"""The model engine against a fake client: record, replay (never spends), spend cap and failure handling."""
import json
from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest

from app.config import Settings
from app.llm import AllowanceExhausted, Budget, Cassette, LiveGate, LLMError, ModelEngine, ReplayMiss, cost_of
from app.retrieval import Hit
from app.sessions import MemorySessions

HITS = [Hit(1, "shipping-options", "Shipping options and costs", "Express shipping takes 2 business days and costs $14.95.", 0.8)]


class FakeStream:
    def __init__(self, chunks):
        self.text_stream = iter(chunks)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return NS(usage=NS(input_tokens=1000, output_tokens=100), stop_reason="end_turn")


class FakeClient:
    def __init__(self):
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        text = json.dumps({"intent": "question", "sentiment": "neutral", "urgency": "low"})
        return NS(content=[NS(type="text", text=text)], usage=NS(input_tokens=400, output_tokens=30))

    def stream(self, **kw):
        self.calls.append(kw)
        return FakeStream(["Express costs ", "$14.95 [1]."])


def engine(tmp_path, mode, replay_only=False, client=None, cap=1.0):
    s = Settings(llm_mode=mode, cassette=str(tmp_path / "c.jsonl"))
    return ModelEngine(s, Cassette(s.cassette), Budget(cap), replay_only, client)


def test_record_then_replay_without_any_call(tmp_path):
    client = FakeClient()
    rec = engine(tmp_path, "record", client=client)
    usage = []
    rec.triage("express price?")
    assert "".join(rec.stream_answer("express price?", HITS, "", usage)) == "Express costs $14.95 [1]."
    assert usage[0].cost_usd == pytest.approx((1000 * 2 + 100 * 10) / 1e6)
    assert "temperature" not in client.calls[1]

    replay = engine(tmp_path, "replay", replay_only=True)
    usage = []
    data, u = replay.triage("express price?")
    assert data["intent"] == "question" and u.cached and u.cost_usd == 0
    assert "".join(replay.stream_answer("express price?", HITS, "", usage)) == "Express costs $14.95 [1]."
    assert usage[0].cached and usage[0].cost_usd == 0


def test_replay_miss_never_reaches_the_network(tmp_path):
    replay = engine(tmp_path, "replay", replay_only=True, client=FakeClient())
    with pytest.raises(ReplayMiss):
        replay.triage("something new")
    with pytest.raises(ReplayMiss):
        list(replay.stream_answer("something new", HITS, "", []))
    assert replay._client.calls == []


def test_spend_cap_blocks_calls(tmp_path):
    client = FakeClient()
    live = engine(tmp_path, "live", client=client, cap=0.001)
    live.budget.add(0.002)
    with pytest.raises(LLMError, match="cap"):
        live.triage("x")
    assert client.calls == []


def test_provider_errors_become_llm_errors(tmp_path):
    class Broken:
        messages = property(lambda self: self)

        def create(self, **kw):
            raise TimeoutError()

    with pytest.raises(LLMError, match="TimeoutError"):
        engine(tmp_path, "live", client=Broken()).triage("x")


def test_auto_mode_serves_recordings_free_and_calls_only_on_a_miss(tmp_path):
    engine(tmp_path, "record", client=FakeClient()).triage("recorded one")
    client = FakeClient()
    auto = engine(tmp_path, "auto", client=client, cap=0)  # no allowance at all
    assert auto.triage("recorded one")[1].cached and client.calls == []
    with pytest.raises(AllowanceExhausted):
        auto.triage("something new")
    funded = engine(tmp_path, "auto", client=client)
    assert not funded.triage("something new")[1].cached and len(client.calls) == 1
    assert "something new" not in (tmp_path / "c.jsonl").read_text()  # auto never records


def test_visitor_limit_counts_messages_not_calls():
    sessions = MemorySessions()
    first = LiveGate(sessions, "203.0.113.9", 1)
    first.check()
    first.check()  # same message
    with pytest.raises(AllowanceExhausted) as caught:
        LiveGate(sessions, "203.0.113.9", 1).check()
    assert caught.value.scope == "visitor"
    LiveGate(sessions, "198.51.100.2", 1).check()  # someone else is unaffected
    assert not any("203.0.113.9" in key for key in sessions._counts)


def test_auto_engines_depend_on_the_key(tmp_path):
    (tmp_path / "c.jsonl").write_text("")
    path = str(tmp_path / "c.jsonl")
    assert Settings(llm_mode="auto", anthropic_key="k", cassette=path).engines == ["live", "rules"]
    assert Settings(llm_mode="auto", anthropic_key="", cassette=path).engines == ["recorded", "rules"]


class Rejected:
    messages = property(lambda self: self)

    def create(self, **kw):
        raise PermissionError("invalid x-api-key sk-ant-secret")

    stream = create


def test_model_failures_are_logged_without_the_provider_message(tmp_path, caplog):
    live = engine(tmp_path, "live", client=Rejected())
    for call in (lambda: live.triage("x"), lambda: list(live.stream_answer("x", HITS, "", []))):
        caplog.clear()
        with pytest.raises(LLMError):
            call()
        assert "PermissionError" in caplog.text and "WARNING" in caplog.text and "sk-ant" not in caplog.text


def test_a_visitors_bad_key_is_not_logged_as_a_fault(tmp_path, caplog, monkeypatch):
    monkeypatch.setattr(ModelEngine, "_make_client", lambda self, api_key="": Rejected())
    with pytest.raises(LLMError):
        engine(tmp_path, "auto").with_key("sk-ant-x").triage("x")
    assert caplog.text == ""


def test_simultaneous_calls_cannot_run_past_the_cap(tmp_path):
    """The first call reserves its likely cost, so the others see the cap as reached while it is still running."""
    import threading

    entered, release = threading.Event(), threading.Event()

    class Slow(FakeClient):
        def create(self, **kw):
            entered.set()
            release.wait(5)
            return super().create(**kw)

    client = Slow()
    live = engine(tmp_path, "live", client=client, cap=0.00001)
    first = threading.Thread(target=live.triage, args=("x",))
    first.start()
    assert entered.wait(5)
    with pytest.raises(AllowanceExhausted):
        live.triage("y")
    release.set()
    first.join()
    assert len(client.calls) == 1 and live.budget.spent == pytest.approx((400 * 0.1 + 30 * 0.5) / 1e6)


def test_a_failed_call_frees_its_reservation(tmp_path):
    live = engine(tmp_path, "live", client=Rejected(), cap=0.00001)
    for _ in range(2):
        with pytest.raises(LLMError, match="PermissionError"):  # not AllowanceExhausted the second time
            live.triage("x")
    assert live.budget.spent == 0


def test_a_billed_but_unusable_reply_is_counted(tmp_path):
    class Garbled(FakeClient):
        def create(self, **kw):
            return NS(content=[NS(type="text", text='{"intent": "que')], usage=NS(input_tokens=1000, output_tokens=200))

    live = engine(tmp_path, "live", client=Garbled())
    with pytest.raises(LLMError):
        live.triage("x")
    assert live.budget.spent == pytest.approx((1000 * 0.1 + 200 * 0.5) / 1e6)


def test_a_reply_cut_off_midway_is_counted(tmp_path):
    class Cut(FakeStream):
        def get_final_message(self):
            raise ConnectionError()

    class Client(FakeClient):
        def stream(self, **kw):
            return Cut(["Express costs ", "$14.95 [1]."])

    live = engine(tmp_path, "live", client=Client())
    with pytest.raises(LLMError):
        list(live.stream_answer("express price?", HITS, "", []))
    assert live.budget.spent > 0


def test_the_budget_starts_from_what_was_already_spent_today():
    sessions = MemorySessions()
    Budget(1.0, sessions).add(0.4)
    assert Budget(1.0, sessions).spent == pytest.approx(0.4)


def answer(e, usage=None):
    return "".join(e.stream_answer("express price?", HITS, "", [] if usage is None else usage))


def test_answers_are_asked_in_a_form_sonnet_5_6_accepts(tmp_path):
    """It cannot turn thinking off (disabled and between_tools are a 400), and thinking uses up max_tokens."""
    client = FakeClient()
    answer(engine(tmp_path, "live", client=client))
    call = client.calls[0]
    assert call["model"] == "claude-sonnet-5-6" and call["thinking"] == {"type": "adaptive"}
    assert call["output_config"] == {"effort": "low"} and call["max_tokens"] >= 1500


def test_every_model_in_use_counts_towards_the_spend_cap():
    s = Settings()
    for model in (s.triage_model, s.answer_model, s.summary_model):
        assert cost_of(model, 1000, 1000) > 0, model


def record_with(tmp_path, model):
    s = Settings(llm_mode="record", cassette=str(tmp_path / "c.jsonl"), answer_model=model)
    answer(ModelEngine(s, Cassette(s.cassette), Budget(1.0), False, FakeClient()))


@pytest.mark.parametrize("mode,replay_only", [("replay", True), ("auto", False)])
def test_answers_recorded_on_sonnet_5_5_still_replay_under_their_own_name(tmp_path, mode, replay_only):
    record_with(tmp_path, "claude-sonnet-5-5")
    client, usage = FakeClient(), []
    assert answer(engine(tmp_path, mode, replay_only, client), usage) == "Express costs $14.95 [1]."
    assert usage[0].model == "claude-sonnet-5-5" and usage[0].cached and client.calls == []


def test_recording_asks_the_current_model_even_if_an_older_one_was_recorded(tmp_path):
    record_with(tmp_path, "claude-sonnet-5-5")
    client = FakeClient()
    answer(engine(tmp_path, "record", client=client))
    assert [c["model"] for c in client.calls] == ["claude-sonnet-5-6"]


def test_a_newer_recording_wins_over_the_sonnet_5_5_one(tmp_path):
    for model in ("claude-sonnet-5-5", "claude-sonnet-5-6"):
        record_with(tmp_path, model)
    usage = []
    answer(engine(tmp_path, "replay", True), usage)
    assert usage[0].model == "claude-sonnet-5-6"


def test_an_answer_lost_while_thinking_is_charged_at_its_upper_limit(tmp_path):
    """Thinking is billed but sends no text, so nothing that arrived shows what the call cost."""
    class Lost(FakeStream):
        def get_final_message(self):
            raise ConnectionError()

    class Client(FakeClient):
        def stream(self, **kw):
            self.calls.append(kw)
            return Lost([])

    client = Client()
    live = engine(tmp_path, "live", client=client)
    with pytest.raises(LLMError):
        answer(live)
    assert live.budget.spent >= cost_of("claude-sonnet-5-6", 0, client.calls[0]["max_tokens"]) > 0


def test_running_out_of_tokens_while_thinking_is_a_model_failure(tmp_path):
    class Spent(FakeStream):
        def get_final_message(self):
            return NS(usage=NS(input_tokens=1000, output_tokens=1500), stop_reason="max_tokens")

    class Client(FakeClient):
        def stream(self, **kw):
            return Spent([])

    live = engine(tmp_path, "live", client=Client())
    with pytest.raises(LLMError, match="ran out"):
        answer(live)
    assert live.budget.spent == pytest.approx((1000 * 2 + 1500 * 10) / 1e6)


# --- What Homelab reads to alert on Slack (app/service_status.py) ---

def refusal(status, message="no"):
    """The provider's real error for an HTTP status."""
    http = anthropic.Anthropic(api_key="sk-ant-test", base_url="http://test", max_retries=0, http_client=httpx2.Client(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(status, json={"error": {"type": "x", "message": message}}))))
    with pytest.raises(anthropic.APIStatusError) as caught:
        http.messages.create(model="m", max_tokens=1, messages=[{"role": "user", "content": "x"}])
    return caught.value


class Refusing(FakeClient):
    """Refuses every call, or only those to one model."""

    def __init__(self, error, model=None):
        super().__init__()
        self.error, self.model = error, model

    def create(self, **kw):
        if self.model in (None, kw["model"]):
            raise self.error
        return super().create(**kw)

    def stream(self, **kw):
        if self.model in (None, kw["model"]):
            raise self.error
        return super().stream(**kw)


def states(capfd):
    lines = [x for x in capfd.readouterr().err.splitlines() if x.startswith("HOMELAB_ALERT ")]
    reports = [json.loads(x.removeprefix("HOMELAB_ALERT ")) for x in lines]
    assert all(set(r) == {"service", "state"} and r["service"] == "claude" for r in reports)
    return [r["state"] for r in reports]


def fail_both(e):
    with pytest.raises(LLMError):
        e.triage("hi")
    with pytest.raises(LLMError):
        answer(e)


@pytest.mark.parametrize("status, message, state", [
    (401, "invalid x-api-key", "key"), (400, "Your credit balance is too low to access the Anthropic API.", "credit")])
def test_a_refused_shared_key_is_reported_for_triage_and_answers(tmp_path, capfd, status, message, state):
    fail_both(engine(tmp_path, "auto", client=Refusing(refusal(status, message))))
    assert states(capfd) == [state, state]


@pytest.mark.parametrize("status", [429, 500, 529])
def test_problems_that_pass_by_themselves_are_not_reported(tmp_path, capfd, status):
    fail_both(engine(tmp_path, "auto", client=Refusing(refusal(status, "Overloaded"))))
    assert states(capfd) == []


def test_working_calls_are_reported_and_replays_are_not(tmp_path, capfd):
    rec = engine(tmp_path, "record", client=FakeClient())
    rec.triage("hi")
    answer(rec)
    assert states(capfd) == ["ok", "ok"]
    rec.triage("hi")
    answer(rec)
    assert states(capfd) == []


def test_an_unreadable_reply_still_means_the_service_works(tmp_path, capfd):
    class Garbled(FakeClient):
        def create(self, **kw):
            return NS(content=[NS(type="text", text="not json")], usage=NS(input_tokens=1, output_tokens=1))

    with pytest.raises(LLMError):
        engine(tmp_path, "auto", client=Garbled()).triage("hi")
    assert states(capfd) == ["ok"]


def test_the_spend_cap_is_not_reported(tmp_path, capfd):
    fail_both(engine(tmp_path, "auto", client=FakeClient(), cap=0))
    assert states(capfd) == []


def test_calls_with_a_visitors_key_are_never_reported(tmp_path, capfd, monkeypatch):
    clients = iter([Refusing(refusal(401)), FakeClient()])
    monkeypatch.setattr(ModelEngine, "_make_client", lambda self, key="": next(clients))
    shared = engine(tmp_path, "auto", client=FakeClient())
    fail_both(shared.with_key("sk-ant-visitor"))
    own = shared.with_key("sk-ant-visitor")
    own.triage("hi")
    answer(own)
    assert states(capfd) == []


def test_one_missing_model_is_not_reported_as_fixed_by_the_other(tmp_path, capfd):
    """Triage and answers use different models. Without this, every message would report broken and working again."""
    s = Settings()
    client = Refusing(refusal(404, "model: gone"), model=s.answer_model)
    e = engine(tmp_path, "auto", client=client)
    with pytest.raises(LLMError):
        answer(e)
    e.triage("hi")
    assert states(capfd) == ["model"]
    client.model = "nothing"
    answer(e)
    e.triage("hi")
    assert states(capfd) == ["ok", "ok"]

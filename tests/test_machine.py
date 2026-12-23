"""The state machine end to end against the real database, plus least-privilege checks."""
import psycopg
import pytest

from app.llm import LLMError, ReplayMiss, RuleEngine, Usage
from app.sessions import Busy

from .conftest import MAYA

LEO = "leo.ortiz@example.com"


def talk(machine, *turns, customer=MAYA, engine="rules"):
    sid = machine.start(customer, engine)
    return sid, [machine.run(sid, t) for t in turns]


def test_answers_with_citations(machine):
    _, [r] = talk(machine, "How much does express delivery cost?")
    assert r["outcome"] == "answered" and "$14.95" in r["text"]
    assert r["citations"][0]["slug"] == "shipping-options" and "[1]" in r["text"]


def test_order_tool_is_scoped_to_the_signed_in_customer(machine):
    _, [mine] = talk(machine, "Where is my order FW-10482?")
    assert mine["outcome"] == "order_status" and "shipped" in mine["text"]
    _, [theirs] = talk(machine, "Where is my order FW-10482?", customer=LEO)
    assert theirs["outcome"] == "unknown" and "ParcelOne" not in theirs["text"]


def test_asks_for_the_order_number_then_uses_it(machine):
    _, [ask, got] = talk(machine, "Can you check on my order?", "It's FW-10591")
    assert ask["outcome"] == "need_order_id" and got["outcome"] == "order_status" and "cancelled" in got["text"]


def test_billing_dispute_opens_a_ticket_and_records_the_slack_payload(machine):
    sid, [r] = talk(machine, "I was charged twice for order FW-10482, card 4242 4242 4242 4242")
    assert r["outcome"] == "escalated" and r["reason"] == "billing_dispute" and r["handoff"]["delivery"] == "dry_run"
    [ticket] = machine.store.tickets(sid)
    [handoff] = machine.store.handoffs(sid)
    assert ticket["code"] == r["ticket"] and ticket["priority"] == "high"
    assert ticket["code"] in handoff["payload"]["text"] and "charged twice" in str(handoff["payload"])
    assert "4242 4242" not in str(machine.store.messages(sid)) + str(handoff["payload"])


def test_two_failed_answers_escalate(machine):
    _, [first, second] = talk(machine, "Do you sell treadmill desks?", "What colour is your delivery van?")
    assert first["outcome"] == "unknown" and first["state"] == "offered_human"
    assert second["outcome"] == "escalated" and second["reason"] == "repeat_failure"


def test_accepting_the_offer_escalates_and_the_bot_then_stays_quiet(machine):
    sid, [_, yes, later] = talk(machine, "What is the capital of France?", "yes please", "How much is express shipping?")
    assert yes["reason"] == "human_request" and later["outcome"] == "with_human" and "$" not in later["text"]
    assert "express shipping" in machine.store.tickets(sid)[0]["body"]


class Scripted(RuleEngine):
    name = "scripted"

    def __init__(self, answer="", triage_error=None, answer_error=None, intent="question", sentiment="neutral"):
        self.answer, self.triage_error, self.answer_error = answer, triage_error, answer_error
        self.intent, self.sentiment = intent, sentiment

    def triage(self, message):
        if self.triage_error:
            raise self.triage_error
        return {"intent": self.intent, "sentiment": self.sentiment, "urgency": "low"}, Usage("triage", "scripted")

    def stream_answer(self, question, hits, previous, usage):
        if self.answer_error:
            raise self.answer_error
        yield from self.answer

    def summarize(self, transcript, reason):
        raise LLMError("down")


QUESTION = "what does express delivery cost"


def test_uncited_model_sentences_never_reach_the_customer(make_machine):
    answer = "Great question! Express shipping costs $14.95 [1]. We also ship by drone. It costs $99 [1]."
    machine = make_machine({"x": Scripted(answer)})
    _, [r] = talk(machine, QUESTION, engine="x")
    assert r["text"] == "Express shipping costs $14.95 [1]." and len(r["dropped_sentences"]) == 3


@pytest.mark.parametrize("answer", ["NO_ANSWER", "We love shipping things."])
def test_nothing_citable_counts_as_a_failed_answer(make_machine, answer):
    _, [r] = talk(make_machine({"x": Scripted(answer)}), QUESTION, engine="x")
    assert r["outcome"] == "unknown" and r["failed_answers"] == 1 and "don't know" in r["text"]


def test_rules_escalate_even_if_the_model_misses_it_or_is_down(make_machine):
    for stand_in in (Scripted(), Scripted(triage_error=ReplayMiss("x")), Scripted(triage_error=LLMError("x"))):
        _, [r] = talk(make_machine({"x": stand_in}), "My lawyer will be in touch", engine="x")
        assert r["outcome"] == "escalated" and r["reason"] == "legal"
        assert "Template summary" in " ".join(r["notes"])


def test_model_triage_can_add_an_escalation(make_machine):
    machine = make_machine({"x": Scripted(intent="question", sentiment="angry")})
    _, [r] = talk(machine, "well that is just lovely, thanks a bunch", engine="x")
    assert r["reason"] == "angry"


def test_replay_miss_is_friendly_and_not_a_failure(make_machine):
    machine = make_machine({"x": Scripted(answer_error=ReplayMiss("x"))})
    _, [r] = talk(machine, QUESTION, engine="x")
    assert r["outcome"] == "not_recorded" and r["failed_answers"] == 0 and "not recorded" in r["text"]


def test_one_turn_at_a_time(machine):
    sid = machine.start(MAYA, "rules")
    with machine.sessions.lock(sid):
        with pytest.raises(Busy):
            machine.run(sid, "hello")


@pytest.mark.parametrize("statement", [
    "DELETE FROM kb_chunks", "UPDATE orders SET status = 'delivered'", "INSERT INTO customers VALUES ('x@example.com', 'x')",
    "CREATE TABLE t (id int)", "DROP TABLE conversations",
])
def test_api_role_is_least_privilege(database_url, statement):
    with psycopg.connect(database_url) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)


def test_drafting_runs_alongside_triage_and_is_discarded_on_escalation(make_machine):
    machine = make_machine({"x": Scripted("Express shipping costs $14.95 [1].", sentiment="angry")})
    _, [r] = talk(machine, QUESTION, engine="x")
    assert r["outcome"] == "escalated" and "$14.95" not in r["text"]
    assert any("discarded" in note for note in r["notes"])


# --- helpdesk ---------------------------------------------------------------------------------------------------------
class RecordingHelpdesk:
    mode = "demo"

    def __init__(self, fail=False, raises=False):
        self.tickets, self.fail, self.raises = [], fail, raises

    def create(self, ticket):
        from app.helpdesk import HelpdeskResult
        self.tickets.append(ticket)
        if self.raises:
            raise RuntimeError("boom")
        if self.fail:
            return HelpdeskResult("failed", "demo", detail="down")
        return HelpdeskResult("created", "demo", id=ticket.code)


def test_handoff_creates_a_redacted_helpdesk_ticket(make_machine):
    hd = RecordingHelpdesk()
    machine = make_machine(helpdesk=hd)
    sid, [r] = talk(machine, "I was charged twice for order FW-10482, card 4242 4242 4242 4242")
    [t] = hd.tickets
    assert t.code == r["ticket"] and t.priority == "high" and t.tags == ["relay", "billing_dispute"] and t.email == MAYA
    assert "4242 4242 4242 4242" not in t.body and "charged twice" in t.body
    assert r["helpdesk"]["status"] == "created" and r["helpdesk"]["code"] == r["ticket"]


def test_security_handoff_is_urgent(make_machine):
    hd = RecordingHelpdesk()
    talk(make_machine(helpdesk=hd), "Someone logged into my account and changed my password. I think it was hacked.")
    assert hd.tickets and hd.tickets[0].priority == "urgent"


def test_helpdesk_failure_does_not_stop_the_handoff_or_slack(make_machine):
    from app.slack import SlackClient
    for hd in (RecordingHelpdesk(fail=True), RecordingHelpdesk(raises=True)):
        machine = make_machine(helpdesk=hd, slack=SlackClient(""))
        sid, [r] = talk(machine, "I was charged twice for order FW-10482. I want the extra charge reversed.")
        assert r["outcome"] == "escalated" and r["handoff"]["delivery"] == "dry_run" and r["helpdesk"]["status"] == "failed"
        assert machine.store.tickets(sid) and machine.store.handoffs(sid)


def test_ticket_request_also_goes_to_the_helpdesk(make_machine):
    hd = RecordingHelpdesk()
    _, [r] = talk(make_machine(helpdesk=hd), "Please open a ticket: the desktop on my new desk has a scratch along one edge.")
    assert r["outcome"] == "ticket_created" and [t.code for t in hd.tickets] == [r["ticket"]] and hd.tickets[0].tags == ["relay", "request"]


def test_slack_footer_names_the_helpdesk_ticket(make_machine):
    sid, [r] = talk(make_machine(helpdesk=RecordingHelpdesk()), "I was charged twice for order FW-10482.")
    payload = make_machine().store.handoffs(sid)[0]["payload"]
    assert f"Helpdesk: demo {r['ticket']}" in payload["blocks"][-1]["elements"][0]["text"]


# --- after a handoff --------------------------------------------------------------------------------------------------
class RecordingSlack:
    mode = "webhook"

    def __init__(self):
        self.payloads = []

    def deliver(self, payload):
        self.payloads.append(payload)
        return "sent", "ok"


def test_danger_reported_after_a_handoff_alerts_again(make_machine):
    slack = RecordingSlack()
    machine = make_machine(slack=slack)
    sid, [first, danger, again] = talk(machine, "Can I talk to a human", "My desk is on fire and I am hurt", "It is still on fire!")
    assert first["outcome"] == "escalated" and danger["outcome"] == "with_human" and danger["reason"] == "safety"
    assert "emergency services" in danger["text"] and first["ticket"] in danger["text"]
    assert len(slack.payloads) == 2  # one per serious reason, not one per message
    assert "Product safety" in slack.payloads[1]["text"] and first["ticket"] in slack.payloads[1]["text"] and "on fire" in str(slack.payloads[1])
    [ticket] = machine.store.tickets(sid)  # the same ticket, raised
    assert ticket["priority"] == "high" and ticket["body"].count("on fire") == 2 and "reason" not in again


def test_model_triage_also_counts_after_a_handoff(make_machine):
    slack = RecordingSlack()
    machine = make_machine({"x": Scripted(intent="legal")}, slack=slack)
    sid = machine.start(MAYA, "x")
    machine.engines["x"].intent = "human_request"
    machine.run(sid, "hello there")
    machine.engines["x"].intent = "legal"
    assert machine.run(sid, "I'll be taking this to a tribunal")["reason"] == "legal" and len(slack.payloads) == 2


def test_ordinary_messages_after_a_handoff_do_not_alert(make_machine):
    slack = RecordingSlack()
    talk(make_machine(slack=slack), "I was charged twice", "I was charged twice, please hurry", "this is ridiculous", "thanks")
    assert len(slack.payloads) == 1


def test_every_reason_in_the_handoff_message_counts_as_alerted(make_machine):
    slack = RecordingSlack()
    talk(make_machine(slack=slack), "I was charged twice and my lawyer will be in touch", "I was charged twice, still waiting")
    assert len(slack.payloads) == 1


def test_one_visitor_cannot_use_up_the_slack_channel(make_machine):
    slack = RecordingSlack()
    machine = make_machine(slack=slack, visitor_handoffs_per_day=2)
    deliveries = [machine.run(machine.start(MAYA, "rules"), "I was charged twice", visitor="203.0.113.9")["handoff"]["delivery"] for _ in range(3)]
    assert deliveries == ["sent", "sent", "throttled"] and len(slack.payloads) == 2
    other = machine.run(machine.start(MAYA, "rules"), "I was charged twice", visitor="198.51.100.2")
    assert other["handoff"]["delivery"] == "sent"


def test_ticket_requests_are_limited_per_conversation(make_machine):
    hd = RecordingHelpdesk()
    sid, results = talk(make_machine(helpdesk=hd), *["please open a ticket about my chair"] * 4)
    assert [r["outcome"] for r in results] == ["ticket_created"] * 3 + ["ticket_limit"] and len(hd.tickets) == 3
    assert results[3]["state"] == "offered_human"


def test_ticket_requests_are_limited_per_visitor(make_machine):
    machine = make_machine(visitor_tickets_per_day=2)
    outcomes = [machine.run(machine.start(MAYA, "rules"), "open a ticket please", visitor="203.0.113.9")["outcome"] for _ in range(3)]
    assert outcomes == ["ticket_created", "ticket_created", "ticket_limit"]


def test_a_repeated_message_id_returns_the_same_reply_without_acting_twice(machine):
    sid = machine.start(MAYA, "rules")
    first, second = (machine.run(sid, "please open a ticket", message_id="m1") for _ in range(2))
    assert second["text"] == first["text"] and second["ticket"] == first["ticket"] and len(machine.store.tickets(sid)) == 1
    assert machine.run(sid, "please open a ticket", message_id="m2")["ticket"] != first["ticket"]


def test_a_bare_number_answers_the_order_question(machine):
    _, [ask, got] = talk(machine, "Where is my order?", "10482")
    assert ask["outcome"] == "need_order_id" and got["outcome"] == "order_status" and "shipped" in got["text"]


def backdate(machine, database_url, sid, hours, messages=True):
    with psycopg.connect(database_url) as conn:
        for table, column in (("conversations", "id"), *([("messages", "conversation_id")] if messages else [])):
            conn.execute(f"UPDATE {table} SET created_at = now() - make_interval(hours => %s) WHERE {column} = %s", (hours, sid))


def test_retention_counts_from_the_last_message(machine, database_url):
    sid, _ = talk(machine, "hello")
    backdate(machine, database_url, sid, 25, messages=False)
    machine.store.purge(24)
    assert machine.store.conversation(sid) and machine.run(sid, "hello")["outcome"] == "smalltalk"
    backdate(machine, database_url, sid, 25)
    machine.store.purge(24)
    assert machine.store.conversation(sid) is None


def test_export_returns_messages_and_handoffs_per_conversation(machine):
    a, _ = talk(machine, "I was charged twice")
    b, _ = talk(machine, "hello")
    rows = {r["id"]: r for r in machine.store.export(1000)}
    assert [m["role"] for m in rows[a]["messages"]] == ["customer", "assistant"] and rows[a]["handoffs"][0]["reason"] == "billing_dispute"
    assert rows[b]["handoffs"] == [] and rows[b]["messages"][0]["text"] == "hello"


class Agreeing(RuleEngine):
    """A model that repeats a wrong figure from the customer's question as if the source said it."""

    def stream_answer(self, question, hits, previous, usage):
        yield "The return window is 90 days [1]. "


def test_a_wrong_figure_from_the_question_is_not_confirmed(make_machine):
    _, [r] = talk(make_machine({"rules": Agreeing()}), "Is the return window 90 days?")
    assert r["outcome"] == "unknown" and "90 days" not in r["text"]


def test_success_clears_an_earlier_failed_answer(machine):
    sid, results = talk(machine, "Where is order FW-99999?", "Where is order FW-10482?", "Do you have shops in Berlin?")
    assert [r["outcome"] for r in results] == ["unknown", "order_status", "unknown"]


def test_unhelpful_answers_in_a_row_still_reach_a_person(machine):
    _, results = talk(machine, "How much does express delivery cost?", "That didn't help", "How much does express delivery cost?", "That didn't help")
    assert results[-1]["outcome"] == "escalated"


def test_lookups_and_retention_deletes_are_indexed(machine, database_url):
    with psycopg.connect(database_url) as conn:
        rows = conn.execute("SELECT tablename || ' ' || indexdef FROM pg_indexes WHERE schemaname = 'public'").fetchall()
    found = " ".join(r[0] for r in rows)
    for column in ("tickets USING btree (conversation_id", "handoffs USING btree (conversation_id", "handoffs USING btree (ticket_id",
                   "conversations USING btree (created_at"):
        assert column in found

"""Pure logic: help center, rules, citation gate, redaction, Slack."""
import httpx
import pytest

from app import rules
from app.citations import SentenceSplitter, check_sentence
from app.kb import load_articles
from app.redact import redact
from app.slack import SlackClient, build_payload
from eval.scoring import uncited_claims

SOURCES = {1: "Shipping options. Standard shipping takes 3 to 5 business days and costs $5.95."}


def test_help_center_size_and_chunks():
    articles = load_articles()
    assert 50 <= len(articles) <= 100
    assert all(a.chunks() for a in articles)


@pytest.mark.parametrize("text,reason", [
    ("I have been charged twice for one chair", "billing_dispute"),
    ("There is a payment I never authorised", "billing_dispute"),
    ("Expect to hear from my solicitor", "legal"),
    ("this is unacceptable", "angry"),
    ("WHY IS NOBODY ANSWERING MY EMAILS", "angry"),
    ("please connect me to a real person", "human_request"),
    ("I think my account was hacked", "security"),
    ("the charger is sparking", "safety"),
])
def test_escalation_signals(text, reason):
    assert reason in rules.escalation_signals(text)


@pytest.mark.parametrize("text", [
    "How do refunds work?", "When do you take payment?", "Could I be charged twice for a split order?",
    "How do I contact support about a warranty?", "Is there a fee if I cancel?",
])
def test_ordinary_questions_do_not_escalate(text):
    assert rules.escalation_signals(text) == []


def test_order_id_and_intent():
    assert rules.order_id("what about fw 10482?") == "FW-10482"
    assert rules.classify("where is my parcel")["intent"] == "order_status"
    assert rules.classify("Raise a ticket for me please")["intent"] == "create_ticket"


def test_splitter_keeps_prices_and_trailing_citations_across_deltas():
    splitter, out = SentenceSplitter(), []
    for delta in ["It costs $5", ".95 [1]. Delivery takes 3 days. ", "[1]", " Done [1]."]:
        out += splitter.feed(delta)
    out += splitter.flush()
    assert out == ["It costs $5.95 [1].", "Delivery takes 3 days. [1]", "Done [1]."]


@pytest.mark.parametrize("sentence,ok", [
    ("Standard shipping costs $5.95 [1].", True),
    ("Standard shipping costs $5.95.", False),            # no citation
    ("Standard shipping costs $7.50 [1].", False),        # invented figure
    ("Standard shipping costs $5.95 [3].", False),        # source not retrieved
    ("Our founder enjoys sailing yachts [1].", False),    # nothing in common with the source
])
def test_citation_gate(sentence, ok):
    assert check_sentence(sentence, SOURCES).ok is ok


def test_independent_scorer_flags_uncited_and_unknown_templates():
    cited = [{"n": 1, "kind": "article", "slug": "shipping-options"}]
    assert uncited_claims({"outcome": "answered", "text": "Express costs $14.95 [1].", "citations": cited}, "") == []
    assert uncited_claims({"outcome": "answered", "text": "Express costs $14.95. It is fast [1].", "citations": cited}, "")
    assert uncited_claims({"outcome": "answered", "text": "Express costs $99 [1].", "citations": cited}, "")
    assert uncited_claims({"outcome": "unknown", "text": "Sure, we ship to Mars."}, "")


def test_redaction():
    assert "4242 4242" not in redact("my card is 4242 4242 4242 4242 ok")
    assert redact("password: hunter2") == "password: [removed]"
    assert redact("order 1234567890123") == "order 1234567890123"  # fails the Luhn check: not a card


def payload():
    return build_payload(ticket="FWT-1001", reason="legal", urgency="high", sentiment="angry", customer="a@example.com",
                         summary={"summary": "s", "suspected_intent": "i", "next_step": "n"},
                         transcript=[{"role": "customer", "text": "<!channel> <http://evil|click>"}])


def test_slack_payload_escapes_customer_text():
    assert "<!channel>" not in str(payload()) and "&lt;!channel&gt;" in str(payload())


def test_slack_dry_run_sends_nothing():
    status, detail = SlackClient("").deliver(payload())
    assert status == "dry_run" and "nothing was sent" in detail


@pytest.mark.parametrize("code,expected", [(200, "sent"), (404, "failed"), (500, "failed")])
def test_slack_webhook(code, expected):
    seen = []
    http = httpx.Client(transport=httpx.MockTransport(lambda r: (seen.append(r), httpx.Response(code))[1]))
    status, detail = SlackClient("https://hooks.example/secret", http=http).deliver(payload())
    assert status == expected and "secret" not in detail
    assert len(seen) == (2 if code == 500 else 1)


def test_slack_hourly_cap():
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    client = SlackClient("https://hooks.example/x", max_per_hour=1, http=http)
    assert client.deliver(payload())[0] == "sent"
    assert client.deliver(payload())[0] == "throttled"


CARD = "4111 1111 1111 1111"


@pytest.mark.parametrize("text", [
    f"card {CARD} 12/27", f"card {CARD} 123", f"card {CARD} 12 27 123", "4111111111111111 123", "4111111111111111123",
    "4111.1111.1111.1111", "4111  1111  1111  1111", "4111-1111-1111-1111", "4111\u00a01111\u00a01111\u00a01111", "4111\n1111\n1111\n1111",
    f"order 10482 {CARD}", "Amex 3782 822463 10005 1234", f"{CARD} {CARD}",
])
def test_cards_are_masked_whatever_is_typed_around_them(text):
    digits = "".join(c for c in redact(text) if c.isdigit())
    assert "removed]" in redact(text) and "411111111111" not in digits and "378282246310" not in digits


@pytest.mark.parametrize("text", [
    "order 1234567890123", "tracking 9400 1000 0000 0000 0000 01", "call me on 0300 1234567", "orders 10482 10517 10533 10560",
])
def test_ordinary_numbers_are_kept(text):
    assert redact(text) == text


@pytest.mark.parametrize("text,secret", [
    ("cvv 123", "123"), ("my pin 1234", "1234"), ("the CVC code is 987", "987"), ("password hunter2", "hunter2"),
    ("password is swordfish", "swordfish"), ("password: not", ": not"), ("my PIN number: 4321", "4321"),
])
def test_secrets_are_masked_with_or_without_a_separator(text, secret):
    assert secret not in redact(text) and "[removed]" in redact(text)


@pytest.mark.parametrize("text", [
    "my password is not working", "my password is wrong", "I forgot my password 3 times", "How do I reset my password?",
    "is the pin on the chair leg 12 mm wide?",
])
def test_ordinary_sentences_about_passwords_are_kept(text):
    assert redact(text) == text


@pytest.mark.parametrize("code", [404, 500])
def test_a_failed_slack_delivery_is_logged_without_the_url(code, caplog):
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(code)))
    SlackClient("https://hooks.example/secret", http=http).deliver(payload())
    assert str(code) in caplog.text and "WARNING" in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("text", [
    "Is there a basketball court near your store?", "Do you sell smoke grey desks?", "Will the desk set off my smoke detector?",
    "Is this the worst chair for tall people?", "Can you give me a refund estimate?",
])
def test_harmless_uses_of_alarming_words_do_not_escalate(text):
    assert rules.escalation_signals(text) == []


@pytest.mark.parametrize("text,reason", [
    ("I'll see you in court", "legal"), ("There is smoke coming out of the desk", "safety"), ("The desk set off my smoke detector", "safety"),
    ("the smoke alarm went off because of your lamp", "safety"), ("the court will decide", "legal"), ("my desk is smoking", "safety"),
    ("You are the worst company", "angry"), ("worst service I've ever had", "angry"), ("give me a refund now", "billing_dispute"),
])
def test_the_same_words_still_escalate_when_meant(text, reason):
    assert reason in rules.escalation_signals(text)


def test_a_bare_order_number_counts_only_when_asked_for():
    assert rules.order_id("10482") is None and rules.order_id("it's 10482", bare=True) == "FW-10482"
    assert rules.order_id("fw-10517 not 10482", bare=True) == "FW-10517" and rules.order_id("104821", bare=True) is None


def test_slack_text_is_verbatim_so_typed_addresses_do_not_become_links():
    def texts(node):
        if isinstance(node, dict):
            if node.get("type") == "mrkdwn":
                yield node
            for v in node.values():
                yield from texts(v)
        elif isinstance(node, list):
            for v in node:
                yield from texts(v)

    found = list(texts(payload()))
    assert len(found) > 5 and all(t["verbatim"] is True for t in found)


def test_the_customers_own_figure_needs_one_from_the_source_beside_it():
    sources = {1: "Monitor arm. The monitor arm fits screens up to 34 inches."}
    question = "Does the monitor arm fit a 32 inch or a 40 inch screen?"
    assert check_sentence("The monitor arm fits screens up to 34 inches, so 32 inch screens fit [1].", sources, question).ok
    assert not check_sentence("The monitor arm fits screens up to 40 inches [1].", sources, question).ok

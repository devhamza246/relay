"""Helpdesk adapters: tested against a mocked HTTP transport only, never a real Zendesk."""
from __future__ import annotations

import base64

import httpx

from app.config import Settings
from app.helpdesk import DemoHelpdesk, HelpdeskTicket, ZendeskHelpdesk, build_helpdesk, priority_for, zendesk_payload

TOKEN = "tok-" + "z" * 20


def ticket(**kw) -> HelpdeskTicket:
    base = dict(code="FWT-1001", subject="billing_dispute: charged twice", body="Customer: charged twice\nBot: opening a ticket",
                priority="high", tags=["relay", "billing_dispute"], email="maya.chen@example.com", name="Maya Chen")
    return HelpdeskTicket(**{**base, **kw})


def zd(handler, **kw) -> ZendeskHelpdesk:
    return ZendeskHelpdesk(kw.pop("subdomain", "fernwick"), "agent@example.com", TOKEN, http=httpx.Client(transport=httpx.MockTransport(handler)))


def test_priority_mapping():
    assert priority_for("security", "normal") == "urgent" and priority_for("legal", "low") == "urgent"
    assert priority_for("safety", "high") == "urgent"
    assert priority_for("billing_dispute", "high") == "high" and priority_for("human_request", "normal") == "normal"
    assert priority_for("request", "weird") == "normal"


def test_payload_is_zendesk_shaped():
    body = zendesk_payload(ticket())["ticket"]
    assert body["subject"] == "billing_dispute: charged twice" and body["priority"] == "high"
    assert body["comment"]["body"].startswith("Customer: charged twice")
    assert body["requester"] == {"name": "Maya Chen", "email": "maya.chen@example.com"}
    assert body["tags"] == ["relay", "billing_dispute"] and body["external_id"] == "FWT-1001"


def test_payload_truncates_long_text():
    body = zendesk_payload(ticket(subject="s" * 500, body="b" * 70000))["ticket"]
    assert len(body["subject"]) <= 200 and len(body["comment"]["body"]) <= 30000


def test_demo_helpdesk_creates_without_network():
    result = DemoHelpdesk().create(ticket())
    assert result.status == "created" and result.id == "FWT-1001" and result.system == "demo"


def test_zendesk_creates_and_returns_agent_url():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(201, json={"ticket": {"id": 4242}})

    result = zd(handler).create(ticket())
    assert result.status == "created" and result.id == "4242" and result.system == "zendesk"
    assert result.url == "https://fernwick.zendesk.com/agent/tickets/4242"
    req = seen[0]
    assert str(req.url) == "https://fernwick.zendesk.com/api/v2/tickets.json" and req.method == "POST"
    assert base64.b64decode(req.headers["authorization"].split()[1]).decode() == f"agent@example.com/token:{TOKEN}"


def test_zendesk_failures_never_leak_the_token():
    for response in (httpx.Response(401), httpx.Response(422, text=TOKEN), httpx.Response(500)):
        result = zd(lambda req, r=response: r).create(ticket())
        assert result.status == "failed" and TOKEN not in result.detail and TOKEN not in str(result.as_dict())

    def boom(req):
        raise httpx.ConnectError(f"cannot reach {req.url} with {TOKEN}")

    result = zd(boom).create(ticket())
    assert result.status == "failed" and TOKEN not in result.detail and "fernwick" not in result.detail


def test_zendesk_retries_once_on_server_error():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(503) if len(calls) == 1 else httpx.Response(201, json={"ticket": {"id": 7}})

    assert zd(handler).create(ticket()).status == "created" and len(calls) == 2


def test_bad_subdomain_makes_no_request():
    seen = []
    for bad in ["evil.com/x", "a@b", "", "-x", "a" * 64, "x.y", "x/../y"]:
        result = ZendeskHelpdesk(bad, "a@b.c", TOKEN, http=httpx.Client(transport=httpx.MockTransport(lambda r: seen.append(r)))).create(ticket())
        assert result.status == "failed"
    assert not seen


def test_build_helpdesk_needs_all_three_settings():
    assert build_helpdesk(Settings(zendesk_subdomain="x")).mode == "demo"
    assert build_helpdesk(Settings(zendesk_subdomain="x", zendesk_email="a@b.c")).mode == "demo"
    assert build_helpdesk(Settings(zendesk_subdomain="x", zendesk_email="a@b.c", zendesk_api_token=TOKEN)).mode == "zendesk"

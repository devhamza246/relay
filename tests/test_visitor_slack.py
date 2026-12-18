"""Visitor-supplied Slack webhook test: validation, SSRF, no logging, no redirects."""
import logging

import httpx
import pytest

from app.slack import VisitorSlack, parse_visitor_webhook

TAIL = "/".join(["T" + "0" * 8, "B" + "0" * 8, "X" * 24])  # built at runtime: push protection flags webhook-shaped literals
GOOD = "https://hooks.slack.com/services/" + TAIL


@pytest.mark.parametrize("url", [
    "http://hooks.slack.com/services/" + TAIL,
    "https://hooks.slack.com.evil.com/services/" + TAIL,
    "https://evil.com/hooks.slack.com/services/" + TAIL,
    "https://user@hooks.slack.com/services/" + TAIL,
    "https://hooks.slack.com:8443/services/" + TAIL,
    GOOD + "?x=1",
    GOOD + "#f",
    GOOD + "/extra",
    "https://hooks.slack.com/services/../../etc",
    "https://127.0.0.1/services/" + TAIL,
    "https://169.254.169.254/latest/meta-data",
    GOOD + "\nHost: evil",
    " " + GOOD, "", "ftp://hooks.slack.com/services/T0/B0/X", "https://hooks.slack.com/services/" + "A" * 400,
])
def test_rejects_anything_but_a_slack_webhook(url):
    with pytest.raises(ValueError):
        parse_visitor_webhook(url)


def test_accepts_a_slack_webhook():
    assert parse_visitor_webhook(GOOD) == GOOD


def make(handler, resolve=lambda host: ["54.230.1.1"]):
    return VisitorSlack(http=httpx.Client(transport=httpx.MockTransport(handler)), resolver=resolve)


def test_sends_only_the_fixed_demo_payload():
    seen = []
    client = make(lambda r: (seen.append(r), httpx.Response(200))[1])
    status, detail = client.send(GOOD)
    assert status == "sent" and len(seen) == 1
    body = seen[0].content.decode()
    assert "Fictional demo data" in body and "FWT-TEST" in body
    assert str(seen[0].url) == GOOD


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.9", "169.254.169.254", "172.16.0.1", "::1", "fd00::1", "0.0.0.0"])
def test_refuses_hosts_that_resolve_to_private_addresses(ip):
    seen = []
    client = make(lambda r: (seen.append(r), httpx.Response(200))[1], resolve=lambda host: ["54.1.1.1", ip])
    status, detail = client.send(GOOD)
    assert status == "failed" and not seen and "XXXX" not in detail


def test_unresolvable_host_fails_without_sending():
    def boom(host):
        raise OSError("nope")

    status, detail = make(lambda r: httpx.Response(200), resolve=boom).send(GOOD)
    assert status == "failed" and "XXXX" not in detail


def test_redirects_are_not_followed():
    seen = []

    def handler(r):
        seen.append(r)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/"})

    client = VisitorSlack(http=httpx.Client(transport=httpx.MockTransport(handler)), resolver=lambda h: ["54.1.1.1"])
    status, detail = client.send(GOOD)
    assert status == "failed" and len(seen) == 1 and "302" in detail


@pytest.mark.parametrize("code,expected", [(200, "sent"), (403, "failed"), (404, "failed"), (500, "failed")])
def test_slack_answers(code, expected):
    status, detail = make(lambda r: httpx.Response(code)).send(GOOD)
    assert status == expected and "XXXX" not in detail


def test_transport_error_never_leaks_the_url(caplog):
    def handler(r):
        raise httpx.ConnectError("failed to connect to " + str(r.url))

    with caplog.at_level(logging.DEBUG):
        status, detail = make(handler).send(GOOD)
    assert status == "failed" and "XXXX" not in detail and "XXXX" not in caplog.text


def test_httpx_request_logging_does_not_expose_the_url(caplog):
    with caplog.at_level(logging.DEBUG):
        make(lambda r: httpx.Response(200)).send(GOOD)
    assert "XXXX" not in caplog.text

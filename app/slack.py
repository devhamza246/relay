"""Slack handoff: the exact Block Kit payload is always built and stored. It is posted only when SLACK_WEBHOOK_URL is set;
otherwise the delivery is a dry run and says so."""
from __future__ import annotations

import collections
import ipaddress
import logging
import re
import socket
import threading
import time

import httpx

# httpx logs every request URL at INFO, and a webhook URL is a secret: keep it out of the logs.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)
log = logging.getLogger("relay")

LABELS = {"billing_dispute": "Billing dispute", "legal": "Legal", "angry": "Angry customer", "human_request": "Asked for a human",
          "repeat_failure": "Two failed answers", "security": "Account security", "safety": "Product safety"}


def escape(text: str) -> str:
    """Slack mrkdwn escaping: stops customer text from creating links or pinging <!channel>."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _mrkdwn(text: str) -> dict:
    """verbatim: Slack does not turn addresses or #names a customer typed into links."""
    return {"type": "mrkdwn", "text": text, "verbatim": True}


def _section(text: str) -> dict:
    return {"type": "section", "text": _mrkdwn(text[:2900])}


def build_payload(*, ticket: str, reason: str, urgency: str, sentiment: str, customer: str, summary: dict,
                  transcript: list[dict], helpdesk: str = "") -> dict:
    label = LABELS.get(reason, reason)
    lines = [f"*{'Customer' if m['role'] == 'customer' else 'Bot'}:* {escape(m['text'])}" for m in transcript]
    body = "\n".join(lines)
    if len(body) > 2800:  # keep the most recent part
        body = "(earlier messages are in the ticket)\n" + body[-2750:]
    return {
        "text": f"Handoff {ticket}: {label} ({urgency} urgency)",
        "blocks": [
            {"type": "header", "text": {"type": "plain_text", "text": f"Handoff {ticket}: {label}"}},
            {"type": "section", "fields": [
                _mrkdwn(f"*Customer*\n{escape(customer)}"),
                _mrkdwn(f"*Urgency*\n{urgency}"),
                _mrkdwn(f"*Sentiment*\n{sentiment}"),
                _mrkdwn(f"*Suspected intent*\n{escape(summary['suspected_intent'])[:300]}"),
            ]},
            _section(f"*Summary*\n{escape(summary['summary'])}"),
            _section(f"*Suggested next step*\n{escape(summary['next_step'])}"),
            {"type": "divider"},
            _section(f"*Transcript*\n{body}"),
            {"type": "context", "elements": [_mrkdwn("Sent by Relay. Fictional demo data." + (f" Helpdesk: {escape(helpdesk)}" if helpdesk else ""))]},
        ],
    }


class SlackClient:
    def __init__(self, webhook_url: str = "", max_per_hour: int = 20, http: httpx.Client | None = None):
        self.webhook_url, self.max_per_hour = webhook_url, max_per_hour
        self._sent: collections.deque = collections.deque()
        self._lock = threading.Lock()
        self._http = http or httpx.Client(timeout=5)

    @property
    def mode(self) -> str:
        return "webhook" if self.webhook_url else "dry_run"

    def deliver(self, payload: dict) -> tuple[str, str]:
        """Returns (status, detail); status is sent, failed, throttled or dry_run. Never raises."""
        if not self.webhook_url:
            return "dry_run", "No SLACK_WEBHOOK_URL: the payload was recorded, nothing was sent to Slack."
        now = time.monotonic()
        with self._lock:
            while self._sent and now - self._sent[0] > 3600:
                self._sent.popleft()
            if len(self._sent) >= self.max_per_hour:
                log.warning("Slack handoff not sent: hourly limit reached")
                return "throttled", f"Hourly Slack limit ({self.max_per_hour}) reached; the ticket is still open."
            self._sent.append(now)
        detail = ""
        for _ in range(2):
            try:
                resp = self._http.post(self.webhook_url, json=payload)
            except httpx.HTTPError as exc:
                detail = f"request failed: {type(exc).__name__}"  # never include the URL: it is a secret
                continue
            if resp.status_code == 200:
                return "sent", "Slack accepted the message."
            detail = f"Slack returned {resp.status_code}"
            if resp.status_code < 500:
                break
        log.warning("Slack handoff not delivered: %s", detail)
        return "failed", detail


# --- Visitor-supplied webhook ---------------------------------------------------------------------------------------
# A visitor can paste their own Slack incoming webhook and send one fixed, fictional message to it. The URL is a secret:
# it is used for this single request, never stored, logged or echoed back in an error.
VISITOR_WEBHOOK = re.compile(r"https://hooks\.slack\.com/services/T[A-Za-z0-9]{2,32}/B[A-Za-z0-9]{2,32}/[A-Za-z0-9]{8,64}")


def parse_visitor_webhook(url: str) -> str:
    """Strict allow-list: exactly https://hooks.slack.com/services/T../B../.. with nothing before or after it.
    Raises ValueError; the message never contains the URL."""
    if not isinstance(url, str) or len(url) > 200 or not VISITOR_WEBHOOK.fullmatch(url):
        raise ValueError("That is not a Slack incoming webhook URL (https://hooks.slack.com/services/T.../B.../...).")
    return url


def resolve_host(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)})


def demo_payload() -> dict:
    """Fixed fictional content: nothing a visitor typed ever goes into it."""
    return build_payload(
        ticket="FWT-TEST", reason="billing_dispute", urgency="high", sentiment="frustrated", customer="maya.chen@example.com",
        summary={"summary": "Fictional test handoff from the Relay demo. A customer says an order was charged twice.",
                 "suspected_intent": "Reverse a duplicate charge", "next_step": "Nothing to do: this is only a test message."},
        transcript=[{"role": "customer", "text": "I was charged twice for order FW-10482. I want the extra charge reversed."},
                    {"role": "bot", "text": "That needs a person. I have opened ticket FWT-TEST and passed on the details."}])


class VisitorSlack:
    """Sends the demo payload to a visitor's webhook. Redirects are never followed and hosts that resolve to a
    non-public address are refused, so the request can only reach Slack."""

    def __init__(self, http: httpx.Client | None = None, resolver=resolve_host):
        self._http = http or httpx.Client(timeout=5, follow_redirects=False)
        self._resolve = resolver

    def send(self, url: str) -> tuple[str, str]:
        """Returns (status, detail): sent or failed. url must already be parsed. Never raises, never includes the URL."""
        try:
            addresses = self._resolve("hooks.slack.com")
            if not addresses or any(not ipaddress.ip_address(a).is_global for a in addresses):
                return "failed", "Refused: the Slack host did not resolve to a public address."
        except (OSError, ValueError):
            return "failed", "Could not look up hooks.slack.com."
        try:
            resp = self._http.post(url, json=demo_payload(), follow_redirects=False)
        except httpx.HTTPError as exc:
            return "failed", f"Request failed: {type(exc).__name__}"  # never include the URL: it is a secret
        if resp.status_code == 200:
            return "sent", "Slack accepted the test message. Check your channel."
        return "failed", f"Slack returned {resp.status_code}" + (" (the webhook was revoked or is wrong)" if resp.status_code in (403, 404) else "")

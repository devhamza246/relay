"""Helpdesk adapters. A handoff or ticket request is turned into a Zendesk-shaped ticket and created through an adapter:
DemoHelpdesk (the built-in demo, no network) or ZendeskHelpdesk (real Zendesk, only when all three ZENDESK_* settings are set).
Only text that was already redacted reaches an adapter. An adapter never raises and never puts a secret in its detail."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

import httpx

PRIORITIES = ("low", "normal", "high", "urgent")
URGENT_REASONS = {"security", "safety", "legal"}
SUBDOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def priority_for(reason: str, urgency: str) -> str:
    if reason in URGENT_REASONS:
        return "urgent"
    return urgency if urgency in PRIORITIES else "normal"


@dataclass(frozen=True)
class HelpdeskTicket:
    code: str  # Relay's own ticket code, sent as external_id
    subject: str
    body: str  # redacted transcript
    priority: str
    tags: list[str]
    email: str
    name: str = ""


@dataclass(frozen=True)
class HelpdeskResult:
    status: str  # created | failed
    system: str  # demo | zendesk
    id: str = ""
    url: str = ""
    detail: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def zendesk_payload(t: HelpdeskTicket) -> dict:
    """The body of POST /api/v2/tickets.json."""
    tags = [re.sub(r"[^a-z0-9_]", "_", x.lower()) for x in t.tags]
    return {"ticket": {
        "subject": t.subject[:200], "comment": {"body": t.body[:30000]}, "priority": t.priority if t.priority in PRIORITIES else "normal",
        "tags": tags, "requester": {"name": t.name or t.email.split("@")[0], "email": t.email}, "external_id": t.code}}


class DemoHelpdesk:
    """The ticket already lives in Relay's own table; the demo UI shows it as a helpdesk ticket. Nothing leaves the server."""
    mode = "demo"

    def create(self, t: HelpdeskTicket) -> HelpdeskResult:
        return HelpdeskResult("created", "demo", id=t.code, detail="Created in the built-in demo helpdesk.")


class ZendeskHelpdesk:
    mode = "zendesk"

    def __init__(self, subdomain: str, email: str, api_token: str, http: httpx.Client | None = None):
        self.subdomain, self.email, self._token = subdomain, email, api_token
        self._http = http or httpx.Client(timeout=5, follow_redirects=False)

    def create(self, t: HelpdeskTicket) -> HelpdeskResult:
        if not SUBDOMAIN.fullmatch(self.subdomain):
            return HelpdeskResult("failed", "zendesk", detail="ZENDESK_SUBDOMAIN is not a valid Zendesk subdomain.")
        base = f"https://{self.subdomain}.zendesk.com"
        detail = ""
        for _ in range(2):
            try:
                resp = self._http.post(f"{base}/api/v2/tickets.json", json=zendesk_payload(t), auth=(f"{self.email}/token", self._token))
            except httpx.HTTPError as exc:
                detail = f"Request failed: {type(exc).__name__}"  # the exception text may hold the URL or token
                continue
            if resp.status_code in (200, 201):
                try:
                    ticket_id = str(resp.json()["ticket"]["id"])
                except (ValueError, KeyError, TypeError):
                    return HelpdeskResult("failed", "zendesk", detail="Zendesk answered without a ticket id.")
                return HelpdeskResult("created", "zendesk", id=ticket_id, url=f"{base}/agent/tickets/{ticket_id}",
                                      detail="Zendesk accepted the ticket.")
            detail = f"Zendesk returned {resp.status_code}"
            if resp.status_code < 500:
                break
        return HelpdeskResult("failed", "zendesk", detail=detail)


def build_helpdesk(settings) -> DemoHelpdesk | ZendeskHelpdesk:
    if settings.zendesk_subdomain and settings.zendesk_email and settings.zendesk_api_token:
        return ZendeskHelpdesk(settings.zendesk_subdomain, settings.zendesk_email, settings.zendesk_api_token)
    return DemoHelpdesk()


def display_name(email: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[._-]+", email.split("@")[0]) if part)


def ticket_view(row: dict, customer: str, reason: str, result: dict | None) -> dict:
    """What the demo shows for a ticket: a Zendesk-style record. `row` is a tickets row, `result` the stored adapter result."""
    result = result or {}
    return {"id": result.get("id") or row["code"], "external_id": row["code"], "subject": row["subject"], "status": "open" if row["kind"] == "handoff" else "new",
            "priority": priority_for(reason, row["priority"]), "tags": ["relay", reason or row["kind"]],
            "requester": {"name": display_name(customer), "email": customer}, "created_at": row["created_at"],
            "comments": [{"public": False, "body": row["body"]}], "system": result.get("system", "demo"), "url": result.get("url", ""),
            "sync": {"status": result.get("status", "created"), "detail": result.get("detail", "")}}

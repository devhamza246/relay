# Helpdesk integration implementation plan

> For agentic workers: use superpowers:executing-plans; steps use checkboxes.

**Goal:** handoffs and ticket requests create a Zendesk-shaped ticket through a pluggable adapter, visible in the demo UI.
**Architecture:** `app/helpdesk.py` (pure payload builder + `DemoHelpdesk` + `ZendeskHelpdesk`), called from `app/machine.py`; result stored in assistant message meta (no migration); surfaced by `/api/sessions/{sid}` and `/api/status`; rendered in `ui/demo.js`.
**Tech Stack:** FastAPI, httpx (MockTransport in tests), vanilla JS.
**Spec:** docs/superpowers/specs/2026-12-18-helpdesk-integration-design.md

## Global Constraints
- No new dependencies, no schema change. Redaction stays first; only already-redacted text goes to a helpdesk.
- Helpdesk failure never blocks a handoff or Slack. Token never in logs, errors or API output.
- Default is the demo adapter. Env: `ZENDESK_SUBDOMAIN`, `ZENDESK_EMAIL`, `ZENDESK_API_TOKEN`.

## Review Focus
- Subdomain with dots/slashes/`@` (SSRF) is rejected without a request.
- Zendesk 401/422/5xx/transport error -> status `failed`, detail has no token or URL credentials.
- Transcript text containing markup/very long text is truncated, not rejected.
- Partial Zendesk env (only subdomain) falls back to demo.
- Handoff still happens and Slack still posts when the helpdesk raises.

### Task 1: adapter module
**Files:** Create `app/helpdesk.py`, `tests/test_helpdesk.py`; modify `app/config.py` (three settings).
**Produces:** `HelpdeskTicket(code, subject, body, priority, tags, email, name)`; `HelpdeskResult(status, id, url, detail)` with `.as_dict()`; `priority_for(reason, urgency) -> str`; `zendesk_payload(t) -> dict`; `DemoHelpdesk().create(t)`; `ZendeskHelpdesk(subdomain, email, token, http=None).create(t)`; `build_helpdesk(settings)`; `.mode` is `demo`|`zendesk`.
- [ ] Tests (no DB): payload shape (`ticket.subject/comment.body/priority/tags/requester/external_id`), priority mapping (security/safety/legal->urgent), 201 -> created with id+agent url, 401/500/transport -> failed without token in detail, bad subdomain -> failed with zero requests, basic-auth header is `email/token:TOKEN`, `build_helpdesk` partial env -> demo.
- [ ] Implement; run `pytest tests/test_helpdesk.py -q`; commit.

### Task 2: wire into machine, API, Slack footer
**Files:** modify `app/machine.py`, `app/api.py`, `app/slack.py` (optional `helpdesk` ref in footer), `tests/test_machine.py`, `tests/test_api.py` (CI-only: need Postgres).
- [ ] Tests: escalation stores `helpdesk` in message meta and event; failing helpdesk still escalates and delivers Slack; ticket request also creates one; `/api/sessions/{sid}` returns Zendesk-shaped `helpdesk` list; `/api/status` has `helpdesk` mode.
- [ ] Implement `Machine(..., helpdesk=None)` defaulting to `DemoHelpdesk()`; run what can run locally; commit.

### Task 3: UI + README
**Files:** modify `ui/demo.js`, `ui/demo.css`, `ui/index.html`, `tests/test_ui.py` (stub API gains `helpdesk`), `README.md`.
- [ ] UI test: after "Billing dispute" a helpdesk card shows id, status, priority, tags, requester. Implement; README section stating demo adapter default and that real Zendesk is mock-tested only.

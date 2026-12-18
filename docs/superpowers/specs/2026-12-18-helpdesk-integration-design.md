# Helpdesk ticket integration (design)

**Why:** buyers of support agents ask for "integrates with Zendesk / our helpdesk / CRM" and Slack escalation. Relay only had
its own ticket rows and Slack. This adds a pluggable helpdesk adapter so a handoff (or a "please open a ticket" request)
creates a ticket in a helpdesk, with Slack kept as the notification.

**Goals:** Zendesk-shaped ticket (subject, redacted transcript as the first comment, priority, tags, requester, external id);
a built-in demo helpdesk that visitors see fill up in the UI; real Zendesk selectable by env; honest README.
**Non-goals:** two-way sync, reading Zendesk replies, other vendors, OAuth, attachments.
**Anti-goals:** weakening redaction (only already-redacted text is sent), failing a handoff because the helpdesk failed,
logging the API token, a DB schema change.

**Approaches:** (1) adapter interface with `DemoHelpdesk` (view over the existing `tickets` table) and `ZendeskHelpdesk`
(httpx, `POST /api/v2/tickets.json`) (chosen); (2) Zendesk only (rejected: unverifiable demo, needs a paid account);
(3) a separate fake Zendesk service container (rejected: more infra, same message to the buyer).

**Design:**
- `app/helpdesk.py`: `HelpdeskTicket` (subject, body, priority low/normal/high/urgent, tags, requester email+name,
  external_id=Relay code), `HelpdeskResult(status created|failed|dry_run, id, url, detail)`, `zendesk_payload()` (pure),
  `DemoHelpdesk`, `ZendeskHelpdesk` (subdomain `^[a-z0-9-]{1,63}$`, basic auth `email/token:API_TOKEN`, 5 s timeout, one retry
  on 5xx/transport error, never raises, detail never contains the token), `build_helpdesk(settings)`.
- Env: `ZENDESK_SUBDOMAIN`, `ZENDESK_EMAIL`, `ZENDESK_API_TOKEN` (all three, else demo).
- Machine: after the local ticket row exists, call the helpdesk for handoffs and ticket requests; the result goes into the
  assistant message meta (`helpdesk`), so no migration. A failure is recorded and shown; the handoff and Slack still happen.
  Slack footer names the helpdesk ticket.
- API: `/api/status` gains `helpdesk` (`demo`|`zendesk`); `/api/sessions/{sid}` gains `helpdesk`: Zendesk-shaped records.
- UI: "What the human agent receives" shows a helpdesk card (id, status, priority, tags, requester, comment, raw JSON) above
  the Slack message.
- Priority: security, safety, legal -> urgent; other handoffs by urgency (high/normal/low).
**Tested:** mock transport only. Real Zendesk is not verified against a live account; the README says so.

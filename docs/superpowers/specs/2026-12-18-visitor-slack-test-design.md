# Visitor Slack webhook test (design)

**Why:** the live demo has no Slack webhook of its own for visitors to see a real delivery. Let a visitor paste their own
Slack incoming webhook and press "Send test" to watch the handoff message land in their workspace.

**Goals:** strict, SSRF-safe, nothing stored or logged, rate limited, only a fixed fictional demo payload is sent.
**Non-goals:** using the visitor's URL for real handoffs; remembering the URL; any other webhook host.

**Approaches considered:** (1) dedicated endpoint, URL in a request header, single request (chosen: header keeps the URL out of
bodies, query strings and access logs, same pattern as `X-Anthropic-Key`); (2) attach the URL to the session so handoffs post
to it (rejected: stores a secret, bigger abuse surface); (3) client-side send from the browser (rejected: Slack webhooks block
CORS and the CSP forbids it).

**Design:** `POST /api/slack-test` with header `X-Slack-Webhook`. Accept only
`https://hooks.slack.com/services/T…/B…/…` (anchored regex, no port, no userinfo, no query). Resolve the host and refuse any
non-global address. Send with redirects off and a 5 s timeout. Rate limit: per minute (shared limiter) and per day per
visitor (`RELAY_VISITOR_SLACK_TESTS_PER_DAY`, default 5, counted only for valid URLs). Errors never echo the URL. The payload is
built from fixed fictional values; no visitor text. UI: a collapsible "Try it with your own Slack webhook" box with a
password-type input, a "Send test" button and a status line; the URL stays in the input only.

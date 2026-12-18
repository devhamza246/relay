# Relay UI motion: design and plan

Intent: make the demo feel alive and easier to follow by animating the moments where state changes, without changing the dispatch-desk look.

## Where motion earns its place (analysis)
| Moment | Today | Motion |
|---|---|---|
| Baton handoff (bot -> offered -> human) | slides via left/width, nodes static | baton and fill move with transform; nodes light up as it passes; a ring pulses on arrival; status line swaps with a short rise |
| Chat panel open / launcher return | appears instantly | panel eases in from the corner; launcher springs back on close |
| Message arrival | appears instantly | bubbles rise in (8px, 280 ms) |
| Reply finishes | citations/tags snap in | citation chips pop, sources and tags fade up, "Handed to a human" tag stamps in |
| Source excerpt | snaps open | fades up |
| "What the agent decided" | list appears whole | rows rise in with a 35 ms stagger |
| Helpdesk ticket, Slack message | appear whole | stagger in order: ticket, badge, Slack message, JSON |
| Suggestion chips | appear whole | stagger in once the page is ready |
| Send test to Slack | plain text only | inline spinner while sending, check pops on success, error shakes once; button shows busy spinner |
| Page errors / failed message | static box | one short shake |

Out of scope: page-load card entrances (the guided tour measures card rectangles), streaming-token animation (layout churn), decorative loops.

## Rules
- Only `transform` and `opacity` animate; baton and fill use `translateX`/`scaleX` (they previously animated `left`/`width`).
- Durations 150-500 ms, ease-out `cubic-bezier(.22,1,.36,1)`; stagger capped.
- `prefers-reduced-motion: reduce` turns every animation and transition off (page and chat widget).
- No layout shift, no sideways scroll at 375 px; no baton overshoot (it would extend past the rail).
- No new dependencies; vanilla CSS and the existing JS.

## Tests
tests/test_ui.py: baton ends at the rail's human end, panel/messages animate, reduced motion leaves no finite animations, no sideways scroll on a phone, Slack test exposes `data-status` sending/sent/error.

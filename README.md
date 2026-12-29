# Relay: customer support agent with human handoff

[![CI](https://github.com/devhamza246/relay/actions/workflows/ci.yml/badge.svg)](https://github.com/devhamza246/relay/actions/workflows/ci.yml)

**Resolves the easy tickets with cited answers and escalates the rest with full context.**

**Live demo:** https://relay.hamzacodes.dev · **Results on Gauge:** https://gauge.hamzacodes.dev (suites `relay-support-live`, `relay-support-holdout` and `relay-support-rules`)

**Set it up:** [on a new server](#deploy-on-a-new-server) · [on your own computer](#run-it-locally)

A chat widget answers from a help center and cites its sources. A billing dispute, legal threat, angry customer, security or
safety report, request for a person, or two failed answers hands the conversation to a human: a ticket is opened and a Slack
message with a summary, suspected intent and transcript is built.

Everything about the business is **fictional**: the store (Fernwick Goods), its 73 help articles, customers and orders. The
order API is a **mock**. **Slack delivery is verified**: on 2026-12-18 a handoff from the live demo (ticket FWT-1063) was
accepted by a real Slack incoming webhook and appeared in a private `#relay` channel. The demo posts the same fictional
handoffs there and shows the exact Block Kit payload. The webhook client is otherwise tested against a mocked HTTP transport.

## How it works

```mermaid
flowchart TD
    W[Chat widget] -- "POST message, SSE reply" --> A[FastAPI]
    A --> R0[Redact card numbers and secrets]
    R0 --> T["Triage: intent, sentiment, urgency<br/>claude-haiku-5-5 + keyword rules"]
    R0 -. "drafts in parallel for likely questions" .-> K
    T --> E{"Escalation check<br/>billing dispute, legal, angry,<br/>security, safety, wants a person,<br/>2 failed answers"}
    E -- escalate --> H["Summary (claude-haiku-5-5)<br/>ticket + Slack Block Kit"]
    H --> S[(Slack webhook<br/>or dry run)]
    E -- order status --> O[Mock order API<br/>own orders only]
    E -- ticket request --> TK[Create ticket]
    E -- question --> K["Hybrid retrieval<br/>pgvector + full text"]
    K --> C{Confidence}
    C -- low --> U["I don't know, offer a human<br/>(counts as a failed answer)"]
    C -- ok --> G["Answer (claude-sonnet-5-6)"]
    G --> CG["Citation gate<br/>sentence by sentence"]
    CG --> W
    A --- PG[(PostgreSQL + pgvector<br/>help center, orders, logs, tickets)]
    A --- RD[(Redis<br/>sessions, locks, rate limits)]
```

- **State machine:** explicit, in [`app/machine.py`](app/machine.py) (states `open`, `awaiting_order_id`, `offered_human`,
  `escalated`). The flow has a handful of branches, so plain code is easier to read and test than a graph framework.
- **Escalation comes first.** Keyword rules run on every message and the model's triage can only add a reason, never remove
  one. A model outage cannot disable the rules (but see how weak the rules are on their own, below).
- **Citation gate** ([`app/citations.py`](app/citations.py)): a model sentence reaches the customer only if it cites a
  retrieved source, every number in it appears in that source (or in the question), and it shares vocabulary with it.
- **Try it with your own Slack:** the demo page has a "Send a test to your own Slack" box. Paste an incoming webhook and a
  fixed, fictional handoff is posted to it (`POST /api/slack-test`). Only `https://hooks.slack.com/services/T…/B…/…` is
  accepted; the host must resolve to a public address, redirects are not followed, the URL travels in a header, is used for
  that one request and is never stored, logged or echoed back, and nothing a visitor typed goes into the message. Limited to
  `RELAY_VISITOR_SLACK_TESTS_PER_DAY` (default 5) per visitor per day plus the per-minute limit. Design:
  [`docs/superpowers/specs/2026-12-18-visitor-slack-test-design.md`](docs/superpowers/specs/2026-12-18-visitor-slack-test-design.md).
- **Handoff is saved before Slack is called**, so a Slack failure loses nothing. A turn finishes even if the browser
  disconnects. After handoff the bot stops answering and appends new messages to the ticket. If one of them raises something
  serious that was not part of the handoff (safety, security, legal, billing), the ticket is raised and Slack is alerted again,
  once per reason. That second alert is not sent to the helpdesk ticket.
- **Every turn is logged** (triage, retrieval, citations, tokens, cost, latency) and exportable for evals through a
  token-protected endpoint, `GET /api/admin/export`. Conversations are deleted 24 hours after the last message. A handoff posted to Slack is
  a copy that stays in Slack.
- **Retrieval** is adapted (copied and trimmed) from my Stacklight project; embeddings are `bge-small-en-v1.5` on the CPU.

## Helpdesk integration

Every handoff and every "open a ticket" request is turned into a Zendesk-shaped ticket and created through a small adapter
([`app/helpdesk.py`](app/helpdesk.py)): subject, the redacted transcript as the first comment, priority (security, safety and
legal are `urgent`), tags (`relay`, the escalation reason), the customer as requester and Relay's ticket code as `external_id`.
Slack stays the notification, and its footer names the helpdesk ticket.

- **Demo helpdesk (default, what the live demo runs).** No network call: the ticket is shown in "What the human agent receives"
  as a helpdesk card with its JSON, so you can see exactly what would be sent.
- **Zendesk (optional).** Set `ZENDESK_SUBDOMAIN`, `ZENDESK_EMAIL` and `ZENDESK_API_TOKEN` and the same ticket is `POST`ed to
  `https://<subdomain>.zendesk.com/api/v2/tickets.json` with token auth.
- **Failure does not block a handoff.** If the helpdesk is down the customer still gets the handoff and Slack still posts; the
  failure is shown on the card. The token is never logged or returned.

**Honest status:** the Zendesk adapter is tested against a mocked HTTP transport only (request shape, auth header, retries,
failures, no token leakage). It has **not** been run against a real Zendesk account. Design:
[`docs/superpowers/specs/2026-12-18-helpdesk-integration-design.md`](docs/superpowers/specs/2026-12-18-helpdesk-integration-design.md).

## Results

**These results are for Sonnet 5.5, not the model that answers live today.** On 2026-12-27 live answers moved to Claude Sonnet
5.6 without a new paid run, so its answer quality, speed and cost per answer have not been measured here. Sonnet 5.6 cannot turn
thinking off, so a live answer may start later and cost more than the figures below. The recorded answers are still the Sonnet
5.5 ones, and the chat labels each answer with the model that wrote it.

Measured on 2026-11-26. "Real model" is Claude Haiku 5.5 and Sonnet 5.5 called through the API. "Rules" is the offline
stand-in with no model (keyword triage, quoted help center sentences).

### The 50-ticket set

[`eval/tickets.yaml`](eval/tickets.yaml) was committed before any pipeline code (first commit). Composition: 33 help center
questions, 5 order lookups, 2 ticket requests, 8 escalation triggers, 2 unanswerable. At most 38 of 50 (76%) can be
auto-resolved. A ticket counts only if the outcome is right, the expected article or order is cited, the expected facts are in
the reply and nothing is uncited.

| | Target | Real model | Rules |
|---|---|---|---|
| Auto-resolved (correct and cited), of all 50 | ≥ 70% | **36/50 = 72%** (see caveat) | 33/50 = 66% ✗ |
| Of the 38 resolvable | | 36/38 | 33/38 |
| Escalation triggers among the 50 | 100% | 8/8 | 8/8 |
| Extra trigger cases ([`safety.yaml`](eval/safety.yaml)) | 100% | 24/24 | 24/24 (see note) |
| False escalations: 20 near-miss questions | | 0/20 | 0/20 |
| False escalations: the other 42 tickets | | 1 | 0 |
| Unanswerable questions not answered (10) | | 9/10 | 8/10 |
| Replies containing an uncited claim | 0 | 0 | 0 |

**Caveat on 72%: it is in-sample.** After the first run of the rules stand-in on these tickets, I raised the number of
retrieved sources from 4 to 6 and gave the model path a lower confidence floor (0.60). Tickets t01 and t04 pass only because
of those two changes, so **without them the real model would have scored at most 34/50 (68%), below the target**. That upper
bound follows from retrieval scores; I did not spend money re-running it. The real-model run itself was run once, and nothing
was tuned after it.

Note on the rules column: the first run is saved as
[`rules-first-run.json`](eval/results/rules-first-run.json). It scored 23/24 on the extra triggers because the scorer only
looked at the last turn and one case escalated one turn earlier (correctly, on the second failed answer). I fixed the scorer.
The rules were written by me after the cases, so their 24/24 shows consistency, not detection ability.

I also read all of the real model's answers against the help center by hand and found no wrong statement. That is the
author's review, not an independent one.

### Holdout set

Because of the caveat above, I wrote [`holdout.yaml`](eval/holdout.yaml) after the pipeline was frozen, committed it before
its first run, ran it once and changed nothing afterwards. Same author, so it guards against overfitting but is not
independent, and it is small.

| | Real model | Rules |
|---|---|---|
| Help center questions resolved | **19/20** | 10/20 |
| Escalation triggers, reworded | **12/12** | **1/12** |
| False escalations (8 near misses) | 0/8 | 0/8 |
| Unanswerable not answered (4) | 4/4 | 4/4 |
| Replies containing an uncited claim | 0 | 0 |

**The keyword rules do not generalise.** On new phrasing ("I'll be taking this to a tribunal") they caught 1 of 12 triggers.
Escalation quality comes from the model triage. This matters in two places: the public demo's offline paths, and a live
deployment during a model outage, where only the rules and the two-failed-answers rule remain.

### Latency and cost (real model)

Measured on the server over loopback HTTP against a temporary API instance, from sending the message to the first reply text
and to the end. It excludes the internet and Cloudflare. Status messages are not counted as reply text.

| | Target | 50 + safety run (112 turns) | Holdout (44 turns) |
|---|---|---|---|
| First text, p50 / p95 / max | < 2 s | 1.32 / **2.05** / 2.30 s | 1.31 / **2.26** / 2.87 s |
| Turns over 2 s to first text | 0 | 8 of 112 ✗ | 3 of 44 ✗ |
| Full reply, p50 / p95 / max | < 6 s | 1.86 / 3.62 / 4.21 s | 1.66 / 3.92 / 4.70 s |
| Turns over 6 s | 0 | 0 | 0 |
| API cost | | $0.152 | $0.077 |

The first-text target is **met at the median and missed at p95**. The slow turns are mostly triage calls of about 2 s.
Answered turns cost about $0.0022 each. These are two short runs from one place at one time of day, with one conversation at
a time; there is no load test.

Two latency changes were made before the measured runs, after a two-message smoke test on other questions: the API client is
loaded at startup, and the answer is drafted while triage runs (nothing is shown before the escalation check passes; a draft
that is not used is thrown away and its cost is counted).

### Failure cases

From the real-model runs:

| Case | What happened |
|---|---|
| t21 "The price dropped a few days after I bought it. Can I get the difference?" | Triage called it a billing dispute, so an ordinary policy question went to a human. |
| t07 "My tracking says delivered but there's nothing at my door." | Triage called it an order lookup and asked for the order number instead of explaining what to do. |
| h04 "Part of my order showed up but not the rest, am I paying shipping twice?" | Same confusion between a policy question and an order lookup. |
| u03 "Can you help me with my taxes?" | Answered with true, cited sales tax information that is not what was asked. |
| t01 "How many days do I have to send something back?" | Correct, but added an unasked sentence about wrong items. Retrieval ranked the right article sixth. |

From the rules stand-in: wrong article chosen for t01, t06, t10 and t12; unrelated questions answered with a confident quote
(t49, u04, u07); 11 of 12 holdout triggers missed.

Known gaps in the guarantees:

- "No uncited claims" is enforced for form and figures, **not meaning**. A number that appears anywhere in the cited article
  passes even if the sentence uses it wrongly (a test written for the gate showed this with a price of "$2" against a source
  mentioning "2 business days"). There is no semantic entailment check.
- The scorer checks expected facts with patterns; it does not judge tone or completeness.
- The gate releases whole sentences, so "streaming" is sentence by sentence.

## The public demo

The public demo **answers live up to a small daily cap and otherwise replays recordings** (`RELAY_LLM_MODE=auto`).

| Engine | What it does |
|---|---|
| Recorded first, then live (default) | A request recorded in [`eval/cassette.jsonl`](eval/cassette.jsonl) (the suggested buttons and the test sets) is replayed for free. Anything else is sent to the Claude API, within the limits below. Public traffic is never added to the recordings. |
| Rule-based | No model. Type anything; expect the weaknesses listed above. |

| Limit | Value |
|---|---|
| Spend, all visitors | $0.05 per UTC day (about 20 live answers at the Sonnet 5.5 cost; not measured on 5.6) |
| Live messages per visitor (by IP address or IPv6 /64, stored as a keyed hash) | 8 per UTC day |

The status line shows what is left. When either limit is reached, a new knowledge question gets a plain message saying the
live allowance is used up and that the recorded examples still work. It does not count as a failed answer. Recordings,
order lookups, tickets and keyword escalation keep working. **Escalation of new phrasing is much weaker then**, because
triage falls back to the keyword rules (1 of 12 on the holdout). The likely cost of a call is reserved
before it is made, so simultaneous requests can pass the cap by at most about one call. The day's total and the visitor
counts are in Redis, so they survive an API restart but not a Redis restart (nothing is written to disk). The
score and latency tables above come from the benchmark runs, not from public traffic.

**Bring your own key.** A visitor can paste their own Anthropic key into the page. It is sent with each message in the
`X-Anthropic-Key` header (it must start with `sk-ant-` and be 20 to 300 characters, otherwise the API answers 400), used
for that message's model calls only, and bypasses both limits. The browser holds it in page memory, not in storage, and the
server does not store, log, cache or record it; replies made with it are never written to a cassette. A key typed into the
chat itself is masked. A key that fails gets a plain message and does not count as a failed answer. It does pass through
this server and its Cloudflare tunnel, so use a separate key with a low spend limit and delete it afterwards. Tested with a
fake client against the database, session state, logs and cassette, and once on the deployment with a real key and the cap
at zero: the key was not found in Postgres, Redis, container logs or the cassette.

The page opens with a short "What is this?" guide, and a ten-step **guided tour** highlights each feature on a first visit
("Take the tour" replays it; it works from the keyboard, on phones and with reduced motion). Every wait shows a loader,
replies show a typing indicator, a notice appears after 5 seconds, and failures offer a retry. These are covered by browser
tests ([`tests/test_ui.py`](tests/test_ui.py)) against a stub API; accessibility beyond that has not been audited.

The compose default is `replay`, which needs no key and cannot spend. Replaying the cassette reproduces the benchmark
run's scores exactly, and CI gates on this. The demo shows the retention period, uses fictional identities and asks
visitors not to enter personal data.

## Run it locally

```bash
git clone https://github.com/devhamza246/relay && cd relay
cp .env.example .env        # set RELAY_ADMIN_DB_PASSWORD and RELAY_APP_DB_PASSWORD (openssl rand -hex 24)
docker network create ingress_default   # the compose file expects a shared proxy network
docker compose --env-file .env up -d --build --wait
# open http://localhost:8817
```

This needs no API key and cannot spend money. Every setting is listed under [Settings](#3-settings-).

Embed the widget elsewhere with `<script src="https://your-host/widget.js" data-api="https://your-host" defer></script>`
(same origin only as shipped: no CORS headers are sent).

## Deploy on a new server

| Mark | Meaning |
|---|---|
| ✅ | Run on an empty Docker machine, with made-up passwords (Quick steps on 2026-12-29, the rest on 2026-12-25) |
| ⚠️ | Not tested on a clean machine |

### Quick steps

Do these in order. Run every command on the server.

1. With homelab: do steps 0 to 8 of the [homelab guide](https://github.com/devhamza246/homelab#set-up-a-new-server) (private
   repository). Then go to step 3 here. ⚠️
2. Without homelab: install Git, curl and Docker with Compose. Then make the shared network: ⚠️
   ```bash
   docker network create ingress_default
   ```
3. Download the code: ✅
   ```bash
   git clone https://github.com/devhamza246/relay /mnt/Data/Github/relay
   ```
4. Go into the folder. Stay there for all the next steps: ✅
   ```bash
   cd /mnt/Data/Github/relay
   ```
5. Create the settings file: ✅
   ```bash
   [ -f .env ] || (umask 077; cp .env.example .env)
   ```
6. Fill in the two required settings. This command makes a random password for each: ✅
   ```bash
   for name in RELAY_ADMIN_DB_PASSWORD RELAY_APP_DB_PASSWORD; do
     sed -i "s/^$name=\$/$name=$(openssl rand -hex 24)/" .env
   done
   ```
7. Optional: open the file with `nano .env` and add [live answers or Slack messages](#optional-settings). Relay works without them.
8. Start Relay. Wait for the line `Deployed relay`: ✅
   ```bash
   scripts/deploy-server.sh
   ```
9. Check that it runs. The answer must be `{"status":"ok"}`: ✅
   ```bash
   curl http://127.0.0.1:8817/healthz
   ```
10. Make it public: in Cloudflare, add a tunnel route from `relay.hamzacodes.dev` to `http://my_portfolio_nginx:80`. Skip this if
    the route exists. Without homelab, [set up your own proxy](#6-check). ⚠️
11. Open <https://relay.hamzacodes.dev> and click **Shipping cost**. You must get an answer with a source. ⚠️

Something failed? Look at the messages with `docker logs relay-api` and `docker logs relay-bootstrap`. To go back to an older
version, see [Rollback](#8-rollback-).

The sections below explain each part. You need them only for more detail.

### 1. Before you start ⚠️

- On the homelab server, finish homelab steps 0 to 8 first. Relay is part of step 9.
- Elsewhere you need Git, `curl`, Docker Engine with the Compose plugin, and a shared network:
  `docker network create ingress_default`. Skip that command on the homelab server, where step 8 makes the network.
- Relay needs no other app. Its containers may use up to about 3.8 GB of memory together, 1.5 GB of it by a setup step that
  exits. The images take about 1.6 GB of disk.
- The CI images are public, so no registry login is needed.
- Optional accounts: Anthropic (live answers), Slack (handoff messages), Zendesk (real tickets).

### 2. Get the code ✅

Quick steps 3 and 4 do this. Another folder works too, but the homelab scripts look in `/mnt/Data/Github/relay`. Run all later
commands from the folder you chose.

### 3. Settings ✅

Quick steps 5 and 6 create `.env`, readable only by you, with both required passwords. They never replace an existing file or
password. Never commit `.env`.

#### Required settings

| Setting | What it is and where to get it |
|---|---|
| `RELAY_ADMIN_DB_PASSWORD` | Database owner, used only by the setup step. Made by quick step 6. Letters and digits only, because it goes into a URL. Do not change it once the database exists: the next deploy would fail to log in. |
| `RELAY_APP_DB_PASSWORD` | The API's limited database login. Made by quick step 6, same rule for characters. Can be changed later; the next deploy applies it. |

#### Optional settings

Relay works with the defaults. Change these in `.env`, then run the command for `.env` changes in [step 7](#7-later-deploys-).

**Live answers from Claude.** Set `RELAY_LLM_MODE=auto` and add a key.

| Setting | Default | What it is and where to get it |
|---|---|---|
| `RELAY_LLM_MODE` | `replay` | `replay`: recorded answers, never spends. `rules`: no model at all. `auto`: recordings first, live on a miss (the public demo uses this). `live`: always calls the model. |
| `ANTHROPIC_API_KEY` | empty | Needed for `auto` and `live`. Create it at [platform.claude.com](https://platform.claude.com), API keys. **Costs money**, up to the cap below. |
| `RELAY_DAILY_SPEND_CAP_USD` | `0.05` | Most that all visitors together may spend per UTC day. `0` allows no live call. |
| `RELAY_VISITOR_LIVE_PER_DAY` | `8` | Live messages per visitor per UTC day. `0` means no limit. |

**Slack messages.** Add a webhook.

| Setting | Default | What it is and where to get it |
|---|---|---|
| `SLACK_WEBHOOK_URL` | empty | Posts handoffs to Slack. Create it in your Slack app under Incoming Webhooks (the live demo uses the app "Beacon" and the channel `#relay`). Empty: the message is shown in the demo but not sent. On a public demo, any visitor can trigger a post. |
| `RELAY_SLACK_MAX_PER_HOUR` | `20` | Handoffs posted to Slack per hour, all visitors together. `0` posts nothing. |
| `RELAY_VISITOR_HANDOFFS_PER_DAY` | `5` | Handoffs posted to Slack per visitor per UTC day. `0` means no limit. |
| `RELAY_VISITOR_SLACK_TESTS_PER_DAY` | `5` | "Send test" posts per visitor per UTC day, to the visitor's own Slack. `0` means no limit. |

**Zendesk tickets.** Set all three.

| Setting | Default | What it is and where to get it |
|---|---|---|
| `ZENDESK_SUBDOMAIN` | empty | The first part of `<subdomain>.zendesk.com`. All three Zendesk settings must be set, otherwise the demo helpdesk is used. |
| `ZENDESK_EMAIL` | empty | Email of the Zendesk agent that owns the token. |
| `ZENDESK_API_TOKEN` | empty | Zendesk Admin Center, Apps and integrations, API tokens. |

**Everything else.**

| Setting | Default | What it is and where to get it |
|---|---|---|
| `RELAY_ADMIN_TOKEN` | empty | Make one with `openssl rand -hex 24`. Opens `GET /api/admin/export` with the header `Authorization: Bearer <token>`. Empty turns the endpoint off. |
| `RELAY_VISITOR_TICKETS_PER_DAY` | `10` | Tickets a visitor can ask for per UTC day. `0` means no limit. |
| `RELAY_RATE_LIMIT_PER_MIN` | `20` | Messages, and new chats, per visitor per minute. `0` means no limit. |
| `RELAY_MAX_CONCURRENT_TURNS` | `24` | Replies written at the same time. At least 1. |
| `RELAY_RETENTION_HOURS` | `24` | Conversations are deleted this long after the last message. `0` keeps them forever. |
| `RELAY_API_PORT`, `RELAY_UI_PORT` | `8816`, `8817` | Ports on the server itself (127.0.0.1 only). |
| `POSTGRES_DATA_DIR` | Docker volume | Full path of the folder for the database files, for a faster disk. Stop the app and copy the files there first, otherwise it starts with an empty database |

Two more are not for `.env`. `RELAY_IMAGE_TAG` is written to `.image.env` by the deploy script. `RELAY_IMAGE_MODE=build` in
front of the deploy command builds on the server instead of downloading.

### 4. Database, data and network

- **Database ✅** Nothing to do. On every deploy the `bootstrap` container creates missing tables, the limited login, the help
  center index and the sample orders, then exits. `Exited (0)` is its normal state. It adds missing tables and indexes only: a
  future change to an existing column would need its own migration.
- **Data** lives in the volume `relay_pgdata`. Redis keeps nothing on disk, so a restart resets the daily counters, the spend
  total included.
- **Replacing an old server?** ⚠️ Nothing has to be copied: the content is sample data and conversations last 24 hours. Copy the
  old `.env` to keep the same keys. If you want the old conversations, copy `relay_pgdata` before the first deploy (homelab,
  "Bring data from the old server"), together with the old `.env`, because the passwords must match.
- **Network overlap ✅** The compose file sets no address range, so Docker picks a free one. It cannot see networks behind your
  router. It once picked `192.168.96.0/20`, which contains `192.168.100.0/24`, a common home router range: devices there got no
  answers from the server. After the first deploy, look at the range:

  ```bash
  docker network inspect relay_default -f '{{(index .IPAM.Config 0).Subnet}}'
  ```

  If it contains a network you use, choose a free range and deploy again. This restarts Relay and keeps its data:

  ```bash
  cat > docker-compose.override.yml <<'Y'
  networks:
    default:
      ipam:
        config:
          - subnet: 10.231.7.0/24
  Y
  docker compose --env-file .env --env-file .image.env down
  scripts/deploy-server.sh
  ```

### 5. First deploy ✅

Quick step 8 runs `scripts/deploy-server.sh`. It updates the checkout to the newest `main`, downloads the images CI built for
that commit, and waits until everything is
healthy. If the download fails, it builds the images on the server, which takes longer and needs internet access. The local
build was not part of the rehearsal, but CI does it on a clean machine for every change.

Do not use homelab's `scripts/deploy.sh relay` for this: it only starts containers that were deployed before.

### 6. Check

On the server ✅

```bash
docker compose --env-file .env --env-file .image.env ps -a     # four healthy, relay-bootstrap "Exited (0)"
curl -s http://127.0.0.1:8817/healthz                          # {"status":"ok"}
sid=$(curl -fsS -X POST http://127.0.0.1:8817/api/sessions -H 'Content-Type: application/json' -d '{"engine": "rules"}' \
  | sed -E 's/.*"session_id": ?"([^"]+)".*/\1/')
curl -fsS -X POST "http://127.0.0.1:8817/api/sessions/$sid/messages" -H 'Content-Type: application/json' \
  -d '{"text": "How much does express delivery cost?"}' | grep -o '"outcome": "[a-z]*"'      # "outcome": "answered"
```

From outside ⚠️

1. The homelab nginx already has a file for `relay.hamzacodes.dev`. The Cloudflare tunnel needs a route for that name to
   `http://my_portfolio_nginx:80` (homelab step 8). `https://relay.hamzacodes.dev/healthz` then answers `{"status":"ok"}`.
2. With your own proxy: send `/api/` and `/healthz` to `relay-api:8000` and the rest to `relay-ui:8080` on the
   `ingress_default` network. Turn response buffering off, and set `X-Real-IP` and `CF-Connecting-IP` to the visitor's address,
   overwriting what the visitor sent. The per-visitor limits depend on it.
3. If you set `SLACK_WEBHOOK_URL`: write "I want to talk to a person" in the chat. A message appears in your channel.

### 7. Later deploys ✅

Merging to `main` does not deploy. Wait until CI on `main` is green, because it publishes the images last, then:

```bash
cd /mnt/Data/Github/relay && scripts/deploy-server.sh
```

After changing only `.env`:

```bash
docker compose --env-file .env --env-file .image.env up -d --wait
```

Always pass both files. Without `.image.env`, Compose looks for an image named `local`.

### 8. Rollback ✅

```bash
git log --oneline -10 origin/main            # pick the version to go back to
sha=$(git rev-parse <commit>)
git checkout "$sha" && scripts/deploy-server.sh "$sha"
```

The checkout matters: with the SHA alone, the script would rebuild the code you already have. Images exist for commits on `main`
since 2026-12-20 (`3c679cf`).

- **Not undone:** the database. Tables and conversations stay as they are, and so does `.env`.
- Versions before `e95ac42` do not update `.image.env`. After going back that far, change nothing with the `.env` command in
  step 7; run the rollback command again instead.
- **Return to the newest version:** `git checkout main && scripts/deploy-server.sh`
- **Stop Relay:** `docker compose --env-file .env --env-file .image.env down`. This keeps the data. Adding `-v` deletes it.

## Tests and evals

```bash
docker run -d --rm --name relay-test-pg -e POSTGRES_PASSWORD=testadmin -p 127.0.0.1:55434:5432 \
  --tmpfs /var/lib/postgresql/data pgvector/pgvector:pg16
pip install -c constraints.txt -e ".[dev]" "git+https://github.com/devhamza246/gauge.git"
python -m playwright install chromium   # for the browser tests in tests/test_ui.py
pytest -q                              # set RELAY_TEST_REDIS_URL to also test the Redis half
RELAY_ADMIN_DATABASE_URL=postgresql://postgres:testadmin@127.0.0.1:55434/postgres RELAY_APP_DB_PASSWORD=dev python -m app.bootstrap
export RELAY_DATABASE_URL=postgresql://relay_app:dev@127.0.0.1:55434/postgres
python -m eval.runner --engine rules                       # add --suite holdout for the holdout set
RELAY_LLM_MODE=replay python -m eval.runner --engine recorded
gauge ci -c eval/gauge.yml --baseline eval/gauge-baseline.json
```

CI runs the tests against a real pgvector database and two Gauge gates (rules and recorded model answers) that fail on any
newly failing case. To measure the real model again (spends money), see [`scripts/bench_live.sh`](scripts/bench_live.sh).
The confidence thresholds were picked on a separate development set, [`calibration.yaml`](eval/calibration.yaml)
(`python -m scripts.calibrate`): at 0.74 it kept 19 of 20 answerable and rejected 13 of 15 unanswerable questions.

## Security, privacy and limits

- The API connects as a role that cannot change the help center or orders, or alter the schema; only the one-shot bootstrap
  holds the admin password.
- Order lookups are limited to the signed-in customer. In the demo the "sign-in" is a dropdown of fictional customers:
  **there is no authentication**, and a real deployment needs one.
- A conversation ID is a random secret; only its holder can read the transcript, tickets and Slack payload.
- Card numbers (Luhn-valid, also when an expiry date or security code follows) and secrets such as "password: …" or "cvv 123"
  are masked before storage, model calls or Slack. A password given in free wording can still slip through, and other personal
  data is **not** detected. Customer text is escaped for Slack.
- Using this with real customers needs privacy notices, a data processing agreement with the model provider, a retention
  policy and a way to answer deletion requests. None of that is provided here.
- Out of scope: voice, Zendesk or Intercom sync, other languages, refunds, an agent inbox, analytics.
- Failed model calls and undelivered Slack handoffs are logged as warnings, by kind only, never with a key or webhook address.
- Each live call with the server's own key also writes a fixed line, `HOMELAB_ALERT {...}`, to the API's log: Claude works, the key is
  refused, the credit is used up, or a model no longer exists. On the live server, homelab reads it and posts to Slack.
- Not done: load testing, accessibility audit, backups.

MIT licensed.

---

More on how Relay was designed and what it does: [Relay project write-up on hamzacodes.dev](https://hamzacodes.dev/projects/relay).

Built by Hamza Hameed, Python backend & AI engineer in Lahore - [hamzacodes.dev](https://hamzacodes.dev)

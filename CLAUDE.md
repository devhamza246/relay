# relay
Purpose: Customer-support agent demo: triage, grounded answers, escalation to Slack, evaluated with gauge.
Stack: Python 3.12, FastAPI (SSE), Postgres + pgvector, Claude Haiku 5.5, Playwright UI tests, Docker.

## Commands
- Install: `pip install -e ".[dev]" "git+https://github.com/devhamza246/gauge.git" && python -m playwright install chromium`
- Run: `docker compose --env-file .env up -d --build --wait` (needs docker network ingress_default)
- Test: `docker run -d --rm --name relay-test-pg -e POSTGRES_PASSWORD=testadmin -p 127.0.0.1:55434:5432 --tmpfs /var/lib/postgresql/data pgvector/pgvector:pg16` then `pytest -q`
- Lint/format: none configured
- Single test: `pytest tests/test_ui.py::<test> -q`

## Conventions
- Card numbers and secrets are redacted before any model call; keep that first in the pipeline.
- Escalation rules (billing dispute, legal, angry, security, safety, wants a person) are tested; extend tests with any change.
- Deploy is manual on the server after merge (rebuild the image).

## Never
- Weaken redaction or the escalation check; post real Slack output in tests (dry run).
- Commit .env or recorded cassettes with secrets.

Superpowers rules from the workspace CLAUDE.md apply here too.

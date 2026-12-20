# Relay CI-built images Implementation Plan

> **For agentic workers:** use superpowers:executing-plans.

**Goal:** Server deploys pull scanned images CI built for the commit instead of building on the NUC.

**Architecture:** CI `images` job builds `Dockerfile` (relay-app) and `ui/Dockerfile` (relay-ui) with buildx GHA cache, Trivy CRITICAL gate (blocking), pushes `ghcr.io/devhamza246/relay-{app,ui}:<sha>` on main only. Compose names those images with `${RELAY_IMAGE_TAG:-local}` (bootstrap and api share relay-app). `scripts/deploy-server.sh [sha]` pulls and runs `up --no-build`; pull failure or `RELAY_IMAGE_MODE=build` falls back to `--build`.

**Same pattern as:** askbase PR 8, docsift PR 13, shortlist PR 23.

## Global Constraints
- No new dependencies, no migrations, no registry credentials touched, tests not disabled.
- Fallback keeps `up -d --build --wait`.

## Review Focus
- Image missing for sha (CI not finished): falls back to build.
- Dirty server checkout: falls back (sha would not match the code).
- bootstrap and api must run the same image.

### Task 1: Tests first (`tests/test_deploy_files.py`)
- [ ] compose images are `ghcr.io/devhamza246/relay-app:${RELAY_IMAGE_TAG:-local}` (bootstrap, api) and `relay-ui` (ui); build blocks kept.
- [ ] deploy script: pull path before `--build` fallback, `RELAY_IMAGE_MODE`, dirty-tree check.
- [ ] ci.yml: `images` job, CRITICAL gate `exit-code: "1"`, push only on main after the gate.

### Task 2: Implement compose, scripts/deploy-server.sh, ci.yml, README note
- [ ] Tests pass; `docker compose config -q`, `bash -n`.

### Task 3: PR, CI green, merge, rollback tag, deploy, smoke check, timings.

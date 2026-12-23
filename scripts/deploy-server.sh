#!/usr/bin/env bash
# Deploy relay on the server from the images CI built for a commit.
#   scripts/deploy-server.sh [FULL_SHA]    (default: current origin/main after a fast-forward)
# Pulls ghcr.io/devhamza246/relay-{app,ui}:<sha> (needs `docker login ghcr.io` on this host) and starts the
# stack with --no-build. Any pull failure, a dirty checkout, or RELAY_IMAGE_MODE=build falls back to a local
# build, so a deploy never depends on the registry. Needs .env and the ingress_default network, like README.
# The running tag is written to .image.env. For any other compose command that recreates containers, pass both files:
#   docker compose --env-file .env --env-file .image.env up -d      (without it compose falls back to the "local" image)
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
sha="${1:-}"
if [[ -z "$sha" ]]; then
    git fetch origin main && git merge --ff-only FETCH_HEAD
    sha=$(git rev-parse HEAD)
fi
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "need a full 40-hex commit SHA" >&2; exit 2; }
compose=(docker compose --env-file .env)

pull_ci_images() {
    [[ "${RELAY_IMAGE_MODE:-pull}" != build ]] || return 1
    git diff --quiet HEAD 2>/dev/null || return 1   # local edits: the SHA tag would not match this code
    [[ "$(git rev-parse HEAD)" == "$sha" ]] || return 1
    RELAY_IMAGE_TAG="$sha" "${compose[@]}" pull --quiet bootstrap ui || return 1
    local image
    for image in app ui; do
        docker image inspect "ghcr.io/devhamza246/relay-$image:$sha" >/dev/null 2>&1 || return 1
    done
}

if pull_ci_images; then
    tag="$sha"
    echo "Deploying CI-built images for $sha"
    RELAY_IMAGE_TAG="$sha" "${compose[@]}" up -d --no-build --wait
else
    tag=local
    echo "CI images unavailable or disabled; building locally" >&2
    RELAY_IMAGE_TAG=local "${compose[@]}" up -d --build --wait
fi
echo "RELAY_IMAGE_TAG=$tag" > .image.env
echo "Deployed relay ${sha:0:12}"

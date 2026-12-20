"""Guards for the CI-built-image deploy (no database needed)."""
import pathlib
import re

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]


def compose() -> dict:
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def test_compose_images_are_ghcr_sha_tags_with_local_default():
    s = compose()["services"]
    app = "ghcr.io/devhamza246/relay-app:${RELAY_IMAGE_TAG:-local}"
    assert s["bootstrap"]["image"] == app and s["api"]["image"] == app  # one image, two commands
    assert s["ui"]["image"] == "ghcr.io/devhamza246/relay-ui:${RELAY_IMAGE_TAG:-local}"
    for name in ("bootstrap", "ui"):  # api reuses the image bootstrap builds
        assert "build" in s[name]  # the local-build fallback keeps working


def test_deploy_script_pulls_ci_images_then_falls_back_to_build():
    path = ROOT / "scripts/deploy-server.sh"
    sh = path.read_text()
    assert path.stat().st_mode & 0o111
    assert "RELAY_IMAGE_MODE" in sh
    assert "git diff --quiet" in sh  # a dirty checkout never claims a CI image
    assert "--no-build" in sh and "up -d --build --wait" in sh
    assert sh.index("--no-build") < sh.index("up -d --build --wait")


def test_ci_pushes_only_scanned_images_from_main():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    gate = ci.index("Gate ")
    push = ci.index("Push ")
    assert gate < push
    assert 'exit-code: "1"' in ci[gate:push]  # CRITICAL gate stays blocking
    assert "- image: app" in ci and "- image: ui" in ci
    assert "ghcr.io/devhamza246/relay-${{ matrix.image }}:${{ github.sha }}" in ci
    assert "refs/heads/main" in ci[push - 300:]
    assert re.search(r"packages: write", ci)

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


def test_ci_pushes_images_only_after_the_tests_and_the_eval_gate_pass():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    assert set(jobs["images"]["needs"]) == {"tests", "eval-gate", "stack"}


def test_image_and_ci_install_the_pinned_versions():
    pins = [line for line in (ROOT / "constraints.txt").read_text().splitlines() if line and not line.startswith("#")]
    assert pins and all(re.fullmatch(r"[a-z0-9.-]+==[\w.]+", p) for p in pins)
    assert "-c constraints.txt" in (ROOT / "Dockerfile").read_text()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    assert ci.count("-c constraints.txt") == 2


def test_deploy_script_records_what_is_running():
    sh = (ROOT / "scripts/deploy-server.sh").read_text()
    assert ".image.env" in sh and ".image.env" in (ROOT / ".gitignore").read_text()
    assert sh.index("--no-build --wait") < sh.index("> .image.env")  # only after the new containers are healthy


def test_every_setting_compose_passes_is_documented():
    passed = set(re.findall(r"\$\{(RELAY_\w+|SLACK_\w+|ZENDESK_\w+|ANTHROPIC_\w+)", (ROOT / "docker-compose.yml").read_text()))
    documented = set(re.findall(r"^#? ?([A-Z_]+)=", (ROOT / ".env.example").read_text(), re.M))
    assert passed - documented - {"RELAY_IMAGE_TAG"} == set()  # the tag is set by scripts/deploy-server.sh


def test_every_numeric_limit_in_config_can_be_set_through_compose():
    limits = set(re.findall(r'_env\("(RELAY_\w+(?:PER_DAY|PER_HOUR|PER_MIN|HOURS|TURNS))"', (ROOT / "app/config.py").read_text()))
    assert limits and all(name in (ROOT / "docker-compose.yml").read_text() for name in limits)


def test_every_container_is_limited():
    for name, service in compose()["services"].items():
        assert service["security_opt"] == ["no-new-privileges:true"], name
        assert service["mem_limit"] and service["pids_limit"], name
        assert service["logging"]["options"]["max-size"], name
    for name in ("bootstrap", "api", "ui"):  # postgres and redis start as root to fix file ownership, then drop it
        assert compose()["services"][name]["cap_drop"] == ["ALL"], name

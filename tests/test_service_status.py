"""The line Homelab's container check reads. Its shape is shared by several apps: change it there first."""
import pytest

from app.service_status import report, state_of


@pytest.mark.parametrize("status, message, state", [
    (401, "invalid x-api-key", "key"),
    (403, "Your request was blocked", "key"),
    (402, "", "credit"),
    (400, "Your credit balance is too low to access the Anthropic API.", "credit"),
    (400, "You have reached your specified API usage limits.", "credit"),
    (404, "model: gone", "model"),
    (400, "messages: at least one message is required", None),
    (429, "This request would exceed your rate limit", None),
    (529, "Overloaded", None),
    (None, "Connection error.", None),
])
def test_only_problems_a_person_must_fix_have_a_state(status, message, state):
    assert state_of(status, message) == state


def test_the_line_is_fixed_and_starts_the_log_line(capfd):
    report("claude", "key")
    report("claude", None)
    assert capfd.readouterr().err == 'HOMELAB_ALERT {"service": "claude", "state": "key"}\n'

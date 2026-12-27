"""The demo page in a real browser against a stub API (no database, no model): guided tour and loading states.

Needs ``playwright install chromium``; set RELAY_BROWSER_CHANNEL=chrome to use an installed Chrome instead.
"""
from __future__ import annotations

import functools
import json
import os
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")
expect = sync_api.expect

UI = Path(__file__).parents[1] / "ui"
STATUS = {"engines": ["live", "rules"], "slack": "dry_run", "articles": 73, "retention_hours": 24,
          "customers": [{"email": "maya.chen@example.com", "name": "Maya Chen", "orders": ["FW-10482"]}],
          "suggestions": [{"label": "Billing dispute", "turns": ["I was charged twice"]}],
          "live_allowance": {"daily_usd": 0.05, "remaining_usd": 0.05, "visitor_per_day": 8, "visitor_remaining": 8,
                             "resets": "00:00 UTC"}}
DONE = {"type": "done", "text": "A billing problem needs a person. Your ticket is FWT-1001.", "outcome": "escalated",
        "state": "escalated", "ticket": "FWT-1001", "engine": "recorded", "failed_answers": 0,
        "handoff": {"delivery": "dry_run"}}


class Stub(SimpleHTTPRequestHandler):
    behaviour: dict = {}
    sent: list = []

    def log_message(self, *args):
        pass

    def _json(self, code: int, data: dict) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/status":
            time.sleep(self.behaviour.get("status_delay", 0))
            if self.behaviour.get("status_fails", 0) > 0:
                self.behaviour["status_fails"] -= 1
                return self._json(503, {"detail": "down"})
            return self._json(200, STATUS)
        if self.path.startswith("/api/sessions/"):
            return self._json(200, self.behaviour.get("session", {"tickets": [], "handoffs": []}))
        return super().do_GET()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path.endswith("/messages"):
            Stub.sent.append(json.loads(body))
        if self.path == "/api/slack-test":
            time.sleep(self.behaviour.get("slack_delay", 0))
            Stub.slack_header = self.headers.get("X-Slack-Webhook")
            code, body = self.behaviour.get("slack_reply", (200, {"status": "sent", "detail": "Slack accepted the test message. Check your channel."}))
            return self._json(code, body)
        if self.path == "/api/sessions":
            return self._json(201, {"session_id": "s1"})
        if self.behaviour.get("message_fails", 0) > 0:
            self.behaviour["message_fails"] -= 1
            return self._json(500, {"detail": "The server had a problem."})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            self.wfile.write(b'data: {"type": "status", "text": "Reading your message"}\n\n')
            self.wfile.flush()
            time.sleep(self.behaviour.get("message_delay", 0))
            done = self.behaviour.get("done", DONE)
            for event in ({"type": "token", "text": done["text"]}, done):
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
        except (BrokenPipeError, ConnectionResetError):
            pass


@pytest.fixture(scope="module")
def base_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Stub, directory=str(UI)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        channel = os.environ.get("RELAY_BROWSER_CHANNEL") or None
        try:
            launched = p.chromium.launch(channel=channel, args=["--no-sandbox"])
        except sync_api.Error as exc:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"no browser available: {str(exc)[:100]}")
        yield launched
        launched.close()


@pytest.fixture
def open_page(browser, base_url):
    Stub.behaviour = {}
    contexts, errors = [], []

    def build(tour_seen=True, width=1280, height=800, init="", **behaviour):
        Stub.behaviour = dict(behaviour)
        context = browser.new_context(viewport={"width": width, "height": height})
        if tour_seen:
            context.add_init_script("localStorage.setItem('relayTourSeen', '1')")
        if init:
            context.add_init_script(init)
        contexts.append(context)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base_url)
        return page

    yield build
    for context in contexts:
        context.close()
    assert errors == []


# -- guided tour ----------------------------------------------------------------------------------------------------
def test_first_visit_starts_the_tour_and_it_can_be_stepped_skipped_and_restarted(open_page):
    page = open_page(tour_seen=False)
    dialog = page.get_by_role("dialog", name="A support agent that knows when to stop")
    expect(dialog).to_be_visible()
    count = page.locator(".tour-count")
    expect(count).to_have_text("Step 1 of 10")
    expect(page.locator(".tour-back")).to_be_disabled()
    page.locator(".tour-next").click()
    page.locator(".tour-next").click()
    expect(count).to_have_text("Step 3 of 10")
    expect(page.locator("section.panel")).to_be_visible()  # the chat box is opened to be shown
    page.locator(".tour-back").click()
    expect(count).to_have_text("Step 2 of 10")
    expect(page.locator("section.panel")).to_be_hidden()
    page.get_by_role("button", name="Skip tour").click()
    expect(page.locator(".tour-root")).to_have_count(0)
    assert page.evaluate("localStorage.getItem('relayTourSeen')") == "1"

    page.reload()
    expect(page.get_by_role("button", name="Billing dispute")).to_be_enabled()
    expect(page.locator(".tour-root")).to_have_count(0)  # remembered
    page.get_by_role("button", name="Take the tour").click()
    expect(count).to_have_text("Step 1 of 10")


def test_tour_works_from_the_keyboard(open_page):
    page = open_page(tour_seen=False)
    expect(page.locator(".tour-next")).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator(".tour-count")).to_have_text("Step 2 of 10")
    page.keyboard.press("ArrowLeft")
    expect(page.locator(".tour-count")).to_have_text("Step 1 of 10")
    for _ in range(5):
        page.keyboard.press("Tab")
        assert page.evaluate("!!document.activeElement.closest('.tour-card')")  # focus cannot leave the dialog
    page.keyboard.press("Escape")
    expect(page.locator(".tour-root")).to_have_count(0)
    expect(page.get_by_role("button", name="Take the tour")).to_be_focused()
    assert page.evaluate("[...document.body.children].every(n => !n.inert)")


def test_every_step_fits_a_phone_screen_and_finishes(open_page):
    page = open_page(tour_seen=False, width=360, height=700)
    for step in range(1, 11):
        expect(page.locator(".tour-count")).to_have_text(f"Step {step} of 10")
        page.wait_for_timeout(300)  # the highlight transition
        card, spot = page.locator(".tour-card").bounding_box(), page.locator(".tour-spot").bounding_box()
        assert card["x"] >= 0 and card["x"] + card["width"] <= 360 and card["y"] >= 0 and card["y"] + card["height"] <= 700
        assert spot["width"] > 20 and spot["height"] > 20, f"step {step} highlights nothing"
        page.locator(".tour-next").click()
    expect(page.locator(".tour-root")).to_have_count(0)


def test_blocked_storage_does_not_break_the_page(open_page):
    page = open_page(tour_seen=False, init="Object.defineProperty(window, 'localStorage', {get() { throw new Error('blocked') }})")
    expect(page.locator(".tour-count")).to_have_text("Step 1 of 10")
    page.get_by_role("button", name="Skip tour").click()
    expect(page.get_by_role("button", name="Billing dispute")).to_be_enabled()


def test_panel_steps_highlight_the_whole_panel_not_just_its_heading(open_page):
    page = open_page(tour_seen=False)
    for step in range(1, 7):
        heading = {1: "what", 5: "inside", 6: "agent"}.get(step)
        if heading:
            page.wait_for_timeout(350)  # the highlight transition
            panel = page.locator(f"section:has(> h2#{heading})").bounding_box()
            spot = page.locator(".tour-spot").bounding_box()
            visible = min(panel["height"], 800 - max(panel["y"], 0))
            assert spot["height"] >= visible and spot["width"] >= panel["width"], f"step {step}"
        page.locator(".tour-next").click()


def test_reduced_motion_stops_the_animations(open_page):
    page = open_page(tour_seen=False)
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate("getComputedStyle(document.querySelector('.tour-spot')).transitionDuration") == "0s"


# -- loading states -------------------------------------------------------------------------------------------------
def test_page_load_shows_a_spinner_then_a_slow_notice(open_page):
    page = open_page(status_delay=6.5)
    loading = page.locator("#page-loading")
    expect(loading).to_contain_text("Loading the demo")
    expect(loading.locator(".spin")).to_be_visible()
    expect(page.locator("#chips .skeleton")).to_have_count(3)
    expect(loading).to_contain_text("longer than usual", timeout=6000)
    expect(loading).to_be_hidden(timeout=5000)
    expect(page.locator("#chips .skeleton")).to_have_count(0)
    expect(page.locator("#engine")).to_be_enabled()
    expect(page.locator("#customer")).to_be_enabled()
    expect(page.locator("#page-loading.card")).to_have_count(1)  # the loading box keeps its card styling
    expect(page.locator("#allowance.muted")).to_have_count(1)


def test_failed_page_load_explains_and_retries(open_page):
    page = open_page(status_fails=1)
    expect(page.get_by_role("alert")).to_contain_text("could not reach its server")
    page.get_by_role("button", name="Try again").click()
    expect(page.get_by_role("button", name="Billing dispute")).to_be_enabled()
    expect(page.locator("#page-loading")).to_be_hidden()


def test_waiting_for_a_reply_is_visible_and_blocks_double_sends(open_page):
    page = open_page(message_delay=6.5)
    chip = page.get_by_role("button", name="Billing dispute")
    chip.click()
    send = page.locator("form button")
    expect(page.locator(".typing")).to_be_visible()
    expect(send).to_be_disabled()
    expect(send.locator(".spin")).to_be_visible()
    expect(chip).to_be_disabled()
    expect(chip).to_have_attribute("aria-busy", "true")
    expect(page.locator("#decision .spin")).to_be_visible()
    expect(page.locator(".slow")).to_contain_text("longer than usual", timeout=6000)
    expect(page.locator(".msg.bot").last).to_contain_text("FWT-1001", timeout=5000)
    expect(page.locator(".typing")).to_have_count(0)
    expect(send).to_be_enabled()
    expect(send).to_have_text("Send")
    expect(chip).to_be_enabled()
    expect(page.locator("#state-badge")).to_contain_text("With a human")


def test_a_failed_message_offers_a_retry(open_page):
    page = open_page(message_fails=1)
    page.get_by_role("button", name="Billing dispute").click()
    expect(page.locator(".msg.error")).to_contain_text("The server had a problem")
    expect(page.locator("#decision")).to_contain_text("did not go through")
    expect(page.locator("form button")).to_be_enabled()
    page.locator(".msg.error .retry").click()
    expect(page.locator(".msg.bot").last).to_contain_text("FWT-1001")
    expect(page.locator(".msg.me")).to_have_count(1)


def test_new_chat_cancels_a_reply_in_flight(open_page):
    page = open_page(message_delay=3)
    page.get_by_role("button", name="Billing dispute").click()
    expect(page.locator(".typing")).to_be_visible()
    page.get_by_role("button", name="New chat").click()
    expect(page.locator("form button")).to_be_enabled()
    page.wait_for_timeout(3500)
    expect(page.locator(".msg")).to_have_count(1)  # only the greeting: the old reply never lands
    expect(page.locator("#state-badge")).to_contain_text("bot is handling")


# -- visitor Slack webhook ------------------------------------------------------------------------------------------
GOOD_HOOK = "https://hooks.slack.com/services/" + "/".join(["T" + "0" * 8, "B" + "0" * 8, "X" * 24])


def test_slack_test_sends_the_url_in_a_header_and_reports_success(open_page):
    page = open_page()
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill(GOOD_HOOK)
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_contain_text("Sent. Slack accepted")
    assert Stub.slack_header == GOOD_HOOK


def test_slack_test_refuses_other_hosts_without_a_request(open_page):
    Stub.slack_header = None
    page = open_page()
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill("http://169.254.169.254/")
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_contain_text("Nothing was sent")
    assert Stub.slack_header is None


def test_slack_test_shows_server_errors(open_page):
    page = open_page(slack_reply=(429, {"detail": "Test limit reached (5 per day). Try again tomorrow."}))
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill(GOOD_HOOK)
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_contain_text("Test limit reached")
    expect(page.get_by_role("button", name="Send test")).to_be_enabled()


HELPDESK_SESSION = {"tickets": [{"code": "FWT-1001", "kind": "handoff", "priority": "high", "status": "open"}], "handoffs": [],
                    "helpdesk": [{"id": "FWT-1001", "external_id": "FWT-1001", "subject": "billing_dispute: charged twice", "status": "open",
                                  "priority": "high", "tags": ["relay", "billing_dispute"], "system": "demo", "url": "",
                                  "requester": {"name": "Maya Chen", "email": "maya.chen@example.com"}, "created_at": "now",
                                  "comments": [{"public": False, "body": "Customer: I was charged twice"}],
                                  "sync": {"status": "created", "detail": ""}}]}


def test_handoff_shows_a_helpdesk_ticket_card(open_page):
    page = open_page(session=HELPDESK_SESSION)
    page.locator("#chips button", has_text="Billing dispute").click()
    card = page.locator("#handoff .zd")
    expect(card).to_contain_text("#FWT-1001")
    expect(card).to_contain_text("Demo helpdesk")
    expect(card).to_contain_text("billing_dispute")
    expect(card).to_contain_text("Maya Chen")
    expect(card).to_contain_text("Customer: I was charged twice")


def test_failed_helpdesk_sync_is_shown_but_the_handoff_stands(open_page):
    failed = json.loads(json.dumps(HELPDESK_SESSION))
    failed["helpdesk"][0]["sync"] = {"status": "failed", "detail": "Zendesk returned 401"}
    page = open_page(session=failed)
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator("#handoff .zd .problem")).to_contain_text("Zendesk returned 401")


# -- motion ---------------------------------------------------------------------------------------------------------
def _running_motion(page) -> list:
    """Finite animations and transitions still playing (spinners and loops are excluded)."""
    return page.evaluate("""() => document.getAnimations().filter(a => a.playState === 'running'
        && a.effect.getComputedTiming().iterations !== Infinity && a.effect.getComputedTiming().duration > 1)
        .map(a => a.animationName || a.transitionProperty)""")


def _lane_geometry(page) -> dict:
    return page.evaluate("""() => { const r = document.querySelector('.rail').getBoundingClientRect(),
        b = document.querySelector('.baton').getBoundingClientRect(); return {rail_l: r.left, rail_r: r.right, l: b.left, r: b.right}; }""")


def test_baton_rides_from_the_bot_end_to_the_human_end_of_the_rail(open_page):
    page = open_page()
    at_start = _lane_geometry(page)
    assert abs(at_start["l"] - at_start["rail_l"]) < 2
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator("#lane")).to_have_attribute("data-at", "human")
    page.wait_for_function("document.getAnimations().filter(a => a.transitionProperty === 'transform' && a.playState === 'running').length === 0")
    at_end = _lane_geometry(page)
    assert abs(at_end["r"] - at_end["rail_r"]) < 2


def test_chat_panel_and_messages_ease_in(open_page):
    page = open_page()
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator("#lane")).to_have_attribute("data-at", "human")
    names = page.evaluate("""() => { const p = RelayWidget.element('panel'); return [p, ...p.querySelectorAll('.msg')]
        .map(n => getComputedStyle(n).animationName); }""")
    assert all(n != "none" for n in names), names


def test_reduced_motion_removes_every_finite_animation(open_page):
    page = open_page()
    page.emulate_media(reduced_motion="reduce")
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator("#lane")).to_have_attribute("data-at", "human")
    page.wait_for_timeout(300)
    assert _running_motion(page) == []
    assert page.evaluate("getComputedStyle(document.querySelector('.baton')).transitionDuration") == "0s"
    assert page.evaluate("getComputedStyle(RelayWidget.element('panel').querySelector('.msg')).animationName") == "none"


def test_motion_never_causes_sideways_scroll_on_a_phone(open_page):
    page = open_page(width=375, height=760, session=HELPDESK_SESSION)
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator("#lane")).to_have_attribute("data-at", "human")
    for _ in range(6):
        assert page.evaluate("document.documentElement.scrollWidth") <= 375
        page.wait_for_timeout(150)


def test_slack_test_shows_sending_then_a_success_state(open_page):
    page = open_page(slack_delay=0.6)
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill(GOOD_HOOK)
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sending")
    expect(page.get_by_role("button", name="Send test")).to_be_disabled()
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sent")
    expect(page.locator("#slack-state")).to_contain_text("Sent. Slack accepted")


def test_slack_test_failures_are_marked_as_errors(open_page):
    page = open_page(slack_reply=(429, {"detail": "Test limit reached (5 per day). Try again tomorrow."}))
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill(GOOD_HOOK)
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "error")
    page.get_by_label("Your Slack incoming webhook URL").fill("http://169.254.169.254/")
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "error")


def test_tour_has_a_step_for_the_slack_test_box(open_page):
    page = open_page(tour_seen=False)
    for _ in range(8):
        page.locator(".tour-next").click()
    expect(page.locator(".tour-count")).to_have_text("Step 9 of 10")
    expect(page.locator(".tour-card h2")).to_have_text("Send a test to your own Slack (optional)")
    assert page.evaluate("document.getElementById('slack-box').open")
    page.locator(".tour-next").click()
    assert not page.evaluate("document.getElementById('slack-box').open")  # restored when leaving the step


# -- auto-scroll to results -----------------------------------------------------------------------------------------
SPY = ("window.__reveals = []; const _sv = Element.prototype.scrollIntoView;"
       "Element.prototype.scrollIntoView = function (o) { window.__reveals.push({id: this.id, behavior: o && o.behavior}); return _sv.call(this, o); };")


def _send_slack_test_from_the_top(page, hook=GOOD_HOOK):
    """Fill the Slack box, then press Send from a scroll position where the result line is below the fold."""
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill(hook)
    page.evaluate("window.scrollTo(0, 0)")
    assert page.evaluate("document.getElementById('slack-state').getBoundingClientRect().top > innerHeight")
    page.evaluate("document.getElementById('slack-send').click()")


def _in_view(page, selector):
    return page.evaluate("(s) => { const r = document.querySelector(s).getBoundingClientRect(); return r.top >= 0 && r.top < innerHeight * 0.6 }", selector)


def test_slack_result_below_the_fold_is_scrolled_into_view_and_focused(open_page):
    page = open_page(height=420, init=SPY)
    _send_slack_test_from_the_top(page)
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sent")
    page.wait_for_function("(() => { const r = document.getElementById('slack-state').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight })()")
    expect(page.locator("#slack-state")).to_be_focused()
    assert page.evaluate("window.__reveals")[-1] == {"id": "slack-state", "behavior": "smooth"}


def test_a_result_already_on_screen_does_not_move_the_page(open_page):
    page = open_page(height=900, init=SPY)
    page.get_by_text("Send a test to your own Slack").click()
    page.get_by_label("Your Slack incoming webhook URL").fill(GOOD_HOOK)
    page.get_by_role("button", name="Send test").click()
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sent")
    page.wait_for_timeout(600)
    assert page.evaluate("window.__reveals") == []


def test_scrolling_by_hand_while_waiting_cancels_the_auto_scroll(open_page):
    page = open_page(height=420, slack_delay=0.8)
    _send_slack_test_from_the_top(page)
    page.mouse.wheel(0, 40)
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sent")
    page.wait_for_timeout(1000)
    assert page.evaluate("scrollY") < 200  # nowhere near the result, which sits far below


def test_reduced_motion_jumps_instead_of_gliding(open_page):
    page = open_page(height=420, init=SPY)
    page.emulate_media(reduced_motion="reduce")
    _send_slack_test_from_the_top(page)
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sent")
    page.wait_for_function("window.__reveals.length > 0")
    assert page.evaluate("window.__reveals")[-1]["behavior"] == "auto"


def test_a_chip_result_is_scrolled_to_but_keeps_focus_in_the_chat(open_page):
    page = open_page(height=420, width=1280)
    page.evaluate("window.scrollTo(0, 0)")
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator("#lane")).to_have_attribute("data-at", "human")
    page.wait_for_function("(() => { const r = document.getElementById('handoff').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight })()")
    assert not page.evaluate("document.activeElement.id === 'handoff'")


def test_phone_result_is_reached_without_sideways_scroll(open_page):
    page = open_page(width=375, height=667)
    _send_slack_test_from_the_top(page)
    expect(page.locator("#slack-state")).to_have_attribute("data-status", "sent")
    page.wait_for_function("(() => { const r = document.getElementById('slack-state').getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight })()")
    assert page.evaluate("document.documentElement.scrollWidth") <= 375


def test_a_retry_is_recognisable_as_the_same_message(open_page):
    page = open_page(message_fails=1)
    Stub.sent.clear()
    page.get_by_role("button", name="Billing dispute").click()
    page.locator(".msg.error .retry").click()
    expect(page.locator(".msg.bot").last).to_contain_text("FWT-1001")
    first, second = Stub.sent
    assert first["message_id"] and first["message_id"] == second["message_id"]


def test_escape_closes_the_chat_and_returns_focus(open_page):
    page = open_page()
    page.locator(".launch").click()
    page.locator(".panel input").press("Escape")
    expect(page.locator(".panel")).to_be_hidden()
    expect(page.locator(".launch")).to_be_focused()


def test_the_message_box_does_not_make_phones_zoom_in(open_page):
    page = open_page()
    page.locator(".launch").click()
    assert page.locator(".panel input").evaluate("e => parseFloat(getComputedStyle(e).fontSize)") >= 16


def test_the_notice_says_handoffs_are_kept_in_slack(open_page):
    expect(open_page().locator(".notice")).to_contain_text("Slack")


@pytest.mark.parametrize("model,cached,label", [
    ("claude-sonnet-5-5", True, "recorded model answer · Claude Sonnet 5.5"),
    ("claude-sonnet-5-6", False, "live model · Claude Sonnet 5.6")])
def test_an_answer_names_the_model_that_wrote_it(open_page, model, cached, label):
    """Recordings come from an older model than live answers. The message can still count as live when only triage was."""
    done = {"type": "done", "text": "Express costs $14.95 [1].", "outcome": "answered", "state": "open", "engine": "live",
            "failed_answers": 0, "citations": [], "usage": [{"role": "triage", "model": "claude-haiku-5-5", "cached": False},
                                                            {"role": "answer", "model": model, "cached": cached}]}
    page = open_page(done=done)
    page.locator("#chips button", has_text="Billing dispute").click()
    expect(page.locator(".msg.bot .tag").last).to_have_text(label)

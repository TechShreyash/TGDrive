"""Demo visitor protection and full-access sessions in real Chromium."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium checks", allow_module_level=True)

import tests.support.browser_helpers as scenarios
from tests.support import browser_fixtures as fixtures
from tests.support.browser_fixtures import ARTIFACTS, expect, login

browser, desktop, server = fixtures.browser, fixtures.desktop, fixtures.server
pytestmark = pytest.mark.e2e
FULL_PASSWORD = "synthetic full demo password"
SAMPLE_CONTENT = b"Welcome to the public TGDrive demo.\n"


def demo_server(monkeypatch, request, *, opened):
    # Resolve the server only after its child process can inherit this policy.
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setenv("DEMO_OPEN", str(opened).lower())
    monkeypatch.setenv("DEMO_ADMIN_PASSWORD", FULL_PASSWORD)
    monkeypatch.delenv("DEMO_ADMIN_PASSWORD_HASH", raising=False)
    return request.getfixturevalue("server")


@pytest.fixture
def open_demo_server(monkeypatch, request):
    return demo_server(monkeypatch, request, opened=True)


@pytest.fixture
def full_demo_server(monkeypatch, request):
    """The same demo with its login form for visitors."""
    return demo_server(monkeypatch, request, opened=False)


def navigate(page, label):
    if label in ("Cache settings", "Transfer limits", "Timezone"):
        sections = page.get_by_role("navigation", name="Settings sections")
        if not sections.is_visible():
            scenarios.open_admin(page)
            page.get_by_role("link", name="Settings", exact=True).click()
        sections.get_by_role(
            "link", name="Cache" if label == "Cache settings" else label, exact=True
        ).click()
        return
    scenarios.open_admin(page)
    page.get_by_role("link", name=label, exact=True).click()


def new_folder(page, name):
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="New Folder", exact=True).click()
    dialog = page.get_by_role("dialog", name="New Folder", exact=True)
    dialog.get_by_label("Folder Name", exact=True).fill(name)
    dialog.get_by_role("button", name="Create Folder", exact=True).click()
    return dialog


def logout(page):
    scenarios.open_admin(page)
    page.get_by_role("button", name="Log Out", exact=True).click()
    expect(page.locator("#login-dialog")).to_be_visible()


@pytest.mark.parametrize(
    ("width", "theme"), [(1536, "light"), (390, "dark"), (1536, "dark")]
)
def test_a_visitor_lands_in_the_open_demo_and_its_owner_can_sign_in(
    open_demo_server, browser, width, theme
):
    url = open_demo_server.url
    mobile = width < 721
    context = browser.new_context(
        viewport={"width": width, "height": 844 if mobile else 695},
        color_scheme=theme,
        has_touch=mobile,
        is_mobile=mobile,
    )
    page = context.new_page()
    visits = []
    page.on(
        "request",
        lambda request: (
            visits.append(request.url)
            if request.url.endswith("/api/demo/session")
            else None
        ),
    )
    try:
        page.goto(url)
        expect(
            page.get_by_role("button", name="Demo Files", exact=True)
        ).to_be_visible()
        expect(page.locator("#login-dialog")).to_have_count(0)
        assert len(visits) == 1
        notice = page.get_by_role("complementary", name="Public demo")
        expect(notice).to_contain_text("Every visitor can open, change and delete")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=ARTIFACTS / f"open-demo-{width}-{theme}.png")
        notice.get_by_role("button", name="Dismiss demo notice").click()
        page.reload()
        expect(
            page.get_by_role("button", name="Demo Files", exact=True)
        ).to_be_visible()
        expect(notice).to_have_count(0)
        assert len(visits) == 1, "A reload keeps the visit"
        config = page.request.get(url + "/api/config").json()
        assert config["demo_read_only"] and not config["demo_admin"]

        scenarios.open_admin(page)
        expect(page.get_by_role("button", name="Log Out", exact=True)).to_have_count(0)
        page.get_by_role("link", name="Owner sign-in", exact=True).click()
        assert page.url == url + "/?signin=1"
        form = page.locator("#login-dialog")
        expect(form.get_by_role("heading", name="Owner sign-in")).to_be_visible()
        page.screenshot(path=ARTIFACTS / f"open-demo-sign-in-{width}-{theme}.png")
        form.get_by_role("link", name="Back to the demo", exact=True).click()
        expect(
            page.get_by_role("button", name="Demo Files", exact=True)
        ).to_be_visible()

        page.goto(url + "/?signin=1")
        page.get_by_label("Password", exact=True).fill(FULL_PASSWORD)
        page.get_by_role("button", name="Log in", exact=True).click()
        expect(form).to_have_count(0)
        assert page.url == url + "/"
        expect(notice).to_have_count(0)
        assert page.request.get(url + "/api/config").json()["demo_admin"]

        # Signing out returns to a visit without showing the form.
        scenarios.open_admin(page)
        page.get_by_role("button", name="Log Out", exact=True).click()
        expect(
            page.get_by_role("button", name="Demo Files", exact=True)
        ).to_be_visible()
        expect(form).to_have_count(0)
        config = page.request.get(url + "/api/config").json()
        assert config["demo_read_only"] and not config["demo_admin"]
    finally:
        context.close()


def test_a_browser_without_cookies_gets_the_form_instead_of_endless_visits(
    open_demo_server, desktop
):
    _, page = desktop
    visits = []

    def without_cookie(route):
        visits.append(route.request.url)
        route.fulfill(json={"status": "ok", "renew_after": 10800})

    page.route("**/api/demo/session", without_cookie)
    page.goto(open_demo_server.url)
    expect(page.locator("#login-dialog")).to_be_visible()
    assert len(visits) == 1


@pytest.mark.parametrize(("width", "theme"), [(1536, "light"), (390, "dark")])
def test_visitors_share_a_speed_check_and_keep_their_own_connection(
    open_demo_server, browser, width, theme
):
    url = open_demo_server.url
    mobile = width < 721
    stage = {
        "detail": "",
        "advice": "",
        "verdict": "good",
        "link": "https://example.invalid/docs",
    }
    report = {
        "summary": "Every measured part is fast enough.",
        "finished_at": "2026-12-28 10:00 UTC",
        "seconds": 60,
        "notes": ["A visitor started this small check. Its speeds are less exact."],
        "stages": [
            stage | {"id": part, "label": label, "value": value} | words
            for part, label, value, words in (
                (
                    "database_answer",
                    "MongoDB answer",
                    1.2,
                    {"result": "1.2 ms", "target": "5 ms or less"},
                ),
                (
                    "telegram_upload",
                    "Server to Telegram",
                    88,
                    {
                        "result": "88 Mbps",
                        "target": "40 Mbps or more",
                        "speeds": [
                            {"label": "One account", "value": 45, "result": "45 Mbps"},
                            {
                                "label": "Both accounts",
                                "value": 88,
                                "result": "88 Mbps",
                            },
                        ],
                        "accounts": [
                            {"label": "Account 1 (bot)", "result": "46 Mbps"},
                            {"label": "Account 2 (bot)", "result": "42 Mbps"},
                        ],
                    },
                ),
                (
                    "memory",
                    "Free memory for TGDrive",
                    900,
                    {"result": "900 MiB", "target": "128 MiB or more"},
                ),
            )
        ],
    }
    connection = stage | {
        "id": "browser_download",
        "label": "Server to your browser",
        "value": 94,
        "result": "94 Mbps",
        "target": "25 Mbps or more",
    }
    state = {
        "phase": "idle",
        "step": "",
        "detail": "",
        "steps_done": 0,
        "steps": 0,
        "report": None,
        "report_age_seconds": None,
    }
    started, tests = [], []

    def check(route):
        request = route.request
        if request.method == "POST":
            started.append(request.post_data_json)
            if state["phase"] == "idle":
                state.update(phase="running", step="Writing to the disk", steps=9)
        answer = dict(state)
        if state["report"] and "download_mbps=" in request.url:
            stages = [*state["report"]["stages"], connection]
            answer["report"] = state["report"] | {"stages": stages}
        route.fulfill(json=answer)

    contexts = []

    def speed_check_tab():
        context = browser.new_context(
            viewport={"width": width, "height": 844 if mobile else 695},
            color_scheme=theme,
            has_touch=mobile,
            is_mobile=mobile,
        )
        contexts.append(context)
        page = context.new_page()
        # The bytes between browser and server use the real routes.
        page.route(re.compile(r"/api/v1/speedcheck(\?|$)"), check)
        page.on(
            "response",
            lambda response: (
                tests.append((response.request.method, response.status))
                if "/speedcheck/browser" in response.url
                else None
            ),
        )
        page.goto(url + "/?view=performance")
        page.get_by_role("tab", name="Speed check", exact=True).click()
        return page, page.get_by_role("region", name="Speed check", exact=True)

    try:
        page, section = speed_check_tab()
        start = section.get_by_role("button", name="Start check", exact=True)
        expect(start).to_be_enabled()
        expect(section.get_by_role("checkbox")).to_have_count(0)
        page.screenshot(path=ARTIFACTS / f"demo-speed-idle-{width}-{theme}.png")
        start.click()
        status = section.get_by_role("status")
        expect(status).to_contain_text("Writing to the disk")
        stop = section.get_by_role("button", name="Stop check", exact=True)
        expect(stop).to_have_count(0)
        assert tests == [("GET", 200), ("POST", 200), ("POST", 200)]
        assert started[0]["browser"]["download_mbps"] > 0
        page.screenshot(path=ARTIFACTS / f"demo-speed-running-{width}-{theme}.png")

        # Somebody who comes later sees the same check.
        _, watching = speed_check_tab()
        expect(watching.get_by_role("status")).to_contain_text("Writing to the disk")

        state.update(phase="finished", report=report, report_age_seconds=125)
        for region, connections in ((section, 1), (watching, 0)):
            expect(region).to_contain_text("Server measured 2 minutes ago")
            results = region.get_by_role("group", name="Speed check results")
            expect(
                results.get_by_text("Server to Telegram", exact=True)
            ).to_be_visible()
            expect(results).to_contain_text("Both accounts88 Mbps")
            expect(results.get_by_role("list", name="Your connection")).to_have_count(
                connections
            )
        saved = section.get_by_role("link", name="Save as Markdown")
        expect(saved).to_have_attribute("href", re.compile("download_mbps="))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=ARTIFACTS / f"demo-speed-result-{width}-{theme}.png")

        # Another start is always possible and joins the shared result.
        section.get_by_role("button", name="Check again", exact=True).click()
        expect(status).to_be_visible()
        expect(section).to_contain_text("Server measured 2 minutes ago")
        assert len(started) == 2
    finally:
        for context in contexts:
            context.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_demo_passwords_switch_permissions_and_preserve_readable_samples(
    full_demo_server, desktop, width
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 960})
    url = full_demo_server.url
    login(page, url + "/?view=settings&section=regional")
    expect(page.get_by_label("Timezone", exact=True)).to_be_disabled()
    expect(page.locator(".demo-mode-notice")).to_be_visible()
    config = page.request.get(url + "/api/config").json()
    assert config["demo_mode"] and config["demo_read_only"]
    assert not config["demo_admin"]

    navigate(page, "Cache settings")
    expect(page.get_by_label("Media disk cache mode", exact=True)).to_be_disabled()
    expect(page.get_by_label("Media memory cache mode", exact=True)).to_be_disabled()
    page.get_by_text("Advanced storage protection", exact=True).click()
    expect(page.get_by_label("Keep disk space free mode", exact=True)).to_be_disabled()
    navigate(page, "Transfer limits")
    expect(
        page.get_by_label("Temporary upload storage mode", exact=True)
    ).to_be_disabled()

    navigate(page, "Performance")
    expect(page.get_by_role("tab", name="Overview")).to_be_visible()
    expect(page.get_by_role("heading", name="Speed check")).to_have_count(0)

    navigate(page, "My Files")
    demo_row = page.locator(".file-row").filter(
        has=page.get_by_role("button", name="Demo Files", exact=True)
    )
    expect(demo_row.locator(".demo-files-read-only-label")).to_have_text("Read-only")
    expect(new_folder(page, "Visitor workspace")).not_to_be_visible()
    expect(
        page.get_by_role("button", name="Visitor workspace", exact=True)
    ).to_be_visible()

    page.get_by_role("button", name="Demo Files", exact=True).press("Enter")
    expect(page.locator(".demo-files-read-only-note")).to_be_visible()
    new_folder(page, "Blocked visitor change")
    protection = page.get_by_role("dialog", name="Demo Files is read-only", exact=True)
    expect(protection).to_be_visible()
    expect(protection).to_contain_text("Open My Files")
    expect(protection.get_by_role("button", name="Close", exact=True)).to_be_focused()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=ARTIFACTS / f"demo-files-protection-{width}.png")
    protection.get_by_role("button", name="Open My Files", exact=True).click()
    expect(protection).not_to_be_visible()
    expect(page.get_by_role("button", name="Demo Files", exact=True)).to_be_visible()

    # Use this same page and login form for the full-access password.
    logout(page)
    page.get_by_label("Password", exact=True).fill(FULL_PASSWORD)
    page.get_by_role("button", name="Log in", exact=True).click()
    expect(page.locator("#login-dialog")).not_to_be_visible()
    config = page.request.get(url + "/api/config").json()
    assert config["demo_mode"] and config["demo_admin"]
    assert not config["demo_read_only"]
    expect(demo_row.locator(".demo-files-read-only-label")).to_have_count(0)

    navigate(page, "Timezone")
    timezone = page.get_by_label("Timezone", exact=True)
    expect(timezone).to_be_enabled()
    expect(page.locator(".demo-mode-notice")).to_have_count(0)
    timezone.fill("UTC")
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/v1/settings/performance")
            and response.request.method == "PATCH"
        )
    ) as saved:
        page.get_by_role("button", name="Save Performance Settings", exact=True).click()
    assert saved.value.ok
    expect(timezone).to_have_value("UTC")
    navigate(page, "Cache settings")
    expect(page.get_by_label("Media disk cache mode", exact=True)).to_be_enabled()
    expect(page.get_by_label("Media memory cache mode", exact=True)).to_be_enabled()

    navigate(page, "My Files")
    page.get_by_role("button", name="Demo Files", exact=True).press("Enter")
    expect(new_folder(page, "Owner sample folder")).not_to_be_visible()
    expect(
        page.get_by_role("button", name="Owner sample folder", exact=True)
    ).to_be_visible()
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    with page.expect_file_chooser() as chooser:
        page.locator("#file-upload-action").click()
    chooser.value.set_files(
        [
            {
                "name": "Demo welcome.txt",
                "mimeType": "text/plain",
                "buffer": SAMPLE_CONTENT,
            }
        ]
    )
    started = scenarios.finish_fixture_uploads(page, full_demo_server, 1)
    assert started[0]["destination"] == "/tgdrive-demo-files"
    expect(
        page.get_by_role("button", name="Demo welcome.txt", exact=True)
    ).to_be_visible()

    # The ordinary password must lose owner capability without a page reload.
    logout(page)
    login(page)
    navigate(page, "Timezone")
    expect(page.get_by_label("Timezone", exact=True)).to_be_disabled()
    expect(page.get_by_label("Timezone", exact=True)).to_have_value("UTC")
    expect(page.locator(".demo-mode-notice")).to_be_visible()
    config = page.request.get(url + "/api/config").json()
    assert config["demo_read_only"] and not config["demo_admin"]

    navigate(page, "My Files")
    page.get_by_role("button", name="Demo Files", exact=True).press("Enter")
    expect(page.locator(".demo-files-read-only-note")).to_be_visible()
    expect(
        page.get_by_role("button", name="Owner sample folder", exact=True)
    ).to_be_visible()
    expect(
        page.get_by_role("button", name="Blocked visitor change", exact=True)
    ).to_have_count(0)
    sample = page.get_by_role("button", name="Demo welcome.txt", exact=True)
    sample.press("Enter")
    expect(page.locator(".text-preview")).to_contain_text(
        SAMPLE_CONTENT.decode().strip()
    )
    page.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_label("Actions for Demo welcome.txt", exact=True).click()
    with page.expect_download() as download:
        page.get_by_role("link", name="Download", exact=True).click()
    assert Path(download.value.path()).read_bytes() == SAMPLE_CONTENT
    page.screenshot(path=ARTIFACTS / f"demo-files-visitor-samples-{width}.png")

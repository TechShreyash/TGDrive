"""Owners can find a retained transfer event from the drive navigation."""

from __future__ import annotations

import os
import time

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 to run Chromium checks", allow_module_level=True)

from tests.support import browser_fixtures as fixtures
from tests.support.browser_fixtures import ARTIFACTS, expect, login

desktop = fixtures.desktop
browser = fixtures.browser
server = fixtures.server
pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    ("width", "theme"),
    [(1536, "dark"), (1536, "light"), (390, "light"), (390, "dark"), (320, "light")],
)
def test_owner_filters_recent_transfer_logs(server, browser, width, theme):
    mobile = width < 721
    page = browser.new_page(
        viewport={"width": width, "height": 844 if mobile else 695},
        color_scheme=theme,
        has_touch=mobile,
        is_mobile=mobile,
    )
    try:
        now = time.time()
        page.route(
            "**/api/v1/logs",
            lambda route: route.fulfill(
                json={
                    "events": [
                        {
                            "event_id": "legacy-1",
                            "at": now - 60,
                            "area": "URL imports",
                            "outcome": "Failed",
                            "filename": "movie.mkv",
                            "code": "REMOTE_HTTP_403",
                            "summary": "The source returned HTTP 403.",
                            "next_step": "Check source availability before retrying.",
                            "support_text": "Event: The import failed.",
                            "details": {
                                "size": 5 * 1024**2,
                                "seconds": 75,
                                "destination": "Films",
                                "job": "job-of-the-movie",
                                "account": "storage-bot-1",
                                "attempt": 3,
                                "error": "RemoteHTTPError",
                            },
                        },
                        {
                            "event_id": "legacy-2",
                            "at": now - 3600,
                            "area": "Bot imports",
                            "outcome": "Failed",
                            "filename": "camera-export.mp4",
                            "code": "TELEGRAM_CHANNEL_ACCESS",
                            "next_step": "Check the storage channel in Connections.",
                        },
                        {
                            "event_id": "legacy-3",
                            "at": now - 4 * 3600,
                            "area": "Archives",
                            "outcome": "Completed",
                            "filename": "field-recordings.zip",
                            "summary": "The archive job finished.",
                            "details": {
                                "size": 120 * 1024**2,
                                "seconds": 60,
                                "items": 14,
                            },
                        },
                        {
                            "event_id": "legacy-4",
                            "at": now - 2 * 86400,
                            "area": "Uploads",
                            "outcome": "Completed",
                            "filename": "notes.txt",
                        },
                        {
                            "event_id": "legacy-5",
                            "at": now - 3 * 86400,
                            "area": "Torrents",
                            "outcome": "Cancelled",
                            "filename": "public-domain-audio",
                        },
                        {
                            "event_id": "legacy-6",
                            "at": now - 3 * 86400,
                            "area": "Torrents",
                            "outcome": "Failed",
                            "filename": "archive-audio",
                            "code": "IMPORT_INTERRUPTED",
                            "summary": "TGDrive stopped before this import finished.",
                            "next_step": "Start a new torrent import.",
                        },
                    ],
                    "oldest_at": now - 3 * 86400,
                }
            ),
        )
        login(page, server.url)
        if mobile:
            page.get_by_role("button", name="Toggle Navigation").click()
        page.get_by_role("link", name="Logs", exact=True).press("Enter")
        expect(page.get_by_role("heading", name="Logs", exact=True)).to_be_visible()
        events = page.get_by_role("list", name="Recent events")
        expect(events.get_by_role("listitem").first).to_contain_text("movie.mkv")
        expect(events.get_by_role("listitem").first).to_contain_text("Failed")
        expect(events.get_by_role("listitem").first).to_contain_text(
            "Check source availability"
        )
        expect(page.get_by_text("Oldest available event", exact=False)).to_be_visible()
        rows = events.locator(":scope > li")
        expect(rows).to_have_count(6)
        interrupted = rows.filter(has_text="archive-audio")
        expect(interrupted).to_contain_text(
            "TGDrive stopped before this import finished."
        )
        expect(interrupted).to_contain_text("Start a new torrent import.")
        expect(events.get_by_role("listitem").first).to_contain_text("HTTP 403")
        archive = rows.filter(has_text="field-recordings.zip")
        for fact in ("14 files", "120 MB", "Took 1m 0s", "2 MB/s"):
            expect(archive).to_contain_text(fact)
        # Technical data stays out of the way until the owner asks for it.
        expect(rows.first).to_contain_text("To Films")
        expect(rows.first).not_to_contain_text("job-of-the-movie")
        toggle = rows.first.get_by_role("button", name="Details", exact=True)
        toggle.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        for detail in ("job-of-the-movie", "storage-bot-1", "RemoteHTTPError", "3"):
            expect(rows.first.get_by_text(detail, exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        search = page.get_by_role("searchbox", name="Search logs")
        assert search.evaluate("""input => {
            const icon = input.parentElement.querySelector(
                '[data-position="left"] svg',
            );
            const style = getComputedStyle(input);
            const left = input.getBoundingClientRect().left;
            const textStart = left + parseFloat(style.paddingInlineStart);
            return icon && textStart >= icon.getBoundingClientRect().right + 4;
        }""")
        controls = (
            search,
            page.get_by_role("button", name="Refresh", exact=True),
            page.get_by_label("Area", exact=True),
            page.get_by_label("Date range", exact=True),
        )
        if mobile:
            # A tap anywhere on a row opens it.
            for target in (*controls, toggle):
                assert (
                    target.evaluate("element => element.getBoundingClientRect().height")
                    >= 44
                )
        else:
            bottoms = [
                control.evaluate("element => element.getBoundingClientRect().bottom")
                for control in controls
            ]
            assert max(bottoms) - min(bottoms) <= 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width in {1536, 390}:
            ARTIFACTS.mkdir(parents=True, exist_ok=True)
            page.evaluate("document.fonts.ready")
            page.screenshot(path=ARTIFACTS / f"owner-logs-{width}-{theme}-timeline.png")
        page.get_by_label("Area", exact=True).select_option(label="Uploads")
        expect(rows).to_have_count(1)
        expect(events).to_contain_text("notes.txt")
        page.get_by_label("Date range", exact=True).select_option("1")
        expect(page.get_by_text("No events match these filters.")).to_be_visible()
        page.get_by_label("Area", exact=True).select_option("")
        search.press("Tab")
        for control in (
            page.get_by_role("button", name="All", exact=True),
            page.get_by_role("button", name="Problems", exact=True),
            page.get_by_label("Area", exact=True),
            page.get_by_label("Date range", exact=True),
            page.get_by_role("button", name="Refresh", exact=True),
        ):
            expect(control).to_be_focused()
            page.keyboard.press("Tab")
        search.fill("check source")
        expect(rows).to_have_count(1)
        expect(events).to_contain_text("movie.mkv")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="Clear filters", exact=True).click()
        expect(search).to_be_focused()
        failures = page.get_by_role("button", name="Problems", exact=True)
        failures.focus()
        failures.press("Space")
        expect(failures).to_have_attribute("aria-pressed", "true")
        expect(rows).to_have_count(3)
        expect(page.get_by_text("3 of 6 events", exact=True)).to_be_visible()
        expect(events).to_contain_text("camera-export.mp4")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width in {1536, 390}:
            search.focus()
            page.screenshot(path=ARTIFACTS / f"owner-logs-{width}-{theme}-filtered.png")

        page.get_by_role("button", name="Clear filters", exact=True).click()
        area = page.get_by_label("Area", exact=True)
        area.select_option(label="Archives")
        expect(events).to_contain_text("field-recordings.zip")
        page.unroute("**/api/v1/logs")
        page.route(
            "**/api/v1/logs",
            lambda route: route.fulfill(
                json={
                    "events": [
                        {
                            "event_id": "legacy-7",
                            "at": now - 60,
                            "area": "Uploads",
                            "outcome": "Completed",
                            "filename": "notes.txt",
                        }
                    ],
                    "oldest_at": now - 60,
                }
            ),
        )
        page.get_by_role("button", name="Refresh", exact=True).click()
        expect(page.get_by_text("No events match these filters.")).to_be_visible()
        expect(area).to_have_value("Archives")
    finally:
        page.close()


@pytest.mark.parametrize("width", [1536, 390])
def test_equal_system_events_share_one_row(server, browser, width):
    page = browser.new_page(
        viewport={"width": width, "height": 844 if width == 390 else 695}
    )
    now = time.time()
    messages = ("TGDrive 2.3.0 started.", "TGDrive 2.3.0 stopped.")
    events = [
        {
            "event_id": f"legacy-{index}",
            "at": now,
            "area": "System",
            "outcome": "Completed",
            "summary": messages[index % 2],
            "support_text": f"Event {index}",
            "details": {"version": "2.3.0", "seconds": index + 1},
        }
        for index in range(8)
    ]
    try:
        page.route(
            "**/api/v1/logs",
            lambda route: route.fulfill(json={"events": events, "oldest_at": now}),
        )
        login(page, server.url + "/?view=logs")
        expect(page.get_by_text("8 events", exact=True)).to_be_visible()
        rows = page.get_by_role("list", name="Recent events").locator(":scope > li")
        expect(rows).to_have_count(2)
        started = rows.filter(has_text=messages[0])
        expect(started).to_contain_text("4 times")
        toggle = started.get_by_role("button", name="Details", exact=True).first
        toggle.click()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        for seconds in (1, 3, 5, 7):
            expect(started.get_by_text(f"Took {seconds}s", exact=True)).to_be_visible()
        started.get_by_role("button", name="Details", exact=True).nth(1).click()
        expect(
            started.get_by_role("button", name="Copy Support Details")
        ).to_be_visible()
        expect(started).to_contain_text("Version")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=ARTIFACTS / f"owner-logs-{width}-repeated.png")
    finally:
        page.close()


@pytest.mark.browser_fast
def test_signed_in_owner_can_open_logs_in_the_recovery_shell(server, desktop):
    _, page = desktop

    def recovery_config(route):
        response = route.fetch()
        route.fulfill(
            response=response, json={**response.json(), "recovery_only": True}
        )

    page.route("**/api/config", recovery_config)
    login(page, server.url + "/?view=logs")
    expect(page.get_by_role("heading", name="Logs", exact=True)).to_be_visible()
    expect(page.get_by_text("No events have been recorded yet.")).to_be_visible()
    expect(
        page.get_by_role("link", name="Storage recovery", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("link", name="My Files", exact=True)).to_have_count(0)


@pytest.mark.parametrize(
    ("width", "clipboard"), [(390, "stub"), (390, "blocked"), (1536, "native")]
)
def test_owner_copies_one_support_event(server, browser, width, clipboard):
    mobile = width < 721
    page = browser.new_page(
        viewport={"width": width, "height": 844 if mobile else 695},
        has_touch=mobile,
        is_mobile=mobile,
    )
    now = time.time()
    details = (
        "Time: 2026-12-08T12:00:00+00:00\n"
        "Area: Connections\n"
        "Outcome: Failed\n"
        "Event: A Telegram connection failed its check.\n"
        "Next step: Open Connections to review the account, channel access, "
        "and any retry time."
    )
    try:
        if clipboard == "native":
            page.context.grant_permissions(
                ["clipboard-read", "clipboard-write"], origin=server.url
            )
        else:
            page.add_init_script(
                """Object.defineProperty(navigator, "clipboard", {
                    value: """
                + (
                    "{ writeText: async text => window.copiedSupportDetails = text }"
                    if clipboard == "stub"
                    else "undefined"
                )
                + "});"
            )
        page.route(
            "**/api/v1/logs",
            lambda route: route.fulfill(
                json={
                    "events": [
                        {
                            "event_id": "legacy-8",
                            "at": now - 30,
                            "area": "Backups",
                            "outcome": "Completed",
                            "summary": "TGDrive confirmed a backup.",
                            "support_text": "This is a different event.",
                        },
                        {
                            "event_id": "legacy-9",
                            "at": now - 60,
                            "area": "Connections",
                            "outcome": "Failed",
                            "connection_position": 3,
                            "summary": "A Telegram connection failed its check.",
                            "next_step": "Open Connections to review the account.",
                            "support_text": details,
                        },
                    ],
                    "oldest_at": now - 60,
                }
            ),
        )
        login(page, server.url + "/?view=logs")
        search = page.get_by_role("searchbox", name="Search logs")
        search.fill("confirmed a backup")
        expect(page.get_by_role("list", name="Recent events")).to_contain_text(
            "TGDrive confirmed a backup."
        )
        page.get_by_role("button", name="Clear filters", exact=True).click()
        events = page.get_by_role("list", name="Recent events")
        rows = events.locator(":scope > li")
        target = rows.filter(has_text="Saved connection 3")
        copy = target.get_by_role("button", name="Copy Support Details")
        expect(copy).to_have_count(0)
        rows.first.get_by_role("button", name="Details", exact=True).focus()
        page.keyboard.press("Tab")
        toggle = target.get_by_role("button", name="Details", exact=True)
        expect(toggle).to_be_focused()
        page.keyboard.press("Enter")
        page.keyboard.press("Tab")
        expect(copy).to_be_focused()
        page.screenshot(path=ARTIFACTS / f"owner-logs-{width}-details.png")
        if mobile:
            assert (
                copy.evaluate("button => button.getBoundingClientRect().height") >= 44
            )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.keyboard.press("Enter")
        if clipboard != "blocked":
            expect(page.get_by_text("Support details copied.")).to_be_visible()
            copied = page.evaluate(
                "navigator.clipboard.readText()"
                if clipboard == "native"
                else "window.copiedSupportDetails"
            )
            assert copied == details
            assert "Saved connection 3" not in copied
            expect(copy).to_be_focused()
        else:
            dialog = page.get_by_role("dialog", name="Copy Support Details")
            report = dialog.get_by_role("textbox", name="Support details")
            expect(report).to_have_value(details)
            expect(report).to_be_focused()
            assert report.evaluate("node => node.selectionEnd") == len(details)
            page.keyboard.press("Escape")
            expect(copy).to_be_focused()
    finally:
        page.close()


def test_identical_log_rows_keep_their_own_copy_controls_after_refresh(server, desktop):
    _, page = desktop
    now = time.time()
    event = {
        "at": now - 60,
        "area": "Uploads",
        "outcome": "Failed",
        "filename": "notes.txt",
        "support_text": "The transfer failed.",
    }
    events: list[dict[str, str | float]] = [
        dict(event, event_id="legacy-2"),
        dict(event, event_id="legacy-1"),
    ]
    page.route(
        "**/api/v1/logs",
        lambda route: route.fulfill(json={"events": events, "oldest_at": event["at"]}),
    )
    login(page, server.url + "/?view=logs")
    entries = page.locator(".owner-logs-timeline > li").filter(has_text="notes.txt")
    expect(entries).to_have_count(2)
    for index in range(2):
        entries.nth(index).get_by_role("button", name="Details", exact=True).click()
    copies = entries.get_by_role("button", name="Copy Support Details", exact=True)
    first_copy = copies.nth(0).element_handle()
    second_copy = copies.nth(1).element_handle()
    events.insert(
        0,
        {
            "event_id": "legacy-3",
            "at": now - 30,
            "area": "Sharing",
            "outcome": "Completed",
            "summary": "A share link was created.",
        },
    )
    page.get_by_role("button", name="Refresh", exact=True).click()
    expect(page.get_by_text("A share link was created.", exact=True)).to_be_visible()
    page.get_by_label("Area", exact=True).select_option(label="Uploads")
    expect(entries).to_have_count(2)
    assert copies.nth(0).evaluate("(node, original) => node === original", first_copy)
    assert copies.nth(1).evaluate("(node, original) => node === original", second_copy)

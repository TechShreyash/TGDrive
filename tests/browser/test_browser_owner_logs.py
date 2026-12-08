"""Owners can find a retained transfer event from the drive navigation."""

from __future__ import annotations

import os
import time

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 to run Chromium checks", allow_module_level=True)

import tests.browser.test_browser_e2e as fixtures
from tests.browser.test_browser_e2e import ARTIFACTS, expect, login

desktop = fixtures.desktop
browser = fixtures.browser
server = fixtures.server
pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    ("width", "theme"), [(1536, "dark"), (390, "light"), (320, "light")]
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
                            "at": now - 60,
                            "area": "URL imports",
                            "outcome": "Failed",
                            "filename": "movie.mkv",
                            "code": "REMOTE_HTTP_403",
                            "next_step": "Check source availability before retrying.",
                        },
                        {
                            "at": now - 3600,
                            "area": "Bot imports",
                            "outcome": "Failed",
                            "filename": "camera-export.mp4",
                            "code": "TELEGRAM_CHANNEL_ACCESS",
                            "next_step": "Check the storage channel in Connections.",
                        },
                        {
                            "at": now - 4 * 3600,
                            "area": "Archives",
                            "outcome": "Completed",
                            "filename": "field-recordings.zip",
                        },
                        {
                            "at": now - 2 * 86400,
                            "area": "Uploads",
                            "outcome": "Completed",
                            "filename": "notes.txt",
                        },
                        {
                            "at": now - 3 * 86400,
                            "area": "Torrents",
                            "outcome": "Cancelled",
                            "filename": "public-domain-audio",
                        },
                        {
                            "at": now - 3 * 86400,
                            "area": "Torrents",
                            "outcome": "Failed",
                            "filename": "archive-audio",
                            "code": "IMPORT_INTERRUPTED",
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
        events = page.get_by_role("list", name="Transfer events")
        expect(events.get_by_role("listitem").first).to_contain_text("movie.mkv")
        expect(events.get_by_role("listitem").first).to_contain_text("Failed")
        expect(events.get_by_role("listitem").first).to_contain_text(
            "Check source availability"
        )
        expect(page.get_by_text("Oldest available event", exact=False)).to_be_visible()
        expect(events.get_by_role("listitem")).to_have_count(6)
        interrupted = events.get_by_role("listitem").filter(has_text="archive-audio")
        expect(interrupted).to_contain_text(
            "TGDrive stopped before this import finished."
        )
        expect(interrupted).to_contain_text("Start a new torrent import.")
        expect(events.get_by_role("listitem").first).to_contain_text("HTTP 403")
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
            targets = (*controls, page.get_by_text("Failures only", exact=True))
            for target in targets:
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
        expect(events.get_by_role("listitem")).to_have_count(1)
        expect(events).to_contain_text("notes.txt")
        page.get_by_label("Date range", exact=True).select_option("1")
        expect(page.get_by_text("No events match these filters.")).to_be_visible()
        page.get_by_label("Area", exact=True).select_option("")
        search.press("Tab")
        expect(page.get_by_role("button", name="Refresh", exact=True)).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.get_by_label("Area", exact=True)).to_be_focused()
        search.fill("check source")
        expect(events.get_by_role("listitem")).to_have_count(1)
        expect(events).to_contain_text("movie.mkv")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.get_by_role("button", name="Clear filters", exact=True).click()
        expect(search).to_be_focused()
        failures = page.get_by_role("checkbox", name="Failures only", exact=True)
        failures.focus()
        failures.press("Space")
        expect(failures).to_be_checked()
        expect(events.get_by_role("listitem")).to_have_count(3)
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
    expect(
        page.get_by_text("No transfer events have been recorded yet.")
    ).to_be_visible()
    expect(
        page.get_by_role("link", name="Storage recovery", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("link", name="My Files", exact=True)).to_have_count(0)

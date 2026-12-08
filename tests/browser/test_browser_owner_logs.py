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


@pytest.mark.parametrize(("width", "theme"), [(1536, "dark"), (390, "light")])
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
                            "next_step": "Check source availability before retrying.",
                        },
                        {
                            "at": now - 2 * 86400,
                            "area": "Uploads",
                            "outcome": "Completed",
                            "filename": "notes.txt",
                        },
                    ],
                    "oldest_at": now - 2 * 86400,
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
        page.get_by_label("Area", exact=True).select_option(label="Uploads")
        expect(events.get_by_role("listitem")).to_have_count(1)
        expect(events).to_contain_text("notes.txt")
        page.get_by_label("Date range", exact=True).select_option("1")
        expect(page.get_by_text("No events match these filters.")).to_be_visible()
        page.get_by_label("Area", exact=True).select_option("")
        search = page.get_by_role("searchbox", name="Search logs")
        search.press("Tab")
        expect(page.get_by_label("Area", exact=True)).to_be_focused()
        search.fill("check source")
        expect(events.get_by_role("listitem")).to_have_count(1)
        expect(events).to_contain_text("movie.mkv")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=ARTIFACTS / f"owner-logs-{width}-{theme}.png")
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

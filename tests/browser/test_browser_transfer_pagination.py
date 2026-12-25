"""Bounded terminal task pages alongside current live uploads."""
# ruff: noqa: F811 - pytest fixture parameters shadow imported fixture functions.

from __future__ import annotations

import os
import time

import pytest

pytestmark = pytest.mark.e2e
if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium tests", allow_module_level=True)

from tests.support.browser_fixtures import (  # noqa: E402
    ARTIFACTS,
    browser,  # noqa: F401 - shared pytest fixture
    desktop,  # noqa: F401 - shared pytest fixture
    expect,
    login,
    server,  # noqa: F401 - shared pytest fixture
)
from tests.support.browser_helpers import (  # noqa: E402
    set_appearance,
)


def test_finished_history_cursor_pages_keep_live_sections_and_reset_filters(
    server,
    desktop,
):
    _, page = desktop

    def job(identity, status, at):
        return {
            "id": identity,
            "name": identity + ".bin",
            "kind": "upload",
            "status": status,
            "phase": "uploading" if status == "running" else status,
            "current": 40 if status == "running" else 100,
            "total": 100,
            "created_at": at,
            "finished_at": at + 1
            if status in {"completed", "error", "cancelled"}
            else None,
            "error": "Provider rejected the upload" if status == "error" else None,
        }

    active = [job("live-running", "running", 1000), job("live-queued", "queued", 999)]
    records = [
        job("recent-success", "completed", 100),
        job("recent-failure", "error", 99),
        *[job(f"recent-error-{at}", "error", at) for at in range(98, 80, -1)],
        job("older-cancelled", "cancelled", 80),
        job("older-success", "completed", 79),
        *[job(f"older-error-{at}", "error", at) for at in range(78, 60, -1)],
        job("oldest-failure", "error", 60),
    ]
    long_name = "multitrack-without-breaks" + "longfilenamesection" * 5 + ".mkv"
    records[23]["name"] = long_name
    page.route(
        "**/api/v1/jobs",
        lambda route: route.fulfill(json={"jobs": active + records[:2]}),
    )
    seen = []
    fail_once = [True]

    def history(route):
        query = route.request.post_data_json
        seen.append(query)
        status = query["status"]
        if status == "error" and fail_once:
            fail_once.pop()
            route.fulfill(
                status=503, json={"detail": "History temporarily unavailable"}
            )
            return
        selected = (
            records
            if status == "finished"
            else []
            if status in {"error", "cancelled"}
            else [record for record in records if record["status"] == status]
        )
        offset = query["offset"]
        batch = selected[offset : offset + 20]
        route.fulfill(
            json={
                "jobs": batch,
                "page": query["page"],
                "page_size": 20,
                "total_tasks": len(selected),
                "total_pages": max(1, (len(selected) + 19) // 20),
                "has_more": offset + 20 < len(selected),
            }
        )

    page.route("**/api/v1/transfers/history/tasks", history)
    login(page, server.url)
    page.goto(server.url + "/?view=activity")
    history_region = page.get_by_role("region", name="Transfer History", exact=True)
    finished = history_region.locator('[data-category="finished"]')
    pager = history_region.get_by_role("navigation", name="Finished transfer pages")
    expect(finished).to_contain_text("recent-success.bin")
    expect(finished).to_contain_text("recent-failure.bin")
    expect(finished.locator(".transfer-item-name")).to_have_text(
        [record["name"] for record in records[:20]]
    )
    assert history_region.locator(".transfer-category").evaluate_all(
        "rows => rows.map(row => row.dataset.category)"
    ) == ["running", "queued", "finished"]
    running = history_region.get_by_role("region", name="Running", exact=True)
    cancel = running.get_by_role("button", name="Cancel All", exact=True)
    cancel.click()
    expect(
        page.get_by_role("dialog", name="Cancel All Uploads?", exact=True)
    ).to_be_visible()
    page.keyboard.press("Escape")
    expect(cancel).to_be_focused()
    previous = pager.get_by_role(
        "button", name="Previous page of finished transfers", exact=True
    )
    next_page = pager.get_by_role(
        "button", name="Next page of finished transfers", exact=True
    )
    expect(previous).to_be_disabled()
    next_page.click()
    expect(pager.get_by_role("status")).to_contain_text("Page 2 of 3")
    expect(finished).to_contain_text("older-cancelled.bin")
    expect(finished).not_to_contain_text("recent-success.bin")
    expect(finished).not_to_contain_text("recent-failure.bin")
    expect(history_region.locator('[data-category="running"]')).to_contain_text(
        "live-running.bin"
    )
    expect(history_region.locator('[data-category="queued"]')).to_contain_text(
        "live-queued.bin"
    )
    next_page.click()
    expect(pager.get_by_role("status")).to_contain_text("Page 3 of 3")
    expect(finished.get_by_role("heading").first).to_contain_text(str(len(records)))
    expect(finished).to_contain_text("oldest-failure.bin")
    expect(next_page).to_be_disabled()
    previous.click()
    expect(pager.get_by_role("status")).to_contain_text("Page 2 of 3")
    expect(finished).to_contain_text("older-success.bin")
    page.screenshot(path=ARTIFACTS / "transfer-pagination-desktop.png", full_page=True)
    filters = history_region.get_by_role("group", name="Filter Finished Transfers")
    filters.get_by_role("button", name="Successful", exact=True).click()
    expect(finished).to_contain_text("recent-success.bin")
    expect(finished).not_to_contain_text("recent-failure.bin")
    page.set_viewport_size({"width": 320, "height": 640})
    expect(finished.get_by_role("heading").first.locator("span")).to_have_text("2")
    expect(pager).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(
        path=ARTIFACTS / "transfer-pagination-single-mobile.png", full_page=True
    )
    page.set_viewport_size({"width": 1440, "height": 900})
    filters.get_by_role("button", name="Failed", exact=True).click()
    expect(history_region.get_by_role("alert")).to_contain_text(
        "History temporarily unavailable"
    )
    history_region.get_by_role("button", name="Try Again", exact=True).click()
    expect(history_region.get_by_role("alert")).to_have_count(0)
    expect(finished.get_by_role("heading", name="No Failed Transfers")).to_be_visible()
    page.get_by_role("button", name="Dismiss Notification", exact=True).click()
    filters.get_by_role("button", name="Cancelled", exact=True).click()
    expect(
        finished.get_by_role("heading", name="No Cancelled Transfers")
    ).to_be_visible()
    page.set_viewport_size({"width": 320, "height": 640})
    set_appearance(page, "dark")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(pager).to_have_count(0)
    page.screenshot(
        path=ARTIFACTS / "transfer-pagination-empty-mobile.png", full_page=True
    )
    filter_buttons = filters.get_by_role("button")
    filter_buttons.evaluate_all(
        "buttons => buttons.forEach(button => button.style.fontSize = '16px')"
    )
    expect(filter_buttons).to_have_count(4)
    filter_buttons.first.focus()
    clear = history_region.get_by_role("button", name="Clear history", exact=True)
    for button in [*filter_buttons.all(), clear]:
        expect(button).to_be_focused()
        expect(button).to_be_in_viewport(ratio=1)
        assert button.evaluate("""button => {
            const rect = button.getBoundingClientRect();
            const hit = document.elementFromPoint(
                rect.left + rect.width / 2, rect.top + rect.height / 2
            );
            return rect.height >= 44 && button.contains(hit);
        }""")
        if button is not clear:
            page.keyboard.press("Tab")
    expect(filters).to_have_js_property("scrollLeft", 0)
    clear.press("Enter")
    expect(
        page.get_by_role("dialog", name="Clear transfer history?", exact=True)
    ).to_be_visible()
    page.keyboard.press("Escape")
    expect(clear).to_be_focused()
    filters.get_by_role("button", name="All", exact=True).press("Enter")
    next_page.click()
    expect(pager.get_by_role("status")).to_contain_text("Page 2 of 3")
    expect(finished).to_contain_text("older-cancelled.bin")
    filename = finished.get_by_text(long_name, exact=True)
    expect(filename).to_be_visible()
    assert filename.evaluate("""node => {
        const lineHeight = parseFloat(getComputedStyle(node).lineHeight);
        return node.getBoundingClientRect().height > lineHeight;
    }""")
    pager.scroll_into_view_if_needed()
    expect(next_page).to_be_in_viewport(ratio=1)
    assert next_page.evaluate("""button => {
        const rect = button.getBoundingClientRect();
        const hit = document.elementFromPoint(
            rect.left + rect.width / 2, rect.top + rect.height / 2
        );
        return rect.height >= 44 && button.contains(hit);
    }""")
    page.screenshot(path=ARTIFACTS / "transfer-pagination-mobile.png", full_page=True)
    assert all(query["limit"] == 20 for query in seen)
    assert any(query["offset"] == 20 for query in seen)
    assert any(query["offset"] == 40 for query in seen)


def test_return_to_transfers_retains_current_page_without_hidden_polling(
    server, desktop
):
    _, page = desktop
    records = [
        {
            "id": f"retained-{index}",
            "name": f"retained-{index}.bin",
            "kind": "upload",
            "status": "completed",
            "phase": "completed",
            "current": 100,
            "total": 100,
            "created_at": 100 - index,
            "finished_at": 101 - index,
        }
        for index in range(21)
    ]
    seen, held = [], []
    hold = False

    def fulfill(route):
        query = route.request.post_data_json
        offset = query["offset"]
        route.fulfill(
            json={
                "jobs": records[offset : offset + 20],
                "page": query["page"],
                "page_size": 20,
                "total_tasks": len(records),
                "total_pages": 2,
                "has_more": offset + 20 < len(records),
            }
        )

    def history(route):
        seen.append(route.request.post_data_json)
        if hold:
            held.append(route)
        else:
            fulfill(route)

    page.route("**/api/v1/jobs", lambda route: route.fulfill(json={"jobs": []}))
    page.route("**/api/v1/transfers/history/tasks", history)
    login(page, server.url)
    page.clock.install()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    assert seen == []
    transfers = page.get_by_role("link", name="Transfers", exact=False)
    transfers.click()
    region = page.get_by_role("region", name="Transfer History", exact=True)
    finished = region.locator('[data-category="finished"]')
    pager = region.get_by_role("navigation", name="Finished transfer pages")
    expect(finished).to_contain_text("retained-0.bin")
    successful = region.get_by_role("button", name="Successful", exact=True)
    successful.click()
    expect(successful).to_have_attribute("aria-pressed", "true")
    pager.get_by_role("button", name="Page 2 of finished transfers", exact=True).click()
    expect(finished).to_contain_text("retained-20.bin")
    page.get_by_role("link", name="My Files", exact=True).click()
    expect(region).to_be_hidden()
    expect(page.locator(".transfer-page")).to_have_count(0)
    assert page.locator("#transfer-dialog").count() <= 1
    assert page.locator("#transfer-list").count() <= 1
    count = len(seen)
    page.clock.fast_forward(31000)
    assert len(seen) == count
    hold = True
    with page.expect_request("**/api/v1/transfers/history/tasks"):
        transfers.click()
    # The response is still held: returning must show the existing page now.
    expect(finished).to_contain_text("retained-20.bin")
    expect(successful).to_have_attribute("aria-pressed", "true")
    expect(pager.get_by_role("status")).to_contain_text("Page 2 of 2")
    expect(
        region.get_by_role("status", name="Loading finished transfers")
    ).to_have_count(0)
    assert seen[-1]["page"] == 2 and seen[-1]["status"] == "completed"
    held.pop().fulfill(status=503, json={"detail": "History temporarily unavailable"})
    expect(region.get_by_role("alert")).to_contain_text(
        "History temporarily unavailable"
    )
    expect(region).to_contain_text("Showing the last loaded history")
    expect(finished).to_contain_text("retained-20.bin")
    page.screenshot(
        path=ARTIFACTS / "transfer-retained-refresh-error.png",
        full_page=True,
        animations="disabled",
    )
    records[20]["name"] = "updated-on-return.bin"
    hold = False
    region.get_by_role("button", name="Try Again", exact=True).click()
    expect(finished).to_contain_text("updated-on-return.bin")
    expect(region.get_by_role("alert")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    expect(page.locator(".sidebar")).to_have_attribute("inert", "")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(
        path=ARTIFACTS / "transfer-retained-mobile.png",
        full_page=True,
        animations="disabled",
    )
    page.set_viewport_size({"width": 1440, "height": 960})
    # A different login must not inherit even a hidden owner's history page.
    page.get_by_role("link", name="My Files", exact=True).click()
    page.get_by_role("button", name="Log Out", exact=True).click()
    expect(page.locator(".transfer-history")).to_have_count(0)
    login(page)
    hold = True
    with page.expect_request("**/api/v1/transfers/history/tasks"):
        transfers.click()
    expect(finished).not_to_contain_text("updated-on-return.bin")
    expect(
        region.get_by_role("status", name="Loading finished transfers")
    ).to_be_visible()
    assert seen[-1]["page"] == 1 and seen[-1]["status"] == "finished"
    fulfill(held.pop())
    expect(finished).to_contain_text("retained-0.bin")


def test_failed_page_jump_stays_on_the_requested_page(server, desktop):
    _, page = desktop
    records = [
        {
            "id": f"jump-{index}",
            "name": f"jump-{index}.bin",
            "kind": "upload",
            "status": "completed",
            "phase": "completed",
            "current": 1,
            "total": 1,
            "created_at": 1000 - index,
            "finished_at": 1001 - index,
        }
        for index in range(61)
    ]
    failing = [True]

    def history(route):
        query = route.request.post_data_json
        if query["page"] == 3 and failing[0]:
            route.fulfill(
                status=503, json={"detail": "History temporarily unavailable"}
            )
            return
        offset = query["offset"]
        route.fulfill(
            json={
                "jobs": records[offset : offset + 20],
                "page": query["page"],
                "page_size": 20,
                "total_tasks": len(records),
                "total_pages": 4,
                "has_more": offset + 20 < len(records),
            }
        )

    page.route("**/api/v1/jobs", lambda route: route.fulfill(json={"jobs": []}))
    page.route("**/api/v1/transfers/history/tasks", history)
    login(page, server.url)
    page.goto(server.url + "/?view=activity")
    region = page.get_by_role("region", name="Transfer History", exact=True)
    finished = region.locator('[data-category="finished"]')
    pager = region.get_by_role("navigation", name="Finished transfer pages")
    pager.get_by_role("button", name="Page 2 of finished transfers", exact=True).click()
    expect(finished).to_contain_text("jump-20.bin")

    pager.get_by_role("button", name="Page 3 of finished transfers", exact=True).click()
    expect(region.get_by_role("alert")).to_contain_text(
        "History temporarily unavailable"
    )
    expect(pager.get_by_role("status")).to_contain_text("Page 3 of 4")
    expect(finished).not_to_contain_text("jump-20.bin")
    failing[0] = False
    region.get_by_role("button", name="Try Again", exact=True).click()
    expect(finished).to_contain_text("jump-40.bin")
    expect(pager.get_by_role("status")).to_contain_text("Page 3 of 4")
    expect(region.get_by_role("alert")).to_have_count(0)


def test_transfer_search_context_is_reset_without_hidden_search_or_late_rows(
    server, desktop
):
    _, page = desktop
    held = []
    seen = []
    hold = False

    def fulfill(route, name):
        route.fulfill(
            json={
                "jobs": [
                    {
                        "id": name,
                        "name": name,
                        "kind": "upload",
                        "status": "completed",
                        "phase": "completed",
                        "current": 100,
                        "total": 100,
                        "created_at": 100,
                        "finished_at": 101,
                    }
                ],
                "page": 1,
                "page_size": 20,
                "total_tasks": 1,
                "total_pages": 1,
                "has_more": False,
            }
        )

    def history(route):
        seen.append(route.request.post_data_json)
        if hold:
            held.append(route)
        else:
            fulfill(route, "all-history.bin")

    page.route("**/api/v1/jobs", lambda route: route.fulfill(json={"jobs": []}))
    page.route("**/api/v1/transfers/history/tasks", history)
    login(page, server.url)
    transfers = page.get_by_role("link", name="Transfers", exact=False)
    transfers.click()
    region = page.get_by_role("region", name="Transfer History", exact=True)
    finished = region.locator('[data-category="finished"]')
    expect(finished).to_contain_text("all-history.bin")
    hold = True
    search = page.get_by_role("searchbox", name="Search Transfers", exact=True)
    with page.expect_request("**/api/v1/transfers/history/tasks"):
        search.fill("needle")
        search.press("Enter")
    expect(finished).not_to_contain_text("all-history.bin")
    assert seen[-1]["q"] == "needle"
    fulfill(held.pop(), "needle.bin")
    expect(finished).to_contain_text("needle.bin")
    # Leaving aborts an in-flight poll; its response cannot replace return data.
    page.clock.install()
    with page.expect_request("**/api/v1/transfers/history/tasks"):
        page.clock.fast_forward(11000)
    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(10)
    assert held, "The polling request must reach its held route before navigation"
    late = held.pop()
    page.get_by_role("link", name="Shared Links", exact=True).click()
    count = len(seen)
    shares_search = page.get_by_role(
        "searchbox", name="Search Shared Links", exact=True
    )
    shares_search.fill("unrelated-share")
    shares_search.press("Enter")
    page.clock.fast_forward(31000)
    assert len(seen) == count
    with page.expect_request("**/api/v1/transfers/history/tasks"):
        transfers.click()
    assert seen[-1]["q"] == ""
    assert all(request["q"] != "unrelated-share" for request in seen)
    expect(search).to_have_value("")
    expect(finished).not_to_contain_text("needle.bin")
    fulfill(held.pop(), "current-history.bin")
    expect(finished).to_contain_text("current-history.bin")
    fulfill(late, "obsolete-history.bin")
    expect(finished).not_to_contain_text("obsolete-history.bin")
    expect(finished).to_contain_text("current-history.bin")

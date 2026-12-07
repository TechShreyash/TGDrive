"""Starred and Trash publish each requested page and keep explicit selections."""

from urllib.parse import parse_qs, urlparse

import pytest

from tests.browser.test_browser_e2e import browser as browser_fixture
from tests.browser.test_browser_e2e import desktop as desktop_fixture
from tests.browser.test_browser_e2e import expect, login
from tests.browser.test_browser_e2e import server as server_fixture

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture


@pytest.mark.parametrize(
    ("view", "action"), [("starred", "Trash"), ("trash", "Restore")]
)
def test_marked_next_retry_and_cross_page_bulk_selection(server, desktop, view, action):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": f"row-{i}", "name": f"File {i}.pdf", "path": "/", "type": "file"}
        for i in range(1, 102)
    ]
    page_requests = []
    held_next = []
    held_count = []
    bulk = []

    def listing(route):
        params = parse_qs(urlparse(route.request.url).query)
        if params.get("counts") == ["true"]:
            held_count.append(route)
            return
        page_requests.append(params)
        if "cursor" in params:
            held_next.append(route)
            return
        route.fulfill(json={"items": rows[:100], "next_cursor": "page-two"})

    def apply_bulk(route):
        bulk.append(route.request.post_data_json)
        route.fulfill(json={"results": []})

    page.route(f"**/api/v1/{view}?*", listing)
    page.route("**/api/v1/nodes/bulk", apply_bulk)
    page.get_by_role("link", name=view.capitalize(), exact=True).click()
    pagination = page.locator(".pagination")
    expect(pagination).to_contain_text("Showing 1\u2013100")
    expect(pagination).not_to_contain_text("of 101")
    assert page_requests == [{"sort": ["date"], "order": ["desc"], "limit": ["100"]}]

    page.get_by_role("button", name="Select", exact=True).click()
    next_page = page.get_by_role("button", name="Next Page", exact=True)
    next_page.click()
    expect(pagination).to_contain_text("Loading page")
    first = page.get_by_label("Select File 1.pdf", exact=True)
    first.check()
    expect(page.get_by_text("1 selected", exact=True)).to_be_visible()
    held_count[0].fulfill(json={"total": 101, "type_counts": {"docs": 101}})
    expect(pagination).to_contain_text("Showing 1\u2013100 of 101")
    expect(first).to_be_checked()
    held_next[0].fulfill(status=503, json={"detail": "Temporary listing failure"})
    expect(pagination.get_by_role("alert")).to_have_text("Temporary listing failure")
    expect(first).to_be_checked()
    pagination.get_by_role("button", name="Try Again", exact=True).click()
    expect(pagination).to_contain_text("Loading page")
    held_next[1].fulfill(json={"items": rows[100:], "next_cursor": None})
    expect(pagination).to_contain_text("Showing 101\u2013101 of 101")
    assert page_requests[1] == page_requests[2]

    second = page.get_by_label("Select File 101.pdf", exact=True)
    second.check()
    expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
    page.get_by_role("button", name="Previous Page", exact=True).click()
    expect(first).to_be_checked()
    next_page.click()
    expect(second).to_be_checked()
    assert len(page_requests) == 3

    page.get_by_role("button", name="Sort by Name", exact=True).click()
    expect(pagination).to_contain_text("Showing 1\u2013100")
    expect(first).to_be_checked()
    expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
    assert page_requests[-1] == {"sort": ["name"], "order": ["asc"], "limit": ["100"]}

    page.get_by_role("button", name=action, exact=True).click()
    assert bulk == [
        {
            "action": action.lower(),
            "paths": ["/row-1", "/row-101"],
            "allow_public_exposure": False,
        }
    ]
    expect(pagination).to_contain_text("Showing 1\u2013100")
    expect(page.get_by_text("2 selected", exact=True)).to_have_count(0)


def test_count_retries_without_blocking_and_cannot_replace_a_filtered_count(
    server, desktop
):
    _, page = desktop
    login(page, server.url)
    row = {"id": "document", "name": "Document.pdf", "path": "/", "type": "file"}
    old_counts = []
    attempts = []

    def listing(route):
        params = parse_qs(urlparse(route.request.url).query)
        filtered = params.get("type") == ["docs"]
        if params.get("counts") != ["true"]:
            route.fulfill(
                json={
                    "items": [row],
                    "next_cursor": None if filtered else "next-page",
                }
            )
        elif filtered:
            route.fulfill(json={"total": 1, "type_counts": {"docs": 1}})
        else:
            attempts.append(route.request.url)
            if len(attempts) == 1:
                route.fulfill(status=503, json={"detail": "Count unavailable"})
            else:
                old_counts.append(route)

    def retry(request):
        return (
            "counts=true" in request.url
            and "/api/v1/starred?" in request.url
            and len(attempts) == 1
        )

    page.route("**/api/v1/starred?*", listing)
    with page.expect_request(retry, timeout=8000):
        page.get_by_role("link", name="Starred", exact=True).click()
        expect(
            page.get_by_role("button", name="Document.pdf", exact=True)
        ).to_be_enabled()
        expect(page.locator(".file-item-count")).to_have_text("Showing 1\u20131")

    page.get_by_role("button", name="Documents", exact=True).click()
    expect(page.locator(".file-item-count")).to_have_text("Showing 1\u20131 of 1")
    old_counts[0].fulfill(json={"total": 999, "type_counts": {"docs": 999}})
    expect(page.locator(".file-item-count")).to_have_text("Showing 1\u20131 of 1")

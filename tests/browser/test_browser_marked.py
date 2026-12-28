"""Starred and Trash publish each requested page and keep explicit selections."""

from urllib.parse import parse_qs, urlparse

import pytest

from tests.support.browser_fixtures import browser as browser_fixture
from tests.support.browser_fixtures import desktop as desktop_fixture
from tests.support.browser_fixtures import expect, login
from tests.support.browser_fixtures import server as server_fixture

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture


@pytest.mark.parametrize(
    ("view", "action"), [("starred", "Trash"), ("trash", "Restore")]
)
@pytest.mark.browser_fast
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
    page.evaluate("window.dispatchEvent(new Event('tgdrive:files-changed'))")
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
    page.evaluate("window.dispatchEvent(new Event('tgdrive:files-changed'))")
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

    with page.expect_response("**/api/v1/nodes/bulk"):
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


def test_history_restores_the_second_starred_page_and_preview(server, desktop):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": f"row-{i}", "name": f"File {i}.txt", "path": "/", "type": "file"}
        for i in range(1, 102)
    ]

    def listing(route):
        params = parse_qs(urlparse(route.request.url).query)
        if params.get("counts") == ["true"]:
            data = {"total": 101, "type_counts": {"docs": 101}}
        elif "cursor" in params:
            data = {"items": rows[100:], "next_cursor": None}
        else:
            data = {"items": rows[:100], "next_cursor": "page-two"}
        route.fulfill(json=data)

    page.route("**/api/v1/starred?*", listing)
    page.get_by_role("link", name="Starred", exact=True).click()
    page.get_by_role("button", name="Next Page", exact=True).click()
    item = page.get_by_role("button", name="File 101.txt", exact=True)
    item.press("Enter")
    close = page.get_by_role("button", name="Close Preview", exact=True)
    expect(close).to_be_visible()

    page.go_back()
    expect(close).not_to_be_visible()
    expect(item).to_be_focused()
    page.go_forward()
    expect(close).to_be_visible()
    page.go_back()
    expect(item).to_be_focused()

    page.get_by_role("link", name="Trash", exact=True).click()
    expect(page.get_by_role("heading", name="Trash", exact=True)).to_be_visible()
    page.go_back()
    expect(item).to_be_focused()
    expect(page.get_by_role("button", name="Previous Page", exact=True)).to_be_enabled()
    expect(page.locator(".file-row.selected")).to_have_count(0)


def test_shifted_preview_replays_the_adjacent_marked_page(server, desktop):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": f"row-{i}", "name": f"File {i}.txt", "path": "/", "type": "file"}
        for i in range(1, 203)
    ]
    stale = False
    replays = []

    def listing(route):
        nonlocal stale
        params = parse_qs(urlparse(route.request.url).query)
        if params.get("counts") == ["true"]:
            data = {"total": len(rows), "type_counts": {"docs": len(rows)}}
        else:
            start = int(params.get("cursor", ["0"])[0])
            replays.append(start)
            if stale and start == 100:
                stale = False
                route.fulfill(status=409, json={"code": "MARKED_CURSOR_STALE"})
                return
            data = {
                "items": rows[start : start + 100],
                "next_cursor": str(start + 100) if start + 100 < len(rows) else None,
            }
        route.fulfill(json=data)

    page.route("**/api/v1/starred?*", listing)
    page.get_by_role("link", name="Starred", exact=True).click()
    page.get_by_role("button", name="Next Page", exact=True).click()
    item = page.get_by_role("button", name="File 200.txt", exact=True)
    item.press("Enter")
    close = page.get_by_role("button", name="Close Preview", exact=True)
    expect(close).to_be_visible()

    rows.insert(0, {"id": "inserted", "name": "New.txt", "path": "/", "type": "file"})
    stale = True
    replays.clear()
    page.reload()
    expect(close).to_be_visible()
    assert replays == [0, 100, 0, 100, 200]
    page.go_back()
    expect(item).to_be_focused()
    expect(page.locator(".pagination")).to_contain_text("Showing 201\u2013203")
    page.go_forward()
    expect(close).to_be_visible()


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


@pytest.mark.parametrize("view", ["starred", "trash"])
def test_previous_cancels_next_and_stale_cursor_refreshes_page_one(
    server, desktop, view
):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": f"row-{i}", "name": f"File {i}.pdf", "path": "/", "type": "file"}
        for i in range(1, 202)
    ]
    held = []
    first_pages = []

    def listing(route):
        params = query_params(route)
        cursor = params.get("cursor", [""])[0]
        if "counts" in params:
            route.fulfill(json={"total": 201, "type_counts": {"docs": 201}})
        elif cursor == "two":
            route.fulfill(json={"items": rows[100:200], "next_cursor": "three"})
        elif cursor:
            held.append(route)
        elif not first_pages:
            first_pages.append(route)
            route.fulfill(json={"items": rows[:100], "next_cursor": "two"})
        else:
            first_pages.append(route)

    page.route(f"**/api/v1/{view}?*", listing)
    page.get_by_role("link", name=view.capitalize(), exact=True).click()
    next_page = page.get_by_role("button", name="Next Page", exact=True)
    previous = page.get_by_role("button", name="Previous Page", exact=True)
    next_page.click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select File 101.pdf", exact=True).check()
    next_page.click()
    expect(page.get_by_text("Loading page…", exact=True)).to_be_visible()
    previous.click()
    held[0].fulfill(json={"items": rows[200:], "next_cursor": None})
    expect(page.get_by_role("button", name="File 1.pdf", exact=True)).to_be_visible()

    next_page.click()
    expect(page.get_by_label("Select File 101.pdf", exact=True)).to_be_checked()
    next_page.click()
    expect(page.get_by_text("Loading page…", exact=True)).to_be_visible()
    with page.expect_request(
        lambda req: "sort=date" in req.url and "cursor=" not in req.url
    ):
        held[1].fulfill(status=409, json={"code": "MARKED_CURSOR_STALE"})
    expect(page.get_by_label("Select File 101.pdf", exact=True)).to_be_checked()
    first_pages[1].fulfill(status=503, json={"detail": "Refresh unavailable"})
    expect(page.get_by_role("alert")).to_have_text("Refresh unavailable")
    expect(page.get_by_text("1 selected", exact=True)).to_be_visible()

    with page.expect_request(
        lambda req: "sort=date" in req.url and "cursor=" not in req.url
    ):
        page.get_by_role("button", name="Try Again", exact=True).click()
    if view == "trash":
        # A deletion that becomes visible again can replace a pending recovery.
        with page.expect_request(
            lambda req: "sort=date" in req.url and "cursor=" not in req.url
        ):
            page.evaluate(
                """window.dispatchEvent(new CustomEvent("tgdrive:files-changed",
                    {detail: {deletion: true}}))"""
            )
        expect(page.get_by_label("Select File 101.pdf", exact=True)).to_be_checked()
    first_pages[-1].fulfill(json={"items": rows[:100], "next_cursor": "two"})
    expect(page.get_by_role("button", name="File 1.pdf", exact=True)).to_be_visible()
    expect(page.get_by_text("1 selected", exact=True)).to_have_count(0)


def query_params(route):
    return parse_qs(urlparse(route.request.url).query)


def mock_starred(page, rows):
    page.route(
        "**/api/v1/starred?*",
        lambda route: route.fulfill(
            json=(
                {"total": len(rows), "type_counts": {"docs": len(rows)}}
                if "counts" in query_params(route)
                else {"items": rows, "next_cursor": None}
            )
        ),
    )


def test_failed_first_page_and_late_unstar_remain_in_their_visit(server, desktop):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": "old", "name": "Old.pdf", "path": "/", "type": "file", "starred": True},
        {
            "id": "keep",
            "name": "Keep.pdf",
            "path": "/",
            "type": "file",
            "starred": True,
        },
    ]
    held = []
    mock_starred(page, rows)
    page.route("**/api/v1/starred", lambda route: held.append(route))
    page.route(
        "**/api/v1/trash?*",
        lambda route: route.fulfill(
            status=503,
            json={"detail": "Trash unavailable"},
        ),
    )
    starred = page.get_by_role("link", name="Starred", exact=True)
    starred.click()
    expect(page.locator(".file-item-count")).to_have_text("Showing 1\u20132 of 2")
    page.get_by_label("Actions for Old.pdf", exact=True).click()
    page.get_by_role("button", name="Remove from Starred", exact=True).click()
    page.get_by_role("link", name="Trash", exact=True).click()
    expect(page.get_by_role("alert")).to_have_text("Trash unavailable")
    expect(page.locator(".file-item-count")).to_have_text("")
    expect(page.get_by_role("button", name="Select", exact=True)).to_have_count(0)

    starred.click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select Keep.pdf", exact=True).check()
    rows.pop(0)
    held[0].fulfill(json={"item": {"id": "old"}})
    expect(page.get_by_role("button", name="Old.pdf", exact=True)).to_have_count(0)
    expect(page.get_by_label("Select Keep.pdf", exact=True)).to_be_checked()


def test_starred_move_reports_skips_and_preserves_an_all_skipped_selection(
    server, desktop
):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": "first", "name": "First.pdf", "path": "/", "type": "file"},
        {"id": "second", "name": "Second.pdf", "path": "/", "type": "file"},
    ]
    mock_starred(page, rows)
    attempts = []

    def move(route):
        attempts.append(route.request.post_data_json)
        route.fulfill(
            json={
                "results": [
                    {"path": "/first", "status": "skipped"},
                    {
                        "path": "/second",
                        "status": "skipped" if len(attempts) == 1 else "moved",
                    },
                ]
            }
        )

    page.route("**/api/v1/nodes/move", move)
    page.get_by_role("link", name="Starred", exact=True).click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select All Files on This Page", exact=True).check()
    page.get_by_role("button", name="Move", exact=True).click()
    dialog = page.get_by_role("dialog", name="Move 2 items")
    dialog.get_by_role("button", name="Private folder", exact=True).click()
    dialog.get_by_label("If a name already exists", exact=True).select_option("skip")
    confirm = dialog.get_by_role("button", name="Move Here", exact=True)
    confirm.click()
    expect(dialog.get_by_role("alert")).to_have_text(
        "Skipped existing items: First.pdf, Second.pdf."
    )
    expect(page.get_by_text("2 selected", exact=True)).to_have_count(1)

    confirm.click()
    expect(dialog).to_have_count(0)
    expect(
        page.get_by_text("Skipped existing items: First.pdf.", exact=True)
    ).to_be_visible()
    expect(page.get_by_text("2 selected", exact=True)).to_have_count(0)


@pytest.mark.parametrize(
    ("origin", "destination", "action"),
    [("starred", "trash", "Trash"), ("trash", "starred", "Restore")],
)
def test_late_metadata_action_refreshes_destination_and_keeps_selection(
    server, desktop, origin, destination, action
):
    _, page = desktop
    login(page, server.url)
    incoming = {"id": "incoming", "name": "Incoming.pdf", "path": "/", "type": "file"}
    rows = [
        {"id": f"row-{i}", "name": f"File {i}.pdf", "path": "/", "type": "file"}
        for i in range(1, 102)
    ]
    held = []

    def listing(route):
        params = query_params(route)
        if "counts" in params:
            result = {"total": len(rows), "type_counts": {"docs": len(rows)}}
        elif "cursor" in params:
            result = {"items": rows[100:], "next_cursor": None}
        else:
            result = {"items": rows[:100], "next_cursor": "page-two"}
        route.fulfill(json=result)

    page.route(
        f"**/api/v1/{origin}?*",
        lambda route: route.fulfill(
            json=(
                {"total": 1, "type_counts": {"docs": 1}}
                if "counts" in query_params(route)
                else {"items": [incoming], "next_cursor": None}
            )
        ),
    )
    page.route(f"**/api/v1/{destination}?*", listing)
    page.route("**/api/v1/nodes/bulk", lambda route: held.append(route))
    page.get_by_role("link", name=origin.capitalize(), exact=True).click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select Incoming.pdf", exact=True).check()
    with page.expect_request("**/api/v1/nodes/bulk"):
        page.get_by_role("button", name=action, exact=True).click()
    page.get_by_role("link", name=destination.capitalize(), exact=True).click()
    page.get_by_role("button", name="Next Page", exact=True).click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select File 101.pdf", exact=True).check()

    rows.insert(0, incoming)
    held[0].fulfill(
        json={
            "results": [
                {
                    "path": "/incoming",
                    "status": "trashed" if action == "Trash" else "restored",
                }
            ]
        }
    )
    expect(page.get_by_role("button", name="Incoming.pdf", exact=True)).to_be_visible()
    expect(page.get_by_text("1 selected", exact=True)).to_be_visible()
    page.get_by_role("button", name="Next Page", exact=True).click()
    expect(page.get_by_label("Select File 101.pdf", exact=True)).to_be_checked()


def test_late_restore_confirmation_keeps_open_delete_dialog(server, desktop):
    _, page = desktop
    login(page, server.url)
    rows = [
        {"id": "first", "name": "First.pdf", "path": "/", "type": "file"},
        {"id": "second", "name": "Second.pdf", "path": "/", "type": "file"},
    ]
    held = []
    page.route(
        "**/api/v1/trash?*",
        lambda route: route.fulfill(
            json=(
                {"total": len(rows), "type_counts": {"docs": len(rows)}}
                if "counts" in query_params(route)
                else {"items": rows, "next_cursor": None}
            )
        ),
    )
    page.route("**/api/v1/nodes/bulk", lambda route: held.append(route))
    page.get_by_role("link", name="Trash", exact=True).click()
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select First.pdf", exact=True).check()
    restore = page.get_by_role("button", name="Restore", exact=True)
    with page.expect_request("**/api/v1/nodes/bulk"):
        restore.click()
    page.get_by_label("Select First.pdf", exact=True).uncheck()
    page.get_by_label("Select Second.pdf", exact=True).check()
    page.get_by_role("button", name="Delete Permanently", exact=True).click()
    delete_dialog = page.get_by_role("dialog", name="Delete Permanently?")
    expect(delete_dialog).to_contain_text("Second.pdf")
    conflict = {
        "detail": "Restoring here makes content publicly accessible.",
        "code": "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED",
    }

    held[0].fulfill(status=409, json=conflict)
    expect(delete_dialog).to_be_visible()
    expect(delete_dialog.get_by_role("alert")).to_contain_text(
        "Close the open dialog and try Restore again in Trash."
    )
    delete_dialog.get_by_role("button", name="Keep in Trash", exact=True).click()
    page.get_by_label("Select Second.pdf", exact=True).uncheck()
    page.get_by_label("Select First.pdf", exact=True).check()
    with page.expect_request("**/api/v1/nodes/bulk"):
        restore.click()
    held[1].fulfill(status=409, json=conflict)
    expect(
        page.get_by_role("dialog", name="Restore to a Shared Folder?")
    ).to_be_visible()

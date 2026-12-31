"""Remembered listings, keyboard control, Trash and connection feedback."""

from __future__ import annotations

from typing import Any

import pytest

from tests.browser.node_pages import (
    NODES,
    ROOT_FOLDER,
    is_listing,
    node_page,
    node_query,
)
from tests.support.browser_fixtures import Server, expect, login
from tests.support.browser_helpers import fixture_nodes

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def rows(count: int, prefix: str = "File") -> list[dict[str, Any]]:
    return [
        {
            "id": f"{prefix.lower()}-{index:03}",
            "name": f"{prefix} {index:03}.txt",
            "path": "/",
            "type": "file",
            "size": 10,
        }
        for index in range(1, count + 1)
    ]


def serve(page: Any, items: list[dict[str, Any]]) -> None:
    page.route(
        NODES,
        lambda route: route.fulfill(
            json=node_page(items, node_query(route.request), ROOT_FOLDER)
        ),
    )


def test_back_shows_the_folder_at_once_and_then_checks_it(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    folder = page.get_by_role("button", name="Preview samples", exact=True)
    folder.press("Enter")
    expect(page.get_by_role("button", name="sample.json", exact=True)).to_be_visible()
    held: list[Any] = []
    page.route(NODES, lambda route: held.append(route))
    page.evaluate(
        """() => {
          window.sawSkeleton = false;
          new MutationObserver(() => {
            window.sawSkeleton ||= !!document.querySelector('.file-skeleton');
          }).observe(document.body, {childList: true, subtree: true});
        }"""
    )
    with page.expect_request(lambda request: is_listing(request, "/")):
        page.go_back()
    # Its own rows are back while the server has not answered yet.
    expect(folder).to_be_visible()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    assert page.evaluate("window.sawSkeleton") is False
    for route in held:
        route.continue_()


def test_opening_folder_keeps_its_name_and_path(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    parent = next(
        item
        for item in fixture_nodes(page, server, "/")
        if item["name"] == "Preview samples"
    )
    created = page.request.post(
        server.url + "/api/createNewFolder",
        data={"path": "/" + parent["id"], "name": "Nested folder"},
    )
    assert created.ok
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    nested = page.get_by_role("button", name="Nested folder", exact=True)
    expect(nested).to_be_visible()
    held: list[Any] = []
    page.route(NODES, lambda route: held.append(route))
    nested.press("Enter")
    expect(page.locator(".file-skeleton")).to_be_visible()
    expect(
        page.get_by_role("heading", name="Nested folder", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("navigation", name="Breadcrumb")).to_contain_text(
        "Preview samples"
    )
    expect(page).to_have_title("Nested folder · TGDrive")
    for route in held:
        route.continue_()


def test_keyboard_moves_selects_and_finds(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    items = rows(20)
    items[11]["name"] = "Zebra.txt"
    serve(page, items)
    login(page, server.url)

    def name(text: str) -> Any:
        return page.get_by_role("button", name=text, exact=True)

    first = name("File 001.txt")
    first.focus()
    page.keyboard.press("ArrowDown")
    expect(name("File 002.txt")).to_be_focused()
    page.keyboard.press("End")
    expect(name("File 020.txt")).to_be_focused()
    page.keyboard.press("Home")
    expect(first).to_be_focused()
    page.keyboard.press("z")
    expect(name("Zebra.txt")).to_be_focused()
    page.wait_for_timeout(750)

    # Space selects instead of opening; Shift extends; Ctrl+A takes the page.
    page.keyboard.press("Space")
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(page.get_by_text("1 selected", exact=True)).to_be_visible()
    page.keyboard.press("Shift+ArrowDown")
    expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
    page.keyboard.press("Control+a")
    expect(page.get_by_text("20 selected", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator(".file-row.selected")).to_have_count(0)

    first.focus()
    page.keyboard.press("F2")
    expect(page.get_by_role("dialog", name="Rename", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    expect(first).to_be_focused()


def test_grid_arrow_keys_follow_the_columns(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    serve(page, rows(20))
    login(page, server.url)
    page.get_by_role("button", name="Grid view", exact=True).click()
    first = page.get_by_role("button", name="File 001.txt", exact=True)
    expect(first).to_be_visible()
    boxes = page.locator(".file-row").evaluate_all(
        "rows => rows.map(row => Math.round(row.getBoundingClientRect().top))"
    )
    columns = boxes.count(boxes[0])
    first.focus()
    page.keyboard.press("ArrowRight")
    expect(page.get_by_role("button", name="File 002.txt", exact=True)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(
        page.get_by_role("button", name=f"File {columns + 2:03}.txt", exact=True)
    ).to_be_focused()


def test_delete_key_trashes_moves_focus_on_and_can_be_undone(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    target = page.get_by_role("button", name="sample.json", exact=True)
    expect(target).to_be_visible()
    index = page.locator(".item-name-button").evaluate_all(
        "names => names.findIndex(name => name.textContent === 'sample.json')"
    )
    target.focus()
    page.keyboard.press("Delete")
    expect(target).to_have_count(0)
    # Files added in the same moment have no fixed order: this row can be last.
    names = page.locator(".item-name-button")
    expect(names.nth(min(index, names.count() - 1))).to_be_focused()
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(page.get_by_text("Restored to your drive.", exact=True)).to_be_visible()
    expect(target).to_be_visible()


def test_selection_spans_pages_and_the_whole_folder(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    serve(page, rows(250))
    login(page, server.url)
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_role("checkbox", name="Select File 001.txt", exact=True).check()
    page.get_by_role("button", name="Next Page", exact=True).click()
    page.get_by_role("checkbox", name="Select File 101.txt", exact=True).check()
    expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
    page.get_by_role("combobox", name="Go to page, 1 to 3", exact=True).select_option(
        "3"
    )
    expect(page.get_by_role("button", name="File 201.txt", exact=True)).to_be_visible()
    page.get_by_role("button", name="First Page", exact=True).click()
    expect(
        page.get_by_role("checkbox", name="Select File 001.txt", exact=True)
    ).to_be_checked()
    page.get_by_role(
        "checkbox", name="Select All Files on This Page", exact=True
    ).check()
    page.get_by_role("button", name="Select all 250 in this folder").click()
    expect(page.get_by_text("250 selected", exact=True)).to_be_visible()


def test_empty_trash_counts_every_item_before_deleting_it(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    trashed = rows(3, "Old")
    sent: list[Any] = []

    def trash(route: Any) -> None:
        if "counts=true" in route.request.url:
            route.fulfill(json={"total": 3, "type_counts": {"docs": 3}})
            return
        # The page shows one match; the count must cover all of Trash.
        everything = "limit=500" in route.request.url
        route.fulfill(
            json={
                "items": trashed if everything else trashed[:1],
                "next_cursor": None,
                "revision": 1,
            }
        )

    def bulk(route: Any) -> None:
        sent.append(route.request.post_data_json)
        route.fulfill(status=202, json={"results": []})

    page.route("**/api/v1/trash?*", trash)
    page.route("**/api/v1/nodes/bulk", bulk)
    page.get_by_role("link", name="Trash", exact=True).click()
    page.get_by_role("button", name="Empty Trash", exact=True).click()
    dialog = page.get_by_role("dialog", name="Empty Trash?", exact=True)
    expect(dialog.get_by_role("button", name="Keep in Trash")).to_be_focused()
    expect(dialog).to_contain_text("all 3 items")
    assert sent == []
    dialog.get_by_role("button", name="Delete 3 Items Permanently").click()
    expect(dialog).to_have_count(0)
    assert sent == [
        {
            "paths": ["/old-001", "/old-002", "/old-003"],
            "action": "delete",
            "allow_public_exposure": False,
        }
    ]


def test_unreachable_server_is_not_a_sign_out(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    page.route("**/api/v1/session", lambda route: route.abort("failed"))
    page.reload()
    expect(page.get_by_text("Could not reach TGDrive", exact=True)).to_be_visible()
    expect(page.locator("#login-dialog")).to_have_count(0)
    page.unroute("**/api/v1/session")
    page.get_by_role("button", name="Try Again", exact=True).click()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()


def test_lost_connection_shows_one_line_until_it_returns(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    context, page = desktop
    login(page, server.url)
    line = page.locator(".connection-lost")
    expect(
        page.get_by_role("button", name="Preview samples", exact=True)
    ).to_be_visible()
    expect(line).to_have_count(0)
    context.set_offline(True)
    expect(line).to_have_text("Could not reach TGDrive. Reconnecting…")
    expect(
        page.get_by_role("button", name="Preview samples", exact=True)
    ).to_be_visible()
    context.set_offline(False)
    expect(line).to_have_count(0)


def test_dragged_files_name_their_destination(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    expect(page.get_by_role("button", name="sample.json", exact=True)).to_be_visible()
    transfer = page.evaluate_handle(
        """() => {
          const data = new DataTransfer();
          data.items.add(new File(['x'], 'dropped.txt'));
          return data;
        }"""
    )
    main = page.locator("#main-content")
    overlay = page.locator(".drop-overlay")
    main.dispatch_event("dragover", {"dataTransfer": transfer})
    expect(overlay).to_have_text("Drop to upload to Preview samples")
    main.dispatch_event("dragleave", {"dataTransfer": transfer})
    expect(overlay).to_have_count(0)
    page.get_by_role("link", name="Trash", exact=True).click()
    main.dispatch_event("dragover", {"dataTransfer": transfer})
    expect(overlay).to_have_text("Open a folder in My Files to upload")


def test_one_missed_check_keeps_the_backup_reading(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    server.control("/backup/protected", method="POST")
    page.goto(server.url + "/?view=storage")
    section = page.get_by_role("region", name="Drive database", exact=True)
    status = section.get_by_role("status")
    expect(status).to_have_text("Saved to MongoDB", timeout=10000)
    missed: list[Any] = []

    def miss_once(route: Any) -> None:
        if missed:
            route.continue_()
            return
        missed.append(route)
        route.fulfill(status=503, json={"detail": "Synthetic outage"})

    page.route("**/api/v1/status", miss_once)
    note = section.get_by_text("Last checked")
    expect(note).to_be_visible(timeout=8000)
    expect(status).to_have_text("Saved to MongoDB")
    expect(note).to_have_count(0, timeout=8000)
    expect(status).to_have_text("Saved to MongoDB")

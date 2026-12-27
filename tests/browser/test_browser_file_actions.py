"""File deletions, trash restore, move navigation, and selection state."""

from __future__ import annotations

import re
from typing import Any

import pytest

from tests.browser.node_pages import (
    NODES,
    ROOT_FOLDER,
    is_listing,
    node_page,
    node_query,
)
from tests.support.browser_fixtures import ARTIFACTS, Server, expect, login
from tests.support.browser_helpers import select_item

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


@pytest.mark.browser_fast
def test_unicode_names_are_text_and_bulk_trash_can_be_restored(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="New Folder", exact=True).click()
    name = "資料 <img src=x onerror=alert(1)>"
    page.get_by_label("Folder Name", exact=True).fill(name)
    page.get_by_role("button", name="Create Folder", exact=True).click()
    expect(page.get_by_role("button", name=name, exact=True)).to_be_visible()
    assert page.locator("img[src=x]").count() == 0
    select_item(page, name)
    page.get_by_role("button", name="Trash", exact=True).click()
    expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)
    page.get_by_role("link", name="Trash", exact=True).click()
    expect(page.get_by_role("button", name=name, exact=True)).to_be_visible()
    select_item(page, name)
    page.get_by_role("button", name="Restore", exact=True).click()
    expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    expect(page.get_by_role("button", name=name, exact=True)).to_be_visible()


def test_a_cyrillic_name_loads_only_its_own_alphabet(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    fonts: list[str] = []
    page.on(
        "request",
        lambda request: (
            fonts.append(request.url.rsplit("/", 1)[1])
            if "/static/fonts/inter-" in request.url
            else None
        ),
    )
    login(page, server.url)
    expect(
        page.get_by_role("button", name="Private folder", exact=True)
    ).to_be_visible()
    page.evaluate("document.fonts.ready")
    assert fonts == []
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="New Folder", exact=True).click()
    page.get_by_label("Folder Name", exact=True).fill("Документы")
    page.get_by_role("button", name="Create Folder", exact=True).click()
    expect(page.get_by_role("button", name="Документы", exact=True)).to_be_visible()
    page.wait_for_function(
        """() => [...document.fonts].some(face =>
            face.family.includes('InterVariable') && face.status === 'loaded')"""
    )
    assert fonts == ["inter-cyrillic.woff2"]


def test_queued_deletion_is_not_reported_complete_early(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    select_item(page, "Private folder")
    page.get_by_role("button", name="Trash", exact=True).click()
    page.get_by_role("link", name="Trash", exact=True).click()
    select_item(page, "Private folder")
    page.get_by_role("button", name="Delete Permanently", exact=True).click()
    expect(page.get_by_role("dialog")).to_contain_text(
        "The original files will remain in Telegram."
    )
    expect(page.get_by_role("dialog")).to_contain_text(
        "Items disappear from Trash once deletion starts and are removed "
        "in the background."
    )
    expect(page.get_by_role("dialog")).to_contain_text(
        "You cannot restore them after deletion."
    )
    failed_refreshes = []

    def trash_refresh(route):
        if not failed_refreshes:
            failed_refreshes.append(True)
            route.fulfill(status=503, json={"detail": "Temporary listing failure"})
        else:
            route.continue_()

    trash_listing = re.compile(r"/api/v1/trash\?.*\blimit=")
    page.route(trash_listing, trash_refresh)
    with page.expect_response(
        lambda response: trash_listing.search(response.url) and response.status == 200
    ):
        page.get_by_role("dialog").get_by_role(
            "button", name="Delete Permanently", exact=True
        ).click()
    page.unroute(trash_listing, trash_refresh)
    assert failed_refreshes
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(
        page.get_by_role("region", name="File Deletion").get_by_role("status")
    ).to_have_text("Deleting 1 item…")
    expect(page.get_by_role("button", name="Private folder", exact=True)).to_have_count(
        0
    )
    expect(page.get_by_role("heading", name="Trash Is Empty")).to_be_visible()
    expect(page.get_by_text("Permanently deleted 1 item.", exact=True)).to_have_count(0)
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    expect(page.get_by_role("region", name="File Deletion")).to_have_count(0)
    page.get_by_role("link", name="Trash", exact=True).click()
    expect(page.get_by_role("region", name="File Deletion")).to_be_visible()
    expect(page.get_by_role("heading", name="Trash Is Empty")).to_be_visible()
    records = server.control()["records"]
    deletion_id = next(
        key for key, value in records.items() if value["phase"] == "deleting"
    )
    server.finish(deletion_id)
    expect(page.get_by_role("region", name="File Deletion")).to_have_count(0)
    expect(page.get_by_role("heading", name="Trash Is Empty")).to_be_visible(
        timeout=10000
    )


@pytest.mark.parametrize("automatic_dismissal", [False, True])
def test_fast_deletion_is_visible_when_an_older_job_poll_is_in_flight(
    server: Server, desktop: tuple[Any, Any], automatic_dismissal: bool
) -> None:
    _, page = desktop
    held = []
    hold = True

    def jobs(route):
        if hold:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/v1/jobs", jobs)
    login(page, server.url)
    select_item(page, "Private folder")
    page.get_by_role("button", name="Trash", exact=True).click()
    page.get_by_role("link", name="Trash", exact=True).click()
    select_item(page, "Private folder")
    page.get_by_role("button", name="Delete Permanently", exact=True).click()
    page.get_by_role("dialog").get_by_role(
        "button", name="Delete Permanently", exact=True
    ).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    notice = page.get_by_role("region", name="File Deletion", exact=True)
    expect(notice.get_by_role("status")).to_have_text("Deleting 1 item…")
    records = server.control()["records"]
    deletion_id = next(
        key for key, value in records.items() if value["phase"] == "deleting"
    )
    server.finish(deletion_id)
    assert held
    hold = False
    for route in held:
        route.fulfill(status=200, json={"jobs": []})
    expect(page.get_by_text("Permanently deleted 1 item.", exact=True)).to_be_visible()
    expect(notice).to_have_count(0)
    expect(page.get_by_role("heading", name="Trash Is Empty")).to_be_visible()
    if not automatic_dismissal:
        page.get_by_role("button", name="Dismiss Notification", exact=True).click()
    expect(page.get_by_text("Permanently deleted 1 item.", exact=True)).to_have_count(
        0, timeout=9000
    )
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    expect(notice).to_have_count(0)
    page.get_by_role("link", name="Trash", exact=True).click()
    with page.expect_response(lambda response: response.url.endswith("/api/v1/jobs")):
        page.reload()
    expect(notice).to_have_count(0)
    expect(page.get_by_text("Permanently deleted 1 item.", exact=True)).to_have_count(0)


def test_bulk_deletion_is_one_notice_with_refresh_failure_and_retry(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    select_item(page, "sample.pdf")
    page.get_by_role("button", name="Trash", exact=True).click()
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    for name in ("Private folder", "資料"):
        select_item(page, name)
    page.get_by_role("button", name="Trash", exact=True).click()
    page.get_by_role("link", name="Trash", exact=True).click()
    for name in ("Private folder", "資料", "sample.pdf"):
        select_item(page, name)
    page.get_by_role("button", name="Delete Permanently", exact=True).click()
    pending = []

    def hold(route):
        pending.append(route)

    bulk = "**/api/v1/nodes/bulk"
    page.route(bulk, hold)
    confirmation = page.get_by_role("dialog")
    with page.expect_request(bulk):
        confirmation.get_by_role(
            "button", name="Delete Permanently", exact=True
        ).click()
    expect(confirmation).to_have_count(0)
    expect(page.get_by_text("Requesting deletion…", exact=True)).to_be_visible()
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    page.get_by_role("link", name="Trash", exact=True).click()
    assert len(pending) == 1
    pending[0].continue_()
    page.unroute(bulk, hold)
    notice = page.get_by_role("region", name="File Deletion", exact=True)
    expect(notice.get_by_role("status")).to_contain_text("Deleting 3 items…")
    expect(notice).to_contain_text("You can close this tab.")
    for name in ("Private folder", "資料", "sample.pdf"):
        expect(page.get_by_role("button", name=name, exact=True)).to_have_count(0)
    page.reload()
    expect(notice.get_by_role("status")).to_contain_text("Deleting 3 items…")
    expect(
        page.get_by_role("heading", name="Trash Is Empty", exact=True)
    ).to_be_visible()
    page.screenshot(path=ARTIFACTS / "deletion-pending-desktop.png")
    page.set_viewport_size({"width": 320, "height": 844})
    expect(notice).to_contain_text("You can close this tab.")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=ARTIFACTS / "deletion-pending-mobile.png")
    page.set_viewport_size({"width": 1440, "height": 960})
    expect(page.locator(".transfer-batch")).to_have_count(0)
    records = server.control()["records"]
    ids = [key for key, record in records.items() if record.get("phase") == "deleting"]
    assert len(ids) == 3
    server.finish(ids[0])
    expect(notice.get_by_role("status")).to_contain_text("Deleting 2 items…")
    expect(notice).to_contain_text("1 completed.")
    server.control("/fail-deletion/" + ids[1], method="POST")
    server.finish(ids[2])
    expect(notice.get_by_role("status")).to_have_text("1 item could not be deleted.")
    jobs = page.request.get(server.url + "/api/v1/jobs").json()["jobs"]
    failed_name = next(job["name"] for job in jobs if job["id"] == ids[1])
    expect(page.get_by_role("button", name=failed_name, exact=True)).to_be_visible()
    expect(notice.locator(".deletion-errors")).not_to_have_attribute("open", "")
    expect(page.locator(".transfer-batch")).to_have_count(0)
    page.reload()
    expect(notice.get_by_role("status")).to_have_text("1 item could not be deleted.")
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    expect(notice).to_have_count(0)
    page.get_by_role("link", name="Trash", exact=True).click()
    expect(notice.get_by_role("status")).to_have_text("1 item could not be deleted.")
    expect(page.locator(".transfer-batch")).to_have_count(0)
    notice.get_by_text("View Failed Items (1)", exact=True).click()
    expect(notice).to_contain_text("Synthetic catalog deletion failed")
    page.set_viewport_size({"width": 320, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=ARTIFACTS / "deletion-failed-mobile.png")
    page.set_viewport_size({"width": 1440, "height": 960})
    notice.get_by_role("button", name="Retry Failed deletions", exact=True).click()
    expect(notice.get_by_role("status")).to_contain_text("Deleting 1 item…")
    expect(page.get_by_role("button", name=failed_name, exact=True)).to_have_count(0)
    server.finish(ids[1])
    expect(page.get_by_text("Permanently deleted 1 item.", exact=True)).to_be_visible()
    expect(notice).to_have_count(0)
    expect(
        page.get_by_role("heading", name="Trash Is Empty", exact=True)
    ).to_be_visible()
    expect(page.locator(".transfer-batch")).to_have_count(0)


def test_move_folder_navigation_clears_failed_listing_and_recovers(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    folder = server.control()["seed"]["folder"]
    failed = []

    def directory(route):
        if is_listing(route.request, folder) and not failed:
            failed.append(True)
            route.fulfill(status=503, json={"detail": "Folder listing interrupted"})
        else:
            route.continue_()

    page.route(NODES, directory)
    page.get_by_label("Actions for Private folder", exact=True).click()
    page.get_by_role("button", name="Move", exact=True).click()
    dialog = page.get_by_role("dialog")
    picker = dialog.locator(".folder-picker")
    picker.get_by_role("button", name="資料", exact=True).click()
    expect(dialog.get_by_role("alert")).to_contain_text("Folder listing interrupted")
    expect(picker.get_by_role("button")).to_have_count(0)
    dialog.get_by_role("navigation", name="Destination breadcrumb").get_by_role(
        "button", name="My Files", exact=True
    ).click()
    expect(picker.get_by_role("button", name="資料", exact=True)).to_be_visible()
    expect(dialog.get_by_role("alert")).to_have_count(0)
    picker.get_by_role("button", name="資料", exact=True).click()
    expect(dialog.get_by_text("This folder has no subfolders.")).to_be_visible()
    expect(dialog.get_by_role("button", name="Move Here")).to_be_enabled()
    expect(dialog.get_by_role("alert")).to_have_count(0)
    dialog.get_by_role("button", name="Cancel", exact=True).click()


def test_background_listing_failure_preserves_files_and_navigation_loads_normally(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    primary = page.get_by_role("button", name="資料", exact=True)
    expect(primary).to_be_visible()
    select_item(page, "資料")
    page.route(
        NODES,
        lambda route: route.fulfill(
            status=503, json={"detail": "Temporary test failure"}
        ),
    )
    page.evaluate("window.dispatchEvent(new Event('tgdrive:files-changed'))")
    expect(page.get_by_role("alert")).to_contain_text("Could not update your files")
    expect(primary).to_be_visible()
    expect(page.get_by_label("Select 資料", exact=True)).to_be_checked()
    expect(page.get_by_role("heading", name="Could Not Load Your Files")).to_have_count(
        0
    )
    page.unroute(NODES)
    held: list[Any] = []
    page.route(NODES, lambda route: held.append(route))
    try:
        page.get_by_role("button", name="Done", exact=True).click()
        primary.press("Enter")
        expect(page.locator(".loading-state")).to_be_visible()
        expect(page.locator(".file-table")).to_have_count(0)
    finally:
        for route in held:
            route.continue_()
        page.unroute(NODES)
    expect(page.get_by_role("button", name="résumé #1.txt", exact=True)).to_be_visible()


def test_selection_mixed_state_and_next_page_scroll_position(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 390, "height": 844})
    contents = {
        f"entry-{index}": {
            "id": f"entry-{index}",
            "path": "/",
            "type": "file",
            "name": f"{index:03d} " + "資料-😀-very-long-filename-" * 10 + ".pdf",
            "size": 12345678,
            "upload_date": "2026-10-17",
        }
        for index in range(105)
    }
    page.route(
        NODES,
        lambda route: route.fulfill(
            json=node_page(
                list(contents.values()), node_query(route.request), ROOT_FOLDER
            )
        ),
    )
    login(page, server.url)
    page.get_by_role("button", name="Select", exact=True).click()
    checkbox = page.get_by_role(
        "checkbox", name="Select All Files on This Page", exact=True
    )
    page.locator("tbody input[type=checkbox]").first.check()
    assert checkbox.evaluate("(input)=>input.indeterminate")
    target = checkbox.locator("..").bounding_box()
    assert target["width"] >= 44 and target["height"] >= 44
    page.get_by_role("button", name="Next Page", exact=True).click()
    expect(page.locator("tbody .file-name").first).to_have_text(
        contents["entry-100"]["name"]
    )
    page.wait_for_function("document.querySelector('.workspace').scrollTop < 5")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

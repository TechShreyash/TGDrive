"""Public shares, exposure confirmation, shared links views, and revocation recovery."""

from __future__ import annotations

from typing import Any

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
    preview_dialog,
)
from tests.support.browser_helpers import select_item, set_appearance

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


@pytest.mark.browser_fast
def test_public_share_stays_readonly_across_move_and_revocation(
    server: Server, desktop: tuple[Any, Any], browser: Any
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_label("Actions for 資料", exact=True).click()
    page.get_by_role("button", name="Share Link", exact=True).click()
    page.get_by_role("button", name="Create Share Link", exact=True).click()
    link = page.get_by_label("Share Link", exact=True).input_value()
    assert "share_" in link
    page.get_by_role("button", name="Done", exact=True).click()
    public_context = browser.new_context(viewport={"width": 390, "height": 844})
    try:
        public = public_context.new_page()
        public.goto(link)
        expect(
            public.get_by_role("button", name="résumé #1.txt", exact=True)
        ).to_be_visible()
        expect(
            public.get_by_role("button", name="Upload Files", exact=True)
        ).to_have_count(0)
        expect(public.locator(".item-actions summary:not([hidden])")).to_have_count(0)
        expect(public.locator(".action-menu:popover-open")).to_have_count(0)
        public_file = public.get_by_role("button", name="résumé #1.txt", exact=True)
        public_file.click()
        expect(public.locator("dialog.file-preview")).to_have_count(0)
        expect(public_file).to_be_focused()
        expect(public.locator(".file-row.selected")).to_have_count(0)
        public_file.dblclick()
        public_dialog = preview_dialog(public)
        expect(public_dialog.locator("pre")).to_contain_text("public content")
        public_dialog.get_by_role("button", name="Close Preview", exact=True).click()
        expect(public_file).to_be_focused()
        page.get_by_label("Actions for 資料", exact=True).click()
        page.get_by_role("button", name="Move", exact=True).click()
        page.get_by_role("dialog").get_by_role(
            "button", name="Private folder", exact=True
        ).click()
        page.get_by_role("button", name="Move Here", exact=True).click()
        expect(page.get_by_role("dialog")).to_have_count(0)
        public.reload()
        expect(
            public.get_by_role("button", name="résumé #1.txt", exact=True)
        ).to_be_visible()
        page.get_by_role("link", name="Shared Links", exact=True).click()
        page.get_by_role("button", name="Revoke Link for 資料", exact=True).click()
        page.get_by_role("button", name="Revoke Link", exact=True).click()
        expect(
            page.get_by_role("heading", name="No Active Share Links")
        ).to_be_visible()
        public.reload()
        expect(
            public.get_by_role("heading", name="Shared Folder Unavailable")
        ).to_be_visible()
    finally:
        public_context.close()


def test_move_and_restore_require_explicit_public_exposure_confirmation(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    seed = server.control()["seed"]
    response = page.request.post(
        server.url + "/api/v1/shares",
        data={"path": seed["folder"], "expires_in_days": 7},
    )
    assert response.ok
    page.get_by_label("Actions for Private folder", exact=True).click()
    page.get_by_role("button", name="Move", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="資料", exact=True).click()
    page.get_by_role("button", name="Move Here", exact=True).click()
    confirmation = page.get_by_label(
        "I understand that files moved here may become public.", exact=True
    )
    expect(confirmation).to_be_visible()
    expect(page.get_by_role("button", name="Move Here", exact=True)).to_be_disabled()
    confirmation.check()
    page.get_by_role("button", name="Move Here", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.get_by_role("button", name="資料", exact=True).dblclick()
    select_item(page, "Private folder")
    page.get_by_role("button", name="Trash", exact=True).click()
    page.get_by_role("link", name="Trash", exact=True).click()
    select_item(page, "Private folder")
    page.get_by_role("button", name="Restore", exact=True).click()
    expect(
        page.get_by_role("heading", name="Restore to a Shared Folder?", exact=True)
    ).to_be_visible()
    page.get_by_role(
        "button", name="Restore and Allow Public Access", exact=True
    ).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("heading", name="Trash Is Empty")).to_be_visible()


def test_shared_links_compact_views_copy_location_and_indicators(server, desktop):
    context, page = desktop
    login(page, server.url)
    context.grant_permissions(["clipboard-read", "clipboard-write"], origin=server.url)
    contents = page.request.post(
        server.url + "/api/getDirectory", data={"path": "/"}
    ).json()["data"]["contents"]
    folder = next(item for item in contents.values() if item["name"] == "資料")
    folder_path = "/" + folder["id"]
    created = page.request.post(
        server.url + "/api/v1/shares",
        data={"path": folder_path, "expires_in_days": None},
    ).json()
    page.reload()
    expect(page.get_by_title("Shared by Link", exact=True)).to_have_count(1)
    page.get_by_role("button", name="資料", exact=True).dblclick()
    expect(
        page.get_by_title("Shared Through Parent Folder", exact=True).first
    ).to_be_visible()
    page.get_by_role("link", name="Shared Links", exact=True).click()
    current = page.request.get(server.url + "/api/v1/shares").json()["shares"][0]
    long_name = "Annual-report-" * 16 + ".pdf"
    expired = dict(
        current,
        id="expired-fixture",
        node_id="expired-node",
        name=long_name,
        type="file",
        size=985000,
        created_at="2020-01-01T10:00:00Z",
        expires_at="2020-01-02T10:00:00Z",
        folder_label="My Files / " + "A-long-directory-name/" * 16,
    )
    legacy = dict(
        current,
        id="legacy-fixture",
        node_id="legacy-node",
        path="/legacy-node",
        name="Previous link.txt",
        type="file",
        size=42000,
        copyable=False,
    )
    page.route(
        "**/api/v1/shares{,?*}",
        lambda route: (
            route.fulfill(json={"shares": [current, expired, legacy]})
            if route.request.method == "GET"
            else route.continue_()
        ),
    )
    page.get_by_role("button", name="Refresh Shared Links", exact=True).click()
    expect(page.locator(".share-row")).to_have_count(2)
    active_row = page.locator(
        ".share-row", has=page.get_by_role("button", name="資料", exact=True)
    )
    copy_button = active_row.locator(".share-copy")
    expect(copy_button).to_have_text("Copy")
    copy_button.click()
    expect(copy_button).to_have_attribute(
        "aria-label", __import__("re").compile("^Link copied")
    )
    copied = page.evaluate("navigator.clipboard.readText()")
    assert created["auth"] in copied and folder["id"] in copied
    expect(page.get_by_text("Unnamed link", exact=False)).to_have_count(0)
    unavailable_row = page.locator(".share-row").filter(has_text="Previous link.txt")
    expect(unavailable_row.locator(".share-copy")).to_have_attribute(
        "aria-disabled", "true"
    )
    expect(unavailable_row.locator(".share-copy")).to_be_disabled()
    copy_requests = []
    page.on(
        "request",
        lambda request: (
            copy_requests.append(request.url)
            if request.url.endswith("/api/v1/shares/link")
            else None
        ),
    )
    unavailable_control = unavailable_row.locator(".share-copy-control")
    unavailable_control.press("Tab")
    page.keyboard.press("Shift+Tab")
    issue = "Original link is unavailable; existing copies still work."
    tooltip = page.get_by_role("tooltip").filter(has_text=issue)
    expect(unavailable_control).to_be_focused()
    expect(unavailable_control).to_have_accessible_description(issue)
    expect(tooltip).to_be_visible()
    unavailable_control.press("Escape")
    expect(tooltip).to_be_hidden()
    expect(unavailable_control).to_be_focused()
    unavailable_control.click()
    expect(unavailable_control).to_be_focused()
    unavailable_row.locator(".share-copy").evaluate("button => button.click()")
    expect(page.locator(".toast-error")).to_have_count(0)
    assert not copy_requests
    expect(page.get_by_role("button", name="New Link", exact=True)).to_have_count(0)
    assert (
        page.request.post(
            server.url + "/api/getDirectory",
            data={"path": "/share_" + folder["id"], "auth": created["auth"]},
        ).status
        == 200
    )
    page.get_by_role("button", name="All 3", exact=True).click()
    expect(page.locator(".share-row")).to_have_count(3)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    for theme in ("light", "dark"):
        set_appearance(page, theme)
        for width, height in ((1440, 960), (390, 844), (320, 640)):
            page.set_viewport_size({"width": width, "height": height})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            # The page needs a moment to follow the new window size.
            page.wait_for_function(
                """() => [...document.querySelectorAll(".share-row")].every(
                    row => row.scrollWidth <= row.clientWidth + 1
                )"""
            )
            page.locator(".share-name").last.focus()
            assert page.evaluate(
                "document.scrollingElement.scrollHeight <= innerHeight + 1"
            )
            assert page.evaluate("scrollY") == 0
            if width in (1440, 390):
                page.screenshot(
                    path=str(ARTIFACTS / f"shared-links-{theme}-{width}.png")
                )
    active_row.get_by_role("button", name="Edit link for 資料", exact=True).click()
    dialog = page.get_by_role("dialog", name="Edit share link", exact=True)
    no_expiry = dialog.get_by_role("checkbox", name="No expiry", exact=True)
    expect(no_expiry).to_be_checked()
    label = dialog.locator("label").filter(has_text="No expiry")
    bounds = label.bounding_box()
    assert bounds is not None and bounds["height"] >= 44
    label.click()
    expect(no_expiry).not_to_be_checked()
    expect(dialog.get_by_label("Expiry date and time", exact=False)).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    page.set_viewport_size({"width": 1440, "height": 960})
    page.get_by_role("button", name="Expired 1", exact=True).click()
    expect(page.locator(".share-row")).to_have_count(1)
    expect(page.locator(".share-row .share-copy")).to_have_attribute(
        "aria-disabled", "true"
    )
    expect(page.locator(".share-row .share-copy")).to_be_disabled()
    expect(page.get_by_role("button", name="New Link", exact=True)).to_have_count(0)
    expect(page.get_by_role("dialog")).to_have_count(0)
    page.get_by_role("button", name="Active 2", exact=True).click()
    page.get_by_role("button", name="Show 資料 in folder", exact=True).click()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    expect(
        page.locator("tr", has=page.get_by_role("button", name="資料", exact=True))
    ).to_have_class(__import__("re").compile("selected"))
    page.get_by_role("link", name="Shared Links", exact=True).click()
    page.get_by_role("button", name="Revoke Link for 資料", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name="Cancel", exact=True).click()
    assert (
        page.request.post(
            server.url + "/api/getDirectory",
            data={"path": "/share_" + folder["id"], "auth": created["auth"]},
        ).status
        == 200
    )
    page.get_by_role("button", name="Revoke Link for 資料", exact=True).click()
    page.get_by_role("button", name="Revoke Link", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    assert (
        page.request.post(
            server.url + "/api/getDirectory",
            data={"path": "/share_" + folder["id"], "auth": created["auth"]},
        ).status
        == 403
    )


def test_history_and_shares_failed_loads_have_retry_without_false_empty_state(
    server, desktop
):
    _, page = desktop
    failing = {"history": True, "shares": True}

    def history(route):
        if failing["history"]:
            route.fulfill(
                status=503, json={"detail": "History temporarily unavailable"}
            )
        else:
            route.fulfill(
                json={
                    "jobs": [],
                    "page": 1,
                    "page_size": 20,
                    "total_tasks": 0,
                    "total_pages": 1,
                    "has_more": False,
                }
            )

    def shares(route):
        if failing["shares"]:
            route.fulfill(
                status=503, json={"detail": "Shared links temporarily unavailable"}
            )
        else:
            route.fulfill(json={"shares": []})

    page.route("**/api/v1/transfers/history/tasks", history)
    page.route("**/api/v1/shares{,?*}", shares)
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    expect(page.get_by_role("button", name="Try Again", exact=True)).to_be_visible()
    expect(
        page.get_by_role("heading", name="No Transfers Yet", exact=True)
    ).to_have_count(0)
    failing["history"] = False
    page.get_by_role("button", name="Try Again", exact=True).click()
    expect(
        page.get_by_role("heading", name="No Transfers Yet", exact=True)
    ).to_be_visible()
    page.get_by_role("link", name="Shared Links", exact=True).click()
    expect(page.get_by_role("button", name="Try Again", exact=True)).to_be_visible()
    failing["shares"] = False
    page.get_by_role("button", name="Try Again", exact=True).click()
    expect(
        page.get_by_role("heading", name="No Active Share Links", exact=True)
    ).to_be_visible()


def test_revoke_failure_stays_in_dialog_and_management_drops_do_not_upload(
    server, desktop
):
    _, page = desktop

    def share_route(route):
        if route.request.method == "DELETE":
            route.fulfill(
                status=503, json={"detail": "Could not revoke this link. Try again."}
            )
        else:
            route.fulfill(
                json={
                    "shares": [
                        {
                            "id": "audit-share",
                            "node_id": "audit-item",
                            "path": "/audit-item",
                            "name": "A shared item",
                            "folder_path": "/",
                            "folder_label": "My Files",
                            "type": "file",
                            "size": 10,
                            "created_at": "2026-10-17T00:00:00Z",
                            "expires_at": None,
                            "copyable": True,
                        }
                    ]
                }
            )

    page.route("**/api/v1/shares{,?*}", share_route)
    login(page, server.url)
    page.get_by_role("link", name="Shared Links", exact=True).click()
    page.get_by_role("button", name="Revoke Link for A shared item", exact=True).click()
    dialog = page.get_by_role("dialog", name="Revoke This Link?", exact=True)
    dialog.get_by_role("button", name="Revoke Link", exact=True).click()
    expect(dialog.get_by_role("alert")).to_have_text(
        "Could not revoke this link. Try again."
    )
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    page.get_by_role("link", name="Transfers", exact=False).click()
    requests = []
    page.on(
        "request",
        lambda request: (
            requests.append(request.url)
            if request.method == "POST" and request.url.endswith("/api/v1/uploads")
            else None
        ),
    )
    page.locator("#main-content").evaluate("""element => {
      const data = new DataTransfer();
      data.items.add(new File(['data'], 'must-not-upload.txt'));
      element.dispatchEvent(new DragEvent('drop', {
        bubbles:true, cancelable:true, dataTransfer:data
      }));
    }""")
    expect(page.get_by_role("alert")).to_contain_text(
        "Open a folder in My Files before dropping files."
    )
    assert requests == []

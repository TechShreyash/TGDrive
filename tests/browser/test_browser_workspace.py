"""Scroll ownership and settings navigation in the production interface."""

from __future__ import annotations

import os
import re
import time

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 to run Chromium checks", allow_module_level=True)

import tests.support.browser_helpers as scenarios
from tests.browser.node_pages import NODES, fetch_with_rows, is_listing, node_query
from tests.support import browser_fixtures as fixtures
from tests.support.browser_fixtures import ARTIFACTS, expect, login

browser = fixtures.browser
desktop = fixtures.desktop
server = fixtures.server

pytestmark = pytest.mark.e2e
PRELOAD = re.compile(r"^Preload during playback")


@pytest.mark.parametrize("width", [1440, 390])
def test_directory_controls_stay_visible_while_only_files_scroll(
    server, desktop, width
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})

    def listing(route):
        response, payload = fetch_with_rows(
            route,
            [
                {
                    "id": f"scroll-{i}",
                    "name": f"scroll-{i:03}.txt",
                    "type": "file",
                    "path": "/",
                    "size": 10,
                }
                for i in range(80)
            ],
        )
        route.fulfill(response=response, json=payload)

    page.route(NODES, listing)
    login(page, server.url)
    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_label("Select scroll-000.txt", exact=True).check()
    # Compact selection actions replace the visible heading in the same slot.
    heading = page.locator(".file-toolbar h1")
    toolbar = page.locator(".file-toolbar")
    before = [heading.bounding_box()["y"], toolbar.bounding_box()["y"]]
    scroll = (
        page.locator(".workspace")
        if width < 721
        else page.get_by_label("File list", exact=True)
    )
    scroll.evaluate("element => element.scrollTop = 700")
    assert scroll.evaluate("element => element.scrollTop") == 700
    if width > 720:
        expect(page.get_by_role("button", name="Move", exact=True)).to_be_in_viewport()
        expect(page.get_by_role("button", name="Trash", exact=True)).to_be_in_viewport()
        assert page.locator(".workspace").evaluate("element => element.scrollTop") == 0
        assert [heading.bounding_box()["y"], toolbar.bounding_box()["y"]] == before
        table_header = page.locator(".file-table thead th").first.bounding_box()
        assert abs(table_header["y"] - scroll.bounding_box()["y"]) <= 1
    else:
        assert heading.bounding_box()["y"] < 0
        assert (
            page.locator(".file-list-scroll").evaluate("element => element.scrollTop")
            == 0
        )
    scroll.focus()
    page.keyboard.press("PageDown")
    page.wait_for_function(
        "selector => document.querySelector(selector).scrollTop > 700",
        arg=".workspace" if width < 721 else ".file-list-scroll",
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=ARTIFACTS / f"directory-fixed-controls-{width}.png")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_admin_navigation_separates_categories_preserves_drafts_and_supports_keyboard(
    server, desktop, width
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    login(page, server.url)

    def open_drawer():
        scenarios.open_admin(page)

    sections = page.get_by_role("navigation", name="Settings sections")

    def navigate(label):
        sections.get_by_role("link", name=label, exact=True).click()

    open_drawer()
    expect(page.get_by_role("button", name="Admin panel", exact=True)).to_have_count(0)
    manage = page.get_by_role("group", name="Tools and settings", exact=True)
    expect(manage.get_by_role("link")).to_have_text(
        ["Performance", "Preloads", "Settings", "Connections", "Backups"]
    )
    page.get_by_role("link", name="Preloads", exact=True).focus()
    page.keyboard.press("Tab")
    expect(manage.get_by_role("link", name="Settings", exact=True)).to_be_focused()
    for label in [
        "Backups",
        "Settings",
        "Connections",
    ]:
        link = page.get_by_role("link", name=label, exact=True)
        assert link.evaluate("node => node.scrollWidth <= node.clientWidth")
        assert (
            link.locator("span").evaluate("node => getComputedStyle(node).whiteSpace")
            == "nowrap"
        )
    manage.get_by_role("link", name="Settings", exact=True).click()
    expect(
        page.get_by_role("heading", name="Settings", exact=True, level=1)
    ).to_be_visible()
    expect(sections.get_by_role("link")).to_have_text(
        ["Cache", "Transfer limits", "Bot imports", "WebDAV", "Timezone"]
    )
    expect(
        page.get_by_role("heading", name="Cache and preloading", exact=True)
    ).to_be_visible()
    preload = page.get_by_role("switch", name=PRELOAD)
    expect(preload).to_be_checked()
    preload.locator("xpath=ancestor::label").click()
    expect(preload).not_to_be_checked()
    expect(page.get_by_label("Timezone", exact=True)).not_to_be_visible()
    navigate("Timezone")
    timezone = page.get_by_label("Timezone", exact=True)
    expect(timezone).to_be_visible()
    timezone.fill("Europe/London")
    expect(preload).not_to_be_visible()
    expect(sections.get_by_role("link", name="Timezone", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    navigate("Transfer limits")
    split = page.get_by_label("File split size (MiB)", exact=True)
    expect(split).to_be_visible()
    split.fill("1024")
    expect(timezone).not_to_be_visible()
    page.go_back()
    expect(timezone).to_have_value("Europe/London")
    navigate("Cache")
    expect(preload).not_to_be_checked()
    navigate("Transfer limits")
    expect(split).to_have_value("1024")
    expect(preload).not_to_be_visible()
    expect(timezone).not_to_be_visible()
    page.screenshot(path=ARTIFACTS / f"admin-transfers-category-{width}.png")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_cache_settings_deep_link_opens_cache_category(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=settings&section=cache")
    expect(
        page.get_by_role("heading", name="Cache and preloading", exact=True)
    ).to_be_visible()
    expect(
        page.get_by_role("navigation", name="Settings sections").get_by_role(
            "link", name="Cache", exact=True
        )
    ).to_have_attribute("aria-current", "page")


@pytest.mark.parametrize("refresh_failure", [False, True])
def test_save_only_current_category_preserves_unrelated_invalid_draft(
    server, desktop, refresh_failure
):
    _, page = desktop
    patches = []

    def policy(route):
        if route.request.method == "PATCH":
            patches.append(route.request.post_data_json)
        route.continue_()

    page.route("**/api/v1/settings/performance", policy)
    login(page, server.url + "/?view=settings&section=cache")
    page.get_by_role("link", name="Transfer limits", exact=True).click()
    page.get_by_label("File split size (MiB)", exact=True).fill("")
    page.get_by_role("link", name="Timezone", exact=True).click()
    page.get_by_label("Timezone", exact=True).fill("UTC")
    if refresh_failure:
        page.route(
            "**/api/config",
            lambda route: route.fulfill(
                status=503, json={"detail": "Temporary configuration outage"}
            ),
        )
    page.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(page.locator(".toast")).to_have_text("Performance settings saved.")
    assert patches == [{"timezone": "UTC"}]
    if refresh_failure:
        state = page.locator(".deployment-config-state")
        expect(state).to_have_attribute("role", "alert")
        expect(page.get_by_label("Timezone", exact=True)).to_be_disabled()
        expect(page.locator(".workspace > fieldset")).to_have_attribute("inert", "")
        page.screenshot(path=ARTIFACTS / "config-refresh-preserved-draft.png")
        page.unroute("**/api/config")
        state.get_by_role("button", name="Try Again", exact=True).click()
        expect(state).to_have_count(0)
        expect(page.get_by_label("Timezone", exact=True)).to_have_value("UTC")
    page.get_by_role("link", name="Transfer limits", exact=True).click()
    expect(page.get_by_label("File split size (MiB)", exact=True)).to_have_value("")
    page.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(page.locator(".performance-settings").get_by_role("alert")).to_contain_text(
        "File split size (MiB) must be"
    )
    assert len(patches) == 1


@pytest.mark.parametrize("query", ["?view=settings", "?view=settings&section=general"])
def test_missing_or_unknown_settings_section_uses_cache_without_url_rewrite(
    server, desktop, query
):
    _, page = desktop
    login(page, server.url + "/" + query)
    expect(
        page.get_by_role("heading", name="Cache and preloading", exact=True)
    ).to_be_visible()
    assert page.url == server.url + "/" + query
    expect(page.get_by_role("link", name="Settings", exact=True)).to_have_attribute(
        "aria-current", "page"
    )
    expect(
        page.get_by_role("navigation", name="Settings sections").get_by_role(
            "link", name="Cache", exact=True
        )
    ).to_have_attribute("aria-current", "page")
    expect(
        page.get_by_role("button", name="Change Appearance", exact=True)
    ).to_be_visible()


@pytest.mark.parametrize("width", [1440, 390])
def test_sidebar_logout_busy_error_retry_and_server_transfer_survives(
    server, desktop, width
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    login(page, server.url)
    scenarios.upload(page, ["logout-keeps-server-transfer.bin"])
    started = server.wait_started(1)
    if page.locator(".sidebar").get_attribute("inert") is not None:
        page.get_by_role("button", name="Toggle Navigation", exact=True).click()
    logout = page.get_by_role("button", name="Log Out", exact=True)
    logout.scroll_into_view_if_needed()
    expect(logout).to_be_in_viewport()
    scroll = page.locator(".sidebar-scroll")
    assert scroll.evaluate("e => getComputedStyle(e).overflowY") == "auto"
    assert page.locator(".sidebar").evaluate("e => e.scrollTop") == 0
    assert (
        page.locator(".sidebar-bottom").evaluate("e => getComputedStyle(e).position")
        == "static"
    )
    page.screenshot(path=ARTIFACTS / f"sidebar-logout-{width}.png")
    held = []
    page.route("**/api/logout", lambda route: held.append(route))
    logout.focus()
    page.keyboard.press("Enter")
    busy = page.get_by_role("button", name="Logging out…", exact=True)
    expect(busy).to_be_disabled()
    expect(busy).to_have_attribute("aria-busy", "true")
    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(10)
    assert len(held) == 1
    held.pop().fulfill(status=503, json={"message": "Please retry logout"})
    expect(page.locator(".sidebar").get_by_role("alert")).to_be_visible()
    expect(logout).to_be_focused()
    page.unroute("**/api/logout")
    logout.click()
    expect(page.locator("#login-dialog")).to_be_visible()
    expect(page.get_by_label("Password", exact=True)).to_be_focused()
    expect(page.get_by_role("button", name="Log Out", exact=True)).to_have_count(0)
    assert server.control()["started"] == started
    server.finish(started[0]["id"])
    login(page)
    if page.locator(".sidebar").get_attribute("inert") is not None:
        page.get_by_role("button", name="Toggle Navigation", exact=True).click()
    page.get_by_role("link", name="Transfers", exact=True).click()
    expect(
        page.get_by_text("logout-keeps-server-transfer.bin", exact=True)
    ).to_be_visible()


@pytest.mark.parametrize("width", [1440, 390])
def test_restore_defaults_is_reviewable_scoped_and_durable(server, desktop, width):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    login(page, server.url + "/?view=settings&section=transfers")
    initial = page.request.get(server.url + "/api/v1/settings/performance").json()
    assert page.request.patch(
        server.url + "/api/v1/settings/performance",
        data={"upload_split_mib": 512, "timezone": "UTC"},
        headers={"If-Match": initial["revision"]},
    ).ok
    page.reload()
    split = page.get_by_label("File split size (MiB)", exact=True)
    expect(split).to_have_value("512")
    page.get_by_role("button", name="Restore defaults", exact=True).click()
    expect(split).to_have_value("2000")
    assert (
        page.request.get(server.url + "/api/v1/settings/performance").json()[
            "upload_split_mib"
        ]
        == 512
    )
    expect(
        page.get_by_role("link", name="Configuration guide", exact=True)
    ).to_have_attribute("href", re.compile(r"/docs/configuration\.md$"))
    page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(split).to_have_value("512")
    page.get_by_role("button", name="Restore defaults", exact=True).click()
    page.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(page.locator(".toast")).to_have_text("Performance settings saved.")
    policy = page.request.get(server.url + "/api/v1/settings/performance").json()
    assert policy["upload_split_mib"] == 2000
    assert policy["timezone"] == "UTC"
    # The notice stays while the mouse is on it, and it can cover the button.
    page.get_by_role("button", name="Dismiss Notification", exact=True).click()
    split.fill("2001")
    page.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(page.locator(".performance-settings").get_by_role("alert")).to_contain_text(
        "between 0 and 2000"
    )
    assert (
        page.request.get(server.url + "/api/v1/settings/performance").json()["revision"]
        == policy["revision"]
    )
    page.get_by_role("button", name="Restore defaults", exact=True).click()
    page.screenshot(path=ARTIFACTS / f"configuration-defaults-{width}.png")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_owner_resource_limits_are_automatic_and_rejected(server, desktop):
    # c24bc4a moved upload storage limits to automatic tuning.
    _, page = desktop
    login(page, server.url + "/?view=settings&section=transfers")
    expect(page.get_by_label("File split size (MiB)", exact=True)).to_be_visible()
    for label in [
        "Maximum file size (GiB)",
        "Temporary upload budget (GiB)",
        "Upload free-space reserve (GiB)",
        "Simultaneous Uploads per Bot",
    ]:
        expect(page.get_by_label(label, exact=True)).to_have_count(0)
    expect(
        page.get_by_role("region", name="Parallel uploads", exact=True)
    ).to_have_count(0)
    initial = page.request.get(server.url + "/api/v1/settings/performance").json()
    assert "max_file_size" not in initial
    rejected = page.request.patch(
        server.url + "/api/v1/settings/performance",
        data={"max_file_size": 32 * 1024**3},
        headers={"If-Match": initial["revision"]},
    )
    assert rejected.status == 422
    assert (
        page.request.get(server.url + "/api/v1/settings/performance").json()["revision"]
        == initial["revision"]
    )


def test_recent_history_keeps_the_third_page_after_sorting_my_files(server, desktop):
    _, page = desktop
    rows = [
        {
            "id": f"recent-{i}",
            "name": f"Recent {i:03}.txt",
            "path": "/",
            "size": 1,
            "type": "file",
        }
        for i in range(1, 206)
    ]

    def recent(route):
        start = int(node_query(route.request).get("cursor", "0"))
        route.fulfill(
            json={
                "items": rows[start : start + 100],
                "next_cursor": str(start + 100) if start + 100 < len(rows) else None,
            }
        )

    page.route("**/api/v1/recent?*", recent)
    login(page, server.url)
    page.get_by_role("link", name="Recent", exact=True).click()
    next_page = page.get_by_role("button", name="Next Page", exact=True)
    next_page.click()
    expect(
        page.get_by_role("button", name="Recent 101.txt", exact=True)
    ).to_be_visible()
    next_page.click()
    item = page.get_by_role("button", name="Recent 201.txt", exact=True)
    expect(item).to_be_visible()
    item.focus()

    page.get_by_role("link", name="My Files", exact=True).click()
    sort = page.get_by_role("button", name="Sort by Name", exact=True)
    with page.expect_request(
        lambda request: (
            is_listing(request, "/") and node_query(request).get("sort") == "name"
        )
    ):
        sort.click()
    page.go_back()
    expect(item).to_be_focused()
    expect(page.locator(".pagination")).to_contain_text("Showing 201\u2013205")


@pytest.mark.parametrize("width", [1440, 390])
def test_back_returns_focus_to_opened_folder_on_its_page(server, desktop, width):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    folders = [
        {"id": f"folder-{i}", "name": f"Folder {i:03}", "type": "folder", "path": "/"}
        for i in range(145)
    ]

    def listing(route):
        if not is_listing(route.request, "/"):
            route.continue_()
            return
        response, payload = fetch_with_rows(route, folders)
        route.fulfill(response=response, json=payload)

    page.route(NODES, listing)
    login(page, server.url)
    page.get_by_role("button", name="Next Page").click()
    folder = page.get_by_role("button", name="Preview samples", exact=True)
    folder.press("Enter")
    heading = page.get_by_role("heading", name="Preview samples", exact=True)
    expect(heading).to_be_visible()
    for _ in range(2):
        page.go_back()
        expect(folder).to_be_focused()
        expect(folder).to_be_in_viewport()
        expect(page.locator(".file-row.selected")).to_have_count(0)
        expect(page.get_by_role("button", name="Select", exact=True)).to_be_visible()
        page.go_forward()
        expect(heading).to_be_visible()

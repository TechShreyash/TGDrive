"""Contextual searches stay within the page and preserve bounded history paging."""
# ruff: noqa: F811 - pytest fixture parameters shadow imported fixture functions.

from __future__ import annotations

import os
from urllib.parse import parse_qs, urlsplit

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium checks", allow_module_level=True)

from tests.browser.node_pages import is_listing, node_query
from tests.support.browser_fixtures import (
    ARTIFACTS,
    browser,  # noqa: F401
    desktop,  # noqa: F401
    expect,
    login,
    server,  # noqa: F401
)
from tests.support.browser_helpers import (
    open_admin,
)

pytestmark = pytest.mark.e2e


def test_slash_search_preserves_query_reload_back_and_clear(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="資料", exact=True).dblclick()
    origin = page.url
    folders = []
    page.on(
        "request",
        lambda request: (
            folders.append(node_query(request)["parent_id"])
            if is_listing(request)
            else None
        ),
    )

    def search_response(term):
        def matches(response):
            url = urlsplit(response.url)
            query = parse_qs(url.query)
            return url.path == "/api/v1/search" and query.get("q") == [term]

        return page.expect_response(matches)

    search = page.get_by_role("searchbox", name="Search Files and Folders", exact=True)
    results = page.get_by_role("heading", name="Search Results", exact=True)
    for index, term in enumerate(("2026/11", "資料/é?# + %")):
        with search_response(term) as response:
            search.fill(term)
        assert response.value.ok
        expect(results).to_be_visible()
        assert parse_qs(urlsplit(page.url).query)["path"] == ["/search_" + term]
        expect(search).to_have_value(term)
        if index == 0:
            with search_response(term) as response:
                page.reload()
            assert response.value.ok
            expect(search).to_have_value(term)
            expect(results).to_be_visible()
            page.go_back()
            expect(page).to_have_url(origin)
            expect(search).to_have_value("")
            with search_response(term) as response:
                search.fill(term)
            assert response.value.ok
            expect(results).to_be_visible()
        action = "Clear Search" if index == 0 else "Back to folder"
        page.get_by_role("button", name=action, exact=True).click()
        expect(page).to_have_url(origin)
        expect(search).to_have_value("")
    assert "11" not in folders and "/11" not in folders
    page.screenshot(path=ARTIFACTS / "slash-search-restored-origin.png")


def test_context_switch_trash_shares_and_preloads_keep_search_scoped(server, desktop):
    _, page = desktop
    login(page, server.url)
    contents = page.request.post(
        server.url + "/api/getDirectory", data={"path": "/"}
    ).json()["data"]["contents"]
    folder = next(item for item in contents.values() if item["name"] == "資料")
    assert page.request.post(
        server.url + "/api/trashFileFolder",
        data={"path": "/" + folder["id"], "trash": True},
    ).ok
    page.get_by_role("link", name="Trash", exact=True).click()
    search = page.get_by_role("searchbox", name="Search Trash", exact=True)
    expect(search).to_be_visible()
    assert (
        search.locator("xpath=ancestor::*[contains(@class,'file-toolbar')]").count()
        == 1
    )
    search.fill("資料")
    expect(page.get_by_role("button", name="資料", exact=True)).to_be_visible()
    search.fill("not in the trash")
    expect(
        page.get_by_role("heading", name="No Matching Trashed Items")
    ).to_be_visible()
    assert "search_" not in page.url
    expect(page.get_by_role("heading", name="Trash", exact=True)).to_be_visible()
    page.get_by_role("button", name="Reset search").click()
    expect(search).to_have_value("")
    expect(search).to_be_focused()

    shares = [
        {
            "id": name,
            "path": "/" + name,
            "name": name,
            "created_at": "2026-10-17T00:00:00Z",
            "expires_at": None,
            "type": "file",
            "copyable": True,
        }
        for name in ("Movie.mp4", "Notes.pdf")
    ]
    page.route(
        "**/api/v1/shares{,?*}", lambda route: route.fulfill(json={"shares": shares})
    )
    page.get_by_role("link", name="Shared Links", exact=True).click()
    search = page.get_by_role("searchbox", name="Search Shared Links", exact=True)
    expect(search).to_have_value("")
    search.fill("movie")
    expect(page.locator(".share-row")).to_have_count(1)
    expect(page.locator(".share-row")).to_contain_text("Movie.mp4")
    assert "view=shares" in page.url
    search.fill("missing")
    expect(page.get_by_role("heading", name="No Matching Share Links")).to_be_visible()

    page.get_by_role("button", name="Reset search").click()
    expect(search).to_be_focused()
    expect(page.locator(".share-row")).to_have_count(2)
    filters = page.get_by_role("group", name="Filter Shared Links")
    filters.get_by_role("button", name="Expired").click()
    search.fill("movie")
    expect(page.get_by_text("The links found are still active.")).to_be_visible()
    page.get_by_role("button", name="Show all links").click()
    expect(filters.get_by_role("button", name="All")).to_be_focused()
    expect(search).to_have_value("movie")
    expect(page.locator(".share-row")).to_have_count(1)
    page.set_viewport_size({"width": 320, "height": 680})
    buttons = filters.get_by_role("button").all()
    boxes = [button.bounding_box() for button in buttons]
    assert max(box["y"] for box in boxes) - min(box["y"] for box in boxes) < 1
    assert all(box["height"] >= 44 for box in boxes)
    page.set_viewport_size({"width": 1440, "height": 960})

    cache = page.request.get(server.url + "/api/v1/preloads").json()
    cache["cache"]["files"] = [
        {
            "id": name,
            "name": name,
            "size": 100,
            "ready_bytes": 100,
            "complete": True,
            "ready_ranges": [[0, 100]],
        }
        for name in ("Movie.mp4", "Interview.mkv")
    ]
    page.route("**/api/v1/preloads", lambda route: route.fulfill(json=cache))
    open_admin(page)
    page.get_by_role("link", name="Preloads", exact=True).click()
    search = page.get_by_role("searchbox", name="Search cached files", exact=True)
    expect(search).to_have_value("")
    expect(page.get_by_role("searchbox")).to_have_count(1)
    search.fill("interview")
    expect(page.locator(".cached-file")).to_have_count(1)
    expect(page.locator(".cached-file")).to_contain_text("Interview.mkv")
    page.keyboard.press("Control+k")
    expect(search).to_be_focused()
    search.press("Escape")
    expect(page.locator(".cached-file")).to_have_count(2)
    page.get_by_role("link", name="My Files", exact=True).click()
    expect(
        page.get_by_role("searchbox", name="Search Files and Folders", exact=True)
    ).to_have_value("")


def test_transfer_search_resets_cursor_and_filters_active_and_old_finished_names(
    server, desktop
):
    _, page = desktop

    def job(identity, name, at, status="completed"):
        return dict(
            id=identity,
            name=name,
            kind="upload",
            status=status,
            phase=status,
            total=100,
            current=50 if status == "running" else 100,
            created_at=at,
            finished_at=at + 1 if status == "completed" else None,
        )

    records = [job(f"record-{i}", f"recent-{i}.bin", 1000 - i) for i in range(55)]
    records.append(job("old-result", "Archive video.mp4", 1))
    active = job("active", "Live video.mp4", 2000, "running")
    page.route("**/api/v1/jobs", lambda route: route.fulfill(json={"jobs": [active]}))
    seen = []

    def history(route):
        params = route.request.post_data_json
        seen.append(params)
        query = params.get("q", "")
        assert isinstance(query, str)
        query = query.lower()
        offset = params["offset"]
        selected = []
        for row in records:
            name = row["name"]
            assert isinstance(name, str)
            if query in name.lower():
                selected.append(row)
        rows = selected[offset : offset + 20]
        route.fulfill(
            json={
                "jobs": rows,
                "page": params["page"],
                "page_size": 20,
                "total_tasks": len(selected),
                "total_pages": max(1, (len(selected) + 19) // 20),
                "has_more": offset + 20 < len(selected),
            }
        )

    page.route("**/api/v1/transfers/history/tasks", history)
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    pager = page.get_by_role("navigation", name="Finished transfer pages")
    pager.get_by_role(
        "button", name="Next page of finished transfers", exact=True
    ).click()
    expect(pager.get_by_role("status")).to_contain_text("Page 2 of 3")
    search = page.get_by_role("searchbox", name="Search Transfers", exact=True)
    search.fill("Archive")
    finished = page.locator('[data-category="finished"]')
    expect(finished).to_contain_text("Archive video.mp4")
    expect(finished.get_by_role("heading").first.locator("span")).to_have_text("1")
    expect(pager).to_have_count(0)
    expect(finished.locator(".transfer-item-name")).to_have_count(1)
    assert seen[-1]["q"] == "Archive" and seen[-1]["offset"] == 0
    expect(page.locator('[data-category="running"]')).to_have_count(0)
    search.fill("Live")
    expect(page.locator('[data-category="running"]')).to_contain_text("Live video.mp4")
    expect(
        page.get_by_role("heading", name="No Matching Finished Transfers")
    ).to_be_visible()
    finished.get_by_role("button", name="Reset search").click()
    expect(search).to_be_focused()
    expect(pager.get_by_role("status")).to_contain_text("Page 1 of 3")
    expect(finished.locator(".transfer-item-name")).to_have_count(20)


def test_touch_selection_is_explicit_and_ignores_management_actions(server, browser):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    try:
        page = context.new_page()
        login(page, server.url)
        first = page.get_by_role("button", name="Preview samples", exact=True)
        second = page.get_by_role("button", name="Private folder", exact=True)
        page.get_by_role("button", name="Select", exact=True).tap()
        first.tap()
        second.tap()
        # Selection mode supports independent, additive taps on different rows.
        expect(page.get_by_text("2 selected", exact=True)).to_be_visible()
        expect(page.get_by_label("Select Preview samples", exact=True)).to_be_checked()
        expect(page.get_by_label("Select Private folder", exact=True)).to_be_checked()
        page.get_by_label("Actions for Private folder", exact=True).tap()
        page.keyboard.press("Escape")
        page.get_by_role("button", name="Done", exact=True).tap()
        second.tap()
        expect(
            page.get_by_role("heading", name="Private folder", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role("button", name="private.txt", exact=True)
        ).to_be_visible()
    finally:
        context.close()


def test_touch_file_opens_without_entering_selection(server, browser):
    context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    try:
        page = context.new_page()
        login(page, server.url)
        page.get_by_role("button", name="Preview samples", exact=True).focus()
        page.keyboard.press("Enter")
        primary = page.get_by_role("button", name="sample.json", exact=True)
        primary.tap()
        expect(page.locator("dialog.file-preview")).to_be_visible()
    finally:
        context.close()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844), (320, 720)])
def test_compact_fixed_directory_controls_leave_room_for_files(
    server, desktop, width, height
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    login(page, server.url)
    folder = page.get_by_role("button", name="資料", exact=True)
    folder.focus()
    folder.press("Enter")
    expect(page.get_by_role("heading", name="資料", exact=True)).to_be_visible()
    expect(
        page.get_by_role("navigation", name="Breadcrumb").get_by_text(
            "資料", exact=True
        )
    ).to_have_count(0)
    search = page.get_by_role("searchbox", name="Search Files and Folders", exact=True)
    if width <= 720:
        expect(search).not_to_be_visible()
        expect(
            page.get_by_role("button", name="Search Files and Folders", exact=True)
        ).to_be_visible()
    else:
        expect(search).to_be_visible()
    ratio = page.locator(".file-list-scroll").evaluate(
        "node => node.clientHeight / node.closest('.workspace').clientHeight"
    )
    if width > 720:
        assert ratio > 0.60
    else:
        assert (
            page.locator(".workspace").evaluate(
                "node => getComputedStyle(node).overflowY"
            )
            == "auto"
        )
    bounds = page.locator(".workspace").bounding_box()
    viewport = page.viewport_size
    if width < 700:
        # Phone: full width, between the top bar and the bottom tab bar.
        top_bar = page.locator(".topbar").bounding_box()
        tab_bar = page.locator(".mobile-tabbar").bounding_box()
        assert bounds["x"] == 0 and abs(bounds["width"] - viewport["width"]) <= 1
        assert abs(bounds["y"] - (top_bar["y"] + top_bar["height"])) <= 1
        assert abs(bounds["y"] + bounds["height"] - tab_bar["y"]) <= 1
    else:
        # Desktop: an inset card with an equal small gutter on the right and bottom.
        right_gap = viewport["width"] - (bounds["x"] + bounds["width"])
        bottom_gap = viewport["height"] - (bounds["y"] + bounds["height"])
        assert 0 <= right_gap <= 16 and abs(right_gap - bottom_gap) <= 1
        assert 0 <= bounds["y"] <= 16
        sidebar = page.locator(".sidebar").bounding_box()
        assert 0 <= bounds["x"] - sidebar["x"] - sidebar["width"] <= 16
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".file-toolbar").evaluate(
        "node => node.scrollWidth <= node.clientWidth + 1"
    )
    page.keyboard.press("Control+k")
    expect(search).to_be_focused()
    if width in (1440, 390):
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=ARTIFACTS / f"directory-compact-search-{width}.png")
    if width < 700:
        page.get_by_role("button", name="Toggle Navigation", exact=True).click()
        sidebar = page.locator(".sidebar")
        assert (
            sidebar.locator(".sidebar-scroll").evaluate(
                "node => getComputedStyle(node).overflowY"
            )
            == "auto"
        )
        logout = page.get_by_role("button", name="Log Out", exact=True)
        logout.scroll_into_view_if_needed()
        expect(logout).to_be_in_viewport()
        documentation = page.get_by_role("link", name="Documentation", exact=True)
        documentation.scroll_into_view_if_needed()
        expect(documentation).to_be_in_viewport()
        open_admin(page)
        page.get_by_role("link", name="Backups", exact=True).focus()
        expect(page.get_by_role("link", name="Backups", exact=True)).to_be_in_viewport()


@pytest.mark.parametrize("width,height", [(1536, 695), (390, 844)])
def test_visitor_searches_the_whole_shared_folder(
    server, desktop, browser, width, height
):
    _, owner = desktop
    login(owner, server.url)
    shared = server.control()["seed"]["folder"]
    inner = owner.request.post(
        server.url + "/api/v1/folders", data={"path": shared, "name": "Holiday"}
    )
    deeper = owner.request.post(
        server.url + "/api/v1/folders",
        data={
            "path": shared + "/" + inner.json()["id"],
            "name": "Holiday photos",
        },
    )
    assert inner.ok and deeper.ok
    private = owner.request.post(
        server.url + "/api/v1/folders", data={"path": "/", "name": "Holiday private"}
    )
    assert private.ok
    share = owner.request.post(
        server.url + "/api/v1/shares", data={"path": shared, "password": "secret"}
    ).json()
    opens = []
    visitor = browser.new_context(
        viewport={"width": width, "height": height}, has_touch=width < 700
    )
    try:
        page = visitor.new_page()
        page.on(
            "request",
            lambda request: (
                opens.append(request.url)
                if request.url.endswith("/shared/opens")
                else None
            ),
        )
        link = f"{server.url}/?path=/share_{shared.strip('/')}&auth={share['auth']}"
        page.goto(link)
        password = page.get_by_label("Share password", exact=True)
        expect(password).to_be_visible()
        page.get_by_role("heading").first.click()
        page.keyboard.press("Control+k")
        password.fill("secret")
        page.keyboard.press("Enter")
        holiday = page.get_by_role("button", name="Holiday", exact=True)
        expect(holiday).to_be_visible()
        # The search shortcut waits for the password.
        expect(page.locator("#file-search:focus")).to_have_count(0)
        holiday.press("Enter")
        expect(page.get_by_role("heading", name="Holiday", exact=True)).to_be_visible()
        folder_url = page.url

        trigger = page.get_by_role("button", name="Search Shared Folder", exact=True)
        if width < 700:
            expect(trigger).to_be_in_viewport(ratio=1)
            trigger.click()
        else:
            page.keyboard.press("/")
        search = page.get_by_role("searchbox", name="Search Shared Folder", exact=True)
        expect(search).to_be_focused()
        search.fill("holiday")
        expect(
            page.get_by_role("heading", name="Search Results", exact=True)
        ).to_be_visible()
        expect(page.locator(".page-subtitle")).to_contain_text("in this shared folder")
        results = page.locator(".file-row")
        expect(results).to_have_count(2)
        expect(page.get_by_text("Holiday private")).to_have_count(0)
        locations = page.locator(".search-result-location")
        assert set(locations.all_inner_texts()) == {"資料", "資料 / Holiday"}
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(
            path=ARTIFACTS / f"visitor-search-{width}.png", animations="disabled"
        )

        # A folder opens as usual, and Back returns to the same results.
        page.get_by_role("button", name="Holiday photos", exact=True).press("Enter")
        expect(
            page.get_by_role("heading", name="Holiday photos", exact=True)
        ).to_be_visible()
        page.go_back()
        expect(search).to_have_value("holiday")
        expect(results).to_have_count(2)

        # So does a file.
        name = "résumé #1.txt"
        search.fill("résumé")
        page.get_by_role("button", name=name, exact=True).first.press("Enter")
        expect(page.get_by_role("dialog", name=name)).to_be_visible()
        page.go_back()
        expect(page.get_by_role("dialog")).to_have_count(0)
        expect(search).to_have_value("résumé")

        # Reloaded or copied results still know which folder to return to.
        copied = visitor.new_page()
        held = []
        copied.route("**/api/v1/shared/search?*", lambda route: held.append(route))
        with copied.expect_request("**/api/v1/shared/search?*"):
            copied.goto(page.url)
        # Before that is known, Escape stays here and does not blame the link.
        box = copied.get_by_role("searchbox", name="Search Shared Folder", exact=True)
        box.press("Escape")
        expect(box).to_have_value("résumé")
        for route in held:
            route.continue_()
        expect(copied.locator(".file-row").first).to_be_visible()
        copied.get_by_role("button", name="Clear Search", exact=True).click()
        expect(copied.get_by_role("heading", name="資料", exact=True)).to_be_visible()
        assert "auth=" + share["auth"] in copied.url
        copied.close()

        search.fill("nothing like this")
        expect(
            page.get_by_role("heading", name="No Matching Files or Folders")
        ).to_be_visible()
        page.get_by_role("button", name="Back to folder", exact=True).click()
        expect(page.get_by_role("heading", name="Holiday", exact=True)).to_be_visible()
        assert page.url == folder_url
        assert len(opens) == 1

        # Embeds show the same folder without a search.
        embed = visitor.new_page()
        embed.goto(link.replace("/?", "/embed?", 1))
        expect(embed.get_by_text("Holiday", exact=True)).to_be_visible()
        expect(embed.get_by_role("searchbox")).to_have_count(0)
        embed.close()

        # Searching a revoked link says the same as opening it.
        assert owner.request.delete(
            server.url + "/api/v1/shares",
            data={"path": shared, "share_id": share["id"]},
        ).ok
        if width < 700:
            trigger.click()
        search.fill("holiday")
        expect(page.get_by_text("This link has expired, was revoked")).to_be_visible()
        expect(search).to_have_count(0)
    finally:
        visitor.close()

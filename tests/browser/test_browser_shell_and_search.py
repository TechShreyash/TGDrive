"""Keyboard/mouse/mobile navigation, search, themes, and visual polish."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tests.browser.node_pages import is_listing, node_query
from tests.support.browser_fixtures import (
    ARTIFACTS,
    ROOT,
    Server,
    expect,
    login,
    preview_dialog,
)
from tests.support.browser_helpers import (
    assert_single_appearance,
    assert_theme_contrast,
    cancel_all,
    open_admin,
    select_folder,
    upload,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def test_keyboard_dialog_focus_and_unicode_search(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    new = page.locator("#new-button")
    new.focus()
    new.press("Enter")
    menu = page.locator("#new-menu")
    expect(menu).to_be_visible()
    expect(menu.get_by_role("button", name="Upload Files", exact=True)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(menu.get_by_role("button", name="Upload Folder", exact=True)).to_be_focused()
    page.keyboard.press("End")
    expect(
        menu.get_by_role("button", name="Import torrent", exact=True)
    ).to_be_focused()
    page.keyboard.press("Home")
    expect(menu.get_by_role("button", name="Upload Files", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(new).to_be_focused()
    expect(new).to_have_attribute("aria-expanded", "false")
    summary = page.get_by_label("Actions for 資料", exact=True)
    summary.click()
    page.get_by_role("button", name="Rename", exact=True).click()
    expect(page.get_by_label("Name", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(summary).to_be_focused()
    search = page.get_by_role("searchbox", name="Search Files and Folders", exact=True)
    search.fill("résumé")
    search.press("Enter")
    expect(
        page.get_by_role("heading", name="Search Results", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("button", name="résumé #1.txt", exact=True)).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    compact_new = page.locator("#compact-new-button")
    expect(compact_new).to_have_count(0)
    search.press("Escape")
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    expect(compact_new).to_be_visible()
    compact_new.focus()
    compact_new.press("Enter")
    expect(menu.get_by_role("button", name="Upload Files", exact=True)).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(
        menu.get_by_role("button", name="Import torrent", exact=True)
    ).to_be_focused()
    page.keyboard.press("Escape")
    expect(menu).to_have_count(0)
    expect(compact_new).to_be_focused()


def test_mouse_double_click_and_mobile_tap_preserve_focus(
    server: Server, desktop: tuple[Any, Any], browser: Any
) -> None:
    _, page = desktop
    login(page, server.url)
    folder = page.get_by_role("button", name="Preview samples", exact=True)
    folder_id = page.locator(".file-row", has=folder).get_attribute("data-item-id")
    assert folder_id
    folder_path = "/" + folder_id
    directory_requests = []
    page.on(
        "request",
        lambda request: (
            directory_requests.append(node_query(request)["parent_id"])
            if is_listing(request, folder_path)
            else None
        ),
    )
    folder.click()
    expect(folder).to_be_focused()
    expect(page.locator(".file-row.selected", has=folder)).to_have_count(1)
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="sample.json", exact=True)).to_have_count(0)
    expect(page.get_by_role("checkbox")).to_have_count(0)
    # Resting on a folder may load it ahead of time, but does not open it.
    assert set(directory_requests) <= {folder_path}
    history_length = page.evaluate("history.length")
    folder.dblclick()
    primary = page.get_by_role("button", name="sample.json", exact=True)
    expect(primary).to_be_visible()
    assert set(directory_requests) == {folder_path}
    assert page.evaluate("history.length") == history_length + 1
    page.evaluate("document.body.style.minHeight='220vh'")
    prior_overflow = page.evaluate("getComputedStyle(document.body).overflow")
    primary.click()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(page.locator(".file-row.selected", has=primary)).to_have_count(1)
    expect(page.get_by_role("checkbox")).to_have_count(0)
    file_row = page.locator(".file-row").filter(has=primary)
    file_row.locator(".size-cell").click()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(page.get_by_role("checkbox")).to_have_count(0)
    history_length = page.evaluate("history.length")
    primary.dblclick()
    dialog = preview_dialog(page)
    assert page.evaluate("history.length") == history_length + 1
    background_y = page.evaluate("scrollY")
    page.mouse.move(20, 20)
    page.mouse.wheel(0, 600)
    page.wait_for_timeout(100)
    assert page.evaluate("scrollY") == background_y, (
        "Preview must lock background scrolling"
    )
    assert page.evaluate("getComputedStyle(document.body).overflow") == "hidden"
    page.keyboard.press("Escape")
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    expect(primary).to_be_focused()
    assert page.evaluate("getComputedStyle(document.body).overflow") == prior_overflow

    primary.press("Enter")
    dialog = preview_dialog(page)
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    expect(primary).to_be_focused()
    actions = page.get_by_label("Actions for sample.json", exact=True)
    actions.click()
    page.get_by_role("button", name="Open", exact=True).click()
    dialog = preview_dialog(page)
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    expect(actions).to_be_focused()

    page.get_by_role("button", name="Select", exact=True).click()
    primary.click()
    expect(page.get_by_label("Select sample.json", exact=True)).to_be_checked()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    primary.click()
    expect(page.get_by_label("Select sample.json", exact=True)).not_to_be_checked()
    file_row.locator(".size-cell").click()
    expect(page.get_by_label("Select sample.json", exact=True)).to_be_checked()
    expect(page.locator("dialog.file-preview")).to_have_count(0)
    page.get_by_role("button", name="Done", exact=True).click()

    context = browser.new_context(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    try:
        mobile = context.new_page()
        login(mobile, server.url)
        folder = mobile.get_by_role("button", name="Preview samples", exact=True)
        folder.tap()
        primary = mobile.get_by_role("button", name="sample.json", exact=True)
        primary.tap()
        mobile_dialog = preview_dialog(mobile)
        expect(mobile_dialog.locator("pre")).to_contain_text('"count": 3')
        mobile_dialog.get_by_role("button", name="Close Preview", exact=True).tap()
        expect(mobile.locator("dialog.file-preview")).to_have_count(0)
    finally:
        context.close()


def test_light_dark_theme_preference_persists_and_preserves_sort_keyboard(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    page.add_init_script(
        "if (!localStorage.getItem('tgdrive.appearance')) "
        "localStorage.setItem('tgdrive.appearance', 'light')"
    )
    page.emulate_media(color_scheme="light")
    page.goto(server.url)
    assert_single_appearance(page)
    assert_theme_contrast(page)
    baseline = page.evaluate("""() => {
      const probe = document.createElement('span');
      probe.style.color = 'var(--canvas)';
      document.body.append(probe);
      const body = getComputedStyle(document.body);
      const result = {
        font: body.fontFamily,
        background: body.backgroundColor,
        canvas: getComputedStyle(probe).color,
        injected: document.querySelectorAll('style[data-mantine-styles]').length
      };
      probe.remove();
      return result;
    }""")
    assert "InterVariable" in baseline["font"]
    assert baseline["background"] == baseline["canvas"]
    assert baseline["injected"] == 0
    login(page)
    page.reload()
    assert_single_appearance(page)
    expect(page.locator("html")).to_have_attribute("data-theme", "light")
    page.get_by_role("button", name="Change Appearance", exact=True).click()
    page.get_by_role("menuitemradio", name="Dark", exact=True).click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    expect(page.locator("html")).to_have_attribute("data-mantine-color-scheme", "dark")
    assert_theme_contrast(page)
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    sort = page.get_by_role("button", name="Sort Files: Date Added", exact=True)
    sort.focus()
    page.keyboard.press("ArrowUp")
    menu = page.get_by_role("menu", name=re.compile(r"^Sort Files: "))
    expect(menu.get_by_role("menuitemradio").last).to_be_focused()
    page.keyboard.press("Escape")
    expect(sort).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(menu.get_by_role("menuitemradio", name="Name", exact=True)).to_be_focused()
    page.keyboard.press("End")
    # Direction choices follow fields; keyboard navigation traverses both groups.
    expect(menu.get_by_role("menuitemradio").last).to_be_focused()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    expect(
        menu.get_by_role("menuitemradio", name="File Size", exact=True)
    ).to_be_focused()
    page.keyboard.press("Home")
    page.keyboard.press("f")
    expect(
        menu.get_by_role("menuitemradio", name="File Size", exact=True)
    ).to_be_focused()
    page.keyboard.press("Enter")
    sort = page.get_by_role("button", name="Sort Files: File Size", exact=True)
    expect(sort).to_be_focused()
    sort.click()
    expect(
        menu.get_by_role("menuitemradio", name="File Size", exact=True)
    ).to_have_attribute("aria-checked", "true")
    page.keyboard.press("Escape")
    expect(sort).to_be_focused()
    page.screenshot(path=ARTIFACTS / "single-theme-desktop.png", full_page=False)
    for width in [390, 320]:
        page.set_viewport_size({"width": width, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert_single_appearance(page)
        assert_theme_contrast(page)
        page.screenshot(path=ARTIFACTS / f"single-theme-{width}.png", full_page=False)


def test_debounced_search_restores_origin_and_document_text_stays_selectable(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="資料", exact=True).dblclick()
    origin = page.url
    search = page.get_by_role("searchbox", name="Search Files and Folders", exact=True)
    before = page.evaluate("history.length")
    search.fill("private")
    expect(
        page.get_by_role("heading", name="Search Results", exact=True)
    ).to_be_visible()
    expect(page.get_by_role("button", name="private.txt", exact=True)).to_be_visible()
    expect(
        page.locator(".search-result-location").filter(has_text="Private folder")
    ).to_be_visible()
    after = page.evaluate("history.length")
    assert after == before + 1
    search.fill("résumé")
    expect(page.get_by_role("button", name="résumé #1.txt", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="private.txt", exact=True)).to_have_count(0)
    assert page.evaluate("history.length") == after
    page.get_by_role("button", name="Clear Search", exact=True).click()
    expect(page).to_have_url(origin)
    expect(search).to_have_value("")
    search.fill("private")
    expect(
        page.get_by_role("heading", name="Search Results", exact=True)
    ).to_be_visible()
    search.press("Escape")
    expect(page).to_have_url(origin)
    expect(search).to_have_value("")
    page.get_by_role("heading").first.click()
    page.keyboard.press("Control+k")
    expect(search).to_be_focused()
    search.fill("input selection")
    search.press("Control+a")
    assert search.evaluate(
        "input=>input.selectionStart===0 && input.selectionEnd===input.value.length"
    )
    search.press("Escape")
    heading = page.get_by_role("heading").first
    assert heading.evaluate("node=>getComputedStyle(node).userSelect") == "none"
    page.evaluate("getSelection().removeAllRanges()")
    bounds = heading.bounding_box()
    assert bounds
    page.mouse.move(bounds["x"] + 2, bounds["y"] + bounds["height"] / 2)
    page.mouse.down()
    page.mouse.move(
        bounds["x"] + bounds["width"] - 2, bounds["y"] + bounds["height"] / 2, steps=10
    )
    page.mouse.up()
    assert page.evaluate("getSelection().toString()") == ""
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="sample.json", exact=True).dblclick()
    dialog = preview_dialog(page)
    pre = dialog.locator("pre")
    expect(pre).to_contain_text('"count": 3')
    assert pre.evaluate("node=>getComputedStyle(node).userSelect") == "text"
    bounds = pre.bounding_box()
    assert bounds
    page.mouse.move(bounds["x"] + 28, bounds["y"] + 32)
    page.mouse.down()
    page.mouse.move(bounds["x"] + 250, bounds["y"] + 77, steps=10)
    page.mouse.up()
    assert page.evaluate("getSelection().toString().length") > 0
    page.keyboard.press("Escape")
    expect(page.locator("dialog.file-preview")).to_have_count(0)


def test_ui_polish_batched_visual_states(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    target = ROOT / "cache/format-qa/ui-polish"
    target.mkdir(parents=True, exist_ok=True)
    directory = tmp_path / "Project release"
    (directory / "notes").mkdir(parents=True)
    (directory / "readme.txt").write_text("data")
    (directory / "notes" / "summary.txt").write_text("data")
    login(page, server.url)

    def capture(name: str) -> None:
        expect(page.locator("html")).to_have_attribute(
            "data-theme", name.split("-", 1)[0]
        )
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.screenshot(path=target / (name + ".png"), full_page=False)

    for mode in ("Dark",):
        page.set_viewport_size({"width": 1440, "height": 960})
        page.get_by_role("button", name="Change Appearance", exact=True).click()
        page.get_by_role("menuitemradio", name=mode, exact=True).click()
        assert_single_appearance(page)
        assert_theme_contrast(page)
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.fonts.check('14px InterVariable')")
        search_alignment = page.locator(".search-form").evaluate("""form=>{
          const field=form.querySelector('input').getBoundingClientRect();
          const box=form.getBoundingClientRect();
          return Math.abs((field.top+field.bottom)/2-(box.top+box.bottom)/2);
        }""")
        assert search_alignment <= 2
        capture(mode.lower() + "-files-desktop")
        page.set_viewport_size({"width": 390, "height": 844})
        capture(mode.lower() + "-files-mobile")
        page.set_viewport_size({"width": 1440, "height": 960})
        page.locator("#new-button").click()
        capture(mode.lower() + "-new-menu")
        page.locator("#new-button").click()
        dialog = select_folder(page, directory)
        expect(dialog.locator(".folder-upload-summary")).to_contain_text(
            "Project release"
        )
        expect(dialog.locator(".folder-upload-summary")).to_contain_text(
            "2 files · 8 B"
        )
        expect(dialog.locator(".folder-upload-destination")).to_have_text("To My Files")
        bounds = dialog.bounding_box()
        assert bounds and bounds["height"] < 400
        capture(mode.lower() + "-folder-desktop")
        page.set_viewport_size({"width": 390, "height": 844})
        bounds = dialog.bounding_box()
        assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 390
        capture(mode.lower() + "-folder-mobile")
        dialog.get_by_role("button", name="Close Dialog", exact=True).click()

    page.set_viewport_size({"width": 1440, "height": 960})
    page.route(
        "**/api/v1/uploads",
        lambda route: route.fulfill(
            status=507, json={"detail": "Synthetic upload staging full"}
        ),
    )
    page.reload()
    upload(page, ["waiting-one.bin", "waiting-two.bin", "waiting-three.bin"])
    panel = page.locator("#transfer-dialog")
    expect(panel.locator(".transfer-batch")).to_have_count(0)
    expect(panel.locator(".transfer-item")).to_have_count(3)
    expect(panel.locator(".transfer-queue-title")).to_contain_text("3 uploads waiting")
    capture("dark-transfer-queued")
    expect(panel.get_by_role("button", name="Show Files", exact=True)).to_have_count(0)
    capture("dark-transfer-filters")
    page.set_viewport_size({"width": 390, "height": 844})
    capture("dark-transfer-mobile")
    expect(page.locator("#transfer-dialog")).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 960})
    cancel_all(page)
    expect(panel.locator(".transfer-item[data-status=cancelled]")).to_have_count(3)
    page.unroute("**/api/v1/uploads")
    page.get_by_role("button", name="Clear Finished", exact=True).click()
    page.set_viewport_size({"width": 1440, "height": 960})
    open_admin(page)
    page.get_by_role("link", name="Connections", exact=True).click()
    section = page.locator(".connection-management")
    premium_button = section.get_by_role(
        "button", name="Connect Premium Account", exact=True
    )
    expect(premium_button).to_be_enabled()
    capture("dark-connections-desktop")
    premium_button.click()
    premium = section.get_by_role("form", name="Connect a Premium Account", exact=True)
    expect(premium.get_by_label("Phone Number", exact=True)).to_have_value("")
    premium.scroll_into_view_if_needed()
    capture("dark-premium-desktop")
    page.set_viewport_size({"width": 390, "height": 844})
    premium.scroll_into_view_if_needed()
    capture("dark-premium-mobile")
    premium.get_by_role("button", name="Cancel Connection", exact=True).click()
    page.locator(".workspace").evaluate("element=>element.scrollTop=0")
    page.get_by_role("button", name="Change Appearance", exact=True).click()
    page.get_by_role("menuitemradio", name="Light", exact=True).click()
    assert_single_appearance(page)
    capture("light-connections-mobile")

    for mode in ("Dark",):
        page.set_viewport_size({"width": 1440, "height": 960})
        page.get_by_role("button", name="Change Appearance", exact=True).click()
        page.get_by_role("menuitemradio", name=mode, exact=True).click()
        assert_single_appearance(page)
        for route, heading in (
            ("connections", "Connections"),
            ("storage", "Backups"),
        ):
            page.goto(server.url + "/?view=" + route)
            expect(
                page.get_by_role("heading", name=heading, exact=True)
            ).to_be_visible()
            if route == "connections":
                expect(
                    page.get_by_role("heading", name="Storage Clients")
                ).to_be_visible()
                expect(page.locator(".connection-management input")).to_have_count(0)
            elif route == "storage":
                expect(
                    page.get_by_role("heading", name="TGDrive library", exact=True)
                ).to_have_count(0)
                expect(
                    page.get_by_role("progressbar", name="Reserved Upload Staging")
                ).to_have_count(0)
                expect(
                    page.get_by_role("region", name="MongoDB catalog", exact=True)
                ).to_be_visible()
            capture(mode.lower() + "-" + route + "-desktop")
            page.set_viewport_size({"width": 390, "height": 844})
            if route == "storage":
                backup_title = page.get_by_role(
                    "heading", name="MongoDB catalog", exact=True
                )
                expect(backup_title).to_be_visible()
                expect(
                    page.get_by_role(
                        "region", name="MongoDB catalog", exact=True
                    ).get_by_role("button", name="Back Up Now", exact=True)
                ).to_be_enabled()
                assert backup_title.bounding_box()["height"] <= 28
                assert (
                    page.locator(".drive-backup-state").bounding_box()["height"] <= 28
                )
            capture(mode.lower() + "-" + route + "-mobile")
            if route == "connections":
                page.locator(".workspace").evaluate(
                    "element=>element.scrollTop=element.scrollHeight"
                )
                footer = page.locator(".connection-footer-note")
                expect(footer).to_be_in_viewport()
                expect(page.locator("#compact-new-button")).to_have_count(0)
                footer_box = footer.bounding_box()
                assert footer_box and footer_box["y"] + footer_box["height"] <= 844
                storage_link = page.get_by_role("link", name="Backups", exact=True)
                if page.locator(".sidebar").get_attribute("inert") is not None:
                    page.get_by_role(
                        "button", name="Toggle Navigation", exact=True
                    ).click()
                storage_link.click()
                expect(
                    page.get_by_role("heading", name="Backups", exact=True)
                ).to_be_in_viewport()
                page.go_back()
                expect(
                    page.get_by_role("heading", name="Connections", exact=True)
                ).to_be_in_viewport()
            page.set_viewport_size({"width": 320, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.set_viewport_size({"width": 1440, "height": 960})


def test_sidebar_link_can_open_in_another_tab(server, desktop):
    context, page = desktop
    login(page, server.url)
    recent = page.get_by_role("link", name="Recent", exact=True)
    with context.expect_page() as opened:
        recent.click(modifiers=["ControlOrMeta"])
    new_page = opened.value
    expect(new_page).to_have_url(server.url + "/?view=recent")
    expect(page).to_have_url(server.url + "/")
    new_page.close()
    recent.click()
    expect(page).to_have_url(server.url + "/?view=recent")


def test_mobile_navigation_traps_focus_closes_and_restores_trigger(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 390, "height": 844})
    login(page, server.url)
    trigger = page.get_by_role("button", name="Toggle Navigation", exact=True)
    trigger.click()
    navigation = page.get_by_role("dialog", name="Drive navigation", exact=True)
    expect(navigation).to_be_visible()
    expect(page.locator("#main-content")).to_have_attribute("inert", "")
    for _ in range(12):
        page.keyboard.press("Tab")
        assert navigation.evaluate("(node)=>node.contains(document.activeElement)")
    page.keyboard.press("Escape")
    expect(navigation).to_have_count(0)
    expect(trigger).to_be_focused()
    trigger.click()
    page.get_by_role("button", name="Close Navigation", exact=True).first.click()
    expect(trigger).to_be_focused()
    trigger.click()
    page.set_viewport_size({"width": 1440, "height": 960})
    expect(navigation).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    expect(trigger).to_have_attribute("aria-expanded", "false")

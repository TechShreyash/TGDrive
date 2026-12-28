"""Website-managed Telegram bot destination in desktop and mobile Chromium."""
# ruff: noqa: F811 - shared pytest fixtures use imported names.

import json
import os
import re

import pytest

pytestmark = pytest.mark.e2e
if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium tests", allow_module_level=True)

from tests.browser.node_pages import NODES  # noqa: E402
from tests.support.browser_fixtures import (  # noqa: E402
    ARTIFACTS,
    browser,  # noqa: F401
    desktop,  # noqa: F401
    expect,
    login,
    server,  # noqa: F401
)
from tests.support.browser_helpers import (  # noqa: E402
    set_appearance,
)


@pytest.mark.parametrize(
    "width,height,theme", [(1536, 695, "dark"), (390, 844, "light")]
)
def test_owner_can_confirm_uncertain_bot_intake_review(
    server, browser, width, height, theme
):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    touch = width <= 720
    page = browser.new_page(
        viewport={"width": width, "height": height},
        color_scheme=theme,
        has_touch=touch,
        is_mobile=touch,
    )

    def activate(control):
        if touch:
            control.tap()
        else:
            control.press("Enter")

    try:
        job = server.control("/bot-intake-review", method="POST")
        route = server.url + f"/api/v1/jobs/{job['id']}/review-bot-intake"
        retry_route = server.url + f"/api/v1/jobs/{job['timeout_id']}/retry"
        assert page.request.post(route, data={}).status == 401
        login(page, server.url + "/?view=activity")
        set_appearance(page, theme)

        timeout = page.get_by_role("listitem").filter(has_text="timed-out.bin")
        expect(timeout).to_contain_text("Bot import failed")
        expect(timeout).to_contain_text("Telegram timed out. Try again.")
        retry = timeout.get_by_role("button", name="Retry timed-out.bin")
        expect(retry).to_have_text("Retry")
        expect(retry).to_be_visible()
        page.screenshot(
            path=ARTIFACTS / f"bot-intake-timeout-{width}.png", animations="disabled"
        )
        with page.expect_response(retry_route) as retried:
            activate(retry)
        assert retried.value.ok
        expect(timeout).to_have_attribute("data-status", "completed")
        assert (
            sum(item["name"] == "timed-out.bin" for item in server.control()["started"])
            == 1
        )

        gone = page.get_by_role("listitem").filter(has_text="gone.bin")
        expect(gone).to_contain_text("Send the file again in Telegram.")
        expect(gone.get_by_role("button", name="Retry gone.bin")).to_have_count(0)

        review = page.get_by_role("button", name="Review temporary copy")
        expect(review).to_be_visible()
        uncertain = page.get_by_role("listitem").filter(has=review)
        expect(uncertain.get_by_role("button", name="Retry relay.bin")).to_have_count(0)
        phase = page.get_by_text("Bot import needs review")
        phase_bounds, review_bounds = phase.bounding_box(), review.bounding_box()
        assert phase_bounds is not None and review_bounds is not None
        assert (
            review_bounds["x"] >= phase_bounds["x"] + phase_bounds["width"]
            or review_bounds["y"] >= phase_bounds["y"] + phase_bounds["height"]
        )
        activate(review)
        dialog = page.get_by_role("dialog", name="Review temporary copy")
        expect(dialog.get_by_role("button", name="Review later")).to_be_focused()
        expect(dialog.get_by_text("relay.bin", exact=False)).to_be_visible()
        expect(
            dialog.get_by_text(
                "Confirm after checking the channel to clear this notice."
            )
        ).to_be_visible()
        dialog.press("Escape")
        expect(review).to_be_focused()

        activate(review)
        page.screenshot(
            path=ARTIFACTS / f"bot-intake-review-{width}.png", animations="disabled"
        )
        with page.expect_response(route) as saved:
            activate(dialog.get_by_role("button", name="Confirm review", exact=True))
        assert saved.value.ok
        assert saved.value.json()["phase"] == "bot_intake_reviewed"
        assert saved.value.json()["status"] == "error"
        expect(dialog).to_have_count(0)
        expect(review).to_have_count(0)
        repeated = page.request.post(route, data={})
        assert repeated.ok
        assert repeated.json()["updated_at"] == saved.value.json()["updated_at"]
        cached = page.get_by_role("listitem").filter(has_text="known-relay.bin")
        expect(cached).to_have_attribute("data-status", "completed")
        expect(cached).to_contain_text("File saved · temporary copy cleanup pending")
        activate(page.get_by_role("button", name="Successful", exact=True))
        expect(cached).to_be_visible()
        expect(page.get_by_text("relay.bin", exact=True)).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    finally:
        page.context.close()


@pytest.mark.parametrize("width,height", [(1536, 695), (390, 844)])
def test_queued_bot_waits_name_the_blocked_resource(server, desktop, width, height):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    page.route(
        "**/api/v1/jobs",
        lambda route: route.fulfill(
            json={
                "jobs": [
                    {
                        "id": phase,
                        "name": name,
                        "kind": "telegram",
                        "status": "queued",
                        "phase": phase,
                        "current": 0,
                        "total": 16,
                    }
                    for phase, name in (
                        ("waiting_for_staging", "waiting-for-space.bin"),
                        ("waiting_for_telegram", "waiting-for-connection.bin"),
                    )
                ]
            }
        ),
    )
    login(page, server.url + "/?view=activity")
    set_appearance(page, "dark" if width > 720 else "light")
    for filename, message in (
        ("waiting-for-space.bin", "Waiting for temporary storage"),
        ("waiting-for-connection.bin", "Waiting for Telegram to reconnect"),
    ):
        row = page.get_by_role("listitem").filter(has_text=filename)
        expect(row.get_by_text(message, exact=True)).to_be_visible()
        expect(row.get_by_role("button", name=f"Cancel {filename}")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(
        path=ARTIFACTS / f"bot-intake-waits-{width}.png", animations="disabled"
    )


@pytest.mark.parametrize("width,height", [(1440, 960), (390, 844)])
def test_bot_folder_deep_link_select_save_reload_and_default(
    server, desktop, width, height
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    login(page, server.url + "/?view=settings&section=bot-imports#bot-mode")
    section = page.locator("#bot-mode")
    expect(
        section.get_by_role("heading", name="Folder and encryption", exact=True)
    ).to_be_visible()
    expect(section.locator(".bot-upload-destination")).to_contain_text(
        "TGDriveBotModeFiles"
    )
    assert page.request.post(
        server.url + "/api/createNewFolder", data={"path": "/", "name": "Bot inbox"}
    ).ok
    page.get_by_role("button", name="Change folder", exact=True).click()
    dialog = page.get_by_role("dialog", name="Choose bot import folder")
    dialog.get_by_role("button", name="Bot inbox", exact=True).click()
    expect(dialog.get_by_role("navigation")).to_contain_text("Bot inbox")
    dialog.get_by_role("button", name="Use this folder", exact=True).click()
    expect(dialog).not_to_be_visible()
    expect(section.get_by_role("status")).to_contain_text("Folder saved")
    snapshot = page.request.get(server.url + "/api/v1/settings/bot-mode").json()
    assert snapshot["folder_label"] == "My Files / Bot inbox"
    assert (
        snapshot["settings_url"]
        == server.url + "/?view=settings&section=bot-imports#bot-mode"
    )
    page.reload()
    expect(section.locator(".bot-upload-destination")).to_contain_text(
        "My Files / Bot inbox"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(
        path=str(ARTIFACTS / f"bot-upload-settings-{width}.png"), full_page=True
    )
    section.get_by_role("button", name="Use default folder", exact=True).click()
    expect(section.locator(".bot-upload-destination")).to_contain_text(
        "TGDriveBotModeFiles"
    )
    assert (
        page.request.get(server.url + "/api/v1/settings/bot-mode").json()["folder_path"]
        is None
    )


def test_folder_picker_read_failure_does_not_save_an_accidental_destination(
    server, desktop
):
    _, page = desktop
    login(page, server.url + "/?view=settings&section=bot-imports#bot-mode")
    page.route(
        NODES,
        lambda route: route.fulfill(
            status=503, json={"detail": "Folder list unavailable"}
        ),
    )
    page.get_by_role("button", name="Change folder", exact=True).click()
    dialog = page.get_by_role("dialog", name="Choose bot import folder")
    expect(dialog.get_by_role("alert")).to_contain_text("Folder list unavailable")
    expect(
        dialog.get_by_role("button", name="Use this folder", exact=True)
    ).to_be_disabled()
    page.unroute(NODES)
    dialog.get_by_role("button", name="Try again", exact=True).click()
    expect(
        dialog.get_by_role("button", name="Use this folder", exact=True)
    ).to_be_enabled()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    assert (
        page.request.get(server.url + "/api/v1/settings/bot-mode").json()["folder_path"]
        is None
    )


@pytest.mark.parametrize("width", [1440, 390])
def test_bot_encryption_switch_saves_truthfully_and_help_returns_focus(
    server, desktop, width
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 900})
    theme = "dark" if width == 1440 else "light"
    login(page, server.url + "/?view=settings&section=bot-imports#bot-mode")
    set_appearance(page, theme)
    section = page.locator("#bot-mode")
    toggle = section.get_by_role("switch", name="Encrypt bot imports", exact=True)
    expect(toggle).to_be_checked()
    geometry = toggle.evaluate("""n=>{
        const box=x=>{
            const r=x.getBoundingClientRect();
            return {x:r.x,y:r.y,width:r.width,height:r.height};
        };
        const style=getComputedStyle(n), label=n.closest('label');
        return {id:n.id,input:box(n),bodyLabel:box(label),
            associated:!!label&&Array.from(n.labels).includes(label)&&label.contains(n),
            opacity:style.opacity,zIndex:style.zIndex,transform:style.transform};
    }""")
    assert geometry["associated"]
    assert geometry["input"]["width"] > 17
    # Fingers need more room than a mouse.
    assert geometry["bodyLabel"]["height"] >= (40 if width == 1440 else 44)
    (ARTIFACTS / f"switch-geometry-{width}.json").write_text(
        json.dumps(geometry, indent=2)
    )
    help_button = section.get_by_role(
        "button", name="About Encrypt bot imports", exact=True
    )
    name = section.get_by_text("Encrypt bot imports", exact=True).bounding_box()
    help_bounds = help_button.bounding_box()
    assert name and help_bounds
    assert name["y"] + name["height"] / 2 == pytest.approx(
        help_bounds["y"] + help_bounds["height"] / 2, abs=1
    )
    help_button.focus()
    page.keyboard.press("Enter")
    help_content = page.get_by_role(
        "dialog", name="About Encrypt bot imports", exact=True
    )
    expect(help_content).to_contain_text("channel access")
    expect(help_content).to_contain_text("temporary unencrypted copy")
    palette = help_content.evaluate("""popup => {
        const probe = document.createElement('span');
        popup.append(probe);
        try {
            probe.style.backgroundColor = 'var(--surface-raised)';
            probe.style.color = 'var(--ink)';
            const style = getComputedStyle(probe);
            return {surface: style.backgroundColor, ink: style.color};
        } finally {
            probe.remove();
        }
    }""")
    expect(help_content).to_have_css("background-color", palette["surface"])
    expect(help_content).to_have_css("color", palette["ink"])
    page.keyboard.press("Escape")
    expect(help_button).to_be_focused()
    # The visible track belongs to the associated label, not a hidden-input proxy.
    page.route(
        "**/api/v1/settings/bot-mode",
        lambda route: route.fulfill(
            status=503, json={"detail": "Bot settings temporarily unavailable"}
        ),
    )
    section.locator(".mantine-Switch-track").first.click()
    expect(section.get_by_role("alert")).to_contain_text("temporarily unavailable")
    expect(toggle).to_be_checked()
    page.unroute("**/api/v1/settings/bot-mode")
    held = []

    def delay_save(route):
        if route.request.method == "PATCH":
            held.append((route, route.fetch()))
        else:
            route.continue_()

    page.route("**/api/v1/settings/bot-mode", delay_save)
    toggle.focus()
    page.keyboard.press("Space")
    expect(toggle).to_be_disabled()
    assert len(held) == 1
    held[0][0].fulfill(response=held[0][1])
    expect(toggle).not_to_be_checked()
    expect(toggle).to_be_enabled()
    page.unroute("**/api/v1/settings/bot-mode")
    page.reload()
    expect(toggle).not_to_be_checked()
    with page.expect_response(
        lambda response: (
            response.request.method == "PATCH"
            and response.url.endswith("/api/v1/settings/bot-mode")
        )
    ):
        toggle.locator("xpath=ancestor::label").click()
    expect(toggle).to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(
        path=ARTIFACTS / f"final-switch-natural-{width}.png", animations="disabled"
    )


def test_bot_encryption_help_fits_short_touch_viewport(server, browser):
    context = browser.new_context(
        viewport={"width": 740, "height": 360},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    try:
        page = context.new_page()
        login(page, server.url + "/?view=settings&section=bot-imports#bot-mode")
        help_button = page.get_by_role(
            "button", name="About Encrypt bot imports", exact=True
        )
        help_button.tap()
        popup = page.get_by_role("dialog", name="About Encrypt bot imports", exact=True)
        expect(popup).to_be_in_viewport(ratio=1)
        text = popup.locator("[data-autofocus]")
        assert text.evaluate("""node => {
            node.scrollTop = node.scrollHeight;
            return node.scrollHeight - node.clientHeight - node.scrollTop <= 1;
        }""")
        page.keyboard.press("Escape")
        expect(help_button).to_be_focused()
    finally:
        context.close()


def bot_settings(page, server):
    return page.request.get(server.url + "/api/v1/settings/bot-mode").json()


@pytest.mark.parametrize(
    "width,height,theme", [(1536, 695, "dark"), (390, 844, "light")]
)
def test_owner_manages_allowed_users_with_the_keyboard(
    server, desktop, width, height, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    login(page, server.url + "/?view=settings&section=bot-imports")
    set_appearance(page, theme)
    section = page.get_by_role("region", name="Allowed users", exact=True)
    expect(section).to_contain_text("No one can send files yet.")
    page.screenshot(
        path=ARTIFACTS / f"bot-imports-empty-{width}.png", animations="disabled"
    )
    identity = section.get_by_label("Telegram user ID", exact=True)
    nickname = section.get_by_label("Nickname (optional)", exact=True)

    identity.fill("@asha")
    page.keyboard.press("Enter")
    expect(section.get_by_role("alert")).to_contain_text("numeric ID")
    expect(identity).to_be_focused()
    assert bot_settings(page, server)["allowed_users_saved"] is False

    identity.fill("7012345678")
    page.keyboard.press("Tab")
    expect(nickname).to_be_focused()
    page.keyboard.type("Asha")
    page.keyboard.press("Enter")
    expect(section.get_by_role("status")).to_contain_text("Asha can now send files")
    expect(identity).to_be_focused()
    expect(identity).to_have_value("")
    long_name = "A very long nickname that has to wrap on a phone screen " + "x" * 8
    identity.fill("42")
    nickname.fill(long_name)
    page.keyboard.press("Enter")
    rows = section.get_by_role("listitem")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("7012345678")

    identity.fill("42")
    page.keyboard.press("Enter")
    expect(section.get_by_role("alert")).to_contain_text("can already send files")

    section.get_by_role("button", name="Edit nickname for Asha").press("Enter")
    expect(nickname).to_be_focused()
    expect(nickname).to_have_value("Asha")
    expect(identity).not_to_be_editable()
    nickname.fill("Asha (work)")
    page.keyboard.press("Enter")
    expect(section.get_by_role("status")).to_have_text("Nickname saved.")
    expect(rows.nth(0)).to_contain_text("Asha (work)")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(
        path=ARTIFACTS / f"bot-imports-users-{width}.png",
        animations="disabled",
        full_page=True,
    )

    remove = section.get_by_role("button", name="Remove Asha (work)", exact=True)
    remove.press("Enter")
    dialog = page.get_by_role("dialog", name="Remove Asha (work)?", exact=True)
    expect(dialog).to_contain_text("queued imports stop")
    expect(dialog.get_by_role("button", name="Cancel", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(remove).to_be_focused()
    remove.press("Enter")
    page.screenshot(
        path=ARTIFACTS / f"bot-imports-remove-{width}.png", animations="disabled"
    )
    dialog.get_by_role("button", name="Remove", exact=True).press("Enter")
    expect(dialog).to_have_count(0)
    expect(rows).to_have_count(1)
    expect(identity).to_be_focused()
    page.reload()
    expect(rows).to_have_count(1)
    assert [row["id"] for row in bot_settings(page, server)["allowed_users"]] == [42]


def test_failed_user_change_keeps_the_list_and_the_typed_values(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=settings&section=bot-imports")
    section = page.get_by_role("region", name="Allowed users", exact=True)
    page.route(
        "**/bot-mode/allowed-users/*",
        lambda route: route.fulfill(
            status=503, json={"detail": "Could not save the bot settings. Try again."}
        ),
    )
    identity = section.get_by_label("Telegram user ID", exact=True)
    identity.fill("55")
    section.get_by_role("button", name="Add user", exact=True).click()
    expect(section.get_by_role("alert")).to_contain_text("Could not save")
    expect(identity).to_have_value("55")
    expect(section.get_by_role("listitem")).to_have_count(0)


def test_nickname_edit_in_an_outdated_tab_does_not_restore_access(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=settings&section=bot-imports")
    section = page.get_by_role("region", name="Allowed users", exact=True)
    section.get_by_label("Telegram user ID", exact=True).fill("42")
    section.get_by_role("button", name="Add user", exact=True).click()
    section.get_by_role("button", name="Edit nickname for 42", exact=True).click()
    # The same person is removed from another tab.
    assert (
        page.evaluate(
            """async () => (await fetch(
            "/api/v1/settings/bot-mode/allowed-users/42",
            { method: "DELETE" },
        )).status"""
        )
        == 200
    )
    section.get_by_label("Nickname (optional)", exact=True).fill("Asha")
    section.get_by_role("button", name="Save nickname", exact=True).click()
    expect(section.get_by_role("alert")).to_contain_text("no longer an Allowed User")
    assert bot_settings(page, server)["allowed_users"] == []


def test_old_bot_links_open_bot_imports(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=settings&section=transfers#bot-mode")
    sections = page.get_by_role("navigation", name="Settings sections")
    expect(
        sections.get_by_role("link", name="Bot imports", exact=True)
    ).to_have_attribute("aria-current", "page")
    expect(page.locator("#bot-mode")).to_be_visible()
    sections.get_by_role("link", name="Transfer limits", exact=True).click()
    expect(page.get_by_label("File split size (MiB)", exact=True)).to_be_visible()
    expect(page.locator("#bot-mode")).to_have_count(0)


@pytest.mark.parametrize("width", [1536, 390])
def test_temporary_copy_switch_needs_encryption(server, desktop, width):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    login(page, server.url + "/?view=settings&section=bot-imports")
    section = page.locator("#bot-mode")
    encrypt = section.get_by_role("switch", name="Encrypt bot imports", exact=True)
    copies = section.get_by_role(
        "switch", name="Keep unencrypted copies out of the storage channel", exact=True
    )
    expect(copies).to_be_enabled()
    expect(copies).not_to_be_checked()
    copies.focus()
    page.keyboard.press("Space")
    expect(copies).to_be_checked()
    expect(section.get_by_role("status")).to_contain_text("Temporary copy setting")
    assert bot_settings(page, server)["avoid_temporary_copies"] is True

    encrypt.focus()
    page.keyboard.press("Space")
    expect(encrypt).not_to_be_checked()
    expect(copies).to_be_disabled()
    expect(copies).not_to_be_checked()
    expect(copies).to_have_accessible_description(re.compile("Turn on encryption"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(
        path=ARTIFACTS / f"bot-imports-copies-{width}.png",
        animations="disabled",
        full_page=True,
    )
    encrypt.focus()
    page.keyboard.press("Space")
    expect(copies).to_be_checked()

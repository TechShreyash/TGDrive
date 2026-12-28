"""The Main Bot in Connections and on the Bot imports page, in Chromium."""
# ruff: noqa: F811 - shared pytest fixtures use imported names.

import os

import pytest

pytestmark = pytest.mark.e2e
if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium tests", allow_module_level=True)

from tests.support.browser_fixtures import (  # noqa: E402
    ARTIFACTS,
    browser,  # noqa: F401
    desktop,  # noqa: F401
    expect,
    login,
    server,  # noqa: F401
)
from tests.support.browser_helpers import set_appearance  # noqa: E402

SIZES = [(1536, 695, "dark"), (390, 844, "light")]
SHARED = "123456:" + "x" * 30
OTHER = "888888:" + "o" * 30


def connections(page, server):
    return page.request.get(server.url + "/api/v1/settings").json()


def shot(page, name):
    page.screenshot(path=ARTIFACTS / f"{name}.png", animations="disabled")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width,height,theme", SIZES)
def test_owner_adds_a_main_bot_with_the_keyboard(server, desktop, width, height, theme):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    login(page, server.url + "/?view=connections")
    set_appearance(page, theme)
    card = page.get_by_role("region", name="Main Bot")
    expect(card).to_contain_text("No Main Bot yet")
    expect(card).to_contain_text("Not set up")
    add = card.get_by_role("button", name="Add token")
    add.focus()
    page.keyboard.press("Enter")
    token = card.get_by_label("Bot token", exact=True)
    expect(token).to_be_focused()
    expect(token).to_have_attribute("type", "password")
    # One connection is edited at a time.
    expect(page.get_by_role("button", name="Add Storage Bot")).to_be_disabled()

    page.keyboard.type("not a token")
    page.keyboard.press("Enter")
    expect(card.get_by_role("alert")).to_contain_text("complete token from BotFather")
    expect(token).to_be_focused()

    token.fill("777777:" + "n" * 30)
    page.keyboard.press("Enter")
    expect(card.get_by_role("alert")).to_contain_text(
        "Post Messages and Delete Messages"
    )
    shot(page, f"main-bot-refused-{width}")
    assert connections(page, server)["main_bot"]["state"] == "not_configured"

    token.fill(OTHER)
    page.keyboard.press("Enter")
    expect(card).to_contain_text("Main Bot verified and saved.")
    expect(card).to_contain_text("Fixture Inbox Bot")
    expect(card.locator(".is-connected")).to_have_text("Connected")
    expect(card.get_by_role("button", name="Change token")).to_be_focused()
    expect(page.get_by_role("button", name="Add Storage Bot")).to_be_enabled()
    assert OTHER not in page.content()
    snapshot = connections(page, server)
    assert OTHER not in str(snapshot) and snapshot["main_bot"]["saved"] is True
    shot(page, f"main-bot-connected-{width}")


@pytest.mark.parametrize("width,height,theme", SIZES)
def test_status_and_reason_are_shown_on_both_pages(
    server, desktop, width, height, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    server.control(
        f"/main-bot?token={SHARED}&problem=TELEGRAM_CREDENTIALS_REVOKED", method="POST"
    )
    login(page, server.url + "/?view=settings&section=bot-imports")
    set_appearance(page, theme)
    status = page.locator(".bot-imports-status")
    expect(status).to_contain_text("Fixture Inbox Bot · Token no longer works")
    shot(page, f"main-bot-status-{width}")
    status.get_by_role("link", name="Manage in Connections").click()
    card = page.get_by_role("region", name="Main Bot")
    expect(card).to_contain_text("Token no longer works")
    expect(card).to_contain_text("Get a new one from BotFather")
    expect(card).to_contain_text("Also a Storage Bot")
    shot(page, f"main-bot-revoked-{width}")


def test_one_new_token_repairs_a_bot_with_two_roles(server, desktop):
    _, page = desktop
    server.control(
        f"/main-bot?token={SHARED}&problem=TELEGRAM_CREDENTIALS_REVOKED&imports=2",
        method="POST",
    )
    login(page, server.url + "/?view=connections")
    card = page.get_by_role("region", name="Main Bot")
    card.get_by_role("button", name="Change token").click()
    expect(card).to_contain_text("A new token for the same bot updates both.")
    expect(card).to_contain_text("MAIN_BOT_TOKEN")
    token = card.get_by_label("New bot token")
    token.fill("123456:" + "r" * 30)
    card.get_by_role("button", name="Verify and Save").click()
    expect(card.locator(".is-connected")).to_have_text("Connected")
    expect(card).to_contain_text("Also a Storage Bot")
    card.get_by_role("button", name="Change token").click()
    expect(card).not_to_contain_text("MAIN_BOT_TOKEN")
    page.keyboard.press("Tab")
    card.get_by_role("button", name="Cancel").click()
    expect(card.get_by_role("button", name="Change token")).to_be_focused()


def test_a_change_from_another_tab_is_loaded_before_saving_again(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=connections")
    card = page.get_by_role("region", name="Main Bot")
    card.get_by_role("button", name="Add token").click()
    current = connections(page, server)
    assert page.request.patch(
        server.url + "/api/v1/settings",
        headers={"Origin": server.url},
        data={"expected_revision": current["revision"], "api_id": 54321},
    ).ok
    token = card.get_by_label("Bot token", exact=True)
    token.fill(OTHER)
    page.keyboard.press("Enter")
    expect(card.get_by_role("alert")).to_contain_text("changed elsewhere")
    expect(token).to_have_value(OTHER)
    page.keyboard.press("Enter")
    expect(card).to_contain_text("Fixture Inbox Bot")
    assert connections(page, server)["api_id"] == 54321


@pytest.mark.parametrize("width,height,theme", SIZES)
def test_turning_off_warns_first_and_turning_on_needs_no_token(
    server, desktop, width, height, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    server.control(f"/main-bot?token={SHARED}&imports=2", method="POST")
    login(page, server.url + "/?view=connections")
    set_appearance(page, theme)
    card = page.get_by_role("region", name="Main Bot")
    toggle = card.get_by_role("switch", name="Receive files in Telegram")
    expect(toggle).to_be_checked()
    toggle.focus()
    page.keyboard.press("Space")
    dialog = page.get_by_role("dialog", name="Turn off the Main Bot?")
    expect(dialog).to_contain_text("This cancels 2 pending imports")
    expect(dialog).to_contain_text("already saved stay in your drive")
    expect(dialog.get_by_role("button", name="Keep Current Bot")).to_be_focused()
    shot(page, f"main-bot-turn-off-{width}")
    page.keyboard.press("Enter")
    expect(dialog).not_to_be_visible()
    expect(toggle).to_be_focused()
    expect(toggle).to_be_checked()
    assert connections(page, server)["main_bot"]["pending_imports"] == 2
    assert connections(page, server)["revision"] == 0

    page.keyboard.press("Space")
    dialog.get_by_role("button", name="Turn Off").click()
    expect(dialog).not_to_be_visible()
    expect(card).to_contain_text("Main Bot turned off.")
    expect(card.locator(".client-health")).to_have_text("Off")
    expect(card).to_contain_text("not saved")
    expect(toggle).not_to_be_checked()
    shot(page, f"main-bot-off-{width}")
    page.reload()
    expect(toggle).not_to_be_checked()
    page.goto(server.url + "/?view=settings&section=bot-imports")
    expect(page.locator(".bot-imports-status")).to_contain_text("Off")

    page.goto(server.url + "/?view=connections")
    toggle.focus()
    page.keyboard.press("Space")
    expect(card.locator(".is-connected")).to_have_text("Connected")
    expect(toggle).to_be_checked()


def test_switching_to_a_different_bot_confirms_cancelled_imports(server, desktop):
    _, page = desktop
    server.control(f"/main-bot?token={SHARED}&imports=1", method="POST")
    login(page, server.url + "/?view=connections")
    card = page.get_by_role("region", name="Main Bot")
    card.get_by_role("button", name="Change token").click()
    token = card.get_by_label("New bot token")
    token.fill(OTHER)
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Switch to a different bot?")
    expect(dialog).to_contain_text("This cancels 1 pending import,")
    page.keyboard.press("Escape")
    expect(token).to_have_value(OTHER)
    page.keyboard.press("Enter")
    dialog.get_by_role("button", name="Switch Bot").click()
    expect(card).to_contain_text("Main Bot verified and saved.")
    expect(card).not_to_contain_text("Also a Storage Bot")
    assert connections(page, server)["main_bot"]["pending_imports"] == 0


def test_a_bot_without_permissions_cannot_be_turned_on(server, desktop):
    _, page = desktop
    server.control(f"/main-bot?token=777777:{'n' * 30}", method="POST")
    login(page, server.url + "/?view=connections")
    card = page.get_by_role("region", name="Main Bot")
    toggle = card.get_by_role("switch", name="Receive files in Telegram")
    toggle.focus()
    page.keyboard.press("Space")  # A bot can always be turned off.
    expect(card.locator(".client-health")).to_have_text("Off")
    expect(toggle).to_be_focused()
    page.keyboard.press("Space")
    expect(card.get_by_role("alert")).to_contain_text("Post Messages and Delete")
    expect(toggle).not_to_be_checked()

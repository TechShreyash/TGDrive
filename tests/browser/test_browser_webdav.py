"""WebDAV app passwords on desktop and phone."""
# ruff: noqa: F811 - shared pytest fixtures use imported names.

import os

import pytest

pytestmark = pytest.mark.e2e
if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium tests", allow_module_level=True)

from tests.support.browser_fixtures import (  # noqa: E402
    ARTIFACTS,
    browser,  # noqa: F401
    expect,
    login,
    server,  # noqa: F401
)
from tests.support.browser_helpers import set_appearance  # noqa: E402


@pytest.mark.parametrize(
    "width,height,theme", [(1536, 695, "dark"), (390, 844, "light")]
)
def test_owner_turns_on_webdav_and_manages_app_passwords(
    server, browser, width, height, theme
):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page = browser.new_page(
        viewport={"width": width, "height": height}, color_scheme=theme
    )
    try:
        login(page, server.url + "/?view=settings&section=webdav")
        set_appearance(page, theme)
        section = page.get_by_role("region", name="WebDAV", exact=True)
        allow = section.get_by_role("switch", name="Allow WebDAV connections")
        expect(allow).not_to_be_checked()
        expect(section.get_by_label("Address", exact=True)).to_have_count(0)
        allow.press("Space")
        expect(section.get_by_label("Address", exact=True)).to_have_value(
            server.url + "/dav/"
        )
        expect(section).to_contain_text("No app passwords yet.")

        create = section.get_by_role("button", name="Create app password", exact=True)
        create.press("Enter")
        expect(section.get_by_role("alert")).to_contain_text("Enter a name")
        name = section.get_by_label("Name", exact=True)
        expect(name).to_be_focused()
        name.fill("Laptop")
        section.get_by_role("switch", name="Read-only").press("Space")
        create.press("Enter")

        dialog = page.get_by_role("dialog", name="Copy your app password", exact=True)
        password = dialog.get_by_label("App password", exact=True).input_value()
        assert len(password) == 32
        page.screenshot(
            path=ARTIFACTS / f"webdav-password-{width}.png", animations="disabled"
        )
        dialog.get_by_role("button", name="Done", exact=True).press("Enter")
        expect(dialog).to_have_count(0)
        rows = section.get_by_role("listitem")
        expect(rows).to_have_count(1)
        expect(rows).to_contain_text("Read-only")
        expect(rows).to_contain_text("Never used")
        assert password not in page.content()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(
            path=ARTIFACTS / f"webdav-settings-{width}.png", animations="disabled"
        )

        revoke = rows.get_by_role("button", name="Revoke Laptop", exact=True)
        revoke.press("Enter")
        confirm = page.get_by_role("dialog", name="Revoke Laptop?", exact=True)
        expect(confirm.get_by_role("button", name="Cancel", exact=True)).to_be_focused()
        confirm.get_by_role("button", name="Revoke", exact=True).press("Enter")
        expect(confirm).to_have_count(0)
        expect(section).to_contain_text("No app passwords yet.")
        page.reload()
        expect(allow).to_be_checked()
        expect(section).to_contain_text("No app passwords yet.")
    finally:
        page.close()

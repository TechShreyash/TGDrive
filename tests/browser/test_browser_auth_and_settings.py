"""Owner login, session recovery, Telegram connection warnings, and settings flows."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    CONTROL,
    PASSWORD,
    Server,
    expect,
    login,
)
from tests.support.browser_helpers import (
    finish_fixture_uploads,
    open_admin,
    row,
    upload,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


@pytest.mark.parametrize("width,height", [(390, 844), (740, 360)])
@pytest.mark.browser_fast
def test_login_failure_returns_to_password_for_correction(
    server, desktop, width, height
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    page.goto(server.url)
    form = page.locator("#login-dialog")
    password = form.get_by_label("Password", exact=True)
    submit = form.get_by_role("button", name="Log in", exact=True)
    expect(submit).to_be_in_viewport(ratio=1)
    held = []
    page.route("**/api/checkPassword", lambda route: held.append(route))
    submit.click()
    assert not held
    password.fill("wrong fixture password")
    submit.click()
    expect(form.get_by_role("button", name="Logging in…")).to_be_disabled()
    password.press("Enter")
    assert len(held) == 1
    held[0].continue_()
    page.unroute("**/api/checkPassword")
    expect(form.get_by_role("alert")).to_have_text("Invalid password")
    expect(password).to_be_focused()
    expect(password).to_have_value("wrong fixture password")
    expect(password).to_have_accessible_description("Invalid password")
    expect(submit).to_be_in_viewport(ratio=1)
    page.screenshot(path=ARTIFACTS / f"login-retry-{width}x{height}.png")
    password.fill(PASSWORD)
    expect(form.get_by_role("alert")).to_have_count(0)
    password.press("Enter")
    expect(form).to_have_count(0)


def test_session_expiry_preserves_server_job_recovery(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    upload(page, ["session-recovery.txt"])
    started = server.wait_started(1)
    response = page.request.post(
        server.url + "/__test__/expire-session", headers=CONTROL
    )
    assert response.ok
    expect(page.locator("#login-dialog")).to_be_visible()
    saved = page.evaluate("JSON.stringify(Object.values(localStorage))")
    assert PASSWORD not in saved
    server.finish(started[0]["id"])
    login(page)
    expect(row(page, "session-recovery.txt")).to_have_attribute(
        "data-status", "completed"
    )
    expect(
        page.get_by_role("button", name="session-recovery.txt", exact=True)
    ).to_be_visible()


def test_settings_backup_status_never_claims_unconfirmed_protection(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    open_admin(page)
    page.get_by_role("link", name="Backups", exact=True).click()
    section = page.get_by_role("region", name="MongoDB catalog", exact=True)
    status = section.get_by_role("status")
    expect(page.locator(".drive-protection")).to_have_count(0)
    expect(status).to_have_text("Saved to MongoDB", timeout=10000)

    def assert_not_protected() -> None:
        expect(status).not_to_have_text("Saved to MongoDB")
        assert "connection-ready" not in (status.get_attribute("class") or "")

    # A confirmed catalog checkpoint cannot protect bytes that are still on
    # the owner's device. Hold an actual receipt PATCH before acknowledgement.
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    held_receipts: list[Any] = []

    def hold_receipt(route: Any) -> None:
        if route.request.method == "PATCH":
            held_receipts.append(route)
        else:
            route.continue_()

    page.route("**/api/v1/uploads/*", hold_receipt)
    try:
        upload(page, ["unfinished-device.txt"])
        deadline = time.monotonic() + 10
        while not held_receipts and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(held_receipts) == 1
        receipt = held_receipts[0].request
        assert receipt.headers["upload-offset"] == "0"
        assert len(receipt.post_data_buffer) == 65536
        offset = page.request.head(receipt.url)
        assert offset.ok and offset.headers["upload-offset"] == "0"
        assert server.control()["started"] == []
        open_admin(page)
        page.get_by_role("link", name="Backups", exact=True).click()
        expect(status).to_have_text("Uploads Still in Progress", timeout=10000)
        assert_not_protected()
        with page.expect_response("**/api/v1/backup") as catalog_backup:
            section.get_by_role("button", name="Back Up Now", exact=True).click()
        assert catalog_backup.value.status == 200
        protected_catalog = catalog_backup.value.json()["recovery"]
        assert (
            protected_catalog["protected_revision"]
            >= (protected_catalog["metadata_revision"])
        )
        expect(status).to_have_text("Uploads Still in Progress", timeout=8000)
        assert_not_protected()
        assert server.control()["started"] == []
        offset = page.request.head(receipt.url)
        assert offset.ok and offset.headers["upload-offset"] == "0"
    finally:
        for route in held_receipts:
            route.continue_()
        page.unroute("**/api/v1/uploads/*", hold_receipt)
    finish_fixture_uploads(page, server, 1)
    server.control("/backup/protected", method="POST")
    expect(status).to_have_text("Saved to MongoDB", timeout=8000)
    baseline_calls = server.control("/backup")["calls"]
    assert baseline_calls == 1

    server.control("/backup/pending", method="POST")
    expect(status).to_have_text("Backing up your latest changes", timeout=8000)
    assert_not_protected()
    server.control("/backup/error", method="POST")
    expect(status).to_have_text("Database Needs Attention", timeout=8000)
    assert_not_protected()
    expect(section.get_by_role("alert")).to_contain_text("Synthetic Telegram")
    # A response claiming 'protected' with an older checkpoint is inconsistent;
    # the owner must never see green confirmation for the newer metadata.
    stale = server.control("/backup/stale", method="POST")["recovery"]
    assert stale["protected_revision"] < stale["metadata_revision"]
    expect(status).to_have_text("Backup Status Unavailable", timeout=8000)
    assert_not_protected()
    server.control("/backup/protected", method="POST")
    expect(status).to_have_text("Saved to MongoDB", timeout=8000)

    def fail_status(route: Any) -> None:
        route.fulfill(
            status=503,
            content_type="application/json",
            body='{"detail":"Synthetic status service unavailable."}',
        )

    page.route("**/api/v1/status", fail_status)
    expect(status).to_have_text("Backup Status Unavailable", timeout=8000)
    assert_not_protected()
    expect(
        section.get_by_role("button", name="Back Up Now", exact=True)
    ).to_be_disabled()
    page.unroute("**/api/v1/status", fail_status)
    expect(status).to_have_text("Saved to MongoDB", timeout=8000)

    server.control("/backup/fail-next", method="POST")
    with page.expect_response("**/api/v1/backup") as failed_backup:
        section.get_by_role("button", name="Back Up Now", exact=True).click()
    assert failed_backup.value.status == 503
    expect(status).to_have_text("Database Needs Attention", timeout=8000)
    assert_not_protected()
    expect(section.get_by_role("alert")).to_contain_text("Backup is not confirmed")
    assert server.control("/backup")["calls"] == baseline_calls + 1

    with page.expect_response("**/api/v1/backup") as confirmed_backup:
        section.get_by_role("button", name="Back Up Now", exact=True).click()
    assert confirmed_backup.value.status == 200
    recovery = confirmed_backup.value.json()["recovery"]
    assert recovery["protected_revision"] >= recovery["metadata_revision"]
    expect(status).to_have_text("Saved to MongoDB", timeout=8000)
    assert server.control("/backup")["calls"] == baseline_calls + 2
    restore = page.get_by_role("region", name="Backups and recovery", exact=True)
    restore.get_by_text("Restore backup", exact=True).click()
    expect(restore.get_by_label("Recovery file (required)", exact=True)).to_be_visible()
    expect(
        restore.get_by_role("button", name="Inspect backup", exact=True)
    ).to_be_disabled()
    # Older database-archive restores were removed with 2.x compatibility.
    expect(page.get_by_text("Database archive (required)")).to_have_count(0)
    page.screenshot(path=ARTIFACTS / "settings-backup-desktop.png", full_page=False)
    page.set_viewport_size({"width": 390, "height": 844})
    expect(status).to_have_text("Saved to MongoDB")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=ARTIFACTS / "settings-backup-mobile.png", full_page=False)


def test_owner_can_pin_a_new_backup_above_that_of_another_installation(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    conflict = {
        "channel": "main",
        "message_id": 77,
        "created_at": "2026-12-27T09:14:00+00:00",
        "files": 1234,
        "readable": True,
        "same_drive": True,
    }
    decided: list[Any] = []

    def status(route: Any) -> None:
        value = route.fetch().json()
        value["recovery"]["pin_conflicts"] = [] if decided else [conflict]
        route.fulfill(json=value)

    def decide(route: Any) -> None:
        decided.append(route.request.post_data_json)
        route.fulfill(json={"recovery": None})

    server.control("/backup/protected", method="POST")
    page.route("**/api/v1/status", status)
    page.route("**/api/v1/backup/use-this-drive", decide)
    open_admin(page)
    page.get_by_role("link", name="Backups", exact=True).click()
    section = page.get_by_role("region", name="MongoDB catalog", exact=True)
    notice = section.get_by_role("alert")
    expect(notice).to_contain_text("a backup of this drive from")
    expect(notice).to_contain_text("with 1,234 files.")
    page.screenshot(path=ARTIFACTS / "settings-pin-conflict-desktop.png")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    choose = section.get_by_role("button", name="Pin My Own Backup", exact=True)
    choose.scroll_into_view_if_needed()
    page.screenshot(path=ARTIFACTS / "settings-pin-conflict-mobile.png")
    choose.click()
    dialog = page.get_by_role("dialog", name="Pin My Own Backup?")
    expect(dialog).to_contain_text("Nothing is deleted in Telegram.")
    page.screenshot(path=ARTIFACTS / "settings-pin-conflict-dialog.png")
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    assert decided == []
    choose.click()
    dialog.get_by_role("button", name="Pin a New Backup", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(choose).to_have_count(0)
    assert decided == [{"message_ids": [77]}]


@pytest.mark.parametrize(
    "codes,client_label",
    [
        (["TELEGRAM_RECONNECTING"], "Reconnecting automatically"),
        (["TELEGRAM_CREDENTIALS_REVOKED"], "Credentials need attention"),
        (["TELEGRAM_CONNECTION_UNAVAILABLE"], "Connection needs attention"),
        (
            ["TELEGRAM_RECONNECTING", "TELEGRAM_CREDENTIALS_REVOKED"],
            "Reconnecting automatically",
        ),
        (["UNKNOWN_ERROR"], "Verified · runtime disconnected"),
    ],
    ids=["reconnecting", "revoked", "unavailable", "mixed", "unknown"],
)
def test_revoked_account_warning_links_to_connections_and_clears(
    server, desktop, codes, client_label
):
    _, page = desktop
    detail = {
        "TELEGRAM_RECONNECTING": (
            "Telegram transport is unavailable; reconnecting automatically."
        ),
        "TELEGRAM_CREDENTIALS_REVOKED": (
            "This storage bot can no longer sign in. Replace its revoked token."
        ),
        "TELEGRAM_CONNECTION_UNAVAILABLE": (
            "Telegram connection requires owner verification."
        ),
        "UNKNOWN_ERROR": "The connection needs owner verification.",
    }[codes[0]]
    issues = [{"code": code, "detail": detail} for code in codes]
    state = {"telegram_ready": False, "telegram_issues": issues}
    page.route("**/api/v1/status", lambda route: route.fulfill(json=state))
    login(page, server.url)
    management = page.request.get(server.url + "/api/v1/settings").json()
    client = management["clients"][0]
    client.update(
        connected=False,
        healthy=False,
        connection_check="passed",
        error_code=codes[0],
        error=detail,
    )
    page.route(
        "**/api/v1/settings",
        lambda route: (
            route.fulfill(json=management)
            if route.request.method == "GET"
            else route.continue_()
        ),
    )
    warning = page.get_by_role("status").filter(has_text=detail)
    expect(warning).to_be_visible()
    heading = (
        "Reconnecting automatically"
        if all(code == "TELEGRAM_RECONNECTING" for code in codes)
        else "A Telegram connection needs attention"
    )
    expect(warning.locator("strong")).to_have_text(heading)
    warning.get_by_role("button", name="Open Connections", exact=True).click()
    expect(
        page.get_by_role("heading", name="Storage Clients", exact=True)
    ).to_be_visible()
    storage = page.get_by_role("region", name="Storage Clients")
    expect(storage.locator(".managed-client-state").first).to_contain_text(client_label)
    expect(page.locator(".restart-required-banner")).to_have_count(0)
    expect(page.locator(".connection-editor")).to_have_count(0)
    state.update(telegram_ready=True, telegram_issues=[])
    expect(warning).not_to_be_visible(timeout=10000)


def test_settings_connection_changes_are_write_only_verified_and_apply_live(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    open_admin(page)
    page.get_by_role("link", name="Connections", exact=True).click()
    section = page.locator(".connection-management")
    storage = section.get_by_role("region", name="Storage Clients")
    initial = page.request.get(server.url + "/api/v1/settings")
    assert initial.ok and initial.json()["revision"] == 0
    assert "api_hash" not in initial.json()
    assert all("credential" not in client for client in initial.json()["clients"])
    expect(section.get_by_role("heading", name="Storage Clients")).to_be_visible()
    expect(storage.locator(".managed-client-info strong").first).to_have_text(
        "TGDrive Test Bot"
    )
    expect(storage.locator(".managed-client-info").first).to_contain_text(
        "@tgdrive_fixture_bot"
    )
    section.get_by_role("button", name="Refresh", exact=True).click()
    expect(storage.locator(".managed-client-state").first).to_contain_text(
        "Token and channel verified"
    )
    expect(storage.locator(".managed-client-info strong").first).to_have_text(
        "TGDrive Test Bot"
    )
    expect(section.get_by_role("heading", name="Telegram API")).to_be_visible()
    expect(section.locator("input")).to_have_count(0)
    expect(section.get_by_role("button", name="Verify and Save")).to_have_count(0)

    def open_form() -> Any:
        section.get_by_role("button", name="Edit API Credentials", exact=True).click()
        form = section.locator("form.connection-editor")
        expect(form.get_by_label("Replace API Hash", exact=True)).to_have_value("")
        return form

    def fill_candidate(form: Any) -> None:
        form.get_by_label("API ID", exact=True).fill("12346")
        form.get_by_label("Replace API Hash", exact=True).fill("b" * 32)

    form = open_form()
    fill_candidate(form)
    held: list[Any] = []
    attempts = 0

    def control_save(route: Any) -> None:
        nonlocal attempts
        if route.request.method != "PATCH":
            route.continue_()
            return
        attempts += 1
        if attempts == 1:
            held.append(route)
        elif attempts == 2:
            route.fulfill(
                status=409,
                json={
                    "detail": "Synthetic concurrent settings change",
                    "code": "SETTINGS_CONFLICT",
                },
            )
        else:
            route.continue_()

    page.route("**/api/v1/settings", control_save)
    form.get_by_role("button", name="Verify and Save", exact=True).click()
    expect(form.get_by_role("status")).to_contain_text(
        "Checking accounts and channel access."
    )
    expect(form.get_by_label("API ID", exact=True)).to_be_disabled()
    deadline = time.monotonic() + 5
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(25)
    assert len(held) == 1
    held[0].fulfill(
        status=503,
        json={
            "detail": "Synthetic channel access could not be verified",
            "code": "SETTINGS_PREFLIGHT_FAILED",
        },
    )
    expect(form.get_by_role("alert")).to_contain_text("could not be verified")
    expect(form.get_by_label("Replace API Hash", exact=True)).to_have_value("b" * 32)
    assert page.request.get(server.url + "/api/v1/settings").json()["revision"] == 0
    form.get_by_role("button", name="Verify and Save", exact=True).click()
    expect(section.locator("form.connection-editor")).to_have_count(0)
    expect(section.get_by_role("alert")).to_contain_text("changed elsewhere")
    form = open_form()
    fill_candidate(form)
    form.get_by_role("button", name="Verify and Save", exact=True).click()
    expect(section.locator("form.connection-editor")).to_have_count(0)
    expect(
        section.get_by_text("Connection verified and saved.", exact=True)
    ).to_be_visible()
    expect(page.locator(".restart-required-banner")).to_have_count(0)

    # Per-client editing remains inline and retains omitted secrets.
    section.get_by_role("button", name="Manage TGDrive Test Bot", exact=True).click()
    form = section.locator("form.connection-editor")
    expect(form.get_by_label("Replace Bot Token", exact=True)).to_have_value("")
    form.get_by_role("button", name="Remove Client", exact=True).click()
    expect(form.locator(".client-removal")).to_be_visible()
    form.get_by_role("button", name="Undo Removal", exact=True).click()
    expect(form.locator(".client-removal")).to_have_count(0)
    form.get_by_label("Replace Bot Token", exact=True).fill("123456:" + "y" * 30)
    form.get_by_role("button", name="Verify and Save", exact=True).click()
    expect(section.locator("form.connection-editor")).to_have_count(0)
    section.get_by_role("button", name="Add Storage Bot", exact=True).click()
    form = section.locator("form.connection-editor")
    token = form.get_by_label("Bot Token", exact=True)
    expect(token).to_be_focused()
    expect(form.locator("input")).to_have_count(1)
    expect(token).to_have_attribute("type", "password")
    token.fill("987654:" + "z" * 30)
    form.get_by_role("button", name="Verify and Save", exact=True).click()
    expect(section.locator("form.connection-editor")).to_have_count(0)
    pending = page.request.get(server.url + "/api/v1/settings")
    assert pending.ok
    body = pending.json()
    assert body["revision"] == 3
    assert "restart_required" not in body and "application_mode" not in body
    assert body["active_clients"][0]["connected"] is True
    added = next(
        client
        for client in body["clients"]
        if client["username"] == "fixture_archive_bot"
    )
    assert added["display_name"] == "Fixture Archive Bot"
    assert added["enabled"] is True
    assert "api_hash" not in body
    serialized = json.dumps(body)
    for secret in ("b" * 32, "123456:" + "y" * 30, "987654:" + "z" * 30):
        assert secret not in serialized
        assert secret not in section.inner_text()
    extra = section.locator(".managed-client-list > li").filter(
        has_text="Fixture Archive Bot"
    )
    expect(extra).to_contain_text("@fixture_archive_bot")
    expect(extra).to_contain_text("Not connected")
    expect(extra.locator(".is-connected")).to_have_count(0)
    section.get_by_role("button", name="Manage Fixture Archive Bot", exact=True).click()
    form = section.locator("form.connection-editor")
    expect(form.get_by_label("Replace Bot Token", exact=True)).to_have_value("")
    form.get_by_role("button", name="Done", exact=True).click()
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    # Saved connections apply live, so file changes are never paused.
    expect(page.locator("#new-button")).to_be_enabled()
    page.reload()
    expect(page.locator(".restart-required-banner")).to_have_count(0)
    expect(page.locator("#new-button")).to_be_enabled()
    open_admin(page)
    page.get_by_role("link", name="Connections", exact=True).click()
    page.set_viewport_size({"width": 320, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(
        path=ARTIFACTS / "settings-saved-pending-mobile.png", full_page=False
    )


def test_settings_guided_premium_login_cancel_code_and_two_step(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    open_admin(page)
    page.get_by_role("link", name="Connections", exact=True).click()
    section = page.locator(".connection-management")
    section.get_by_role("button", name="Connect Premium Account", exact=True).click()
    premium = section.get_by_role("form", name="Connect a Premium Account", exact=True)
    premium.get_by_label("Phone Number", exact=True).fill("+441234567801")
    premium.get_by_role("button", name="Send Login Code", exact=True).click()
    expect(premium.get_by_label("Telegram Login Code", exact=True)).to_be_focused()
    with page.expect_response(
        lambda response: (
            response.request.method == "DELETE" and "/premium-login/" in response.url
        )
    ) as cancelled:
        premium.get_by_role("button", name="Cancel Connection", exact=True).click()
    assert cancelled.value.status == 200
    expect(section.locator(".premium-connection")).to_have_count(0)
    section.get_by_role("button", name="Connect Premium Account", exact=True).click()
    premium = section.get_by_role("form", name="Connect a Premium Account", exact=True)
    premium.get_by_label("Account Name", exact=True).fill("My verified Premium")
    premium.get_by_label("Phone Number", exact=True).fill("+441234567802")
    premium.get_by_role("button", name="Send Login Code", exact=True).click()
    code = premium.get_by_label("Telegram Login Code", exact=True)
    expect(code).to_be_focused()
    code.fill("00000")
    premium.get_by_role("button", name="Verify Code", exact=True).click()
    expect(premium.get_by_role("alert")).to_have_text(
        "That code is incorrect. Try again."
    )
    expect(code).to_have_value("")
    expect(code).to_be_focused()
    page.keyboard.type("12345")
    premium.get_by_role("button", name="Verify Code", exact=True).click()
    password = premium.get_by_label("Telegram Two-Step Password", exact=True)
    expect(password).to_be_focused()
    expect(password).to_have_attribute("type", "password")
    password.fill("synthetic-two-step-password")
    premium.get_by_role("button", name="Connect Account", exact=True).click()
    expect(section.locator(".premium-connection")).to_have_count(0)
    expect(
        section.get_by_text("Premium account verified and saved.", exact=True)
    ).to_be_visible()
    account = section.locator(".managed-client-list > li").filter(
        has_text="My verified Premium"
    )
    expect(account).to_contain_text("Not connected")
    expect(account).not_to_contain_text("Premium is not active")
    assert page.locator("input[type=password]").count() == 0
    snapshot = page.request.get(server.url + "/api/v1/settings").json()
    assert "restart_required" not in snapshot
    assert "synthetic-premium-session-for-browser-tests" not in json.dumps(snapshot)
    assert not any("credential" in client for client in snapshot["clients"])

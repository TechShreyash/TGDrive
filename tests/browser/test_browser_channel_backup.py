"""Owner backup UX uses the real routes with an offline replica service."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium checks", allow_module_level=True)

from tests.support import browser_fixtures as fixtures
from tests.support.browser_fixtures import ARTIFACTS, CONTROL, expect, login
from tests.support.browser_helpers import open_admin

browser, desktop, server = fixtures.browser, fixtures.desktop, fixtures.server
pytestmark = pytest.mark.e2e
BOT = "222222222:" + "a" * 35
MAIN_BOT = "333333333:" + "b" * 35
BACKUP_CHANNEL = "-1003333333333"
NEW_MAIN_CHANNEL = "-1004444444444"
KEY = "c" * 64


@pytest.fixture(autouse=True)
def keep_console_errors(desktop, request):
    _, page = desktop
    errors = []
    expected_http_errors = set()

    def collect(message):
        if message.type == "error":
            text = message.text
            if (
                message.location["url"] in expected_http_errors
                and text.startswith("Failed to load resource:")
                and "422" in text
            ):
                return
            for secret in (BOT, MAIN_BOT, KEY):
                text = text.replace(secret, "<redacted>")
            errors.append(text)

    page.on("console", collect)
    yield expected_http_errors
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / (request.node.name + "-console.json")).write_text(json.dumps(errors))
    assert errors == []


def open_storage(page):
    open_admin(page)
    page.get_by_role("link", name="Backups", exact=True).click()
    section = page.get_by_role("region", name="Backups and recovery", exact=True)
    expect(section).to_be_visible()
    return section


def scenario(page, server, name):
    response = page.request.post(
        server.url + "/__test__/replica/" + name, headers=CONTROL
    )
    assert response.ok
    page.get_by_role("button", name="Refresh channel backup status", exact=True).click()


def capture(page, name):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=ARTIFACTS / name, animations="disabled")


@pytest.mark.parametrize("backup_error", [None, "Telegram pin could not be verified"])
def test_database_protection_does_not_claim_a_telegram_backup(
    server, desktop, backup_error
):
    _, page = desktop
    page.route(
        "**/api/v1/status",
        lambda route: route.fulfill(
            json={
                "telegram_ready": True,
                "admission_paused": False,
                "recovery": {
                    "state": "protected",
                    "metadata_revision": 5,
                    "protected_revision": 5,
                    "last_success_at": None,
                    "backup_error": backup_error,
                },
            }
        ),
    )
    login(page, server.url)
    open_storage(page)
    database = page.get_by_role("region", name="MongoDB catalog", exact=True)
    expect(database.get_by_role("status")).to_have_text("Saved to MongoDB")
    expect(database).to_contain_text(
        "Last Confirmed Telegram Backup: Not confirmed yet"
    )
    expect(database).not_to_contain_text("Scheduled Automatically")
    if backup_error:
        expect(database.get_by_role("alert")).to_have_text(backup_error)
    expect(page.locator(".start-new-drive")).to_have_count(0)
    expect(
        page.get_by_role("region", name="TGDrive library", exact=True)
    ).to_have_count(0)
    for heading in ["Temporary upload storage", "Current Transfers"]:
        expect(page.get_by_role("heading", name=heading, exact=True)).to_have_count(0)


@pytest.mark.parametrize("download_available", [False, True])
def test_unverified_discovery_preserves_local_backup_access(
    server, desktop, download_available
):
    _, page = desktop
    verified = False
    response = page.request.post(
        server.url + "/__test__/replica/protected", headers=CONTROL
    )
    assert response.ok

    def status(route):
        route.fulfill(
            json={
                "telegram_ready": True,
                "backup": [{"status": "confirmed" if verified else "unverified"}],
                "recovery": {
                    "state": "protected",
                    "metadata_revision": 5,
                    "protected_revision": 5,
                    "last_success_at": "2026-11-01T08:00:00Z" if verified else None,
                    "backup_error": None
                    if verified
                    else "The recovery pin could not be checked",
                },
            }
        )

    def replica(route):
        response = route.fetch()
        payload = response.json()
        payload["backup_file_available"] = download_available
        route.fulfill(response=response, json=payload)

    page.route("**/api/v1/status", status)
    page.route("**/api/v1/replica", replica)
    login(page, server.url)
    section = open_storage(page)
    database = page.get_by_role("region", name="MongoDB catalog", exact=True)
    expect(database).to_contain_text("Backup discovery unverified")
    expect(database).to_contain_text("does not establish that the archive is corrupt")
    expect(database).to_contain_text("Not confirmed yet")
    expect(
        database.get_by_role("button", name="Back Up Now", exact=True)
    ).to_be_enabled()
    if download_available:
        with page.expect_download() as download:
            section.get_by_role("link", name="Download backup", exact=True).click()
        assert (
            Path(download.value.path()).read_bytes()
            == b"synthetic encrypted recovery file"
        )
    else:
        expect(
            section.get_by_role("button", name="Download backup", exact=True)
        ).to_be_disabled()
        expect(section).not_to_contain_text("after the first backup is confirmed")
    verified = True
    page.get_by_role("button", name="Check Again", exact=True).click()
    expect(database).not_to_contain_text("Backup discovery unverified")
    expect(database.locator(".backup-confirmation-date")).not_to_contain_text(
        "Not confirmed yet"
    )


@pytest.mark.parametrize(
    "width,height,theme",
    [(1536, 695, "dark"), (820, 1180, "dark"), (390, 844, "light")],
)
def test_standalone_backup_shows_confirmation_during_retry(
    server, desktop, width, height, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
    pending = True

    def status(route):
        route.fulfill(
            json={
                "telegram_ready": True,
                "backup": [{"status": "pending" if pending else "confirmed"}],
                "recovery": {
                    "state": "protected",
                    "metadata_revision": 5,
                    "protected_revision": 5,
                    "last_success_at": "2026-11-01T08:00:00Z",
                    "standalone_backup": {
                        "last_trigger": "manual" if pending else "scheduled",
                        "next_eligible_at": None if pending else 4102444800,
                        "retry_pending": pending,
                        "retry_after": 4102441200 if pending else None,
                    },
                },
            }
        )

    page.route("**/api/v1/status", status)
    login(page, server.url)
    open_storage(page)
    database = page.get_by_role("region", name="MongoDB catalog", exact=True)
    expect(database).to_contain_text("Started by Back Up Now")
    expect(database).not_to_contain_text("Not confirmed yet")
    expect(database).to_contain_text("Retry pending")
    expect(database).to_contain_text("Retry after")
    expect(database).not_to_contain_text("Next scheduled backup")
    capture(page, f"backup-retry-{width}.png")
    pending = False
    database.get_by_role("button", name="Check Again", exact=True).click()
    expect(database).to_contain_text("Started on schedule")
    expect(database).to_contain_text("Next scheduled backup")
    expect(database).not_to_contain_text("Retry pending")
    capture(page, f"backup-schedule-{width}.png")


@pytest.mark.parametrize(
    "width,theme", [(1440, "light"), (390, "dark"), (320, "light")]
)
def test_channel_backup_setup_progress_pause_errors_and_private_exports(
    server, desktop, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 900 if width > 720 else 844})
    page.add_init_script("localStorage.setItem('tgdrive.appearance','" + theme + "')")
    login(page, server.url)
    section = open_storage(page)
    database = page.get_by_role("region", name="MongoDB catalog", exact=True)
    expect(database).to_be_visible()
    expect(
        database.get_by_role("button", name="Back Up Now", exact=True)
    ).to_be_enabled()
    section.get_by_role("button", name="Set up backup channel", exact=True).click()
    setup = section.locator("form").filter(
        has=page.get_by_role("button", name="Verify and start backup", exact=True)
    )
    setup.get_by_label("Backup channel ID", exact=True).fill(BACKUP_CHANNEL)
    setup.get_by_label("Backup bot token", exact=True).fill(BOT)
    submit = section.get_by_role("button", name="Verify and start backup", exact=True)
    expect(submit).to_be_disabled()
    section.get_by_role(
        "checkbox", name="I created the backup channel", exact=False
    ).check()
    capture(page, f"channel-backup-setup-{theme}-{width}.png")
    submit.click()
    expect(section.locator(".channel-backup-phase")).to_contain_text(
        "Copying to the backup channel"
    )
    expect(
        section.get_by_role("progressbar", name="Channel copy progress", exact=True)
    ).to_have_attribute("value", str(1024**2))
    expect(section.get_by_text("Project archive.zip", exact=True)).to_be_visible()
    expect(setup.get_by_label("Backup bot token", exact=True)).to_have_count(0)
    expect(
        section.get_by_role("heading", name="Backups and recovery", exact=True)
    ).to_be_focused()
    section.scroll_into_view_if_needed()
    capture(page, f"channel-backup-progress-{theme}-{width}.png")
    section.get_by_role("button", name="Pause", exact=True).click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("Paused")
    section.get_by_role("button", name="Resume", exact=True).click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("Copying")
    scenario(page, server, "error")
    expect(section.get_by_role("alert")).to_contain_text("Backup bot cannot read")
    expect(
        section.get_by_text(
            "Restore the bot's administrator permissions, then retry.", exact=True
        )
    ).to_be_visible()
    expect(section.locator(".channel-backup-feedback")).not_to_contain_text("0")
    section.get_by_role("alert").scroll_into_view_if_needed()
    capture(page, f"channel-backup-error-{theme}-{width}.png")
    section.get_by_role("button", name="Retry", exact=True).click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("Copying")
    scenario(page, server, "waiting")
    expect(section.locator(".channel-backup-phase")).to_contain_text("Waiting to retry")
    expect(section.get_by_text("Next retry:", exact=False)).to_contain_text("2026")
    section.locator(".channel-backup-phase").scroll_into_view_if_needed()
    capture(page, f"channel-backup-waiting-{theme}-{width}.png")
    scenario(page, server, "waiting-mongodb")
    expect(section.locator(".channel-backup-phase")).to_contain_text("Waiting to retry")
    expect(section.get_by_role("alert")).to_contain_text(
        "The backup database is temporarily unavailable."
    )
    expect(section.get_by_text("Next retry:", exact=False)).to_contain_text("2026")
    scenario(page, server, "protected")
    expect(section.locator(".channel-backup-phase")).to_contain_text("Backup confirmed")
    expect(section.locator(".channel-backup-confirmation")).to_contain_text(
        "catalog revision 9"
    )
    with page.expect_download() as backup_download:
        section.get_by_role("link", name="Download backup", exact=True).click()
    assert backup_download.value.suggested_filename == "tgdrive-backup.tgdb"
    assert (
        Path(backup_download.value.path()).read_bytes()
        == b"synthetic encrypted recovery file"
    )
    # Backups open with ENCRYPTION_KEY; there is no separate key to save.
    expect(section.get_by_role("link", name="Save recovery key")).to_have_count(0)
    scenario(page, server, "many-events")
    section.locator("summary").filter(has_text="Activity and report").click()
    expect(section.locator(".channel-backup-report li")).to_have_count(30)
    with page.expect_download() as report_download:
        section.get_by_role("link", name="Download report", exact=True).click()
    report = Path(report_download.value.path()).read_text()
    assert BOT not in report and KEY not in report and MAIN_BOT not in report
    assert "bot_token" not in report and "credentials" not in report
    section.locator("summary").filter(has_text="Backup settings").click()
    section.get_by_role("button", name="Disable automatic backup", exact=True).click()
    section.get_by_role("button", name="Confirm disable", exact=True).click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("not enabled")
    section.get_by_role("button", name="Enable backup", exact=True).click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("Copying")


@pytest.mark.parametrize(
    "width,retry_at", [(390, 0), (1536, 4_102_444_800)], ids=["390", "1536"]
)
def test_unconfirmed_telegram_backup_explains_how_to_check_again(
    server, desktop, width, retry_at
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    assert page.request.post(
        server.url + "/__test__/replica/recovery-only", headers=CONTROL
    ).ok

    def unconfirmed(route):
        response = route.fetch()
        status = response.json()
        status.update(
            backup_discovery_unconfirmed=True,
            phase="waiting" if retry_at else "error",
            total_files=0,
            total_parts=0,
            total_bytes=0,
            error={"code": "REPLICA_UNAVAILABLE", "retry_at": retry_at},
        )
        route.fulfill(response=response, json=status)

    page.route("**/api/v1/replica", unconfirmed)
    login(page, server.url)
    section = page.get_by_role("region", name="Recover your drive", exact=True)
    expect(
        section.get_by_text("Telegram backup not confirmed", exact=True)
    ).to_be_visible()
    if retry_at:
        expect(
            section.get_by_text(re.compile(r"TGDrive checks again at .+\. You can"))
        ).to_be_visible()
    else:
        expect(
            section.get_by_text("restart TGDrive to check again", exact=False)
        ).to_be_visible()
    expect(section.get_by_label("Recovery file (required)", exact=True)).to_be_enabled()
    expect(section.get_by_role("progressbar")).to_have_count(0)
    expect(
        section.get_by_role("button", name="Pause recovery", exact=True)
    ).to_have_count(0)
    expect(
        section.get_by_role("button", name="Restore drive", exact=True)
    ).to_have_count(0)
    capture(page, f"recovery-unconfirmed-{width}.png")


def test_a_found_backup_offers_a_restore_and_nothing_to_resume(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 1440, "height": 760})
    assert page.request.post(
        server.url + "/__test__/replica/recovery-only", headers=CONTROL
    ).ok

    def found(route):
        response = route.fetch()
        status = response.json()
        status.update(
            phase="paused",
            error=None,
            recovery_started=False,
            recovery_candidate={
                "revision": 1284,
                "files": 2316,
                "bytes": 418 * 1024**3,
                "channel": status["source_channel"],
                "complete": False,
                "has_database": True,
                "source_is_backup": False,
                "discovered": True,
                "created_at": "2026-12-28T09:24:11+00:00",
            },
        )
        route.fulfill(response=response, json=status)

    page.route("**/api/v1/replica", found)
    login(page, server.url)
    section = page.get_by_role("region", name="Recover your drive", exact=True)
    expect(section.locator(".channel-backup-phase")).to_have_text("No recovery started")
    expect(
        section.get_by_role("button", name="Restore drive", exact=True)
    ).to_be_enabled()
    expect(
        section.get_by_role("button", name="Resume recovery", exact=True)
    ).to_have_count(0)
    capture(page, "storage-recovery.png")


@pytest.mark.parametrize(
    "catalog_only,width,theme", [(False, 320, "light"), (True, 390, "dark")]
)
@pytest.mark.browser_fast
def test_recovery_only_inspection_confirmation_resume_and_activation(
    server, desktop, catalog_only, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    page.add_init_script("localStorage.setItem('tgdrive.appearance','" + theme + "')")
    response = page.request.post(
        server.url + "/__test__/replica/recovery-only", headers=CONTROL
    )
    assert response.ok
    if not catalog_only:
        response = page.request.post(
            server.url + "/__test__/replica/main-unavailable", headers=CONTROL
        )
        assert response.ok
    login(page, server.url)
    expect(
        page.get_by_role("heading", name="Storage recovery", exact=True)
    ).to_be_visible()
    expect(page.locator(".file-browser")).to_have_count(0)
    section = page.get_by_role("region", name="Recover your drive", exact=True)
    capture(page, f"channel-recovery-initial-{theme}-{width}.png")
    section.get_by_label("Recovery file (required)", exact=True).set_input_files(
        {
            "name": "tgdrive-backup.tgdb",
            "mimeType": "application/octet-stream",
            "buffer": b"synthetic encrypted recovery file",
        }
    )
    section.get_by_role("button", name="Inspect backup", exact=True).click()
    expect(
        section.get_by_role("heading", name="Recovery copy found", exact=True)
    ).to_be_visible()
    expect(
        section.get_by_role("heading", name="Recovery copy found", exact=True)
    ).to_be_focused()
    database_only = section.get_by_role(
        "checkbox",
        name="Restore the database only on this surviving channel",
        exact=True,
    )
    if catalog_only:
        expect(database_only).to_be_checked()
    else:
        expect(database_only).not_to_be_checked()
    # The candidate and credentials are server-side; a page reload resumes the review.
    page.reload()
    expect(
        section.get_by_role("heading", name="Recovery copy found", exact=True)
    ).to_be_visible()
    target = "-1001234567890" if catalog_only else NEW_MAIN_CHANNEL
    if catalog_only:
        expect(database_only).to_be_checked()
        expect(
            section.get_by_label("Replacement Storage Bot token (optional)", exact=True)
        ).to_be_empty()
    else:
        section.get_by_label("New main channel ID", exact=True).fill(target)
        section.get_by_label("New Storage Bot token", exact=True).fill(MAIN_BOT)
    confirmation = (
        section.locator("label").filter(has_text="to confirm").locator("input")
    )
    copy = section.get_by_role(
        "button",
        name="Verify and prepare database restore"
        if catalog_only
        else "Copy to new main channel",
        exact=True,
    )
    confirmation.fill("-1001111111111")
    expect(copy).to_be_disabled()
    confirmation.fill(target)
    expect(copy).to_be_enabled()
    capture(page, f"channel-recovery-review-{theme}-{width}.png")
    copy.click()
    expect(section.locator(".channel-backup-phase")).to_contain_text(
        "Preparing the recovered drive"
    )
    section.get_by_role("button", name="Pause recovery", exact=True).click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("Paused")
    section.get_by_role("button", name="Resume recovery", exact=True).click()
    # Advance the synthetic transport only after the UI requested a confirmed target.
    scenario(page, server, "recovery-ready")
    expect(
        section.get_by_role("heading", name="Recovered drive verified", exact=True)
    ).to_be_visible()
    activate = section.get_by_role(
        "button", name="Activate recovered drive", exact=True
    )
    expect(activate).to_be_disabled()
    section.get_by_label(
        "Type " + target + " to activate this recovered drive", exact=True
    ).fill(target)
    activate.click()
    expect(section.locator(".channel-backup-phase")).to_contain_text("Restart required")
    expect(
        section.get_by_text("The recovered drive is saved.", exact=False)
    ).to_be_visible()
    state = page.request.get(server.url + "/__test__/replica", headers=CONTROL).json()
    recovery = next(item for item in state["events"] if item["action"] == "recover")
    assert (
        recovery["channel"] == int(target) and recovery["catalog_only"] is catalog_only
    )
    assert state["events"][-1]["action"] == "activate"
    assert any(item["action"] == "inspect_file" for item in state["events"])
    assert not page.evaluate(
        "Object.values(localStorage).some(value => value.includes('"
        + BOT
        + "') || value.includes('"
        + KEY
        + "'))"
    )
    capture(page, f"channel-recovery-activated-{theme}-{width}.png")


@pytest.mark.parametrize("width,theme", [(1536, "light"), (390, "dark")])
def test_invalid_recovery_replacement_keeps_previous_option(
    server, desktop, keep_console_errors, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844 if width < 700 else 695})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance', '{theme}')")
    assert page.request.post(
        server.url + "/__test__/replica/recovery-only", headers=CONTROL
    ).ok
    login(page, server.url)
    section = page.get_by_role("region", name="Recover your drive", exact=True)
    file_input = section.get_by_label("Recovery file (required)", exact=True)
    inspect = section.get_by_role("button", name="Inspect backup", exact=True)
    file_input.set_input_files(
        {
            "name": "saved-backup.tgdb",
            "mimeType": "application/octet-stream",
            "buffer": b"synthetic encrypted recovery file",
        }
    )
    inspect.click()
    candidate = section.get_by_role("heading", name="Recovery copy found", exact=True)
    expect(candidate).to_be_visible()
    expect(section.get_by_text("-1001234567890", exact=True)).to_be_visible()
    expect(section.get_by_text("7", exact=True)).to_be_visible()

    import_url = server.url + "/api/v1/replica/import"
    keep_console_errors.add(import_url)
    file_input.set_input_files(
        {
            "name": "invalid-replacement.tgdb",
            "mimeType": "application/octet-stream",
            "buffer": b"invalid recovery file",
        }
    )
    with page.expect_response(import_url) as rejected:
        inspect.click()
    assert rejected.value.status == 422
    alert = section.get_by_role("alert")
    expect(alert).to_contain_text(
        "Recovery key or file validation failed; nothing changed. "
        "Still showing the previously inspected option for revision 7 "
        "on channel -1001234567890."
    )
    expect(candidate).to_be_visible()
    expect(section.get_by_text("-1001234567890", exact=True)).to_be_visible()
    expect(
        section.get_by_role("button", name="Verify and prepare database restore")
    ).to_be_disabled()
    expect(
        section.get_by_role("button", name="Activate recovered drive", exact=True)
    ).to_have_count(0)
    capture(page, f"recovery-rejected-replacement-{theme}-{width}.png")


def test_file_import_validates_and_accepts_replacement_access(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 390, "height": 844})
    login(page, server.url)
    section = open_storage(page)
    section.get_by_text("Restore backup", exact=True).click()
    file_input = section.get_by_label("Recovery file (required)", exact=True)
    inspect = section.get_by_role("button", name="Inspect backup", exact=True)
    expect(inspect).to_be_disabled()
    file_input.set_input_files(
        {"name": "wrong.txt", "mimeType": "text/plain", "buffer": b"x"}
    )
    inspect.click()
    expect(section.get_by_role("alert")).to_contain_text("encrypted .tgdb")
    state = page.request.get(server.url + "/__test__/replica", headers=CONTROL).json()
    assert not state["events"]
    response = page.request.post(
        server.url + "/__test__/replica/access-revoked", headers=CONTROL
    )
    assert response.ok
    file_input.set_input_files(
        {
            "name": "tgdrive-backup.tgdb",
            "mimeType": "application/octet-stream",
            "buffer": b"synthetic encrypted recovery file",
        }
    )
    state = page.request.get(server.url + "/__test__/replica", headers=CONTROL).json()
    assert not state["events"]
    response = page.request.post(
        server.url + "/__test__/replica/access-revoked", headers=CONTROL
    )
    assert response.ok
    section.get_by_text("Channel access changed?", exact=True).click()
    section.get_by_label("Surviving channel ID (optional)", exact=True).fill(
        BACKUP_CHANNEL
    )
    token_input = section.get_by_label("Replacement bot token (optional)", exact=True)
    token_input.fill(BOT)
    inspect.click()
    expect(
        section.get_by_role("heading", name="Recovery copy found", exact=True)
    ).to_be_focused()
    expect(token_input).to_have_value("")
    expect(
        section.get_by_role(
            "checkbox",
            name="Restore the database only on this surviving channel",
            exact=True,
        )
    ).not_to_be_checked()
    state = page.request.get(server.url + "/__test__/replica", headers=CONTROL).json()
    assert state["events"][-1] == {
        "action": "inspect_file",
        "channel": int(BACKUP_CHANNEL),
        "replacement_access": True,
    }
    assert not page.evaluate(
        "Object.values(localStorage).some(value => value.includes('"
        + BOT
        + "') || value.includes('"
        + KEY
        + "'))"
    )
    capture(page, "recovery-file-replacement-access-390.png")


def test_demo_file_restore_is_disabled_without_disabling_private_backup_exports(
    server, desktop
):
    _, page = desktop
    page.set_viewport_size({"width": 390, "height": 844})
    for name in ("protected", "file-restore-disabled"):
        response = page.request.post(
            server.url + "/__test__/replica/" + name, headers=CONTROL
        )
        assert response.ok
    login(page, server.url)
    section = open_storage(page)
    section.get_by_text("Restore backup", exact=True).click()
    expect(
        section.get_by_text(
            "Only the owner of this demo can restore a recovery file.", exact=False
        )
    ).to_be_visible()
    expect(
        section.get_by_label("Recovery file (required)", exact=True)
    ).to_be_disabled()
    expect(
        section.get_by_role("button", name="Inspect backup", exact=True)
    ).to_be_disabled()
    section.get_by_text("Channel access changed?", exact=True).click()
    expect(
        section.get_by_label("Surviving channel ID (optional)", exact=True)
    ).to_be_disabled()
    expect(
        section.get_by_label("Replacement bot token (optional)", exact=True)
    ).to_be_disabled()
    expect(
        page.get_by_role("region", name="MongoDB catalog", exact=True).get_by_role(
            "button", name="Back Up Now", exact=True
        )
    ).to_be_enabled()
    expect(section.get_by_role("link", name="Save recovery key")).to_have_count(0)
    with page.expect_download() as saved_file:
        section.get_by_role("link", name="Download backup", exact=True).click()
    assert (
        Path(saved_file.value.path()).read_bytes()
        == b"synthetic encrypted recovery file"
    )
    state = page.request.get(server.url + "/__test__/replica", headers=CONTROL).json()
    assert not any(item["action"] == "inspect_file" for item in state["events"])
    capture(page, "recovery-file-demo-disabled-390.png")


def test_enabled_backup_refreshes_idle_lag_without_manual_reload(server, desktop):
    _, page = desktop
    page.clock.install()
    login(page, server.url)
    response = page.request.post(
        server.url + "/api/v1/replica/configure",
        data={
            "channel_id": int(BACKUP_CHANNEL),
            "bot_token": BOT,
            "independent_accounts": True,
        },
    )
    assert response.ok
    response = page.request.post(
        server.url + "/__test__/replica/protected", headers=CONTROL
    )
    assert response.ok
    section = open_storage(page)
    expect(section.locator(".channel-backup-phase")).to_contain_text("Backup confirmed")
    response = page.request.post(
        server.url + "/__test__/replica/lagging", headers=CONTROL
    )
    assert response.ok
    page.clock.fast_forward(15001)
    expect(section.locator(".channel-backup-confirmation")).to_contain_text(
        "Catalog revision 10 is waiting to be protected"
    )
    expect(section.locator(".channel-backup-phase")).to_contain_text("Ready to sync")


@pytest.mark.browser_fast
def test_slow_backup_poll_updates_progress_before_starting_the_next_request(
    server, desktop
):
    _, page = desktop
    page.clock.install()
    login(page, server.url)
    response = page.request.post(
        server.url + "/api/v1/replica/configure",
        data={
            "channel_id": int(BACKUP_CHANNEL),
            "bot_token": BOT,
            "independent_accounts": True,
        },
    )
    assert response.ok
    section = open_storage(page)
    progress = section.get_by_role(
        "progressbar", name="Channel copy progress", exact=True
    )
    expect(progress).to_have_attribute("value", str(1024**2))
    held = []
    requests = []
    payload = page.request.get(server.url + "/api/v1/replica").json()
    payload["done_bytes"] = 2 * 1024**2

    def delay_status(route):
        requests.append(route.request)
        if len(requests) == 1:
            held.append(route)
        else:
            route.fulfill(json=payload)

    page.route("**/api/v1/replica", delay_status)
    try:
        with page.expect_request("**/api/v1/replica"):
            page.clock.fast_forward(5001)
        # Deliver this response later than the five-second active polling interval.
        # An interval timer would start a second request and discard this progress.
        page.clock.fast_forward(6001)
        assert len(requests) == 1
        held.pop().fulfill(json=payload)
        expect(progress).to_have_attribute("value", str(2 * 1024**2))
        with page.expect_response("**/api/v1/replica"):
            page.clock.fast_forward(5001)
        assert len(requests) == 2
    finally:
        for route in held:
            route.fulfill(json=payload)
        page.unroute("**/api/v1/replica", delay_status)


@pytest.mark.parametrize(
    "phase,has_prior",
    [
        ("protected", True),
        ("syncing", True),
        ("waiting", True),
        ("error", True),
        ("syncing", False),
    ],
)
def test_independent_backup_scopes_standalone_history(
    server, desktop, phase, has_prior
):
    _, page = desktop
    problem = (
        {"code": "PROVIDER_WAIT", "detail": "The backup provider is unavailable"}
        if phase == "error"
        else {"code": "REPLICA_FLOOD_WAIT", "retry_at": time.time() + 3600}
        if phase == "waiting"
        else None
    )
    newest = "2026-11-11T08:00:00Z" if has_prior else "2026-11-03T08:00:00Z"
    page.route(
        "**/api/v1/status",
        lambda route: route.fulfill(
            json={
                "telegram_ready": True,
                "admission_paused": False,
                "backup": [{"status": "unverified"}],
                "recovery": {
                    "state": "protected",
                    "metadata_revision": 84,
                    "protected_revision": 84,
                    "last_success_at": newest,
                    "summary": {
                        "restore_point_at": newest,
                        "restore_point_revision": 84,
                        "unprotected_changes": 0,
                    },
                    "independent_backup": {
                        "enabled": True,
                        "phase": phase,
                        "protected_revision": (84 if phase == "protected" else 83)
                        if has_prior
                        else 0,
                        "last_success_at": "2026-11-11T08:00:00Z"
                        if has_prior
                        else None,
                        "error": problem,
                    },
                },
            }
        ),
    )
    login(page, server.url + "/?view=storage")
    database = page.get_by_role("region", name="MongoDB catalog", exact=True)
    expect(database).to_contain_text("Saved to MongoDB")
    expect(
        database.get_by_text("Backup discovery unverified", exact=True)
    ).not_to_be_visible()
    # The main channel's backup counts before the backup channel has its first.
    expect(database.locator(".backup-confirmation-date strong")).to_contain_text(
        "Nov 11, 2026" if has_prior else "Nov 3, 2026"
    )
    if phase != "protected":
        expect(database).to_contain_text(
            "Saved in the main channel. "
            + (
                "The backup channel needs attention."
                if phase == "error"
                else "Files are being copied"
                if phase == "syncing"
                else "The backup channel waits until "
            )
        )
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=ARTIFACTS / f"backup-main-saved-{phase}-{has_prior}.png")
    database.get_by_text("Main-channel backup history", exact=True).click()
    expect(database).to_contain_text(
        "Unverified discovery does not establish archive corruption"
    )
    expect(database).to_contain_text("remains downloadable below")
    expect(
        database.get_by_role("button", name="Back Up Now", exact=True)
    ).to_be_enabled()

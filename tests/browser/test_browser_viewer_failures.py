"""Every viewer ends a failure the same way, for the owner and for a visitor."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
    preview_dialog,
)
from tests.support.browser_fixtures import browser as browser_fixture
from tests.support.browser_fixtures import desktop as desktop_fixture
from tests.support.browser_fixtures import server as server_fixture
from tests.support.browser_helpers import assert_rendered_pdf_page

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture

# A player retries by itself before it offers another try.
PLAYER_WAIT_MS = 60_000
BLAMES_BROWSER = re.compile("this browser|your browser", re.IGNORECASE)
RAW_BROWSER_TEXT = re.compile("failed to fetch|networkerror", re.IGNORECASE)


@dataclass(frozen=True)
class Viewer:
    file: str
    source: str
    shown: Callable[[Any, Any], None]


VIEWERS = {
    "video": Viewer(
        "multitrack.mkv",
        "/file",
        lambda page, _dialog: page.wait_for_function(
            "() => document.querySelector('movi-player')?.duration > 4"
        ),
    ),
    "audio": Viewer(
        "sample.wav",
        "/file",
        lambda page, _dialog: page.wait_for_function(
            "() => document.querySelector('audio')?.readyState > 0"
        ),
    ),
    "image": Viewer(
        "sample.png",
        "/file",
        lambda page, _dialog: page.wait_for_function(
            "() => document.querySelector('.preview-surface img')?.naturalWidth === 16"
        ),
    ),
    "pdf": Viewer(
        "sample.pdf",
        "/file",
        lambda page, _dialog: assert_rendered_pdf_page(page, "sample.pdf", 1),
    ),
    "text": Viewer(
        "reports.csv",
        "/api/v1/preview",
        lambda _page, dialog: expect(dialog.locator("pre")).to_contain_text("alpha,3"),
    ),
    "markdown": Viewer(
        "Read me.md",
        "/api/v1/preview",
        lambda _page, dialog: expect(
            dialog.get_by_role("heading", name="Local setup")
        ).to_be_visible(),
    ),
    "zip": Viewer(
        "folders.zip",
        "/api/v1/books",
        lambda _page, dialog: expect(
            dialog.get_by_role("region", name="ZIP contents")
        ).to_be_visible(),
    ),
}


def shared_folder(server: Server, owner: Any) -> tuple[str, dict[str, Any]]:
    folder = server.control()["seed"]["preview_folder"]
    response = owner.request.post(server.url + "/api/v1/shares", data={"path": folder})
    assert response.ok, response.text()
    share = response.json()
    query = {"path": "/share_" + folder.rsplit("/", 1)[-1], "auth": share["auth"]}
    return server.url + "/?" + urlencode(query), share


def seed_samples(server: Server) -> None:
    server.control("/zip", method="POST")
    server.control("/document-samples", method="POST")


def retry_with_keyboard(page: Any, dialog: Any) -> None:
    retry = dialog.get_by_role("button", name="Try again", exact=True)
    expect(retry).to_be_visible(timeout=PLAYER_WAIT_MS)
    for _ in range(80):
        if retry.evaluate("element => element === document.activeElement"):
            break
        page.keyboard.press("Tab")
    expect(retry).to_be_focused()
    page.keyboard.press("Enter")


@pytest.mark.parametrize("role", ["owner", "visitor"])
@pytest.mark.parametrize("kind", VIEWERS)
def test_viewer_recovers_from_telegram_and_connection_failures(
    server: Server, desktop: tuple[Any, Any], browser: Any, kind: str, role: str
) -> None:
    viewer = VIEWERS[kind]
    seed_samples(server)
    _, owner = desktop
    login(owner, server.url)

    def telegram(outcome: str) -> None:
        server.control("/telegram/" + outcome, method="POST")

    context = None
    answers: list[str] = []
    url, _ = shared_folder(server, owner)
    # From here on nothing may reach the server's cache, or no read would fail.
    telegram("busy")
    if role == "visitor":
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()
        page.goto(url)
    else:
        page = owner
        page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.on(
        "response",
        lambda response: answers.append(
            f"{response.status} {urlsplit(response.url).path}"
        ),
    )
    row = page.get_by_role("button", name=viewer.file, exact=True)
    expect(row).to_be_visible()

    def drop(route: Any) -> None:
        route.abort("connectionreset")

    # The status a viewer asks for is lost together with the file.
    dropped = re.compile(
        "(" + re.escape(viewer.source) + r"|/api/v1/file-status)\?",
    )
    advice = (
        "Restore it from a configured channel backup"
        if role == "owner"
        else "This file is unavailable right now"
    )
    busy = "server is busy" if kind == "pdf" else "waiting queue is full"
    failures = {"busy": busy, "missing": advice, "dropped": "connection"}
    try:
        for failure, message in failures.items():
            if failure == "dropped":
                page.route(dropped, drop)
            else:
                telegram(failure)
            row.press("Enter")
            dialog = preview_dialog(page)
            # The player words a wait itself; only the missing file is its business.
            if kind != "video" or failure == "missing":
                announced = dialog.locator("[role=alert], [role=status]").filter(
                    has_text=re.compile(message, re.IGNORECASE)
                )
                expect(announced.first).to_be_visible(timeout=PLAYER_WAIT_MS)
                expect(dialog).not_to_contain_text(BLAMES_BROWSER)
            retry = dialog.get_by_role("button", name="Try again", exact=True)
            expect(retry).to_be_visible(timeout=PLAYER_WAIT_MS)
            expect(dialog).not_to_contain_text(RAW_BROWSER_TEXT)
            expect(dialog.locator(".preview-download")).to_be_visible()
            if failure == "missing":
                page.screenshot(path=ARTIFACTS / f"viewer-missing-{kind}-{role}.png")
            if failure == "busy" or (kind == "video" and failure == "dropped"):
                # Closing a failed viewer returns to the file it was opened from.
                # A video goes on by itself, so its second try is not needed here.
                dialog.get_by_role("button", name="Close Preview", exact=True).click()
                expect(page.locator("dialog.file-preview")).to_have_count(0)
                expect(row).to_be_focused()
                expect(row).to_be_in_viewport()
                continue
            if failure == "dropped":
                page.unroute(dropped, drop)
            else:
                telegram("ok")
            retry_with_keyboard(page, dialog)
            viewer.shown(page, dialog)
            expect(retry).to_have_count(0, timeout=PLAYER_WAIT_MS)
            dialog.get_by_role("button", name="Close Preview", exact=True).click()
            expect(page.locator("dialog.file-preview")).to_have_count(0)
    except AssertionError as error:
        # The trace covers only the owner's page.
        page.screenshot(path=ARTIFACTS / f"viewer-failed-{kind}-{role}.png")
        error.add_note("Last answers: " + ", ".join(answers[-20:]))
        raise
    finally:
        telegram("ok")
        if context is not None:
            context.close()


# The player asks for access after its own failure. test_browser_embeds covers it.
@pytest.mark.parametrize("kind", [kind for kind in VIEWERS if kind != "video"])
def test_viewer_offers_no_download_after_access_ended(
    server: Server, desktop: tuple[Any, Any], browser: Any, kind: str
) -> None:
    viewer = VIEWERS[kind]
    seed_samples(server)
    _, owner = desktop
    login(owner, server.url)
    for ending in ("password", "expired", "revoked"):
        url, share = shared_folder(server, owner)
        with browser.new_context(viewport={"width": 390, "height": 844}) as guest:
            page = guest.new_page()
            page.goto(url)
            row = page.get_by_role("button", name=viewer.file, exact=True)
            expect(row).to_be_visible()
            if ending == "revoked":
                changed = owner.request.delete(
                    server.url + "/api/v1/shares", data={"share_id": share["id"]}
                )
            else:
                change = (
                    {"password": "new viewer fixture password"}
                    if ending == "password"
                    else {
                        "expires_at": (
                            datetime.now(UTC) + timedelta(seconds=2)
                        ).isoformat()
                    }
                )
                changed = owner.request.patch(
                    server.url + "/api/v1/shares",
                    data={"share_id": share["id"], **change},
                )
            assert changed.ok, changed.text()
            if ending == "expired":
                page.wait_for_timeout(2500)
            row.press("Enter")
            dialog = page.locator("dialog.file-preview")
            if ending == "password":
                expect(dialog.get_by_label("Share password", exact=True)).to_be_visible(
                    timeout=15000
                )
            else:
                expect(dialog.get_by_role("alert")).to_contain_text(
                    "Ask the owner for a new link.", timeout=15000
                )
                expect(
                    dialog.get_by_role("button", name="Try again", exact=True)
                ).to_have_count(0)
            expect(dialog.get_by_role("link", name="Download")).to_have_count(0)


def test_audio_without_a_request_or_an_error_loads_again(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    asked: list[Any] = []
    held: list[Any] = []

    def hold_the_first(route: Any) -> None:
        asked.append(route)
        # It never reaches the server, as in a stuck browser.
        if not held:
            held.append(route)
        else:
            route.continue_()

    page.route(re.compile(r"/file\?"), hold_the_first)
    # The second time, the server still knows the answers of the first time.
    for _ in range(2):
        asked.clear()
        held.clear()
        page.get_by_role("button", name=VIEWERS["audio"].file, exact=True).press(
            "Enter"
        )
        page.wait_for_function(
            "() => document.querySelector('audio')?.readyState > 0", timeout=30000
        )
        assert len(asked) > 1
        page.keyboard.press("Escape")
        expect(page.locator("dialog.file-preview")).to_have_count(0)


@pytest.mark.parametrize(
    ("kind", "content"),
    [("image", b"\x89PNG\r\n\x1a\n damaged"), ("audio", b"RIFF damaged WAVE")],
)
def test_damaged_media_offers_only_the_download(
    server: Server, desktop: tuple[Any, Any], kind: str, content: bytes
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    # The server delivered the file, so the browser is what cannot show it.
    page.route(
        re.compile(r"/api/v1/file-status\?"),
        lambda route: route.fulfill(json={"phase": None, "started": True}),
    )
    page.route(re.compile(r"/file\?"), lambda route: route.fulfill(body=content))
    page.get_by_role("button", name=VIEWERS[kind].file, exact=True).press("Enter")
    dialog = preview_dialog(page)
    expect(dialog.get_by_role("alert")).to_contain_text(BLAMES_BROWSER)
    expect(dialog.get_by_role("button", name="Try again", exact=True)).to_have_count(0)
    expect(dialog.locator(".preview-download")).to_be_visible()

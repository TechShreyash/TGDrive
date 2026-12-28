"""Archive listing uses real authenticated routes and the isolated parser."""

import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
    preview_dialog,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


@pytest.mark.parametrize("width,theme", [(1440, "light"), (390, "dark")])
def test_zip_folder_navigation_without_extracting(
    server: Server, desktop, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance', '{theme}')")
    original_requests = []
    page.on(
        "request",
        lambda request: (
            original_requests.append(request.url) if "/file?" in request.url else None
        ),
    )
    login(page, server.url)
    server.control("/zip", method="POST")
    page.reload()
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="folders.zip", exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.get_by_role("region", name="ZIP contents")).to_be_visible()
    expect(dialog.get_by_text("Password protected", exact=True)).to_be_visible()
    expect(
        dialog.get_by_text("<img src=x onerror=alert(1)>.txt", exact=True)
    ).to_be_visible()
    assert dialog.locator(".archive-preview img").count() == 0
    dialog.get_by_role("button", name="Documents", exact=True).click()
    dialog.get_by_role("button", name="nested", exact=True).click()
    expect(dialog.get_by_text("notes.txt", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="ZIP contents", exact=True).click()
    dialog.get_by_role("button", name="empty", exact=True).click()
    expect(dialog.get_by_text("This folder is empty.", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="ZIP contents", exact=True).click()
    dialog.get_by_role("button", name="many", exact=True).click()
    expect(dialog.get_by_text("Page 1 of 2", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="Next", exact=True).click()
    expect(dialog.get_by_text("file-104.txt", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not original_requests
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=ARTIFACTS / f"zip-{width}-{theme}.png")


@pytest.mark.parametrize("width,theme", [(1536, "light"), (390, "dark")])
def test_single_files_open_and_download_from_a_zip(
    server: Server, desktop, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 695})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance', '{theme}')")
    login(page, server.url)
    server.control("/zip", method="POST")
    page.reload()
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="folders.zip", exact=True).dblclick()
    dialog = preview_dialog(page)

    # A web page from a ZIP is shown as its text and never runs.
    dialog.get_by_role("button", name="page.html", exact=True).click()
    expect(dialog.get_by_role("heading", name="page.html", exact=True)).to_be_focused()
    expect(dialog.get_by_role("region", name="Contents of page.html")).to_have_text(
        "<script>window.archiveRan = 1</script>"
    )
    assert page.evaluate("window.archiveRan") is None
    page.screenshot(path=ARTIFACTS / f"zip-file-{width}-{theme}.png")
    dialog.get_by_role("button", name="Back to ZIP", exact=True).click()
    expect(dialog.get_by_role("button", name="page.html", exact=True)).to_be_focused()

    dialog.get_by_role("button", name="photo.png", exact=True).click()
    photo = dialog.get_by_role("img", name="photo.png", exact=True)
    expect(photo).to_be_visible()
    assert photo.evaluate("image => image.decode().then(() => image.naturalWidth)") > 0
    dialog.get_by_role("button", name="Back to ZIP", exact=True).click()

    dialog.get_by_role("button", name="damaged.txt", exact=True).click()
    expect(dialog.get_by_role("alert")).to_contain_text("damaged inside the archive")
    dialog.get_by_role("button", name="Back to ZIP", exact=True).click()

    # The first file is marked as encrypted.
    expect(dialog.get_by_role("link", name="Download large.bin")).to_have_count(0)
    dialog.get_by_role("button", name="Documents", exact=True).click()
    dialog.get_by_role("button", name="nested", exact=True).click()
    with page.expect_download() as download:
        dialog.get_by_role("link", name="Download notes.txt", exact=True).click()
    assert download.value.suggested_filename == "notes.txt"
    assert Path(download.value.path()).read_bytes() == b"hello"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width,theme", [(1536, "light"), (390, "dark")])
def test_other_archives_open_as_folders(server: Server, desktop, width, theme):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844 if width == 390 else 695})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance', '{theme}')")
    login(page, server.url)
    server.control("/other-archives", method="POST")
    page.reload()
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()

    def show(name):
        page.get_by_role("button", name=name, exact=True).dblclick()
        return preview_dialog(page)

    def close(dialog):
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)

    # Single files open and download from a plain TAR, as from a ZIP.
    dialog = show("folders.tar")
    expect(dialog.get_by_role("region", name="TAR contents")).to_be_visible()
    expect(dialog.get_by_role("button", name="Extract archive")).to_have_count(0)
    dialog.get_by_role("button", name="page.html", exact=True).click()
    expect(dialog.get_by_role("region", name="Contents of page.html")).to_have_text(
        "<script>window.archiveRan = 1</script>"
    )
    assert page.evaluate("window.archiveRan") is None
    dialog.get_by_role("button", name="Back to TAR", exact=True).click()
    dialog.get_by_role("button", name="photo.png", exact=True).click()
    expect(dialog.get_by_role("img", name="photo.png", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="Back to TAR", exact=True).click()
    dialog.get_by_role("button", name="Documents", exact=True).click()
    dialog.get_by_role("button", name="nested", exact=True).click()
    with page.expect_download() as download:
        dialog.get_by_role("link", name="Download notes.txt", exact=True).click()
    assert Path(download.value.path()).read_bytes() == b"hello"
    close(dialog)

    dialog = show("long.tar")
    expect(dialog.get_by_text("This list is not complete.")).to_be_visible()
    expect(dialog.get_by_role("link", name="Download clip-00.bin")).to_be_visible()
    close(dialog)

    dialog = show("packed.tar.gz")
    expect(dialog.get_by_text("The files in this TAR are compressed.")).to_be_visible()
    expect(dialog.get_by_text("photo.png", exact=True)).to_be_visible()
    close(dialog)

    # Compressed files are listed, and the owner can extract them from there.
    dialog = show("packed.7z")
    expect(dialog.get_by_role("region", name="7z contents")).to_be_visible()
    expect(dialog.get_by_text("photo.png", exact=True)).to_be_visible()
    expect(dialog.get_by_role("link", name="Download photo.png")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=ARTIFACTS / f"7z-{width}-{theme}.png")
    dialog.get_by_role("button", name="Extract archive", exact=True).click()
    extract = page.get_by_role("dialog", name="Extract archive", exact=True)
    expect(extract).to_be_visible()
    expect(extract.get_by_text("packed.7z")).to_be_visible()
    expect(extract.get_by_label("New folder name", exact=True)).to_be_focused()
    assert "preview=" not in page.url
    page.keyboard.press("Escape")
    expect(extract).to_have_count(0)


def test_a_shared_7z_offers_no_extraction(server: Server, desktop, browser):
    _, owner = desktop
    login(owner, server.url)
    path = server.control("/other-archives", method="POST")["paths"]["packed.7z"]
    share = owner.request.post(server.url + "/api/v1/shares", data={"path": path})
    auth = share.json()["auth"]
    with browser.new_context() as guest:
        page = guest.new_page()
        page.goto(server.url + "/embed?" + urlencode({"path": path, "auth": auth}))
        expect(
            page.get_by_text("Download the 7z and extract it to open them.")
        ).to_be_visible()
        expect(page.get_by_role("button", name="Extract archive")).to_have_count(0)


def test_zip_preview_share_is_scoped_and_revocable(server: Server, desktop, browser):
    _, owner = desktop
    login(owner, server.url)
    path = server.control("/zip", method="POST")["path"]
    share = owner.request.post(
        server.url + "/api/v1/shares",
        data={"path": path, "label": "ZIP review", "expires_in_days": 1},
    ).json()
    public = browser.new_context()
    try:
        entry_url = (
            server.url
            + "/api/v1/archive-entry?"
            + urlencode({"path": path, "entry": "Documents/nested/notes.txt"})
        )
        assert public.request.get(entry_url).status in (401, 403)
        entry_url += "&" + urlencode({"auth": share["auth"]})
        entry = public.request.get(entry_url)
        assert entry.body() == b"hello"
        assert entry.headers["content-disposition"].startswith("attachment")
        url = server.url + "/api/v1/books?" + urlencode({"path": path})
        assert public.request.get(url).status in (401, 403)
        allowed = url + "&" + urlencode({"auth": share["auth"]})
        response = public.request.get(allowed)
        assert response.status == 200
        assert response.json()["kind"] == "archive"
        conditional = {"If-None-Match": response.headers["etag"]}
        assert public.request.get(allowed, headers=conditional).status == 304
        owner.request.delete(
            server.url + "/api/v1/shares", data={"share_id": share["id"]}
        )
        assert public.request.get(allowed, headers=conditional).status in (
            401,
            403,
            404,
        )
        assert public.request.get(entry_url).status in (401, 403, 404)
    finally:
        public.close()


@pytest.mark.parametrize("outcome", ["temporary", "password", "revoked"])
def test_zip_preview_uses_public_link_outcomes(
    server: Server, desktop, browser, outcome
):
    _, owner = desktop
    login(owner, server.url)
    path = server.control("/zip", method="POST")["path"]
    response = owner.request.post(server.url + "/api/v1/shares", data={"path": path})
    assert response.ok, response.text()
    share = response.json()

    with browser.new_context() as guest:
        page = guest.new_page()
        pending = []
        # Verify the ZIP request owns the outcome without its optional queue check.
        page.route("**/api/v1/file-status?*", lambda route: route.fulfill(json={}))
        page.route("**/api/v1/books?*", lambda route: pending.append(route))
        page.goto(
            server.url + "/embed?" + urlencode({"path": path, "auth": share["auth"]})
        )
        expect(page.get_by_text("Reading ZIP directory…")).to_be_visible()
        # The same message shows while the viewer's own script loads.
        deadline = time.monotonic() + 5
        while not pending and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert len(pending) == 1
        held = pending.pop()
        if outcome == "temporary":
            held.fulfill(status=503, json={"detail": "Private parser failure"})
            expect(page.get_by_role("alert")).to_contain_text(
                "The shared item could not load. Check your connection and try again."
            )
            expect(page.get_by_text("Private parser failure")).to_have_count(0)
            page.unroute("**/api/v1/books?*")
            page.get_by_role("button", name="Try again", exact=True).click()
        else:
            if outcome == "password":
                changed = owner.request.patch(
                    server.url + "/api/v1/shares",
                    data={
                        "share_id": share["id"],
                        "password": "new ZIP fixture password",
                    },
                )
            else:
                changed = owner.request.delete(
                    server.url + "/api/v1/shares", data={"share_id": share["id"]}
                )
            assert changed.ok, changed.text()
            held.continue_()
            page.unroute("**/api/v1/books?*")
            if outcome == "revoked":
                expect(page.get_by_role("alert")).to_contain_text(
                    "Ask the owner for a new link."
                )
                expect(page.get_by_role("button", name="Try again")).to_have_count(0)
                expect(
                    page.get_by_role("link", name="Download Original")
                ).to_have_count(0)
                return
            field = page.get_by_label("Share password", exact=True)
            expect(field).to_be_visible()
            field.fill("new ZIP fixture password")
            field.press("Enter")

        expect(page.get_by_role("region", name="ZIP contents")).to_be_visible()

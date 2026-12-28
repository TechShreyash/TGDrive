"""Archive dialogs and server-job feedback on the production browser bundle.

Archive payloads and job progress are synthetic; Python archive tests exercise
the real archive readers, ZIP writer, upload pipeline and recovery behavior.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from tests.browser.node_pages import (
    NODES,
    ROOT_FOLDER,
    fetch_with_rows,
    is_listing,
    node_page,
    node_query,
)
from tests.support import browser_fixtures as fixtures
from tests.support.browser_fixtures import ARTIFACTS, expect, login

browser, desktop, server = fixtures.browser, fixtures.desktop, fixtures.server
pytestmark = pytest.mark.e2e
ZIP_NAME = "Project files.zip"
ZIP_ID = "fixture-archive-source"


class ArchiveRequests:
    def __init__(self, page: Any, source_name: str = ZIP_NAME):
        self.source_name = source_name
        self.requests: list[dict[str, Any]] = []
        self.jobs: list[dict[str, Any]] = []
        self.reject: tuple[int, dict[str, str]] | None = None
        page.route(NODES, self.directory)
        page.route(
            "**/api/v1/jobs", lambda route: route.fulfill(json={"jobs": self.jobs})
        )
        page.route("**/api/v1/transfers/history/tasks", self.history)
        page.route("**/api/v1/jobs/fixture-archive-*/cancel", self.cancel)
        page.route("**/api/v1/archives", self.start)
        page.route("**/api/v1/archives/extract", self.start)

    def directory(self, route: Any) -> None:
        parent = node_query(route.request).get("parent_id", "/")
        response, body = fetch_with_rows(
            route,
            [
                {
                    "id": ZIP_ID,
                    "path": parent,
                    "name": self.source_name,
                    "type": "file",
                    "size": 4096,
                }
            ],
        )
        route.fulfill(response=response, json=body)

    def start(self, route: Any) -> None:
        payload = route.request.post_data_json
        extracting = route.request.url.endswith("/extract")
        self.requests.append({"extracting": extracting, **payload})
        if self.reject:
            status, body = self.reject
            route.fulfill(status=status, json=body)
            return
        at = time.time()
        job = {
            "id": "fixture-archive-" + str(len(self.jobs)),
            "name": self.source_name if extracting else payload["name"],
            "kind": "extract" if extracting else "archive",
            "status": "running",
            "phase": "extracting" if extracting else "archiving",
            "current": 1024,
            "total": 4096,
            "created_at": at - 10,
            "started_at": at - 5,
            "destination": payload["destination"],
            "location": {
                "available": True,
                "folder_path": "/",
                "folder_label": "My Files",
            },
        }
        self.jobs.append(job)
        route.fulfill(json={"id": job["id"], "job": job})

    def cancel(self, route: Any) -> None:
        identity = route.request.url.split("/")[-2]
        job = next(job for job in self.jobs if job["id"] == identity)
        job.update(status="cancelled", phase="cancelled", finished_at=time.time())
        route.fulfill(json=job)

    def history(self, route: Any) -> None:
        status = route.request.post_data_json["status"]
        jobs = [
            job
            for job in self.jobs
            if job["status"] in {"completed", "cancelled", "error"}
            and (status in {"all", "finished"} or status == job["status"])
        ]
        route.fulfill(
            json={
                "jobs": jobs,
                "page": 1,
                "page_size": 20,
                "total_tasks": len(jobs),
                "total_pages": 1,
                "has_more": False,
            }
        )


def item_action(page: Any, name: str, action: str) -> None:
    page.locator(f'summary[aria-label="Actions for {name}"]').click()
    page.get_by_role("button", name=action, exact=True).click()


def assert_dialog_layout(page: Any, dialog: Any) -> None:
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert dialog.evaluate("element => element.scrollWidth <= element.clientWidth + 1")
    for control in dialog.locator("input, button").all():
        if not control.is_visible():
            continue
        control.scroll_into_view_if_needed()
        assert control.evaluate("""element => {
            const rect = element.getBoundingClientRect();
            return rect.left >= 0 && rect.right <= innerWidth
                && rect.top >= 0 && rect.bottom <= innerHeight;
        }""")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_create_zip_single_and_bulk_actions_start_server_work(server, desktop, width):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    archive = ArchiveRequests(page)
    login(page, server.url)
    item_action(page, "Private folder", "Create ZIP")
    dialog = page.get_by_role("dialog", name="Create ZIP", exact=True)
    expect(dialog.get_by_label("ZIP name", exact=True)).to_have_value(
        "Private folder.zip"
    )
    expect(dialog.get_by_label("ZIP name", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()

    page.get_by_role("button", name="Select", exact=True).click()
    page.get_by_role("checkbox", name="Select Private folder", exact=True).check()
    page.get_by_role("checkbox", name="Select 資料", exact=True).check()
    page.get_by_role("button", name="Create ZIP", exact=True).click()
    expect(
        dialog.get_by_text("2 selected files and folders", exact=True)
    ).to_be_visible()
    expect(dialog.get_by_label("ZIP name", exact=True)).to_have_value("Archive.zip")
    dialog.get_by_label("ZIP name", exact=True).fill("Together.zip")
    assert_dialog_layout(page, dialog)
    page.screenshot(path=ARTIFACTS / f"archive-create-{width}.png")
    dialog.get_by_role("button", name="Create ZIP", exact=True).click()
    expect(dialog).not_to_be_visible()
    assert len(archive.requests) == 1
    assert archive.requests[0]["name"] == "Together.zip"
    assert archive.requests[0]["destination"] == "/"
    assert len(archive.requests[0]["paths"]) == 2
    assert archive.requests[0]["allow_public_exposure"] is False

    page.goto(server.url + "/?view=activity")
    row = page.locator(".transfer-page .transfer-item").filter(has_text="Together.zip")
    expect(row.locator(".transfer-phase")).to_contain_text("ZIP")
    expect(row.get_by_role("progressbar")).to_be_visible()
    expect(row.get_by_role("button", name="Choose File", exact=True)).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=ARTIFACTS / f"archive-progress-{width}.png")
    with page.expect_response(lambda response: response.url.endswith("/cancel")):
        row.get_by_role("button", name="Cancel Together.zip", exact=True).click()
    page.reload()
    expect(row).to_have_attribute("data-status", "cancelled")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_extract_zip_current_and_new_folder_keep_clear_destinations(
    server, desktop, width
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    if width == 1440:
        page.add_init_script("localStorage.setItem('tgdrive.appearance', 'dark')")
    archive = ArchiveRequests(page)
    login(page, server.url)
    for current_folder in (False, True):
        item_action(page, ZIP_NAME, "Extract archive")
        dialog = page.get_by_role("dialog", name="Extract archive", exact=True)
        expect(
            dialog.get_by_role("radio", name="New folder", exact=True)
        ).to_be_checked()
        expect(dialog.get_by_label("New folder name", exact=True)).to_have_value(
            "Project files"
        )
        if current_folder:
            dialog.get_by_role("radio", name="This folder", exact=True).check()
            expect(dialog.get_by_label("New folder name", exact=True)).to_have_count(0)
        else:
            dialog.get_by_label("New folder name", exact=True).fill("Unpacked project")
        assert_dialog_layout(page, dialog)
        if not current_folder:
            page.screenshot(path=ARTIFACTS / f"archive-extract-{width}.png")
        dialog.get_by_role("button", name="Extract archive", exact=True).click()
        expect(dialog).not_to_be_visible()
        payload = archive.requests[-1]
        assert payload["path"] == "/" + ZIP_ID
        assert payload["destination"] == "/"
        assert payload["folder_name"] == (
            None if current_folder else "Unpacked project"
        )
        assert payload["allow_public_exposure"] is False
    assert len(archive.requests) == 2
    if width == 1440:
        page.get_by_role("button", name="Private folder", exact=True).press("Enter")
        item_action(page, ZIP_NAME, "Extract archive")
        dialog = page.get_by_role("dialog", name="Extract archive", exact=True)
        expect(
            dialog.get_by_text("My Files / Private folder", exact=True)
        ).to_be_visible()
        page.keyboard.press("Escape")


@pytest.mark.parametrize("width", [1440, 320])
@pytest.mark.parametrize(
    "source_name,folder_name",
    [
        ("Project files.7z", "Project files"),
        ("Photos.RAR", "Photos"),
        ("Source bundle.tar.gz", "Source bundle"),
        ("notes.txt.gz", "notes.txt"),
    ],
)
def test_common_archive_formats_offer_extraction_with_clear_folder_names(
    server, desktop, width, source_name, folder_name
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    archive = ArchiveRequests(page, source_name)
    login(page, server.url)
    item_action(page, source_name, "Extract archive")
    dialog = page.get_by_role("dialog", name="Extract archive", exact=True)
    expect(dialog.get_by_label("New folder name", exact=True)).to_have_value(
        folder_name
    )
    expect(dialog.get_by_label("New folder name", exact=True)).to_be_focused()
    assert_dialog_layout(page, dialog)
    if source_name.endswith(".tar.gz"):
        page.screenshot(path=ARTIFACTS / f"archive-tar-gz-{width}.png")
    dialog.get_by_role("button", name="Extract archive", exact=True).click()
    expect(dialog).not_to_be_visible()
    assert archive.requests == [
        {
            "extracting": True,
            "path": "/" + ZIP_ID,
            "destination": "/",
            "folder_name": folder_name,
            "allow_public_exposure": False,
        }
    ]


def test_archive_failures_stay_inline_and_public_destination_requires_consent(
    server, desktop
):
    _, page = desktop
    archive = ArchiveRequests(page)
    login(page, server.url)
    item_action(page, "Private folder", "Create ZIP")
    dialog = page.get_by_role("dialog", name="Create ZIP", exact=True)
    submit = dialog.get_by_role("button", name="Create ZIP", exact=True)
    name = dialog.get_by_label("ZIP name", exact=True)
    name.fill("")
    expect(submit).to_be_disabled()
    name.fill("Shared bundle.zip")
    archive.reject = (
        507,
        {"detail": "Not enough temporary storage. Free space and retry."},
    )
    submit.click()
    expect(dialog.get_by_role("alert")).to_contain_text("Not enough temporary storage")
    expect(name).to_have_value("Shared bundle.zip")
    expect(submit).to_be_enabled()

    archive.reject = (
        409,
        {"detail": "Destination is public", "code": "PUBLIC_EXPOSURE"},
    )
    submit.click()
    consent = dialog.get_by_role(
        "checkbox", name="I understand that files created here may become public."
    )
    expect(consent).to_be_visible()
    expect(submit).to_be_disabled()
    consent.check()
    expect(submit).to_be_enabled()
    archive.reject = None
    submit.click()
    expect(dialog).not_to_be_visible()
    assert [row["allow_public_exposure"] for row in archive.requests] == [
        False,
        False,
        True,
    ]


@pytest.mark.parametrize("width,height", [(1536, 695), (820, 1180), (390, 844)])
def test_zip_password_and_retry_are_entered_separately(server, desktop, width, height):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    if width > 390:
        page.add_init_script("localStorage.setItem('tgdrive.appearance', 'dark')")
    archive = ArchiveRequests(page)
    login(page, server.url)
    item_action(page, ZIP_NAME, "Extract archive")
    dialog = page.get_by_role("dialog", name="Extract archive", exact=True)
    dialog.get_by_label("ZIP password (optional)", exact=True).fill("wrong-password")
    dialog.get_by_role("button", name="Extract archive", exact=True).click()
    expect(dialog).not_to_be_visible()
    assert archive.requests[-1]["password"] == "wrong-password"
    job = archive.jobs[-1]
    job.update(
        status="error",
        phase="extracting",
        error="Incorrect ZIP password. Try again.",
        archive_password_required=True,
        finished_at=time.time(),
    )

    rejected = False

    def retry(route):
        nonlocal rejected
        if not rejected:
            rejected = True
            route.fulfill(
                status=503, json={"detail": "Retry is temporarily unavailable"}
            )
            return
        assert route.request.post_data_json == {"password": "right-password"}
        job.update(status="running", phase="extracting", error=None)
        route.fulfill(json=job)

    page.route("**/api/v1/jobs/fixture-archive-*/retry", retry)
    page.goto(server.url + "/?view=activity")
    row = page.locator(".transfer-page .transfer-item").filter(has_text=ZIP_NAME)
    row.get_by_role("button", name=f"Retry {ZIP_NAME}", exact=True).click()
    prompt = page.get_by_role("dialog", name="Retry password-protected ZIP")
    field = prompt.get_by_label("ZIP password")
    expect(field).to_have_value("")
    expect(field).to_be_focused()
    expect(prompt.get_by_text(ZIP_NAME, exact=True)).to_be_visible()
    field.fill("right-password")
    submit = prompt.get_by_role("button", name="Retry", exact=True)
    submit.click()
    expect(prompt.get_by_role("alert")).to_have_text("Retry is temporarily unavailable")
    page.screenshot(
        path=ARTIFACTS / f"archive-retry-{width}.png", animations="disabled"
    )
    expect(field).to_be_focused()
    with page.expect_response(lambda response: response.url.endswith("/retry")):
        prompt.get_by_role("button", name="Retry", exact=True).click()
    expect(prompt).not_to_be_visible()
    stored = page.evaluate("JSON.stringify(localStorage)")
    assert "right-password" not in stored and "wrong-password" not in stored


def test_new_job_state_discards_an_open_archive_retry_password(server, desktop):
    _, page = desktop
    page.clock.install()
    archive = ArchiveRequests(page)
    at = time.time()
    job = {
        "id": "fixture-archive-0",
        "name": ZIP_NAME,
        "kind": "extract",
        "status": "error",
        "phase": "extracting",
        "current": 0,
        "total": 4096,
        "created_at": at - 10,
        "started_at": at - 5,
        "updated_at": at,
        "finished_at": at,
        "retained": True,
        "archive_password_required": True,
    }
    archive.jobs.append(job)
    login(page, server.url + "/?view=activity")
    row = page.locator(".transfer-page .transfer-item").filter(has_text=ZIP_NAME)
    retry = row.get_by_role("button", name=f"Retry {ZIP_NAME}", exact=True)
    retry.click()
    prompt = page.get_by_role("dialog", name="Retry password-protected ZIP")
    field = prompt.get_by_label("ZIP password")
    field.fill("discard-this-password")

    def refresh_job():
        with (
            page.expect_response("**/api/v1/jobs") as live,
            page.expect_response("**/api/v1/transfers/history/tasks") as saved,
        ):
            page.clock.fast_forward(61000)
        assert live.value.json()["jobs"] == [job]
        assert saved.value.json()["jobs"] == (
            [] if job["status"] == "running" else [job]
        )

    # A failure can still be retried when the staged archive no longer needs
    # a password. Keep the row in Finished to exercise the same open dialog.
    job.update(
        updated_at=at + 1,
        archive_password_required=False,
        error="Temporary storage is unavailable.",
    )
    refresh_job()
    expect(row).to_contain_text("Temporary storage is unavailable.")
    expect(prompt).to_have_count(0)

    job.update(status="running", updated_at=at + 2, finished_at=None, error=None)
    refresh_job()
    expect(row).to_have_attribute("data-status", "uploading")

    job.update(
        status="error",
        updated_at=at + 3,
        finished_at=at + 3,
        archive_password_required=True,
        error="Incorrect ZIP password. Try again.",
    )
    refresh_job()
    expect(row).to_have_attribute("data-status", "error")
    expect(row).to_contain_text("Incorrect ZIP password. Try again.")
    expect(prompt).to_have_count(0)
    retry.click()
    expect(field).to_have_value("")


@pytest.mark.parametrize(
    ("status", "saved", "counts"),
    [
        ("completed", 40, "3 skipped"),
        ("error", 12, "12 of 40 files saved · 3 skipped"),
        ("cancelled", 12, "12 of 40 files saved · 3 skipped"),
    ],
)
def test_ended_extraction_shows_its_counts_and_opens_its_output_folder(
    server, desktop, status, saved, counts
):
    _, page = desktop
    archive = ArchiveRequests(page)
    location_requests = []
    login(page, server.url)
    assert page.request.post(
        server.url + "/api/createNewFolder",
        data={"path": "/", "name": "Unpacked project"},
    ).ok
    contents = page.request.post(
        server.url + "/api/getDirectory", data={"path": "/"}
    ).json()["data"]["contents"]
    folder = next(
        item for item in contents.values() if item["name"] == "Unpacked project"
    )
    destination = "/" + folder["id"]
    location = {
        "available": True,
        "folder_path": destination,
        "folder_label": "My Files / Unpacked project",
    }

    def locate(route):
        payload = route.request.post_data_json
        location_requests.append(payload)
        route.fulfill(
            json=location
            if payload["destination"] == destination
            else {"available": True, "folder_path": "/", "folder_label": "My Files"}
        )

    def output_directory(route):
        if not is_listing(route.request, destination):
            route.fallback()
            return
        note = {
            "id": "extracted-note",
            "path": destination,
            "name": "Extracted note.txt",
            "type": "file",
            "size": 8192,
        }
        output = {
            **folder,
            "breadcrumbs": [
                *ROOT_FOLDER["breadcrumbs"],
                {"id": folder["id"], "name": folder["name"], "path": destination},
            ],
        }
        route.fulfill(json=node_page([note], node_query(route.request), output))

    page.route("**/api/v1/transfers/location", locate)
    page.route(NODES, output_directory)
    item_action(page, ZIP_NAME, "Extract archive")
    dialog = page.get_by_role("dialog", name="Extract archive", exact=True)
    dialog.get_by_label("New folder name", exact=True).fill("Unpacked project")
    dialog.get_by_role("button", name="Extract archive", exact=True).click()
    expect(dialog).not_to_be_visible()
    page.goto(server.url + "/?view=activity")
    row = page.locator(".transfer-page .transfer-item").filter(has_text=ZIP_NAME)
    expect(row).to_have_attribute("data-status", "uploading")
    archive.jobs[0].update(
        status=status,
        phase="uploading" if status == "error" else status,
        error="Telegram refused a file." if status == "error" else None,
        archive_files={
            "total": 40,
            "saved": saved,
            "skipped": {"empty": 2, "link": 1},
        },
        current=8192,
        total=8192,
        destination=destination,
        location=location,
        finished_at=time.time(),
    )
    expect(row).to_have_attribute("data-status", status, timeout=15000)
    expect(row.locator(".transfer-file-counts")).to_have_text(counts)
    row.screenshot(path=ARTIFACTS / f"archive-counts-{status}.png")
    expect(row.locator(".transfer-location")).to_have_text(
        "My Files / Unpacked project"
    )
    if status != "error":  # A failed row has its reason there instead.
        expect(row.locator(".transfer-bytes")).to_contain_text("8 KB")
    row.get_by_role(
        "button", name="Show " + ZIP_NAME + " in folder", exact=True
    ).click()
    expect(
        page.get_by_role("button", name="Extracted note.txt", exact=True)
    ).to_be_visible()
    assert location_requests == [
        {
            "transfer_id": archive.jobs[0]["id"],
            "destination": destination,
            "completed": False,
        }
    ]
    assert parse_qs(urlparse(page.url).query)["path"] == [destination]
    page.screenshot(path=ARTIFACTS / f"archive-output-navigation-{status}.png")

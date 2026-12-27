"""Transfer panel controls, history filters, pagination, and locate/preview."""

from __future__ import annotations

import time
from typing import Any

import pytest

from tests.support.browser_fixtures import ARTIFACTS, Server, expect, login
from tests.support.browser_helpers import (
    assert_layout,
    cancel_all,
    finish_fixture_uploads,
    row,
    upload,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def test_transfer_progress_and_safe_panel_controls(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    page.emulate_media(color_scheme="dark")
    login(page, server.url)
    expect(page.locator(".drive-protection")).to_have_count(0)
    fraction = 0.0
    second_phase = "uploading"
    second_size_known = True
    second_percentage = None

    def measured_progress(route: Any) -> None:
        response = route.fetch()
        payload = response.json()
        for job in payload["jobs"]:
            if job["status"] in {"queued", "running"}:
                if job["name"] == "batch-second.bin":
                    job["total"] = 192 * 1024 if second_size_known else 0
                    job["phase"] = job["stage_phase"] = second_phase
                    if second_percentage is not None:
                        job["percentage"] = second_percentage
                own_fraction = (
                    0.5
                    if job["name"] == "batch-first.bin" and fraction == 0.25
                    else fraction
                )
                job["current"] = (
                    48 * 1024
                    if job["name"] == "batch-second.bin" and not second_size_known
                    else int(job["total"] * own_fraction)
                )
        route.fulfill(response=response, json=payload)

    page.route("**/api/v1/jobs*", measured_progress)
    upload(page, ["single-progress.bin"])
    server.wait_started(1)
    single = row(page, "single-progress.bin")
    expect(single.locator(".transfer-phase")).to_have_text("Uploading to Telegram")
    expect(single.get_by_role("progressbar")).to_have_attribute("value", "0")
    expect(single.locator(".transfer-bytes")).to_have_text("0 B / 64 KB")
    expect(page.get_by_role("button", name="Show Files", exact=True)).to_have_count(0)
    expect(
        page.get_by_role("button", name="Add files to upload queue", exact=True)
    ).to_have_count(0)
    expect(page.get_by_role("button", name="Clear Finished", exact=True)).to_have_count(
        0
    )

    fraction = 0.25
    expect(single.get_by_role("progressbar")).to_have_attribute("value", "0.25")
    expect(single.locator(".transfer-bytes")).to_have_text("16 / 64 KB")
    expect(single.locator(".transfer-batch-percent")).to_have_text("25%")
    panel_progress = page.get_by_role("progressbar", name="Transfer panel progress")
    expect(panel_progress).to_have_count(0)
    page.get_by_role("link", name="Transfers", exact=False).click()
    expect(single.get_by_role("progressbar")).to_have_attribute("value", "0.25")
    expect(page.get_by_role("button", name="Show Files", exact=True)).to_have_count(0)
    page.screenshot(
        path=ARTIFACTS / "single-transfer-stage-progress.png", full_page=True
    )

    page.get_by_role("link", name="My Files", exact=True).click()
    page.get_by_role("button", name="Hide Transfer Details", exact=True).click()
    expect(page.locator("#transfer-list")).not_to_be_visible()
    expect(panel_progress).to_have_attribute("aria-valuenow", "25")
    fraction = 0.5
    expect(panel_progress).to_have_attribute("aria-valuenow", "50")
    expect(page.locator(".transfer-panel-progress-label")).to_contain_text(
        "single-progress.bin"
    )
    expect(page.locator(".transfer-panel-progress-label")).to_contain_text("50%")
    page.screenshot(path=ARTIFACTS / "upload-progress-panel-collapsed.png")
    page.get_by_role("button", name="Show Transfer Details", exact=True).click()
    expect(single).to_be_visible()
    expect(single.get_by_role("progressbar")).to_have_attribute("value", "0.5")
    page.screenshot(path=ARTIFACTS / "upload-progress-panel-expanded.png")
    page.set_viewport_size({"width": 390, "height": 844})
    # The phone layout replaces the expanded desktop panel with its summary.
    # Wait for that React transition before examining controls from the new layout.
    expect(page.locator("#transfer-dialog")).to_have_count(0)
    assert_layout(page)
    mobile_panel = page.get_by_role("button", name="Open transfer progress")
    expect(mobile_panel).to_contain_text("single-progress.bin")
    expect(mobile_panel.locator(".transfer-panel-stage-metrics")).to_contain_text(
        "32 / 64 KB"
    )
    expect(mobile_panel.get_by_role("progressbar")).to_have_attribute(
        "aria-valuenow", "50"
    )
    page.locator(".mobile-transfer-status").screenshot(
        path=ARTIFACTS / "queue-mobile.png"
    )
    page.screenshot(path=ARTIFACTS / "single-transfer-mobile.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 960})

    page.get_by_role("button", name="Cancel All", exact=True).click()
    confirmation = page.get_by_role("dialog", name="Cancel All Uploads?", exact=True)
    expect(confirmation).to_be_visible()
    expect(confirmation).to_contain_text("1 unfinished upload")
    expect(
        confirmation.get_by_role("button", name="Keep Uploading", exact=True)
    ).to_be_focused()
    expect(single).to_have_attribute("data-status", "uploading")
    page.keyboard.press("Escape")
    expect(confirmation).to_have_count(0)
    expect(single).to_have_attribute("data-status", "uploading")
    cancel_all(page)
    expect(single).to_have_attribute("data-status", "cancelled")
    page.get_by_role("button", name="Clear Finished", exact=True).click()
    expect(single).to_have_count(0)

    page.set_viewport_size({"width": 1440, "height": 960})
    fraction = 0
    upload(page, ["batch-first.bin", "batch-second.bin"])
    server.wait_started(3)
    expect(page.locator(".transfer-batch")).to_have_count(0)
    expect(row(page, "batch-first.bin").locator(".transfer-bytes")).to_have_text(
        "0 B / 64 KB"
    )
    expect(row(page, "batch-second.bin").locator(".transfer-bytes")).to_have_text(
        "0 B / 192 KB"
    )
    fraction = 0.25
    expect(row(page, "batch-first.bin").locator(".transfer-bytes")).to_have_text(
        "32 / 64 KB"
    )
    expect(row(page, "batch-second.bin").locator(".transfer-bytes")).to_have_text(
        "48 / 192 KB"
    )
    expect(page.get_by_role("button", name="Show Files", exact=True)).to_have_count(0)
    page.get_by_role("button", name="Hide Transfer Details", exact=True).click()
    expect(panel_progress).to_have_attribute("aria-valuenow", "31.25")
    expect(page.locator(".transfer-panel-progress-label")).to_contain_text(
        "Uploading to Telegram"
    )
    expect(page.locator(".transfer-panel-stage-metrics")).to_contain_text("2 files")
    expect(page.locator(".transfer-panel-stage-metrics")).to_contain_text("80 / 256 KB")
    expect(page.get_by_role("button", name="Cancel All", exact=True)).to_have_count(0)
    expect(page.locator(".transfer-panel-progress-label strong")).to_contain_text(
        "and 1 more"
    )
    page.screenshot(path=ARTIFACTS / "multi-transfer-telegram-bytes.png")
    page.emulate_media(color_scheme="light", reduced_motion="reduce")
    page.screenshot(path=ARTIFACTS / "multi-transfer-light.png")
    second_phase = "downloading"
    upload_stage = page.locator(".transfer-panel-progress").filter(
        has_text="batch-first.bin"
    )
    download_stage = page.locator(".transfer-panel-progress").filter(
        has_text="batch-second.bin"
    )
    expect(upload_stage.get_by_role("progressbar")).to_have_attribute(
        "aria-valuenow", "50"
    )
    expect(download_stage.get_by_role("progressbar")).to_have_attribute(
        "aria-valuenow", "25"
    )
    expect(upload_stage).to_contain_text("32 / 64 KB")
    expect(download_stage).to_contain_text("48 / 192 KB")
    page.screenshot(path=ARTIFACTS / "mixed-transfer-stages.png")

    second_size_known = False
    second_phase = "uploading"
    expect(download_stage).to_contain_text("48 KB transferred")
    expect(download_stage.get_by_role("progressbar")).to_have_attribute(
        "data-indeterminate", "true"
    )
    expect(upload_stage.get_by_role("progressbar")).to_have_attribute(
        "aria-valuenow", "50"
    )
    second_size_known = True

    second_phase = "finalizing"
    second_percentage = 65
    expect(download_stage).to_contain_text("Publishing to the channel")
    expect(download_stage.get_by_role("progressbar")).to_have_attribute(
        "aria-valuenow", "65"
    )
    expect(download_stage).not_to_contain_text("192 KB")
    second_percentage = None
    expect(download_stage.get_by_role("progressbar")).to_have_attribute(
        "data-indeterminate", "true"
    )
    expect(download_stage).not_to_contain_text("192 KB")
    page.get_by_role("button", name="Show Transfer Details", exact=True).click()
    expect(panel_progress).to_have_count(0)
    page.get_by_role("button", name="All transfers", exact=True).click()
    expect(
        page.get_by_role("heading", name="Transfers", exact=True).first
    ).to_be_visible()
    expect(row(page, "batch-second.bin")).to_be_visible()
    cancel_all(page)


def test_transfer_history_filters_cleared_records_and_empty_state(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    page.emulate_media(color_scheme="dark")
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    history = page.get_by_role("region", name="Transfer History", exact=True)
    filters = history.get_by_role("group", name="Filter Finished Transfers", exact=True)
    expect(
        history.get_by_role("heading", name="No Transfers Yet", exact=True)
    ).to_be_visible()
    expect(
        history.get_by_role("button", name="Upload Files", exact=True)
    ).to_have_count(0)
    expect(filters).to_have_count(0)
    expect(history.get_by_role("button", name="Clear history")).to_have_count(0)
    history.get_by_role("button", name="Open My Files").click()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    page.get_by_role("link", name="Transfers", exact=False).click()
    # New first opens the destination context instead of a picker on Transfers.
    page.locator("#new-button").click()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    expect(page.locator("#file-upload-action")).to_be_visible()
    page.keyboard.press("Escape")

    held = []

    def hold_first(route: Any) -> None:
        if route.request.method == "PATCH":
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/v1/uploads/*", hold_first)
    upload(page, ["history-first.bin", "history-second.bin"])
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(30)
    # History behavior is independent of the browser's receive concurrency.
    assert held
    page.get_by_role("link", name="Transfers", exact=False).click()
    expect(filters).to_have_count(0)
    expect(history.get_by_role("button", name="Show Files", exact=True)).to_have_count(
        0
    )
    expect(history.locator(".transfer-item-name")).to_have_count(2)
    expect(row(page, "history-first.bin")).to_be_visible()
    expect(row(page, "history-second.bin")).to_be_visible()
    for route in held:
        route.continue_()
    page.unroute("**/api/v1/uploads/*", hold_first)
    finish_fixture_uploads(page, server, 2)
    filters.get_by_role("button", name="Successful", exact=True).click()
    expect(history.locator(".transfer-batch")).to_have_count(0)
    expect(history.locator(".transfer-item-name")).to_have_count(2)
    page.get_by_role("link", name="My Files", exact=True).click()
    expect(page.locator("#transfer-dialog")).to_have_count(0, timeout=10000)

    page.get_by_role("link", name="Transfers", exact=False).click()
    filters.get_by_role("button", name="Successful", exact=True).click()
    expect(history.get_by_role("button", name="Show Files", exact=True)).to_have_count(
        0
    )
    expect(history.locator(".transfer-item-name")).to_have_count(2)
    expect(history.locator("time")).to_have_count(2)
    expect(
        history.get_by_role("button", name="Clear Finished", exact=True)
    ).to_have_count(0)
    page.screenshot(path=ARTIFACTS / "transfer-history-dark.png", full_page=True)
    # Prove server history remains after browser tracking is removed/reloaded.
    page.evaluate("localStorage.clear()")
    page.reload()
    filters.get_by_role("button", name="Successful", exact=True).click()
    expect(history.locator(".transfer-item-name")).to_have_count(2)
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme="light")
    assert_layout(page)
    for name in ("All", "Successful", "Failed", "Cancelled"):
        expect(filters.get_by_role("button", name=name, exact=True)).to_be_in_viewport()
    page.screenshot(path=ARTIFACTS / "transfer-history-mobile.png", full_page=True)
    filters.get_by_role("button", name="Cancelled", exact=True).click()
    expect(
        history.get_by_role("heading", name="No Cancelled Transfers", exact=True)
    ).to_be_visible()
    expect(
        history.get_by_role("button", name="Upload Files", exact=True)
    ).to_have_count(0)


def test_transfer_task_numbered_pages_keep_folder_intact(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    now = time.time()
    metadata = {
        "id": "explicit-folder-task-0001",
        "name": "Uploaded folder",
        "root_path": "/uploaded-folder",
        "created_at": now,
    }
    members = [
        {
            "id": "folder-member-" + str(index),
            "name": f"member-{index:02}.txt",
            "kind": "upload",
            "folder_upload": metadata,
            "destination": metadata["root_path"],
            "status": "completed",
            "phase": "completed",
            "current": 100,
            "total": 100,
            "created_at": now,
            "finished_at": now,
        }
        for index in range(72)
    ]
    ordinary = [
        {
            "id": "ordinary-task-" + str(index),
            "name": f"separate-{index:02}.txt",
            "kind": "upload",
            "destination": "/",
            "status": "completed",
            "phase": "completed",
            "current": 100,
            "total": 100,
            "created_at": now - index - 1,
            "finished_at": now,
        }
        for index in range(22)
    ]
    offsets = []

    def history(route: Any) -> None:
        payload = route.request.post_data_json
        offset = payload.get("offset", 0)
        offsets.append(offset)
        assert offset in (0, 20)
        route.fulfill(
            json={
                "jobs": members + ordinary[:19] if offset == 0 else ordinary[19:],
                "page": payload["page"],
                "page_size": 20,
                "total_tasks": 23,
                "total_pages": 2,
                "has_more": offset == 0,
            }
        )

    page.route("**/api/v1/transfers/history/tasks", history)
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    center = page.get_by_role("region", name="Transfer History", exact=True)
    finished = center.locator('.transfer-category[data-category="finished"]')
    folder = center.locator('[data-batch-id="explicit-folder-task-0001"]')
    navigation = center.get_by_role("navigation", name="Finished transfer pages")
    first = navigation.get_by_role(
        "button", name="Page 1 of finished transfers", exact=True
    )
    second = navigation.get_by_role(
        "button", name="Page 2 of finished transfers", exact=True
    )
    expect(finished.locator(".transfer-category-title > span")).to_have_text("23")
    expect(folder.locator(".transfer-batch-count")).to_have_text("72 files")
    expect(center.locator(".transfer-item")).to_have_count(19)
    expect(first).to_have_attribute("aria-current", "page")
    second.click()
    expect(finished.locator(".transfer-category-title > span")).to_have_text("23")
    expect(folder).to_have_count(0)
    expect(center.locator(".transfer-item")).to_have_count(3)
    expect(second).to_have_attribute("aria-current", "page")
    assert 20 in offsets
    first.click()
    expect(first).to_have_attribute("aria-current", "page")
    expect(finished.locator(".transfer-category-title > span")).to_have_text("23")
    expect(folder.locator(".transfer-batch-count")).to_have_text("72 files")
    folder.get_by_role("button", name="Show Files", exact=True).click()
    expect(folder.locator(".transfer-item")).to_have_count(20)
    for count in (40, 60, 72):
        folder.locator("button.transfer-show-more").click()
        expect(folder.locator(".transfer-item")).to_have_count(count)
    expect(folder.locator("button.transfer-show-more")).to_have_count(0)
    assert offsets[-1] == 0


def test_transfer_sections_locate_highlight_and_normal_preview(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    upload(page, ["completed-location.txt"])
    first = server.wait_started(1)[0]
    server.control("/finish/" + first["id"], method="POST")
    expect(page.locator(".transfer-item[data-status=completed]")).to_be_visible()
    upload(page, ["still-running.bin"], add=True)
    server.wait_started(2)
    held = []

    def hold_device(route: Any):
        if route.request.method == "PATCH":
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/v1/uploads/*", hold_device)
    receiving = [f"device-receiving-{index}.bin" for index in range(3)]
    upload(page, [*receiving, "queued-device.bin"], add=True)
    page.get_by_role("link", name="Transfers", exact=False).click()
    history = page.get_by_role("region", name="Transfer History", exact=True)
    for label in ("Running", "Queued", "Finished"):
        expect(history.get_by_role("region", name=label, exact=True)).to_be_visible()
    # Three small files are sent together, so the fourth waits its turn.
    queued = history.get_by_role("region", name="Queued", exact=True)
    expect(queued.get_by_role("listitem")).to_have_count(1)
    expect(queued).to_contain_text("queued-device.bin")
    completed = history.locator(".transfer-item[data-status=completed]")
    expect(completed.locator(".transfer-location")).to_have_text("My Files")
    expect(completed).not_to_contain_text("Elapsed")
    expect(completed.locator(".transfer-batch-percent")).to_have_count(0)
    expect(completed.locator(".transfer-bytes")).not_to_contain_text("/")
    page.screenshot(path=ARTIFACTS / "transfer-sections-light.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    page.emulate_media(color_scheme="dark")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=ARTIFACTS / "transfer-sections-mobile.png", full_page=True)
    completed.locator(".transfer-item-name").dblclick()
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    selected = page.locator(".file-row.selected")
    expect(selected).to_have_count(1)
    expect(selected).to_contain_text("completed-location.txt")
    expect(page.get_by_role("dialog")).to_have_count(0)
    selected.get_by_role("button", name="completed-location.txt", exact=True).dblclick()
    expect(page.get_by_role("dialog")).to_be_visible()
    for route in held:
        route.abort()


def test_four_transfers_leave_history_controls_in_view(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 1536, "height": 695})
    page.emulate_media(color_scheme="light", reduced_motion="reduce")
    login(page, server.url)
    names = ["Study book.pdf", "Reference.pdf", "Lecture notes.pdf", "Revision.pdf"]
    queue_last_two = True

    def job_progress(route):
        response = route.fetch()
        payload = response.json()
        for job in payload["jobs"]:
            if queue_last_two and job["name"] in names[2:]:
                job.update(status="queued", phase="queued", current=0)
            elif job["name"] in names:
                job.update(current=48 * 1024)
        route.fulfill(response=response, json=payload)

    page.route("**/api/v1/jobs*", job_progress)
    upload(page, names)
    server.wait_started(len(names))
    page.get_by_role("link", name="Transfers", exact=False).click()
    history = page.get_by_role("region", name="Transfer History", exact=True)
    running = history.get_by_role("region", name="Running", exact=True)
    queued = history.get_by_role("region", name="Queued", exact=True)
    # Files the server already received stay in Running while Telegram is busy.
    expect(running.get_by_role("listitem")).to_have_count(4)
    expect(queued).to_have_count(0)
    expect(running.get_by_text("48 / 64 KB", exact=True)).to_have_count(2)

    page.screenshot(path=ARTIFACTS / "transfer-density-1536.png")
    for item in history.locator(".transfer-item").all():
        assert item.bounding_box()["height"] <= 58
    expect(history.get_by_text("You can close this tab", exact=True)).to_have_count(1)
    last_row = history.get_by_role("listitem").last
    expect(last_row).to_be_in_viewport(ratio=1)
    expect(history.get_by_role("button", name="Clear history")).to_have_count(0)

    queue_last_two = False
    expect(running.get_by_text("48 / 64 KB", exact=True)).to_have_count(4)
    expect(last_row).to_be_in_viewport(ratio=1)
    page.screenshot(path=ARTIFACTS / "transfer-density-four-running.png")

    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        page.emulate_media(color_scheme="dark")
        expect(last_row).to_be_in_viewport(ratio=1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        cancel = running.get_by_role("button", name="Cancel Study book.pdf")
        assert cancel.bounding_box()["width"] >= 44
        assert cancel.bounding_box()["height"] >= 44
        assert cancel.evaluate("""button => {
            const rect = button.getBoundingClientRect();
            return button.contains(document.elementFromPoint(
                rect.x + rect.width / 2, rect.y + rect.height / 2
            ));
        }""")
        page.screenshot(path=ARTIFACTS / f"transfer-density-{width}.png")

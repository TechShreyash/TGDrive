"""Transfer row/column layout, folder headers, and inline recovery controls."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

from tests.support.browser_fixtures import ARTIFACTS, Server, expect, login

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def test_transfer_columns_handle_long_names_paths_and_narrow_screens(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    long_name = "Very-long-file-" + "filenamewithoutspaces" * 10 + "-résumé-写真.zip"
    long_folder = "My Files / " + "Projects-with-a-long-name / " * 16 + "Final"
    now = time.time()
    jobs = []
    for index, status in enumerate(
        ("completed", "cancelled", "queued", "running", "error")
    ):
        jobs.append(
            {
                "id": "column-fixture-" + str(index),
                "name": long_name if status != "cancelled" else "Cancelled-upload.zip",
                "status": status,
                "phase": "uploading" if status == "running" else status,
                "current": 100 if status == "completed" else 40,
                "total": 100,
                "kind": "upload",
                "destination": "/",
                "created_at": now - 100,
                "finished_at": now if status in ("completed", "cancelled") else None,
                "error": "Transfer cancelled"
                if status == "cancelled"
                else "Unbroken_error_" + "details" * 40
                if status == "error"
                else None,
                "location": {
                    "available": True,
                    "folder_path": "/",
                    "folder_label": long_folder,
                    "item_id": "exact",
                    "display_path": long_folder + " / " + long_name,
                },
            }
        )
    page.route(
        "**/api/v1/transfers/history/tasks",
        lambda route: route.fulfill(
            json={
                "jobs": jobs,
                "page": 1,
                "page_size": 20,
                "total_tasks": len(jobs),
                "total_pages": 1,
                "has_more": False,
            }
        ),
    )
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    history = page.get_by_role("region", name="Transfer History", exact=True)
    expect(history.locator(".transfer-item")).to_have_count(5)
    completed = history.locator(".transfer-item[data-status=completed]")
    expect(completed.locator(".transfer-item-name")).to_have_attribute(
        "title", long_name
    )
    expect(completed.locator(".transfer-location")).to_have_attribute(
        "title", long_folder + " / " + long_name
    )
    for inactive_location in history.locator(
        ".transfer-item:not([data-status=completed])"
    ).all():
        expect(
            inactive_location.get_by_role("button", name="Show ", exact=False)
        ).to_have_count(0)
        inactive_location.locator(".transfer-item-name").dblclick()
        expect(
            page.get_by_role("heading", name="Transfers", exact=True)
        ).to_be_visible()
    cancelled = history.locator(".transfer-item[data-status=cancelled]")
    expect(cancelled.locator(".transfer-item-actions button")).to_have_count(0)
    expect(cancelled.locator(".transfer-error")).to_have_count(0)

    for width in (1920, 1440, 1100, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 1000})
        page.emulate_media(color_scheme="dark" if width < 720 else "light")
        page.wait_for_timeout(50)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        layout = completed.evaluate("""row => {
          const rect = el => {
            const r = el.getBoundingClientRect();
            return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,
              width:r.width,height:r.height};
          };
          return {row:rect(row), name:rect(row.querySelector('.transfer-item-name')),
            folder:rect(row.querySelector('.transfer-location')),
            size:rect(row.querySelector('.transfer-bytes')),
            date:rect(row.querySelector('time')),
            actions:rect(row.querySelector('.transfer-item-actions'))};
        }""")
        for field in ("name", "folder", "size", "date", "actions"):
            assert layout[field]["x"] >= layout["row"]["x"] - 1, (width, field, layout)
            assert layout[field]["right"] <= layout["row"]["right"] + 1, (
                width,
                field,
                layout,
            )
        if width >= 1440:
            # The folder is on the status line, below the name and the numbers.
            assert layout["name"]["bottom"] <= layout["folder"]["y"] + 1
            # Size, date and buttons share the centre line of the row.
            centers = [
                layout[field]["y"] + layout[field]["height"] / 2
                for field in ("size", "date", "actions")
            ]
            assert max(centers) - min(centers) <= 1.5, (width, layout)
            assert layout["name"]["right"] <= layout["size"]["x"]
            assert layout["size"]["right"] <= layout["date"]["x"]
            assert layout["row"]["height"] <= 60
        toggle = completed.get_by_role("button", name="Show full filename", exact=True)
        if width in (390, 320):
            name = completed.locator(".transfer-item-name")
            expect(toggle).to_be_visible()
            assert name.evaluate(
                """node => {
                    const lineHeight = parseFloat(getComputedStyle(node).lineHeight);
                    return node.clientHeight <= 2 * lineHeight + 1;
                }"""
            )
            toggle.press("Enter")
            expect(name).to_have_text(long_name)
            assert name.evaluate("n => n.clientHeight >= n.scrollHeight - 1")
            completed.get_by_role("button", name="Collapse filename", exact=True).press(
                "Space"
            )
            expect(toggle).to_be_focused()
            expect(
                cancelled.get_by_role("button", name="Show full filename")
            ).to_have_count(0)
        else:
            expect(toggle).to_have_count(0)
        if width in (1920, 390):
            page.screenshot(
                path=ARTIFACTS / ("transfer-columns-" + str(width) + ".png"),
                full_page=True,
            )


def test_retry_count_appears_beside_cancel_without_moving_rows(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    at = time.time()
    folder_upload = {
        "id": "shift-folder",
        "name": "Holiday pictures",
        "root_path": "/holiday",
        "created_at": at,
    }
    names = ["first.jpg", "second.jpg", "third.jpg", "Alone.jpg"]
    saved = [
        {
            "key": "shift-" + str(index),
            "jobId": "shift-job-" + str(index),
            "name": name,
            "size": 65536,
            "total": 65536,
            "current": 0,
            "lastModified": 0,
            "destination": "/holiday" if index < 3 else "/",
            "state": "uploading",
            "phase": "Uploading to Telegram",
            "initiatedHere": True,
            "batchCreatedAt": (at + index) * 1000,
            **({"folderUpload": folder_upload} if index < 3 else {}),
        }
        for index, name in enumerate(names)
    ]
    page.add_init_script(
        "localStorage.setItem('tgdrive.uploads.v2', "
        + json.dumps(json.dumps(saved))
        + ");"
    )
    failed: set[int] = set()

    def jobs(route: Any) -> None:
        route.fulfill(
            json={
                "jobs": [
                    {
                        "id": "shift-job-" + str(index),
                        "name": name,
                        "kind": "upload",
                        "destination": saved[index]["destination"],
                        "status": "error" if index in failed else "running",
                        "phase": "error" if index in failed else "uploading",
                        "error": "Telegram failed" if index in failed else None,
                        "current": 16384,
                        "total": 65536,
                        "created_at": at + index,
                        "started_at": at + index,
                        **({"folder_upload": folder_upload} if index < 3 else {}),
                    }
                    for index, name in enumerate(names)
                ]
            }
        )

    page.route("**/api/v1/jobs*", jobs)
    login(page, server.url)
    folder = page.locator('[data-batch-id="shift-folder"] .transfer-batch-summary')
    alone = page.locator(".transfer-item").filter(has_text="Alone.jpg")
    cancel = folder.get_by_role("button", name="Cancel Upload of Holiday pictures")
    retry = folder.locator(".transfer-retry")

    def rows() -> list[Any]:
        return page.locator(".transfer-batch-summary, .transfer-item").evaluate_all(
            "rows => rows.map(row => [row.offsetTop, row.offsetHeight])"
        )

    for view in ("floating", "page", "phone"):
        if view == "page":
            page.get_by_role("link", name="Transfers", exact=False).click()
            expect(page.locator(".transfer-page")).to_be_visible()
        if view == "phone":
            page.set_viewport_size({"width": 390, "height": 844})
        failed.clear()
        expect(retry).to_have_count(0)
        expect(alone).to_be_visible()
        before = rows()
        failed.update({0, 2})
        expect(retry).to_have_text("Retry (2)")
        assert rows() == before, view
        buttons = [retry.bounding_box(), cancel.bounding_box()]
        assert buttons[0]["x"] + buttons[0]["width"] <= buttons[1]["x"] + 1
        assert (
            abs(
                buttons[0]["y"]
                + buttons[0]["height"] / 2
                - buttons[1]["y"]
                - buttons[1]["height"] / 2
            )
            <= 1
        )
        assert folder.evaluate("""row => {
          const box = row.getBoundingClientRect();
          return [...row.querySelectorAll('button, strong, span')].every(part => {
            const own = part.getBoundingClientRect();
            return own.width <= 1 || own.right <= box.right + 1;
          });
        }"""), view
        page.screenshot(path=ARTIFACTS / f"transfer-retry-inline-{view}.png")


def test_original_file_recovery_action_is_inline_and_not_stacked(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    name = "Long original video filename " + "archive-" * 15 + ".mkv"
    saved = [
        {
            "key": "recovery-layout",
            "initiatedHere": True,
            "name": name,
            "size": 4500000000,
            "lastModified": 0,
            "destination": "/",
            "state": "receiving",
            "phase": "Sending from this device",
            "current": 3900000000,
            "total": 4500000000,
            "createdAt": time.time() * 1000,
        }
    ]
    page.add_init_script(
        "localStorage.setItem('tgdrive.uploads.v2', "
        + json.dumps(json.dumps(saved))
        + ");"
    )
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    item = page.locator(".transfer-item[data-status=awaiting_file]")
    expect(item).to_be_visible()
    action = item.get_by_role("button", name="Choose File", exact=True)
    expect(
        item.locator(".transfer-recovery").get_by_role("button", name="Choose File")
    ).to_be_visible()
    expect(item.locator(".transfer-item-actions button")).to_have_count(1)
    expect(
        item.locator(".transfer-item-actions").get_by_role(
            "button", name="Cancel " + name
        )
    ).to_be_visible()
    expect(
        item.get_by_role("button", name="Show " + name + " in folder")
    ).to_have_count(0)
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 960})
        page.emulate_media(color_scheme="dark" if width == 1440 else "light")
        expect(action).to_be_visible()
        bounds = item.evaluate("""row => {
          const r = el => {
            const b=el.getBoundingClientRect();
            return {x:b.x,y:b.y,right:b.right,bottom:b.bottom,height:b.height};
          };
          return {row:r(row), recovery:r(row.querySelector('.transfer-recovery')),
            message:r(row.querySelector('.transfer-recovery-message')),
            action:r(row.querySelector('.transfer-recovery-button')),
            cancel:r(row.querySelector('.transfer-item-actions button'))};
        }""")
        assert bounds["action"]["right"] <= bounds["recovery"]["right"] + 1
        assert bounds["cancel"]["y"] < bounds["action"]["bottom"]
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        if width == 1440:
            message_center = bounds["message"]["y"] + bounds["message"]["height"] / 2
            action_center = bounds["action"]["y"] + bounds["action"]["height"] / 2
            assert abs(message_center - action_center) <= 1
        page.screenshot(
            path=ARTIFACTS / ("transfer-recovery-" + str(width) + ".png"),
            full_page=True,
        )
    with page.expect_file_chooser():
        action.click()


def test_ordinary_files_stay_separate_and_folder_headers_stay_compact(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    now = time.time() * 1000
    saved = []
    jobs = []
    for batch_id, batch_name, count, folder, state in (
        ("six-files", "6 files", 6, False, "completed"),
        (
            "photos",
            "Photos from a long memorable holiday " + "album-" * 12,
            3,
            True,
            "completed",
        ),
        ("one-folder", "Single document folder", 1, True, "completed"),
        ("running-files", "2 files", 2, False, "uploading"),
        ("needs-files", "3 files", 3, False, "awaiting_file"),
    ):
        for index in range(count):
            identity = batch_id + "-" + str(index)
            name = (
                "Long filename " + "photo-" * 20
                if folder
                else batch_id + "-document-" + str(index)
            ) + ".txt"
            relative = (
                batch_name + ("/nested/" if folder and index else "/") + name
                if folder
                else None
            )
            destination = (
                "/photos/nested" if folder and index else "/photos" if folder else "/"
            )
            folder_upload = (
                {
                    "id": batch_id + "-folder-selection",
                    "name": batch_name,
                    "root_path": "/photos",
                    "created_at": now / 1000,
                }
                if folder
                else None
            )
            saved.append(
                {
                    "key": identity,
                    "initiatedHere": True,
                    **({"folderUpload": folder_upload} if folder_upload else {}),
                    "jobId": identity if state != "awaiting_file" else None,
                    "name": name,
                    "size": 64 * 1024 * 1024,
                    "lastModified": 0,
                    "destination": destination,
                    "relativePath": relative,
                    "batchId": folder_upload["id"] if folder_upload else batch_id,
                    "batchName": batch_name,
                    "batchCreatedAt": now,
                    "state": state,
                    "phase": "Upload completed"
                    if state == "completed"
                    else "Choose the original file to resume"
                    if state == "awaiting_file"
                    else "Uploading to Telegram",
                    "current": 64 * 1024 * 1024
                    if state == "completed"
                    else 30 * 1024 * 1024,
                    "total": 64 * 1024 * 1024,
                    "finishedAt": now if state == "completed" else None,
                }
            )
            if state == "completed":
                jobs.append(
                    {
                        "id": identity,
                        "name": name,
                        "destination": destination,
                        **({"folder_upload": folder_upload} if folder_upload else {}),
                        "status": "completed",
                        "phase": "completed",
                        "current": 64 * 1024 * 1024,
                        "total": 64 * 1024 * 1024,
                        "created_at": now / 1000 - 100,
                        "finished_at": now / 1000,
                        "location": {
                            "available": True,
                            "folder_path": destination,
                            "folder_label": (
                                "My Files / "
                                + batch_name
                                + (" / nested" if index else "")
                            )
                            if folder
                            else "My Files",
                            "item_id": identity,
                            "display_path": name,
                        },
                    }
                )
    page.add_init_script(
        "localStorage.setItem('tgdrive.uploads.v2', "
        + json.dumps(json.dumps(saved))
        + ");"
    )

    def task_history(route: Any) -> None:
        payload = route.request.post_data_json
        rows = jobs
        total = len(
            {
                ("folder", job["folder_upload"]["id"])
                if job.get("folder_upload")
                else ("file", job["id"])
                for job in rows
            }
        )
        route.fulfill(
            json={
                "jobs": rows,
                "page": payload["page"],
                "page_size": 20,
                "total_tasks": total,
                "total_pages": 1,
                "has_more": False,
            }
        )

    page.route("**/api/v1/transfers/history/tasks", task_history)
    login(page, server.url)
    page.get_by_role("link", name="Transfers", exact=False).click()
    history = page.get_by_role("region", name="Transfer History", exact=True)
    multi = history.locator(".transfer-item").filter(
        has=page.locator(".transfer-item-name", has_text="six-files-document-")
    )
    folder = history.locator(".transfer-batch").filter(
        has=page.locator(
            ".transfer-batch-name", has_text="Photos from a long memorable holiday"
        )
    )
    single_folder = history.locator(".transfer-batch").filter(
        has=page.locator(".transfer-batch-name", has_text="Single document folder")
    )
    expect(multi).to_have_count(6)
    expect(history.locator(".transfer-batch")).to_have_count(2)
    expect(folder.locator(".transfer-batch-count")).to_have_text("3 files")
    expect(single_folder.locator(".transfer-batch-count")).to_have_text("1 file")
    expect(multi.locator(".transfer-batch-status")).to_have_count(0)
    expect(multi.locator(".transfer-history-time")).to_have_count(6)
    expect(
        history.locator(".transfer-item")
        .filter(
            has=page.locator(".transfer-item-name", has_text="running-files-document-")
        )
        .locator(".transfer-item-actions .icon-button[title='Show in Folder']")
    ).to_have_count(0)
    expect(
        history.locator(".transfer-item")
        .filter(
            has=page.locator(".transfer-item-name", has_text="needs-files-document-")
        )
        .get_by_role("button", name="Choose File", exact=True)
    ).to_have_count(3)
    for width in (1920, 1440, 390, 320):
        page.set_viewport_size({"width": width, "height": 1000})
        page.emulate_media(color_scheme="dark" if width >= 1440 else "light")
        if width >= 1440:
            assert (
                folder.locator(".transfer-batch-summary").bounding_box()["height"] <= 64
            )
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        assert history.locator(".transfer-batch-summary").evaluate_all("""
          rows => rows.every(row => {
          const b=row.getBoundingClientRect();
          const selectors = ['button', '.transfer-batch-size',
            '.transfer-batch-time', '.transfer-batch-location'].join(',');
          return [...row.querySelectorAll(selectors)].every(el=>{
            const r=el.getBoundingClientRect();return r.x>=b.x-1&&r.right<=b.right+1;
          });
        })""")
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.emulate_media(color_scheme="dark")
    location_requests = []

    def locate_route(route):
        location_requests.append(route.request.url)
        route.fulfill(json={"available": True, "folder_path": "/photos"})

    page.route("**/api/v1/transfers/location", locate_route)
    folder.locator(".transfer-batch-name").dblclick(delay=30)
    expect(
        folder.get_by_role("button", name="Show Files", exact=True)
    ).to_have_attribute("aria-expanded", "false")
    assert location_requests == []
    folder.get_by_role("button", name="Show Files", exact=True).click()
    folder.get_by_role("button", name="Hide Files", exact=True).click()
    assert location_requests == []
    expect(page.get_by_role("heading", name="Transfers", exact=True)).to_be_visible()
    expect(multi.get_by_role("button", name="Show Files", exact=True)).to_have_count(0)
    expect(multi).to_have_count(6)
    folder.get_by_role("button", name="Show Files", exact=True).click()
    expect(folder.locator(".transfer-item")).to_have_count(3)
    expect(
        folder.locator(".transfer-batch-files .transfer-history-time")
    ).to_have_count(0)
    assert all(
        not label.startswith("My Files")
        for label in folder.locator(
            ".transfer-child .transfer-location"
        ).all_text_contents()
    )
    single_folder.get_by_role("button", name="Show Files", exact=True).click()
    expect(single_folder.locator(".transfer-item")).to_have_count(1)
    assert folder.locator(".transfer-child").evaluate_all("""rows => rows.every(row => {
      const title = row.querySelector('.transfer-item-title').getBoundingClientRect();
      const bytes = row.querySelector('.transfer-bytes').getBoundingClientRect();
      return title.right <= bytes.left + 1;
    })""")
    folder.scroll_into_view_if_needed()
    page.screenshot(path=ARTIFACTS / "compact-batches-desktop.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 1000})
    page.emulate_media(color_scheme="light")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    folder.scroll_into_view_if_needed()
    page.screenshot(path=ARTIFACTS / "compact-batches-mobile.png", full_page=True)

    folder.get_by_role("button", name="Show Photos", exact=False).click()
    assert len(location_requests) == 1
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()

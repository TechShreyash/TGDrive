"""Resumable uploads, folder uploads, cancellation, and queue display."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from tests.browser.node_pages import NODES, fetch_with_rows, is_listing
from tests.support.browser_fixtures import ARTIFACTS, Server, expect, login
from tests.support.browser_helpers import (
    UPLOAD_RECOVERY_RECORDS,
    assert_layout,
    cancel_all,
    finish_fixture_uploads,
    fixture_nodes,
    open_admin,
    row,
    select_folder,
    select_item,
    upload,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


@pytest.mark.browser_fast
def test_resumable_multiple_files_navigation_and_mobile_layout(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    expect(page.get_by_role("heading", name="My Files", exact=True)).to_be_visible()
    upload(page, ["first.txt", "second.txt"])
    started = {item["name"]: item["id"] for item in server.wait_started(2)}
    expect(row(page, "first.txt")).to_have_attribute("data-status", "uploading")
    expect(row(page, "second.txt")).to_have_attribute("data-status", "uploading")
    page.get_by_role("button", name="Hide Transfer Details", exact=True).click()
    expect(page.locator("#transfer-list")).not_to_be_visible()
    page.get_by_role("link", name="Trash", exact=True).click()
    expect(page.get_by_role("heading", name="Trash", exact=True)).to_be_visible()
    page.locator(".drive-nav").get_by_role("link", name="My Files", exact=True).click()
    page.get_by_role("button", name="資料", exact=True).dblclick()
    expect(page.get_by_role("button", name="résumé #1.txt", exact=True)).to_be_visible()
    page.get_by_role("link", name="Transfers", exact=False).click()
    expect(page.get_by_role("heading", name="Transfers", exact=True)).to_be_visible()
    expect(page.locator("#transfer-toggle")).to_have_count(0)
    page.go_back()
    expect(page.get_by_role("button", name="résumé #1.txt", exact=True)).to_be_visible()
    expect(page.locator("#transfer-toggle")).to_have_attribute("aria-expanded", "false")
    page.get_by_role("button", name="Show Transfer Details", exact=True).click()
    toggle = page.locator("#transfer-toggle")
    for destination in (
        "Recent",
        "Starred",
        "Performance",
        "Preloads",
        "Settings",
        "Connections",
        "Backups",
        "Shared Links",
    ):
        open_admin(page)
        page.locator(".drive-nav").get_by_role(
            "link", name=destination, exact=True
        ).click()
        expect(
            page.get_by_role("heading", name=destination, exact=True).first
        ).to_be_visible()
        expect(toggle).to_have_attribute("aria-expanded", "true")
        expect(row(page, "first.txt")).to_be_visible()
    toggle.click()
    page.go_back()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(
        page.get_by_role("progressbar", name="Transfer panel progress")
    ).to_be_visible()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(row(page, "first.txt").locator(".transfer-metrics")).to_contain_text("/s")
    expect(row(page, "first.txt").locator(".transfer-metrics")).to_contain_text(
        "remaining"
    )
    assert_layout(page)
    page.screenshot(path=ARTIFACTS / "react-desktop.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    expect(
        page.get_by_role("button", name="Open transfer progress", exact=True)
    ).to_be_visible()
    expect(page.locator(".transfer-center")).to_have_count(0)
    assert_layout(page)
    page.screenshot(path=ARTIFACTS / "react-mobile.png", full_page=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    server.finish(started["first.txt"])
    expect(row(page, "first.txt")).to_have_attribute("data-status", "completed")
    clear = page.get_by_role("button", name="Clear Finished", exact=True)
    expect(clear).to_be_enabled()
    clear.click()
    expect(row(page, "first.txt")).to_have_count(0)
    expect(row(page, "second.txt")).to_be_visible()
    server.finish(started["second.txt"])
    expect(row(page, "second.txt")).to_have_attribute("data-status", "completed")
    expect(clear).to_be_enabled()
    clear.click()
    expect(page.locator(".transfer-batch")).to_have_count(0)
    page.wait_for_timeout(1800)
    expect(page.locator(".transfer-batch")).to_have_count(0)


def test_uploads_wait_for_the_connection_and_then_continue(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    context, page = desktop
    login(page, server.url)
    names = [f"offline-{index}.txt" for index in range(6)]
    panel = page.locator("#transfer-dialog")
    notice = panel.locator(".transfer-connection-notice")
    context.set_offline(True)
    try:
        upload(page, names)
        expect(notice).to_contain_text("continue automatically")
        expect(panel.locator(".transfer-item[data-status=queued]")).to_have_count(6)
        page.screenshot(path=ARTIFACTS / "uploads-wait-for-connection.png")
    finally:
        context.set_offline(False)
    started = server.wait_started(6)
    assert {item["name"] for item in started} == set(names)
    expect(notice).to_have_count(0)
    expect(panel.locator(".transfer-item[data-status=error]")).to_have_count(0)


def test_upload_starts_again_after_a_restart_ended_its_receipt(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    ended: list[str] = []

    def end_first_receipt(route):
        receipt = route.request.url.rsplit("/", 1)[-1]
        if (
            not ended
            and route.request.method == "PATCH"
            and route.request.headers.get("upload-offset") != "0"
        ):
            ended.append(receipt)
        if receipt in ended:
            route.fulfill(
                status=410,
                json={
                    "detail": "TGDrive stopped before this transfer finished.",
                    "code": "UPLOAD_INTERRUPTED",
                },
            )
        else:
            route.continue_()

    page.route("**/api/v1/uploads/*", end_first_receipt)
    page.locator("#file-input").set_input_files(
        {
            "name": "restarted.bin",
            "mimeType": "application/octet-stream",
            "buffer": b"r" * (10 * 1024 * 1024),
        }
    )
    # Playwright answers the held requests only while it waits for the page.
    expect(row(page, "restarted.bin")).to_have_attribute("data-status", "uploading")
    started = server.wait_started(1)
    assert ended and started[0]["id"] not in ended
    expect(row(page, "restarted.bin")).to_have_count(1)
    server.finish(started[0]["id"])
    expect(row(page, "restarted.bin")).to_have_attribute("data-status", "completed")


def test_reload_reselect_checks_original_and_resumes_acknowledged_bytes(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    payload = {
        "name": "resumable.bin",
        "mimeType": "application/octet-stream",
        "buffer": b"x" * (10 * 1024 * 1024),
    }

    def interrupt_after_first_chunk(route):
        if (
            route.request.method == "PATCH"
            and route.request.headers.get("upload-offset") != "0"
        ):
            # A refusal ends the attempt. A lost connection would keep retrying.
            route.fulfill(status=409, json={"detail": "Synthetic interruption"})
        else:
            route.continue_()

    page.route("**/api/v1/uploads/*", interrupt_after_first_chunk)
    page.locator("#file-input").set_input_files(payload)
    expect(row(page, "resumable.bin")).to_have_attribute("data-status", "error")
    assert server.control()["started"] == []
    page.unroute("**/api/v1/uploads/*", interrupt_after_first_chunk)
    page.add_init_script("""
      const originalDigest = crypto.subtle.digest.bind(crypto.subtle);
      crypto.subtle.digest = async (...args) => {
        await new Promise(resolve => { window.__releaseOriginalCheck = resolve; });
        return originalDigest(...args);
      };
    """)
    page.reload()
    expect(row(page, "resumable.bin")).to_have_attribute("data-status", "error")
    expect(row(page, "resumable.bin").locator(".transfer-recovery")).to_be_visible()
    with page.expect_file_chooser() as chooser:
        row(page, "resumable.bin").get_by_role(
            "button", name="Choose File", exact=True
        ).click()
    resumed_offsets = []
    page.on(
        "request",
        lambda request: (
            resumed_offsets.append(request.headers.get("upload-offset"))
            if request.method == "PATCH" and "/api/v1/uploads/" in request.url
            else None
        ),
    )
    chooser.value.set_files(payload)
    checking = row(page, "resumable.bin")
    expect(checking).to_have_attribute("data-status", "verifying")
    expect(checking.get_by_role("progressbar")).to_have_attribute("value", "0.8")
    expect(checking.locator(".transfer-bytes")).to_have_text("8 / 10 MB")
    expect(checking.locator(".transfer-metrics")).not_to_contain_text("/s")
    expect(checking.locator(".transfer-verification .spinner")).to_be_visible()
    page.screenshot(path=ARTIFACTS / "resume-keeps-upload-progress.png", full_page=True)
    page.evaluate("window.__releaseOriginalCheck()")
    started = server.wait_started(1)
    assert resumed_offsets and resumed_offsets[0] == str(8 * 1024 * 1024)
    expect(row(page, "resumable.bin")).to_have_attribute("data-status", "uploading")
    server.finish(started[0]["id"])
    expect(row(page, "resumable.bin")).to_have_attribute("data-status", "completed")
    expect(page.get_by_role("button", name="resumable.bin", exact=True)).to_be_visible()


def test_cancellation_waits_for_server_confirmation(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    upload(page, ["cancel-me.txt"])
    started = server.wait_started(1)
    expect(row(page, "cancel-me.txt")).to_be_visible()
    page.get_by_role("button", name="Cancel cancel-me.txt", exact=True).click()
    expect(row(page, "cancel-me.txt")).to_have_attribute("data-status", "cancelled")
    assert server.control()["records"][started[0]["id"]]["status"] == "cancelled"
    expect(page.get_by_role("button", name="cancel-me.txt", exact=True)).to_have_count(
        0
    )


@pytest.mark.parametrize("width", [1440, 390])
def test_folder_upload_refresh_keeps_table_selection_page_and_scroll(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path, width: int
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 960})
    held: list[tuple[Any, Any, dict[str, Any]]] = []
    hold = False

    def listing(route: Any) -> None:
        if not is_listing(route.request, "/"):
            route.fallback()
            return
        response, payload = fetch_with_rows(
            route,
            [
                {
                    "id": f"stable-{i}",
                    "name": f"stable-{i:03}.txt",
                    "type": "file",
                    "path": "/",
                    "size": 10,
                }
                for i in range(130)
            ],
        )
        if hold:
            held.append((route, response, payload))
        else:
            route.fulfill(response=response, json=payload)

    page.route(NODES, listing)
    login(page, server.url)
    directory = tmp_path / "Stable upload"
    directory.mkdir()
    for i in range(3):
        (directory / f"upload-{i}.txt").write_bytes(b"folder upload contents")
    dialog = select_folder(page, directory)
    dialog.get_by_role("button", name="Upload", exact=True).click()
    expect(dialog).not_to_be_visible()
    started = server.wait_started(3)
    expect(page.get_by_role("button", name="Stable upload", exact=True)).to_be_visible()
    hide = page.get_by_role("button", name="Hide Transfer Details", exact=True)
    if hide.is_visible():
        hide.click()
    page.get_by_role("button", name="Next Page", exact=True).click()
    select_item(page, "stable-110.txt")
    page.get_by_label("Select stable-110.txt", exact=True).focus()
    page.evaluate("""() => {
      window.stableTable = document.querySelector('.file-table');
      window.stableRow = document.querySelector('[data-item-id="stable-110"]');
      window.tableRemovals = 0;
      new MutationObserver(records => {
        for (const record of records) for (const removed of record.removedNodes)
          if (removed === window.stableTable || removed.contains?.(window.stableTable))
            window.tableRemovals++;
      }).observe(document.querySelector('.workspace'), {childList:true, subtree:true});
      window.stableScroll = document.querySelector(
        innerWidth < 721 ? '.workspace' : '.file-list-scroll');
      window.stableScroll.scrollTop = 250;
    }""")
    scroll = page.evaluate("window.stableScroll.scrollTop")
    assert scroll > 0
    hold = True
    try:
        for item in started:
            server.finish(item["id"])
            deadline = time.monotonic() + 10
            while not held and time.monotonic() < deadline:
                page.wait_for_timeout(50)
            assert len(held) == 1
            expect(page.locator(".loading-state")).to_have_count(0)
            expect(
                page.get_by_label("Select stable-110.txt", exact=True)
            ).to_be_checked()
            route, response, payload = held.pop()
            route.fulfill(response=response, json=payload)
            page.evaluate(
                "() => new Promise(resolve => requestAnimationFrame("
                "() => requestAnimationFrame(resolve)))"
            )
            expect(
                page.get_by_label("Select stable-110.txt", exact=True)
            ).to_be_checked()
            expect(
                page.get_by_label("Select stable-110.txt", exact=True)
            ).to_be_focused()
            expect(page.locator(".pagination")).to_contain_text("Showing 101\u2013")
            assert page.evaluate("window.stableScroll.scrollTop") == scroll
            assert page.evaluate(
                "window.stableTable === document.querySelector('.file-table')"
            )
            assert page.evaluate(
                "window.stableRow === "
                "document.querySelector('[data-item-id=stable-110]')"
            )
            assert page.evaluate("window.tableRemovals") == 0
        page.screenshot(path=ARTIFACTS / f"stable-folder-upload-{width}.png")
    finally:
        hold = False
        for route, response, payload in held:
            route.fulfill(response=response, json=payload)


def test_directory_picker_preserves_nested_paths_and_waits_for_atomic_tree(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    directory = tmp_path / "Project release"
    payloads = {
        "readme.txt": b"Project root readme.",
        "alpha/notes.txt": b"Alpha notes; distinct bytes.",
        "beta/deep/notes.txt": b"Nested beta notes; same basename.",
    }
    for relative, content in payloads.items():
        path = directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (directory / "empty.txt").write_bytes(b"")
    (directory / "empty-directory").mkdir()
    login(page, server.url)
    response = page.request.post(
        server.url + "/api/createNewFolder",
        data={"path": "/", "name": directory.name},
    )
    assert response.ok
    original = next(
        item
        for item in fixture_nodes(page, server, "/")
        if item["name"] == directory.name
    )
    held: list[tuple[Any, Any, dict[str, Any]]] = []
    upload_requests: list[str] = []
    page.on(
        "request",
        lambda request: (
            upload_requests.append(request.url)
            if request.method == "POST" and request.url.endswith("/api/v1/uploads")
            else None
        ),
    )

    def hold_tree_reply(route: Any) -> None:
        response = route.fetch()
        assert response.ok, response.text()
        held.append((route, response, response.json()))

    page.route("**/api/v1/folders/tree", hold_tree_reply)
    dialog = select_folder(page, directory)
    expect(dialog.get_by_role("button", name="Upload", exact=True)).to_be_visible()
    assert server.control()["started"] == []
    expect(dialog.locator(".folder-upload-summary")).to_contain_text("3 files")
    expect(dialog.locator(".folder-upload-destination")).to_have_text("To My Files")
    expect(dialog.locator(".folder-upload-help")).to_have_count(0)
    assert "resumable upload queue" not in dialog.inner_text()
    assert "Keep this tab open" not in dialog.inner_text()
    page.screenshot(path=ARTIFACTS / "folder-upload-review.png", full_page=False)
    dialog.get_by_role("button", name="Upload", exact=True).click()
    try:
        expect(
            dialog.get_by_role("button", name="Cancel Preparation", exact=True)
        ).to_be_visible()
        deadline = time.monotonic() + 10
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert len(held) == 1
        assert upload_requests == [], (
            "No file receipt may precede folder acknowledgement"
        )
        assert server.control()["started"] == []
        request_body = held[0][0].request.post_data_json
        tree = held[0][2]
        assert request_body["root_name"] == directory.name
        assert request_body["destination"] == "/"
        assert request_body["client_request_id"]
        assert {tuple(parts) for parts in request_body["folders"]} == {
            ("alpha",),
            ("beta",),
            ("beta", "deep"),
        }
        assert tree["root"]["id"] != original["id"]
        assert tree["root"]["name"] != directory.name
        assert set(tree["folders"]) == {"", "alpha", "beta", "beta/deep"}
        held[0][0].fulfill(response=held[0][1])
        held.clear()
    finally:
        page.unroute("**/api/v1/folders/tree", hold_tree_reply)
        for route, response, _ in held:
            route.fulfill(response=response)
    expect(dialog).not_to_be_visible()
    started = finish_fixture_uploads(page, server, len(payloads))
    expected_destinations = {
        ("readme.txt", tree["folders"][""]),
        ("notes.txt", tree["folders"]["alpha"]),
        ("notes.txt", tree["folders"]["beta/deep"]),
    }
    assert {(item["name"], item["destination"]) for item in started} == (
        expected_destinations
    )
    assert len(upload_requests) == len(payloads)
    for relative, content in payloads.items():
        parts = relative.split("/")
        parent = tree["folders"]["/".join(parts[:-1])]
        items = fixture_nodes(page, server, parent)
        item = next(item for item in items if item["name"] == parts[-1])
        assert item["type"] == "file"
        response = page.request.get(
            server.url + "/file",
            params={"path": parent + "/" + item["id"], "download": "1"},
        )
        assert response.ok and response.body() == content
    root_items = fixture_nodes(page, server, tree["folders"][""])
    assert not any(
        item["name"] in {"empty.txt", "empty-directory"} for item in root_items
    )
    assert fixture_nodes(page, server, "/" + original["id"]) == []
    saved = page.evaluate(UPLOAD_RECOVERY_RECORDS)
    assert len(saved) == len(payloads)
    assert {item.get("relativePath") for item in saved} == {
        directory.name + "/" + relative for relative in payloads
    }
    page.screenshot(path=ARTIFACTS / "folder-upload-complete.png", full_page=False)


def test_folder_preparation_retries_response_loss_and_cancels_without_files(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    directory = tmp_path / "Retry project"
    directory.mkdir()
    (directory / "retry.txt").write_bytes(b"Retry-safe directory upload.")
    login(page, server.url)
    attempts: list[dict[str, Any]] = []
    prepared: list[dict[str, Any]] = []

    def lose_first_reply(route: Any) -> None:
        attempts.append(route.request.post_data_json)
        response = route.fetch()
        assert response.ok, response.text()
        prepared.append(response.json())
        if len(attempts) == 1:
            route.abort("failed")
        else:
            route.fulfill(response=response)

    page.route("**/api/v1/folders/tree", lose_first_reply)
    dialog = select_folder(page, directory)
    dialog.get_by_role("button", name="Upload", exact=True).click()
    expect(
        dialog.get_by_role("button", name="Retry Preparation", exact=True)
    ).to_be_visible()
    assert len(prepared) == 1
    assert server.control()["started"] == []
    dialog.get_by_role("button", name="Retry Preparation", exact=True).click()
    expect(dialog).not_to_be_visible()
    page.unroute("**/api/v1/folders/tree", lose_first_reply)
    assert len(attempts) == 2
    assert attempts[0] == attempts[1]
    assert prepared[0]["folders"] == prepared[1]["folders"]
    assert prepared[0]["root"]["id"] == prepared[1]["root"]["id"]
    finish_fixture_uploads(page, server, 1)
    matching = [
        item
        for item in fixture_nodes(page, server, "/")
        if item["name"] == directory.name
    ]
    assert len(matching) == 1

    cancelled_directory = tmp_path / "Cancelled project"
    cancelled_directory.mkdir()
    (cancelled_directory / "never-queued.txt").write_bytes(b"Do not enqueue.")
    held: list[tuple[Any, dict[str, Any]]] = []

    def hold_cancelled_reply(route: Any) -> None:
        response = route.fetch()
        assert response.ok, response.text()
        held.append((route, response.json()))

    page.route("**/api/v1/folders/tree", hold_cancelled_reply)
    dialog = select_folder(page, cancelled_directory)
    dialog.get_by_role("button", name="Upload", exact=True).click()
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(held) == 1
    prepared_root = held[0][1]["folders"][""]
    try:
        dialog.get_by_role("button", name="Cancel Preparation", exact=True).click()
        for route, _ in held:
            route.abort("aborted")
        held.clear()
        expect(dialog.get_by_role("status")).to_contain_text(
            "Preparation cancelled. No files were queued."
        )
        expect(
            dialog.get_by_role("button", name="Retry Preparation", exact=True)
        ).to_be_visible()
        assert len(server.control()["started"]) == 1
        assert fixture_nodes(page, server, prepared_root) == []
        dialog.get_by_role("button", name="Close", exact=True).click()
        expect(dialog).not_to_be_visible()
        assert (
            page.locator(".transfer-item-name", has_text="never-queued.txt").count()
            == 0
        )
    finally:
        page.unroute("**/api/v1/folders/tree", hold_cancelled_reply)
        for route, _ in held:
            route.abort("aborted")


def test_large_folder_upload_stays_compact_bounded_and_filterable(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    login(page, server.url)
    names = [f"batch-file-{number:03}.txt" for number in range(100)]
    directory = tmp_path / "Batch files"
    directory.mkdir()
    for name in names:
        (directory / name).write_bytes(b"x" * 65536)
    dialog = select_folder(page, directory)
    dialog.get_by_role("button", name="Upload", exact=True).click()
    expect(dialog).not_to_be_visible()
    batch = page.locator(".transfer-batch")
    expect(batch).to_have_count(1)
    expect(batch).to_be_visible()
    toggle = batch.locator("button.transfer-batch-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(batch.locator(".transfer-item")).to_have_count(0)
    batch_name = batch.locator(".transfer-batch-name").inner_text()
    progress = batch.locator(".transfer-batch-summary > progress")
    expect(progress).to_be_visible()
    assert progress.get_attribute("aria-label") in {
        "Device upload progress for " + batch_name,
        "Telegram upload progress for " + batch_name,
    }
    expect(batch.locator(".transfer-batch-status")).to_contain_text("100")
    page.screenshot(path=ARTIFACTS / "upload-batch-collapsed.png", full_page=False)
    server.wait_started(100)
    assert len(server.control()["started"]) == 100, (
        "Device receipts must continue independently of busy Telegram jobs"
    )
    expect(batch).to_have_attribute("data-stage", "telegram")
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(batch.locator(".transfer-item")).to_have_count(20)
    expect(
        batch.get_by_role("group", name="Files shown for " + batch_name, exact=True)
    ).to_have_count(0)

    expect(batch.locator(".transfer-item")).to_have_count(20)
    batch.locator("button.transfer-show-more").click()
    expect(batch.locator(".transfer-item")).to_have_count(40)
    page.screenshot(path=ARTIFACTS / "upload-batch-expanded.png", full_page=False)
    toggle.click()
    expect(batch.locator(".transfer-item")).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    heading = page.get_by_role("heading", name="My Files", exact=True).bounding_box()
    assert heading is not None and heading["height"] <= 64, (
        "Mobile toolbar actions must not squeeze the heading into vertical letters"
    )
    expect(batch).to_have_count(0)
    expect(page.locator(".mobile-transfer-status")).to_be_visible()
    page.screenshot(path=ARTIFACTS / "upload-batch-mobile.png", full_page=False)
    page.set_viewport_size({"width": 1440, "height": 960})
    cancel_all(page)
    deadline = time.monotonic() + 15
    saved = []
    while time.monotonic() < deadline:
        saved = page.evaluate(UPLOAD_RECOVERY_RECORDS)
        if len(saved) == 100 and all(item["state"] == "cancelled" for item in saved):
            break
        page.wait_for_timeout(100)
    assert len(saved) == 100 and all(item["state"] == "cancelled" for item in saved)
    assert len({item["batchId"] for item in saved}) == 1
    expect(batch.locator(".transfer-batch-name")).to_have_text(directory.name)
    toggle.click()
    expect(batch.locator(".transfer-files-toolbar")).to_have_count(0)
    expect(batch.locator(".transfer-item")).to_have_count(20)
    assert all(
        item.get_attribute("data-status") == "cancelled"
        for item in batch.locator(".transfer-item").all()
    )
    root = saved[0]["folderUpload"]["root_path"]
    assert not any(item["name"] in names for item in fixture_nodes(page, server, root))


def test_queued_uploads_have_no_elapsed_speed_or_eta(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    page.route(
        "**/api/v1/uploads",
        lambda route: route.fulfill(
            status=507, json={"detail": "Synthetic upload staging full"}
        ),
    )
    login(page, server.url)
    upload(page, ["waiting-one.bin", "waiting-two.bin"])
    panel = page.locator("#transfer-dialog")
    expect(panel.locator(".transfer-batch")).to_have_count(0)
    expect(panel.locator(".transfer-item")).to_have_count(2)
    expect(panel.locator(".transfer-queue-title")).to_contain_text("2 uploads waiting")
    page.wait_for_timeout(1200)
    assert "Elapsed" not in panel.inner_text()
    assert "remaining" not in panel.inner_text()
    assert "/s" not in panel.inner_text()
    assert server.control()["started"] == []
    saved = page.evaluate(UPLOAD_RECOVERY_RECORDS)
    assert len(saved) == 2
    assert all(
        item["state"] == "queued" and not item.get("startedAt") for item in saved
    )
    expect(panel.get_by_role("button", name="Show Files", exact=True)).to_have_count(0)
    assert "Elapsed" not in panel.inner_text()
    expect(panel.locator("select")).to_have_count(0)
    expect(panel.locator('[data-filter="active"]')).to_have_count(0)
    expect(panel.locator('[data-filter="attention"]')).to_have_count(0)
    page.screenshot(path=ARTIFACTS / "queued-upload-no-elapsed.png", full_page=False)
    cancel_all(page)
    expect(panel.locator(".transfer-item[data-status=cancelled]")).to_have_count(2)

"""Torrent import controls and recovery against synthetic HTTP job responses."""

from __future__ import annotations

from typing import Any

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    Server,
    expect,
    login,
)
from tests.support.browser_fixtures import browser as browser_fixture
from tests.support.browser_fixtures import desktop as desktop_fixture
from tests.support.browser_fixtures import server as server_fixture
from tests.support.browser_helpers import (
    UPLOAD_RECOVERY_RECORDS,
)

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_url_compatibility_switch_keeps_thumb_inside_track_without_importing(
    server: Server, desktop: tuple[Any, Any], width: int, theme: str
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 960})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
    page.emulate_media(reduced_motion="reduce")
    starts: list[str] = []

    def unexpected_import(route: Any) -> None:
        starts.append(route.request.url)
        route.abort()

    page.route("**/api/v1/transfers/url", unexpected_import)
    login(page, server.url)
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="Upload from URL", exact=True).click()
    dialog = page.get_by_role("dialog", name="Upload from URL", exact=True)
    expect(dialog).to_contain_text("Save to My Files")
    invalid = dialog.get_by_label("Direct File URL", exact=True)
    invalid.fill("incomplete-link")
    dialog.get_by_role("button", name="Start Import", exact=True).click()
    expect(dialog.get_by_role("alert")).to_contain_text("Enter a direct HTTP")
    expect(invalid).to_have_value("incomplete-link")
    dialog.get_by_label("Direct File URL", exact=True).fill(
        "https://example.invalid/switch-check.bin"
    )
    switch = dialog.get_by_role("checkbox", name="Compatibility Mode", exact=False)
    expect(switch).to_be_visible()
    expect(switch).to_have_css("width", "40px")
    expect(switch).to_have_css("height", "24px")

    def assert_thumb_inside(checked: bool) -> None:
        if checked:
            expect(switch).to_be_checked()
        else:
            expect(switch).not_to_be_checked()
        geometry = page.wait_for_function(
            """el => {
                const rail = getComputedStyle(el);
                const thumb = getComputedStyle(el, '::before');
                const box = el.getBoundingClientRect();
                const x = parseFloat(thumb.left) +
                    parseFloat(rail.borderLeftWidth) +
                    (parseFloat(thumb.translate) || 0);
                const y = parseFloat(thumb.top) + parseFloat(rail.borderTopWidth);
                const w = parseFloat(thumb.width), h = parseFloat(thumb.height);
                const center = x + w / 2;
                if (el.checked ? center <= box.width / 2 : center >= box.width / 2)
                    return false;
                return {x, y, w, h, width: box.width, height: box.height};
            }""",
            arg=switch.element_handle(),
        ).json_value()
        assert geometry["w"] > 0 and geometry["h"] > 0
        assert geometry["x"] >= 0 and geometry["y"] >= 0
        assert geometry["x"] + geometry["w"] <= geometry["width"] + 0.5
        assert geometry["y"] + geometry["h"] <= geometry["height"] + 0.5

    assert_thumb_inside(False)
    page.screenshot(path=ARTIFACTS / f"url-switch-off-{width}-{theme}.png")
    dialog.locator("label.check-field").click()
    assert_thumb_inside(True)
    page.screenshot(path=ARTIFACTS / f"url-switch-on-{width}-{theme}.png")
    switch.focus()
    page.keyboard.press("Space")
    assert_thumb_inside(False)
    switch.click()
    assert_thumb_inside(True)
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).not_to_be_visible()
    assert starts == []


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_torrent_import_metadata_and_reload_keep_server_identity(
    server: Server, desktop: tuple[Any, Any], width: int
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 960})
    job = {
        "id": "torrent-server-job",
        "name": "Sample folder",
        "kind": "torrent",
        "source_kind": "torrent",
        "status": "running",
        "phase": "torrent_metadata",
        "current": 0,
        "total": 0,
        "destination": "/",
    }
    starts: list[dict[str, Any]] = []

    def start(route: Any) -> None:
        starts.append(route.request.post_data_json)
        route.fulfill(json={"status": "ok", "id": job["id"]})

    page.route("**/api/v1/transfers/torrent", start)
    page.route(
        "**/api/getTransferProgress",
        lambda route: route.fulfill(json={"status": "ok", "data": job}),
    )
    page.route(
        "**/api/v1/jobs",
        lambda route: route.fulfill(json={"jobs": [job] if starts else []}),
    )
    login(page, server.url)
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="Import torrent", exact=True).click()
    dialog = page.get_by_role("dialog", name="Import torrent", exact=True)
    expect(dialog).to_be_visible()
    source = "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Sample%20folder"
    dialog.get_by_label("Magnet link or torrent URL", exact=True).fill(source)
    expect(dialog.get_by_label("Compatibility Mode", exact=False)).to_have_count(0)
    assert dialog.evaluate(
        "el => el.getBoundingClientRect().right <= window.innerWidth"
    )
    page.screenshot(path=ARTIFACTS / f"torrent-dialog-{width}.png")
    dialog.get_by_role("button", name="Start Import", exact=True).click()
    expect(dialog).not_to_be_visible()
    if width <= 720:
        page.get_by_role("button", name="Open transfer progress", exact=True).click()
    else:
        expect(page.locator(".transfer-center")).to_be_visible()
    toggle = page.get_by_role("button", name="Show Transfer Details", exact=True)
    if toggle.count():
        toggle.click()
    expect(page.get_by_text("Reading torrent metadata…", exact=True)).to_be_visible()
    meter = page.locator(".transfer-precheck-progress")
    expect(meter).to_be_visible()
    expect(meter).not_to_have_attribute("aria-valuenow", "0")
    expect(page.locator(".transfer-item progress")).to_have_count(0)
    assert len(starts) == 1
    assert starts[0]["url"] == source
    assert starts[0]["path"] == "/"
    assert starts[0]["client_request_id"]
    page.reload()
    expect(page.get_by_text("Reading torrent metadata…", exact=True)).to_be_visible()
    expect(
        page.get_by_text("Choose the original file to resume", exact=True)
    ).to_have_count(0)
    saved = page.evaluate(UPLOAD_RECOVERY_RECORDS)
    receipt = next(item for item in saved if item.get("jobId") == job["id"])
    assert receipt["kind"] == "torrent"
    assert receipt["state"] == "uploading"
    assert len(starts) == 1
    page.screenshot(path=ARTIFACTS / f"torrent-reloaded-{width}.png")


def test_multi_file_torrent_waits_for_a_file_choice(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    job: dict[str, Any] = {
        "id": "torrent-choice-job",
        "name": "Album",
        "kind": "torrent",
        "source_kind": "torrent",
        "status": "queued",
        "phase": "torrent_select",
        "current": 0,
        "total": 12,
        "destination": "/",
        "torrent_choice": [
            {"path": "Album/a.txt", "size": 3},
            {"path": "Album/Disc/b.bin", "size": 4},
            {"path": "Album/Extra/c.bin", "size": 5},
        ],
    }
    starts: list[dict[str, Any]] = []
    choices: list[dict[str, Any]] = []

    def start(route: Any) -> None:
        starts.append(route.request.post_data_json)
        route.fulfill(json={"status": "ok", "id": job["id"]})

    def choose(route: Any) -> None:
        choices.append(route.request.post_data_json)
        job.update(status="running", phase="downloading", total=8)
        job.pop("torrent_choice")
        route.fulfill(json=job)

    page.route("**/api/v1/transfers/torrent", start)
    page.route("**/api/v1/jobs/torrent-choice-job/torrent-files", choose)
    page.route(
        "**/api/getTransferProgress",
        lambda route: route.fulfill(json={"status": "ok", "data": job}),
    )
    page.route(
        "**/api/v1/jobs",
        lambda route: route.fulfill(json={"jobs": [job] if starts else []}),
    )
    login(page, server.url)
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="Import torrent", exact=True).click()
    dialog = page.get_by_role("dialog", name="Import torrent", exact=True)
    dialog.get_by_label("Magnet link or torrent URL", exact=True).fill(
        "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=Album"
    )
    dialog.get_by_role("button", name="Start Import", exact=True).click()
    toggle = page.get_by_role("button", name="Show Transfer Details", exact=True)
    if toggle.count():
        toggle.click()
    page.get_by_role("button", name="Choose files (3)", exact=True).click()
    picker = page.get_by_role("form", name="Choose files from Album", exact=True)
    expect(picker).to_be_visible()
    assert starts[0]["select_files"] is True
    all_files = picker.get_by_role("checkbox", name="All files", exact=True)
    expect(all_files).to_be_checked()
    all_files.uncheck()
    expect(picker.get_by_role("button", name="Import 0 files · 0 B")).to_be_disabled()
    all_files.check()
    picker.get_by_role("checkbox", name="Disc/b.bin").uncheck()
    expect(all_files).to_have_js_property("indeterminate", True)
    submit = picker.get_by_role("button", name="Import 2 files · 8 B", exact=True)
    page.screenshot(path=ARTIFACTS / "torrent-file-choice.png")
    submit.click()
    expect(picker).to_have_count(0)
    assert choices == [{"files": [0, 2]}]


@pytest.mark.parametrize("width", [1536, 390])
def test_several_links_start_together_and_refused_lines_stay(
    server: Server, desktop: tuple[Any, Any], width: int
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    requests: list[dict[str, Any]] = []
    jobs: list[dict[str, Any]] = []

    def start(route: Any) -> None:
        body = route.request.post_data_json
        requests.append(body)
        if len(requests) == 1:
            route.abort("connectionreset")
            return
        results = []
        for link in body["links"]:
            identity = {"client_request_id": link["client_request_id"]}
            if link["url"].endswith("private.bin"):
                problem = "Remote URL uses a non-public IP address"
                results.append(identity | {"status": 422, "error": problem})
                continue
            job = {
                "id": "job-" + link["client_request_id"],
                "name": link["url"].rsplit("/", 1)[-1],
                "kind": "remote",
                "status": "running",
                "phase": "checking_source",
                "current": 0,
                "total": 0,
                "destination": "/",
            }
            jobs.append(job)
            results.append(identity | {"status": 200, "id": job["id"], "data": job})
        route.fulfill(json={"status": "ok", "results": results})

    page.route("**/api/v1/transfers/links", start)
    page.route("**/api/v1/jobs", lambda route: route.fulfill(json={"jobs": list(jobs)}))
    login(page, server.url)
    page.locator("#new-button:visible, #compact-new-button:visible").click()
    page.get_by_role("button", name="Upload from URL", exact=True).click()
    dialog = page.get_by_role("dialog", name="Upload from URL", exact=True)
    field = dialog.get_by_label("Direct File URL", exact=True)
    name = dialog.get_by_label("File name (optional)", exact=True)
    expect(name).to_be_enabled()
    field.fill("https://example.com/one.bin")
    height = field.bounding_box()["height"]
    dialog.get_by_role("button", name="Add another link", exact=True).click()
    expect(field).to_be_focused()
    page.keyboard.type("https://example.com/two.bin")
    # In a list, Enter adds a line instead of starting the import.
    page.keyboard.press("Enter")
    page.keyboard.insert_text(
        "https://example.com/two.bin\n\nhttp://192.168.1.10/private.bin\n"
        "magnet:?xt=urn:btih:" + "a" * 40
    )
    assert field.bounding_box()["height"] > height
    expect(name).to_be_disabled()
    submit = dialog.get_by_role("button", name="Start 4 Imports", exact=True)
    submit.click()
    # The connection dropped, so every line is still there.
    expect(dialog.get_by_role("alert")).to_be_visible()
    submit.click()
    expect(field).to_have_value(
        "http://192.168.1.10/private.bin\nmagnet:?xt=urn:btih:" + "a" * 40
    )
    problems = dialog.get_by_role("alert")
    expect(problems).to_contain_text("Remote URL uses a non-public IP address")
    expect(problems).to_contain_text("Use Import torrent for it.")
    expect(field).to_have_attribute("aria-invalid", "true")
    assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    page.screenshot(path=ARTIFACTS / f"several-links-{width}.png")
    first, second = requests
    assert [link["url"] for link in first["links"]] == [
        "https://example.com/one.bin",
        "https://example.com/two.bin",
        "http://192.168.1.10/private.bin",
    ]
    assert first == second
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    if width <= 720:
        page.get_by_role("button", name="Open transfer progress", exact=True).click()
    toggle = page.get_by_role("button", name="Show Transfer Details", exact=True)
    if toggle.count():
        toggle.click()
    # Separate imports, in the order of the lines.
    expect(page.locator(".transfer-item .transfer-item-name")).to_have_text(
        ["one.bin", "two.bin"]
    )

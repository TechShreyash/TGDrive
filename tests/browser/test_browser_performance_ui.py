"""Owner cache and performance controls in real Chromium."""
# ruff: noqa: F811 - pytest fixture parameters shadow imported fixture functions.

from __future__ import annotations

import json
import os
import re
import time

import pytest

pytestmark = pytest.mark.e2e
if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium tests", allow_module_level=True)

from tests.support.browser_fixtures import (  # noqa: E402
    ARTIFACTS,
    browser,  # noqa: F401 - shared pytest fixture
    desktop,  # noqa: F401 - shared pytest fixture
    expect,
    login,
    server,  # noqa: F401 - shared pytest fixture
)
from tests.support.browser_helpers import (  # noqa: E402
    open_admin,
    set_appearance,
)

WAITING_TEXT = "No reading yet"
LAST_CHECKED = re.compile("^Last checked ")


def test_cache_entry_names_purposes_search_and_scoped_eviction(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = page.request.get(server.url + "/api/v1/preloads").json()
    snapshot["jobs"] = []
    snapshot["active_jobs"] = 0
    filename = (
        "Cyberpunk.Edgerunners.S02E01.Last.Chance.for.a.Slow.Dance.1080p."
        "NF.WEB-DL.DUAL.DDP5.1.H.264-VARYG.mkv"
    )
    files = [
        {
            "id": identity,
            "name": name,
            "message_id": 17 + index,
            "size": 100,
            "ready_bytes": ready,
            "complete": ready == 100,
            "ready_ranges": [[0, ready]],
            **({"purpose": purpose} if purpose else {}),
        }
        for index, (identity, name, purpose, ready) in enumerate(
            (
                ("original-key", filename, "original", 20),
                ("poster-key", filename, "poster", 100),
                ("unknown-key", "", "unknown", 100),
                ("legacy-key", "Old download.mp4", None, 100),
            )
        )
    ]
    snapshot["cache"]["files"] = files.copy()
    cleared = []

    def inventory(route):
        if route.request.method == "POST":
            body = route.request.post_data_json
            cleared.append(body)
            snapshot["cache"]["files"] = [
                file
                for file in snapshot["cache"]["files"]
                if file["id"] != body["file_id"]
            ]
            route.fulfill(json={"status": "ok"})
        else:
            route.fulfill(json=snapshot)

    page.route("**/api/v1/preloads**", inventory)
    page.goto(server.url + "/?view=preloads")
    expect(page.get_by_role("heading", name="Cached entries")).to_be_visible()
    rows = page.locator(".cached-file")
    expect(rows).to_have_count(4)
    original = rows.filter(has=page.get_by_text(filename, exact=True))
    expect(original.locator(".cache-ready-state")).to_have_text("Partial")
    expect(original).to_contain_text("20 / 100 B cached")
    # What "Partial" means is said once for the list, not in every row.
    expect(page.get_by_text("Partial entries hold", exact=False)).to_have_count(1)
    expect(original.locator(".cached-file-note")).to_have_count(0)
    poster = rows.filter(has_text="Poster for " + filename)
    expect(poster.locator(".cache-ready-state")).to_have_text("Poster cached")
    expect(rows.filter(has_text="Cached data · message 19")).to_contain_text(
        "Fully cached"
    )
    expect(rows.filter(has_text="Old download.mp4")).to_contain_text("Fully cached")
    page.get_by_role("button", name="Fully cached 3", exact=True).click()
    expect(rows).to_have_count(3)
    search = page.get_by_role("searchbox", name="Search cached files", exact=True)
    search.fill("poster for cyberpunk")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("Poster cached")
    search.fill("cached data")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("message 19")
    search.fill("")
    page.get_by_role("button", name="All 4", exact=True).click()
    page.screenshot(
        path=ARTIFACTS / "cache-entry-purposes-desktop.png", animations="disabled"
    )
    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_role("button", name="Change Appearance", exact=True).click()
    page.get_by_role("menuitemradio", name="Dark", exact=True).click()
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        poster.scroll_into_view_if_needed()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        title = poster.locator("strong")
        expect(title).to_have_attribute("title", "Poster for " + filename)
        assert title.evaluate("node => node.clientHeight <= 63")
        assert title.evaluate("node => getComputedStyle(node).webkitLineClamp") == "3"
        assert title.bounding_box()["width"] >= 180
        assert poster.bounding_box()["height"] <= 160
        state = poster.locator(".cache-ready-state").bounding_box()
        heading = poster.locator(".cached-file-heading").bounding_box()
        assert state["y"] >= heading["y"] + heading["height"]
        page.screenshot(
            path=ARTIFACTS / f"cache-entry-long-names-{width}-dark.png",
            animations="disabled",
        )
    poster.get_by_role(
        "button", name="Evict cached bytes for Poster for " + filename, exact=True
    ).click()
    dialog = page.get_by_role("dialog", name="Clear cached entry?", exact=True)
    expect(dialog).to_contain_text("Poster for " + filename)
    expect(dialog.get_by_role("button", name="Keep Cache")).to_be_focused()
    dialog.get_by_role("button", name="Clear Cached Entry", exact=True).click()
    expect(rows).to_have_count(3)
    assert cleared == [{"file_id": "poster-key"}]
    assert snapshot["cache"]["files"] == [files[0], files[2], files[3]]
    expect(original).to_contain_text("20 / 100 B cached")


def test_cache_inventory_filters_verified_coverage_and_clear_actions(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = page.request.get(server.url + "/api/v1/preloads").json()
    snapshot["cache"]["files"] = [
        {
            "id": "ready-file",
            "name": "Prepared movie.mp4",
            "size": 100,
            "ready_bytes": 100,
            "complete": True,
            "ready_ranges": [[0, 100]],
        },
        {
            "id": "partial-file",
            "name": "Interview.mkv",
            "size": 100,
            "ready_bytes": 100,
            "complete": True,
            "ready_ranges": [[0, 10], [90, 100]],
        },
    ]
    snapshot["jobs"] = [
        {
            "id": "active",
            "file_id": "partial-file",
            "name": "Interview.mkv",
            "state": "preparing",
            "mode": "auto",
            "bytes_done": 20,
            "target_bytes": 100,
            "size": 100,
            "start": 0,
            "end": 100,
        },
        {
            "id": "failed",
            "file_id": "other-file",
            "name": "Uncached video.mp4",
            "state": "failed",
            "mode": "manual",
            "bytes_done": 0,
            "target_bytes": 100,
            "size": 100,
            "start": 0,
            "end": 100,
            "error": "Telegram is temporarily unavailable",
        },
    ]
    snapshot["active_jobs"] = 1
    page.route("**/api/v1/preloads", lambda route: route.fulfill(json=snapshot))
    cleared = []

    def clear(route):
        cleared.append(route.request.post_data_json)
        if len(cleared) == 1:
            route.fulfill(status=503, json={"detail": "Cache is busy. Try again."})
        else:
            route.fulfill(json={"status": "ok"})

    page.route("**/api/v1/preloads/clear", clear)
    page.goto(server.url + "/?view=preloads")
    expect(page.locator(".cached-file")).to_have_count(2)
    expect(
        page.locator(".cached-file").filter(has_text="Interview.mkv")
    ).to_contain_text("Preloading")
    ready = page.locator(".cached-file").filter(has_text="Prepared movie")
    partial = page.locator(".cached-file").filter(has_text="Interview.mkv")
    # Ready rows hide the coverage bar; the painted range stays in the markup.
    expect(ready.locator("svg[role=img]")).to_be_hidden()
    expect(ready.locator(".cache-coverage-ready")).to_have_attribute("x", "0")
    expect(ready.locator(".cache-coverage-ready")).to_have_attribute("width", "1000")
    expect(ready.locator(".cache-ready-state")).to_have_text("Fully cached")
    segments = partial.locator(".cache-coverage-ready")
    expect(segments).to_have_count(2)
    assert [segments.nth(i).get_attribute("x") for i in range(2)] == ["0", "900"]
    assert [segments.nth(i).get_attribute("width") for i in range(2)] == ["100", "100"]
    assert ready.locator(".cache-coverage-ready").evaluate(
        "node => getComputedStyle(node).fill"
    ) != segments.first.evaluate("node => getComputedStyle(node).fill")
    expect(partial.locator(".cache-ready-state")).to_contain_text("Partial")
    expect(page.get_by_text("Cached ranges", exact=False)).to_have_count(0)
    expect(page.get_by_text("Cache details and recent preparations")).to_have_count(0)
    expect(page.get_by_role("heading", name="Preload queue")).to_be_visible()
    expect(
        page.get_by_text("Telegram is temporarily unavailable", exact=True)
    ).to_be_visible()
    page.get_by_role("button", name="Fully cached 1", exact=True).click()
    expect(page.locator(".cached-file")).to_have_count(1)
    expect(page.locator(".cached-file")).to_contain_text("Prepared movie")
    page.get_by_role("button", name="Partial 1", exact=True).click()
    expect(page.locator(".cache-coverage")).to_contain_text("20 / 100 B cached")
    expect(page.locator(".cache-coverage")).to_contain_text("20%")
    page.get_by_role("searchbox", name="Search cached files", exact=True).fill(
        "missing"
    )
    expect(
        page.get_by_text("No cached entries match this filter.", exact=False)
    ).to_be_visible()
    page.get_by_role("searchbox", name="Search cached files", exact=True).fill("")
    page.get_by_role("button", name="All 2", exact=True).click()

    # Retain tiny-range edge checks above; judge the composition with realistic
    # synthetic file sizes and actual tier counters, independent of coverage.
    gib = 1024**3
    snapshot["cache"]["memory"]["bytes"] = 80 * 1024**2
    snapshot["cache"]["memory"]["effective_max_bytes"] = 256 * 1024**2
    snapshot["cache"]["disk"]["max_bytes"] = 10 * gib
    snapshot["cache"]["files"][0].update(
        name="Prepared movie - director's cut remastered full edition 2026.mp4",
        size=2 * gib,
        ready_bytes=2 * gib,
        ready_ranges=[[0, 2 * gib]],
    )
    snapshot["cache"]["files"][1].update(
        size=gib, ready_ranges=[[0, gib // 10], [gib * 9 // 10, gib]]
    )
    snapshot["cache"]["disk"]["bytes"] = 2 * gib + gib // 10 + (gib - gib * 9 // 10)
    page.get_by_role("button", name="Refresh Cache Inventory").click()
    expect(page.get_by_role("group", name="Memory cache", exact=True)).to_contain_text(
        "31%"
    )
    expect(page.get_by_role("group", name="Disk cache", exact=True)).to_contain_text(
        "22%"
    )
    page.screenshot(path=ARTIFACTS / "owner-preloads-desktop.png", full_page=True)
    page.get_by_role("button", name="Evict cached bytes for Interview.mkv").click()
    dialog = page.get_by_role("dialog", name="Clear cached entry?", exact=True)
    expect(dialog.get_by_role("button", name="Keep Cache")).to_be_focused()
    assert cleared == []
    dialog.get_by_role("button", name="Keep Cache").click()
    expect(dialog).not_to_be_visible()
    page.get_by_role("button", name="Evict cached bytes for Interview.mkv").click()
    dialog.get_by_role("button", name="Clear Cached Entry", exact=True).click()
    expect(dialog.get_by_role("alert")).to_have_text("Cache is busy. Try again.")
    expect(page.locator(".toast")).to_have_count(0)
    dialog.get_by_role("button", name="Clear Cached Entry", exact=True).click()
    feedback = page.get_by_text(
        "Cached bytes evicted. The original is unchanged.", exact=True
    )
    expect(feedback).to_have_count(1)
    expect(feedback).to_be_visible()
    assert cleared == [{"file_id": "partial-file"}] * 2
    page.get_by_role("button", name="Dismiss Notification").click()
    page.set_viewport_size({"width": 390, "height": 844})
    set_appearance(page, "dark")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(
        page.get_by_role("searchbox", name="Search cached files", exact=True)
    ).to_be_visible()
    page.screenshot(path=ARTIFACTS / "owner-preloads-mobile-dark.png", full_page=True)

    # The same coverage and controls stay usable in compact layouts and themes.
    for width, theme in [
        (1440, "light"),
        (1440, "dark"),
        (390, "light"),
        (390, "dark"),
        (320, "dark"),
    ]:
        page.set_viewport_size({"width": width, "height": 900})
        set_appearance(page, theme)
        if width == 320 and theme == "dark":
            brand = page.locator(".mobile-brand .brand-logo")
            expect(brand.locator("img:visible")).to_have_count(1)
            expect(brand.locator(".brand-logo-dark")).to_be_visible()
            expect(brand.locator(".brand-logo-icon")).not_to_be_visible()
        if width <= 640:
            selector = page.get_by_role("combobox", name="Filter cached entries")
            selector.select_option("ready")
            expect(page.locator(".cached-file")).to_have_count(1)
            expect(page.locator(".cached-file")).to_contain_text("Prepared movie")
            selector.select_option("partial")
            expect(page.locator(".cached-file")).to_contain_text("Interview.mkv")
            selector.select_option("all")
        expect(page.locator(".cached-file")).to_have_count(2)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(
            path=ARTIFACTS / f"preloads-compact-{width}-{theme}.png", full_page=True
        )

    help_panel = page.locator(".preload-help")
    summary = help_panel.get_by_text("About preloading", exact=True)
    summary.focus()
    page.keyboard.press("Enter")
    expect(help_panel).to_have_attribute("open", "")
    expect(
        help_panel.get_by_role("link", name="Read the preloading guide")
    ).to_have_attribute(
        "href",
        "https://github.com/TechShreyash/TGDrive/blob/main/docs/usage.md"
        "#preload-a-file-for-smoother-playback-and-downloads",
    )
    expect(help_panel).to_contain_text("downloads fetch their requested ranges")
    page.keyboard.press("Enter")
    expect(help_panel).not_to_have_attribute("open", "")

    cancellations = []

    def cancel(route):
        cancellations.append(route.request.url)
        snapshot["jobs"][0]["state"] = "cancelled"
        snapshot["active_jobs"] = 0
        route.fulfill(json={"status": "ok"})

    page.route("**/api/v1/preloads/active/cancel", cancel)
    page.get_by_role("button", name="Cancel preload of Interview.mkv").click()
    expect(
        page.get_by_role("button", name="Cancel preload of Interview.mkv")
    ).to_have_count(0)
    assert len(cancellations) == 1
    expect(partial.locator(".cache-ready-state")).to_have_text("Partial")
    expect(partial).to_contain_text("The last preload was cancelled.")

    page.get_by_role("button", name="Clear Cache", exact=True).click()
    all_dialog = page.get_by_role(
        "dialog", name="Clear all cached entries?", exact=True
    )
    expect(all_dialog.get_by_role("button", name="Keep Cache")).to_be_focused()
    assert cleared == [{"file_id": "partial-file"}] * 2
    all_dialog.get_by_role("button", name="Keep Cache").click()
    expect(all_dialog).not_to_be_visible()
    page.get_by_role("button", name="Clear Cache", exact=True).click()
    all_dialog.get_by_role("button", name="Clear All Cache", exact=True).click()
    feedback = page.get_by_text(
        "Cached bytes cleared. Originals remain in Telegram.", exact=True
    )
    expect(feedback).to_have_count(1)
    expect(feedback).to_be_visible()
    assert cleared == [{"file_id": "partial-file"}, {"file_id": "partial-file"}, {}]

    snapshot["cache"]["files"] = []
    snapshot["cache"]["memory"].update(max_bytes=256 * 1024**2, effective_max_bytes=0)
    snapshot["cache"]["disk"]["available"] = False
    page.get_by_role("button", name="Refresh Cache Inventory").click()
    expect(page.get_by_text("No cache entries yet", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Clear Cache", exact=True)).to_be_disabled()
    expect(page.get_by_role("group", name="Server cache usage")).to_contain_text(
        "Unavailable"
    )
    expect(page.get_by_role("group", name="Server cache usage")).not_to_contain_text(
        "Disabled"
    )
    page.screenshot(path=ARTIFACTS / "preloads-empty-unavailable-320-dark.png")


def test_cache_settings_groups_and_scoped_save(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.goto(server.url + "/?view=settings&section=cache")
    expect(
        page.get_by_role("heading", name="Cache and preloading", exact=True)
    ).to_be_visible()
    limits = page.get_by_role("group", name="Media cache limits", exact=True)
    playback = page.get_by_role("group", name="Playback", exact=True)
    for settings_width, theme in ((1440, "dark"), (390, "light")):
        page.set_viewport_size({"width": settings_width, "height": 900})
        set_appearance(page, theme)
        page.evaluate("document.fonts.ready")
        mode = limits.get_by_label("Media disk cache mode", exact=True)
        expect(mode).to_have_css(
            "background-color",
            page.locator(".workspace").evaluate(
                "node => getComputedStyle(node).backgroundColor"
            ),
        )
        mode.focus()
        page.keyboard.press("Tab")
        page.keyboard.press("Shift+Tab")
        expect(mode).to_be_focused()
        expect(mode).to_have_css("outline-width", "2px")
        mode.blur()
        # Controls share one width and one edge, whichever card they are in.
        boxes = [
            control.bounding_box()
            for control in (
                mode,
                limits.get_by_label("Media memory cache mode", exact=True),
                playback.get_by_label("Stream working memory mode", exact=True),
            )
        ]
        for box in boxes[1:]:
            assert box["x"] == pytest.approx(boxes[0]["x"], abs=1)
            assert box["width"] == pytest.approx(boxes[0]["width"], abs=1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(
            path=ARTIFACTS / f"cache-heading-alignment-{settings_width}.png",
            full_page=True,
            animations="disabled",
        )
    page.set_viewport_size({"width": 390, "height": 844})
    # Owner ceilings are distinct from the governor effective budgets.
    expect(page.get_by_role("group", name="Cache storage", exact=True)).to_have_count(0)
    expect(page.get_by_label("Media disk cache mode", exact=True)).to_be_visible()
    expect(page.get_by_label("Media memory cache mode", exact=True)).to_be_visible()
    expect(playback).to_be_visible()
    # Save appears with the first change.
    save = page.get_by_role("button", name="Save Performance Settings")
    expect(save).to_have_count(0)
    preload = page.get_by_role("switch", name="Preload during playback", exact=True)
    expect(preload).to_be_checked()
    expect(preload).to_have_accessible_description(
        "Loads the next part of a video or song before you need it."
    )
    preload.locator("xpath=ancestor::label").click()
    expect(page.get_by_text("Unsaved changes", exact=True)).to_be_visible()
    expect(page.get_by_text("Preload during playback: On → Off")).to_be_visible()
    expect(save).to_be_enabled()
    expect(save).to_be_in_viewport()
    with page.expect_response(
        lambda response: (
            response.request.method == "PATCH"
            and response.url.endswith("/api/v1/settings/performance")
        )
    ) as saved:
        save.click()
    assert saved.value.ok, saved.value.text()
    assert saved.value.request.post_data_json == {"auto_preload": False}
    assert saved.value.json()["auto_preload"] is False
    expect(page.locator(".toast")).to_have_text("Performance settings saved.")
    expect(preload).not_to_be_checked()
    expect(save).to_have_count(0)
    page.screenshot(
        path=ARTIFACTS / "owner-performance-settings-mobile.png", full_page=True
    )


def test_saved_timezone_refreshes_configuration_and_performance(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=settings&section=regional")
    timezone = page.get_by_role("textbox", name="Timezone", exact=True)
    initial = timezone.input_value()
    zone = "Europe/London" if initial == "UTC" else "UTC"
    timezone.fill(zone)

    with (
        page.expect_response(
            lambda response: (
                response.request.method == "PATCH"
                and response.url.endswith("/api/v1/settings/performance")
            )
        ) as saved,
        page.expect_response(
            lambda response: response.url.endswith("/api/config")
        ) as config,
    ):
        page.get_by_role("button", name="Save Performance Settings").click()
    assert saved.value.ok, saved.value.text()
    assert config.value.ok and config.value.json()["timezone"] == zone
    expect(page.get_by_text("Timezone saved for this installation.")).to_be_visible()

    open_admin(page)
    page.get_by_role("link", name="Performance", exact=True).click()
    page.get_by_role("button", name="Custom range", exact=True).click()
    expect(
        page.get_by_text(f"The chart uses {zone} time.", exact=False)
    ).to_be_visible()


def measured_snapshot(page, server):
    snapshot = page.request.get(server.url + "/api/v1/performance").json()
    now = time.time()
    snapshot.update(reported_at=now, drive_sampled_at=now)
    if snapshot.get("management_stats") is not None:
        snapshot["management_stats"].update(
            staging_sampled_at=now, disk_sampled_at=now, reported_at=now
        )
    snapshot["server"].update(
        at=now,
        sampled_at=now,
        stale_after_seconds=15,
        cpu={"percent": 12.5, "scope": "host"},
        network={
            "available": True,
            "interface": "eth0",
            "sent_bytes_per_second": 2_000_000,
            "received_bytes_per_second": 1_000_000,
        },
        history=[
            {
                "at": now - 15 + index * 3,
                "sent_bytes_per_second": None
                if index == 3
                else (index + 1) * 2_000_000 / 6,
                "received_bytes_per_second": None
                if index == 3
                else (index + 1) * 1_000_000 / 6,
                "network_interface": "eth0",
            }
            for index in range(6)
        ],
    )
    capacity = {
        "filesystem": {
            "available": True,
            "total_bytes": 100 * 1024**3,
            "free_bytes": 80 * 1024**3,
            "used_bytes": 20 * 1024**3,
        },
        "backing": {
            "configured": True,
            "available": True,
            "total_bytes": 50 * 1024**3,
            "free_bytes": 30 * 1024**3,
            "used_bytes": 20 * 1024**3,
        },
        "effective": {
            "available": True,
            "total_bytes": 50 * 1024**3,
            "free_bytes": 30 * 1024**3,
            "headroom_bytes": 25 * 1024**3,
        },
        "scope": "configured_backing_probe",
    }
    snapshot["server"]["disk"]["capacity"] = capacity
    snapshot["tuning"] = {
        "running": True,
        "interval_seconds": 5,
        "values": {"cache_memory_bytes": 256 * 1024**2},
        "reasons": {"cache_memory_bytes": "Resource-based ceiling"},
        "measurements": {},
    }
    snapshot["resource_summary"] = {
        "sampled_at": now,
        "cpu": {"scope": "cgroup", "source": "cgroup_v2", "capacity_cores": 1.5},
        "memory": {
            "scope": "cgroup",
            "source": "cgroup_v2",
            "used_bytes": 256 * 1024**2,
            "limit_bytes": 1024**3,
            "cgroup_limit_bytes": 1024**3,
            "environment_total_bytes": 8 * 1024**3,
            "limit_source": "cgroup_v2",
            "available_bytes": 512 * 1024**2,
        },
        "storage": {"data": capacity, "cache": capacity},
    }
    snapshot["traffic"].update(
        at=now, download_bytes_per_second=0, upload_bytes_per_second=0
    )
    snapshot["telegram"]["accounts"] = [
        {
            "name": "storage-bot-with-a-long-name-8066775295",
            "kind": "bot",
            "uploads": 1,
            "downloads": 0,
            "combined_limit": 3,
            "cooldown_seconds": 0,
            "requests": {
                "active": 4,
                "queued": 0,
                "upload_bytes": 347 * 1024**2,
                "download_bytes": 0,
                "effective_limit": 8,
                "configured_limit": 8,
                "effective_parts_per_second": 48,
                "configured_parts_per_second": 48,
                "floods": 0,
                "failed": 0,
                "completed": 1,
                "bytes": 347 * 1024**2,
            },
        }
    ]
    snapshot["diagnosis"] = {
        "sampled_at": now,
        "state": "active",
        "stale_after_seconds": 15,
        "window_seconds": 30,
        "observed_seconds": 12,
        "workload": {
            "playback_requests": 0,
            "download_requests": 0,
            "unknown_file_requests": 0,
            "upload_requests": 0,
        },
        "telegram_inbound_bytes_per_second": None,
        "cache_hits": None,
        "cache_misses": None,
        "constraints": [
            {
                "code": "telegram_cooldown",
                "certainty": "observed",
                "evidence": [{"name": "cooldown", "value": 3, "unit": "seconds"}],
            }
        ],
    }
    return snapshot


def tab(page, name):
    page.get_by_role("tab", name=name, exact=True).click()
    return page.get_by_role("tabpanel", name=name, exact=True)


def region(scope, name):
    return scope.get_by_role("region", name=name, exact=True)


def status_banner(page):
    return region(page, "What is going on")


def tile(page, label):
    readings = page.get_by_role("group", name="Readings, choose one for the chart")
    return readings.get_by_role("button", name=re.compile("^" + label))


def reading(page, label):
    return tile(page, label).locator(".pf-value")


def expect_network(page, sent, received):
    for label, rate in (("Sent by server", sent), ("Received by server", received)):
        value = (
            WAITING_TEXT if rate is None else re.compile(rf"^{re.escape(rate)}\s*Mbps$")
        )
        expect(reading(page, label)).to_have_text(value)


def time_range(page, name):
    return page.get_by_role("group", name="Time range").get_by_role(
        "button", name=name, exact=True
    )


def technical(page):
    """Open the technical details of the Server tab."""
    server_tab = page.get_by_role("tabpanel", name="Server", exact=True)
    details = server_tab.locator("details").filter(has_text="Technical details")
    if details.get_attribute("open") is None:
        details.locator("summary").click()
    return details


def fact(scope, label):
    name = re.compile(f"^{re.escape(label)}$")
    return (
        scope.locator("dl > div")
        .filter(has=scope.page.get_by_role("term").filter(has_text=name))
        .get_by_role("definition")
        .first
    )


def assert_no_sideways_scroll(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.locator(".workspace").evaluate("n => n.scrollWidth <= n.clientWidth")


@pytest.mark.parametrize(
    "width,theme",
    [(1920, "light"), (1440, "dark"), (820, "light"), (390, "light"), (320, "dark")],
)
def test_performance_views_keep_layout_and_measured_activity(
    server, desktop, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 695 if width > 1160 else 844})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
    page.emulate_media(reduced_motion="reduce")
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["telegram"]["queued"] = 2
    snapshot["telegram"]["accounts"][0]["cooldown_seconds"] = 3
    snapshot["telegram"]["accounts"][0]["requests"]["queued"] = 2
    for index, sample in enumerate(snapshot["server"]["history"]):
        sample.update(
            cpu_percent=30 + index,
            cpu_scope="cgroup",
            memory_bytes=(128 + index) * 1024**2,
        )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    overview = page.get_by_role("tabpanel", name="Overview", exact=True)
    expect(page.get_by_role("tab", name="Overview", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    expect_network(page, "16", "8")
    expect(page.get_by_role("tab")).to_have_text(
        ["Overview", "Speed check", "Server", "Telegram"]
    )
    waiting = status_banner(page)
    expect(waiting).to_contain_text("2 operations queued, 1 account paused by Telegram")
    network = region(overview, "Network")
    expect(network).to_have_count(1)
    expect(tile(page, "Sent by server")).to_have_attribute("aria-pressed", "true")
    # The missing sample splits each line in two instead of being bridged.
    sent = network.locator('[data-series="sent"] polyline')
    received = network.locator('[data-series="received"] polyline')
    expect(sent).to_have_count(2)
    expect(received).to_have_count(2)
    # Only one line is filled, so colour is not the only difference.
    expect(network.locator('[data-series="sent"] polygon')).to_have_count(2)
    expect(network.locator('[data-series="received"] polygon')).to_have_count(0)
    stroke = "n => getComputedStyle(n).stroke"
    assert sent.first.evaluate(stroke) != received.first.evaluate(stroke)

    workspace = page.locator(".workspace")
    page.evaluate("document.fonts.ready")
    workspace.evaluate("n => n.scrollTo({top: 0, behavior: 'instant'})")
    expect(workspace).to_have_js_property("scrollTop", 0)
    assert_no_sideways_scroll(page)
    page.screenshot(
        path=ARTIFACTS / f"performance-overview-{width}-{theme}.png",
        animations="disabled",
    )
    if width <= 820:
        tabs = page.get_by_role("tablist", name="Performance views").bounding_box()
        assert tabs and tabs["x"] >= 0 and tabs["x"] + tabs["width"] <= width
        tabs_center = tabs["y"] + tabs["height"] / 2
        for button in page.get_by_role("tab").all():
            bounds = button.bounding_box()
            assert bounds and bounds["height"] >= 44
            assert abs(bounds["y"] + bounds["height"] / 2 - tabs_center) <= 1

    accounts_button = waiting.get_by_role("button", name="View Accounts")
    accounts_button.focus()
    expect(accounts_button).to_be_focused()
    if width <= 720:
        footer = page.get_by_role("navigation", name="Sections", exact=True)
        bounds = accounts_button.bounding_box()
        assert bounds["y"] + bounds["height"] <= footer.bounding_box()["y"]

    plot = network.locator(".pf-chart-plot").bounding_box()
    times = network.locator(".pf-chart-times").bounding_box()
    assert plot and times and plot["y"] + plot["height"] <= times["y"] + 1
    tooltip = network.locator(".pf-chart-tip")
    expect(tooltip).to_have_count(0)
    inspect = network.get_by_role("button", name="Inspect Network samples")
    inspect.press("Home")
    expect(tooltip).to_contain_text("Sent")
    expect(tooltip).to_contain_text("Received")
    inspect.press("Escape")
    expect(tooltip).to_have_count(0)
    expect(inspect).to_be_focused()

    # Each headline number chooses the one chart below.
    for label in ("CPU", "Memory"):
        tile(page, label).click()
        expect(tile(page, label)).to_have_attribute("aria-pressed", "true")
        expect(tile(page, "Sent by server")).to_have_attribute("aria-pressed", "false")
        expect(
            region(overview, label).get_by_role(
                "button", name=f"Inspect {label} samples"
            )
        ).to_be_visible()

    totals = region(overview, "Total traffic")
    totals.scroll_into_view_if_needed()
    expect(totals.get_by_role("group", name="Whole server")).to_be_visible()
    bounds = totals.bounding_box()
    assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
    assert page.evaluate("document.scrollingElement.scrollHeight <= innerHeight + 1")

    status_banner(page).get_by_role("button", name="View Accounts").press("Enter")
    telegram_tab = page.get_by_role("tab", name="Telegram", exact=True)
    expect(telegram_tab).to_be_focused()
    expect(telegram_tab).to_have_attribute("aria-selected", "true")
    accounts = page.get_by_role("tabpanel", name="Telegram", exact=True)
    account = region(accounts, snapshot["telegram"]["accounts"][0]["name"])
    expect(account).to_contain_text("Sent347 MiB")
    expect(account).to_contain_text("Received0 B")
    expect(account).to_contain_text("Paused, about 3 s")
    assert_no_sideways_scroll(page)
    page.screenshot(
        path=ARTIFACTS / f"final-accounts-{width}-{theme}.png", animations="disabled"
    )

    server_tab = tab(page, "Server")
    expect(region(server_tab, "Memory cache")).to_be_visible()
    expect(region(server_tab, "CPU")).to_contain_text("1.5 cores")
    expect(region(server_tab, "Limits TGDrive chose")).to_be_visible()
    assert_no_sideways_scroll(page)
    details = technical(page)
    expect(fact(details, "TGDrive process")).to_be_visible()
    assert_no_sideways_scroll(page)
    workspace.evaluate("n => n.scrollTo({top: 0, behavior: 'instant'})")
    page.screenshot(
        path=ARTIFACTS / f"performance-server-{width}-{theme}.png",
        animations="disabled",
    )

    # Nothing is cut off: every tab name and every headline number is whole.
    workspace.evaluate("n => n.scrollTo({top: 0, behavior: 'instant'})")
    for button in page.get_by_role("tab").all():
        bounds = button.bounding_box()
        assert bounds and bounds["x"] >= 0
        assert bounds["x"] + bounds["width"] <= width, button.inner_text()
    tab(page, "Overview")
    for label in ("Sent by server", "Received by server", "CPU", "Memory"):
        value = reading(page, label)
        assert value.evaluate("n => n.scrollWidth <= n.clientWidth"), label


@pytest.mark.parametrize(
    "width,height,theme", [(1536, 695, "dark"), (390, 844, "light")]
)
def test_showcase_tuning_reports_effective_values_and_retains_stale_reading(
    monkeypatch, request, desktop, width, height, theme
):
    monkeypatch.setenv("TGDRIVE_UI_SHOWCASE", "1")
    server = request.getfixturevalue("server")
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
    login(page, server.url)
    response = page.request.get(server.url + "/api/v1/performance")
    assert response.ok
    snapshot = response.json()
    assert snapshot["tuning"]["values"]["cache_disk_bytes"] == 6 * 1024**3
    assert snapshot["tuning"]["values"]["staging_budget_bytes"] == 12 * 1024**3
    assert snapshot["tuning"]["measurements"]["disk_effective_free"] == 14 * 1024**3

    page.clock.install()
    page.goto(server.url + "/?view=performance")
    tuning = region(tab(page, "Server"), "Limits TGDrive chose")
    expect(tuning).to_contain_text("Example values")
    expect(tuning).to_contain_text("6 GiB")
    expect(tuning).to_contain_text("Half of the free space")
    expect(tuning).to_contain_text("12 GiB")
    expect(tuning).not_to_contain_text("startup ceiling")
    fits_line = tuning.get_by_text("12 GiB", exact=True).first.evaluate("""value => {
        const range = document.createRange();
        range.selectNodeContents(value);
        return range.getClientRects().length === 1;
    }""")
    assert fits_line
    assert_no_sideways_scroll(page)
    page.screenshot(
        path=ARTIFACTS / f"tuning-example-{width}.png", animations="disabled"
    )

    state = "stale"

    def report(route):
        payload = {**snapshot, "tuning": dict(snapshot["tuning"])}
        if state == "stale":
            payload["tuning"]["measurements"] = {
                "sampled_at": snapshot["server"]["at"] - 45
            }
        elif state == "missing":
            payload["tuning"] = None
        route.fulfill(json=payload)

    page.route("**/api/v1/performance*", report)
    page.clock.fast_forward(6000)
    expect(tuning).to_contain_text("Last known values")
    expect(tuning).to_contain_text("6 GiB")
    state = "missing"
    page.clock.fast_forward(6000)
    expect(tuning).to_contain_text("TGDrive is measuring this server")
    expect(tuning).not_to_contain_text("6 GiB")
    state = "fresh"
    page.clock.fast_forward(6000)
    expect(tuning).to_contain_text("6 GiB")
    expect(tuning).not_to_contain_text("Last known values")


@pytest.mark.parametrize("state", ["missing", "stale", "zero"])
def test_performance_missing_and_stale_samples_never_become_zero(
    server, desktop, state
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    if state == "missing":
        snapshot.pop("resource_summary")
        snapshot.pop("diagnosis")
        snapshot["server"].pop("sampled_at")
    elif state == "stale":
        snapshot["server"]["sampled_at"] -= 60
        snapshot["diagnosis"]["sampled_at"] -= 60
    else:
        snapshot["server"]["network"].update(
            sent_bytes_per_second=0, received_bytes_per_second=0
        )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    if state == "zero":
        expect_network(page, "0", "0")
        return
    expect_network(page, None, None)
    expect(reading(page, "CPU")).to_have_text(WAITING_TEXT)
    expect(status_banner(page)).to_contain_text("Waiting for a new reading")
    expect(status_banner(page)).not_to_contain_text("Everything is running well")
    cpu = region(tab(page, "Server"), "CPU")
    expect(cpu).to_contain_text(WAITING_TEXT)
    expect(cpu).not_to_contain_text("%")
    expect(cpu.get_by_role("meter")).to_have_count(0)


def test_performance_failed_poll_preserves_context_and_recovers(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    at = snapshot["server"]["at"]
    snapshot["telegram"]["history"] = [
        {"at": at - 3, "active": 0, "queued": 0},
        {"at": at, "active": 0, "queued": 0},
    ]
    fail = False

    def respond(route):
        if fail:
            route.fulfill(
                status=503, json={"detail": "Snapshot temporarily unavailable"}
            )
        else:
            route.fulfill(json=snapshot)

    page.clock.install()
    page.route("**/api/v1/performance*", respond)
    page.goto(server.url + "/?view=performance")
    expect_network(page, "16", "8")
    fail = True
    page.clock.fast_forward(5100)
    expect(page.locator("#performance").get_by_role("alert")).to_contain_text(
        "Showing the last readings."
    )
    expect(page.locator(".toast-error")).to_have_count(0)
    expect_network(page, None, None)
    telegram = tab(page, "Telegram")
    expect(region(telegram, "Telegram status")).to_contain_text(
        "Waiting for a new reading"
    )
    expect(telegram.get_by_role("group", name="Right now")).to_contain_text(
        "No reading"
    )
    # The recorded idle samples stay, as real zeros.
    load = region(telegram, "Recent load")
    load.get_by_role("button", name="Inspect Recent load samples").press("End")
    expect(load.get_by_role("status")).to_contain_text("Running 0, Waiting 0")
    tab(page, "Overview")
    fail = False
    page.clock.fast_forward(5100)
    expect_network(page, "16", "8")
    expect(page.locator("#performance").get_by_role("alert")).not_to_be_visible()


def recorded_history(snapshot):
    now = snapshot["server"]["at"]
    recorded_samples = [
        {**sample, "at": now - 180 + 60 * index}
        for index, sample in enumerate(snapshot["server"]["history"][:2])
    ]
    return {
        "samples": recorded_samples,
        "bucket_seconds": 60,
        "earliest_at": recorded_samples[0]["at"],
        "tracked_since": recorded_samples[0]["at"],
        "totals": {},
    }


def test_performance_history_loads_without_a_live_snapshot(server, desktop):
    _, page = desktop
    login(page, server.url)
    recorded = recorded_history(measured_snapshot(page, server))
    pending = []
    page.route("**/api/v1/performance*", lambda route: pending.append(route))
    page.route(
        "**/api/v1/performance/history?*", lambda route: route.fulfill(json=recorded)
    )
    with page.expect_request("**/api/v1/performance*"):
        page.goto(server.url + "/?view=performance")

    try:
        time_range(page, "Last hour").click()
        network = region(page, "Network")
        inspect = network.get_by_role("button", name="Inspect Network samples")
        inspect.press("Home")
        readout = network.locator(".pf-chart-tip")
        expect(readout).to_contain_text("Mbps")
        expect(
            page.get_by_role("group", name="Readings, choose one for the chart")
        ).to_have_count(0)
        before = readout.inner_text()
        pending.pop().fulfill(status=503, json={"detail": "Snapshot unavailable"})
        expect(page.locator("#performance").get_by_role("alert")).to_contain_text(
            "Snapshot unavailable"
        )
        expect(readout).to_have_text(before, use_inner_text=True)
    finally:
        for route in pending:
            route.fulfill(status=503, json={"detail": "End of fixture"})


def test_performance_staging_reads_from_performance_without_settings_polling(
    server, desktop
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["management_stats"].update(
        staging_reserved_bytes=2 * 1024**3,
        staging_budget_bytes=8 * 1024**3,
        disk_capacity=snapshot["resource_summary"]["storage"]["cache"],
    )
    pending = []
    settings_calls = []
    refreshing = False
    fail_initial = True

    def performance(route):
        if fail_initial:
            route.fulfill(status=503, json={"detail": "Snapshot unavailable"})
        elif refreshing:
            pending.append(route)
        else:
            route.fulfill(json=snapshot)

    page.clock.install()
    page.route(
        "**/api/v1/settings",
        lambda route: (settings_calls.append(route.request.url), route.continue_()),
    )
    page.route("**/api/v1/performance*", performance)
    page.goto(server.url + "/?view=performance")
    expect(page.locator("#performance").get_by_role("alert").first).to_contain_text(
        "Snapshot unavailable"
    )
    server_tab = tab(page, "Server")
    uploads = region(server_tab, "Upload space")
    expect(uploads).to_have_count(0)
    assert not settings_calls

    fail_initial = False
    with page.expect_response(lambda r: "/api/v1/performance?" in r.url):
        page.clock.fast_forward(5_100)
    expect(uploads).to_contain_text("2 GiB" + "of 8 GiB")
    headroom = fact(technical(page), "Room for uploads")
    expect(headroom).to_have_text("25 GiB")
    assert not settings_calls

    try:
        refreshing = True
        with page.expect_request("**/api/v1/performance*"):
            page.clock.fast_forward(5_100)
        expect(uploads).to_contain_text("2 GiB" + "of 8 GiB")
        page.clock.fast_forward(10_100)
        expect(uploads).to_contain_text("Waiting for a new reading")
        expect(uploads).not_to_contain_text("GiB")
        expect(headroom).to_have_count(0)
        assert not settings_calls
    finally:
        for route in pending:
            route.fulfill(status=503, json={"detail": "End of fixture"})


def test_performance_explains_unverified_headroom_and_background_waits(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    storage = snapshot["resource_summary"]["storage"]
    for role, headroom in (("data", 75), ("cache", 74)):
        storage[role] = {
            **storage[role],
            "backing": {
                **storage[role]["backing"],
                "configured": False,
                "available": False,
            },
            "effective": {
                **storage[role]["effective"],
                "headroom_bytes": headroom * 1024**3,
            },
        }
    # A server that has just started may not have read its disk yet.
    snapshot["server"]["disk"].update(
        available=True,
        free_bytes=80 * 1024**3,
        total_bytes=100 * 1024**3,
        capacity=storage["data"],
    )
    snapshot["management_stats"]["disk_capacity"] = storage["cache"]
    snapshot["database"] = None
    snapshot["tuning"]["background"] = {"active": 1, "limit": 1, "waiting": 2}
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    expect(status_banner(page)).to_contain_text(
        "2 jobs will start when the server is less busy"
    )
    server_tab = tab(page, "Server")
    expect(region(server_tab, "Disk")).to_contain_text("80 GiB" + "free of 100 GiB")
    # A database that did not report its size leaves no card behind.
    expect(region(server_tab, "Catalog database")).to_have_count(0)
    details = technical(page)
    expect(fact(details, "Room for new files")).to_have_text("75 GiB")
    expect(fact(details, "Room for uploads")).to_have_text("74 GiB")
    expect(fact(details, "Host disk check")).to_have_text("Not set up (optional)")


def test_performance_live_readings_expire_independently_of_chart_history(
    server, desktop
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    now = snapshot["server"]["at"]
    snapshot["drive"].update(files=123, folders=12, total_bytes=456)
    snapshot["drive_sampled_at"] = now - 10
    snapshot["resource_summary"]["sampled_at"] = now - 5
    recorded = recorded_history(snapshot)
    pending = []
    polling = False

    def performance(route):
        if polling:
            pending.append(route)
        else:
            route.fulfill(json=snapshot)

    page.clock.install()
    page.route(
        "**/api/v1/performance/history?*", lambda route: route.fulfill(json=recorded)
    )
    page.route("**/api/v1/performance*", performance)
    page.goto(server.url + "/?view=performance")
    library = region(page, "Your drive")
    time_range(page, "Last hour").click()
    expect(library).to_contain_text("123")
    expect_network(page, "16", "8")
    chart = region(page, "Network")
    inspect = chart.get_by_role("button", name="Inspect Network samples")
    inspect.press("Home")
    readout = chart.locator(".pf-chart-tip")
    expect(readout).to_be_visible()
    before = readout.inner_text()

    try:
        polling = True
        with page.expect_request("**/api/v1/performance*"):
            page.clock.fast_forward(5_100)
        expect(library).to_contain_text("Counting your files")
        expect(library).not_to_contain_text("123")
        expect_network(page, "16", "8")

        disk = region(tab(page, "Server"), "Disk")
        expect(disk).to_contain_text("30 GiB" + "free of 50 GiB")
        page.clock.fast_forward(5_100)
        expect(disk).to_contain_text(WAITING_TEXT)
        expect(disk).not_to_contain_text("GiB")

        tab(page, "Overview")
        expect_network(page, "16", "8")
        page.clock.fast_forward(5_100)
        expect_network(page, None, None)
        inspect.press("Home")
        expect(readout).to_have_text(before, use_inner_text=True)
        pending.pop().fulfill(status=503, json={"detail": "Snapshot unavailable"})
        expect(page.locator("#performance").get_by_role("alert")).to_contain_text(
            "Snapshot unavailable"
        )
        expect(readout).to_have_text(before, use_inner_text=True)
        time_range(page, "Live, 5 minutes").click()
        expect(reading(page, "CPU")).to_have_text(WAITING_TEXT)
    finally:
        for route in pending:
            route.fulfill(status=503, json={"detail": "End of fixture"})


def test_performance_poll_waits_for_the_pending_snapshot(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 390, "height": 844})
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    old = json.loads(json.dumps(snapshot))
    old["server"]["network"]["sent_bytes_per_second"] = 99_000_000
    held = []
    calls = 0

    def respond(route):
        nonlocal calls
        calls += 1
        if calls == 2:
            held.append(route)
        else:
            route.fulfill(json=snapshot)

    page.clock.install()
    page.route("**/api/v1/performance*", respond)
    page.goto(server.url + "/?view=performance")
    expect_network(page, "16", "8")
    network = region(page, "Network")
    inspect = network.get_by_role("button", name="Inspect Network samples")
    inspect.press("Home")
    readout = network.locator(".pf-chart-tip")
    expect(readout).to_be_visible()
    inspected_text = readout.text_content()
    workspace = page.locator(".workspace")
    scroll_top = workspace.evaluate("node => node.scrollTop")
    with page.expect_request(lambda request: "/api/v1/performance?" in request.url):
        page.clock.fast_forward(5100)
    page.clock.fast_forward(10_000)
    assert calls == 2 and len(held) == 1
    held[0].fulfill(json=old)
    expect_network(page, "792", "8")
    page.clock.fast_forward(5100)
    expect_network(page, "16", "8")

    expect(page.get_by_role("tab", name="Overview", exact=True)).to_have_attribute(
        "aria-selected", "true"
    )
    expect(time_range(page, "Live, 5 minutes")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(inspect).to_be_focused()
    expect(readout).to_have_text(inspected_text)
    expect(workspace).to_have_js_property("scrollTop", scroll_top)


def test_performance_help_supports_keyboard_escape_and_focus_return(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=performance")
    help_button = page.get_by_role("button", name="About Network", exact=True)
    expect(help_button).to_be_visible()
    help_button.focus()
    page.keyboard.press("Enter")
    content = page.get_by_role("dialog", name="About Network", exact=True).filter(
        has_text="All traffic of this server"
    )
    expect(content).to_be_visible()
    expect(content.locator("[data-autofocus]")).to_be_focused()
    page.keyboard.press("Escape")
    expect(content).not_to_be_visible()
    expect(help_button).to_be_focused()
    help_button.press("Enter")
    expect(content).to_be_visible()
    expect(content.locator("[data-autofocus]")).to_be_focused()
    help_button.press("Escape")
    expect(content).not_to_be_visible()
    expect(help_button).to_be_focused()
    page.set_viewport_size({"width": 390, "height": 844})
    help_button.click()
    expect(content).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_transfer_speed_controls_preserve_conflicts_and_category_save(server, desktop):
    _, page = desktop
    login(page, server.url)
    saved = page.request.get(server.url + "/api/v1/settings/performance").json()
    saved.update(
        upload_limit_bytes_per_second=None, download_limit_bytes_per_second=1_234_567
    )
    requests = []
    conflict = True

    def settings(route):
        nonlocal saved
        if route.request.method == "PATCH":
            requests.append(route.request.post_data_json)
            assert route.request.headers["if-match"] == saved["revision"]
            if conflict:
                route.fulfill(
                    status=409,
                    json={"detail": "Settings changed elsewhere", "code": "CONFLICT"},
                )
            else:
                saved = {
                    **saved,
                    **route.request.post_data_json,
                    "revision": '"saved-speed"',
                }
                route.fulfill(json=saved)
        else:
            route.fulfill(json=saved)

    page.route("**/api/v1/settings/performance", settings)
    page.goto(server.url + "/?view=settings&section=transfers")
    upload = page.get_by_role(
        "combobox", name="Upload from server limit mode", exact=True
    )
    upload.select_option("custom")
    page.get_by_role(
        "textbox", name="Upload from server limit (Mbps)", exact=True
    ).fill("80")
    save = page.get_by_role("button", name="Save Performance Settings", exact=True)
    save.click()
    expect(page.get_by_role("alert")).to_contain_text("Settings changed elsewhere")
    expect(save).to_be_disabled()
    conflict = False
    page.get_by_role("button", name="Reload Latest Settings", exact=True).click()
    expect(upload).to_have_value("unlimited")
    upload.select_option("custom")
    page.get_by_role(
        "textbox", name="Upload from server limit (Mbps)", exact=True
    ).fill("80")
    save.click()
    expect(save).to_have_count(0)
    assert requests == [{"upload_limit_bytes_per_second": 10_000_000}] * 2
    expect(
        page.get_by_role("combobox", name="Download to server limit mode")
    ).to_have_value("custom")
    page.reload()
    expect(upload).to_have_value("custom")
    expect(
        page.get_by_role("textbox", name="Upload from server limit (Mbps)")
    ).to_have_value(re.compile(r"^80(?:\.0+)? Mbps$"))


@pytest.mark.parametrize(
    "width,height,theme",
    [(1536, 695, "dark"), (820, 1180, "light"), (390, 844, "dark")],
)
def test_transfer_speed_controls_save_both_limits_to_the_backend(
    server, desktop, width, height, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
    login(page, server.url)
    page.goto(server.url + "/?view=performance")
    tab(page, "Server")
    link = page.get_by_role("link", name="Upload space settings", exact=True)
    expect(status_banner(page)).to_be_hidden()
    link.scroll_into_view_if_needed()
    expect(link).to_be_in_viewport()

    assert_no_sideways_scroll(page)
    page.screenshot(path=ARTIFACTS / f"server-speed-limits-{width}.png")
    if width == 820:
        link.focus()
        expect(link).to_be_focused()
        link.press("Enter")
    else:
        link.click()
    expect(page).to_have_url(re.compile(r"\?view=settings&section=transfers$"))
    for direction, rate in (("Upload from server", "80"), ("Download to server", "20")):
        page.get_by_role(
            "combobox", name=f"{direction} limit mode", exact=True
        ).select_option("custom")
        page.get_by_role("textbox", name=f"{direction} limit (Mbps)", exact=True).fill(
            rate
        )
    with page.expect_response(
        lambda response: (
            response.request.method == "PATCH"
            and response.url.endswith("/api/v1/settings/performance")
        )
    ) as saved:
        page.get_by_role("button", name="Save Performance Settings", exact=True).click()
    assert saved.value.ok, saved.value.text()
    persisted = page.request.get(server.url + "/api/v1/settings/performance").json()
    assert persisted["upload_limit_bytes_per_second"] == 10_000_000
    assert persisted["download_limit_bytes_per_second"] == 2_500_000

    page.reload()
    for direction, rate in (("Upload from server", "80"), ("Download to server", "20")):
        expect(
            page.get_by_role("textbox", name=f"{direction} limit (Mbps)", exact=True)
        ).to_have_value(re.compile(rf"^{rate}(?:\.0+)? Mbps$"))


def test_intentional_speed_wait_is_separate_from_network_failure(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    direction = {
        "configured_bytes_per_second": 1024,
        "effective_bytes_per_second": 512,
        "waiting": 2,
        "admitted_bytes": 123,
        "wait_seconds": 30,
    }
    snapshot["bandwidth"] = {
        "upload": direction,
        "download": {**direction, "waiting": 0},
        "native_engines": 1,
        "scope": "managed_file_payload",
    }
    snapshot["diagnosis"]["constraints"] = []
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    waiting = status_banner(page)
    expect(waiting).to_contain_text("Held back by your speed limit")
    expect(waiting).to_contain_text("Upload waiting at <0.01 Mbps")
    expect(waiting).not_to_contain_text("Download waiting")
    expect_network(page, "16", "8")
    waiting.get_by_role("link", name="Change Limits", exact=True).click()
    expect(page).to_have_url(re.compile(r"\?view=settings&section=transfers$"))
    expect(
        page.get_by_role("heading", name="Transfer limits", exact=True)
    ).to_be_visible()


def test_overview_shows_stream_waits_but_omits_idle_cooldowns(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["telegram"]["queued"] = 0
    snapshot["telegram"]["accounts"][0]["cooldown_seconds"] = 3
    snapshot["diagnosis"]["constraints"] = []
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    waiting = status_banner(page)
    expect(waiting).to_contain_text("Everything is running well")
    expect(waiting.get_by_role("button", name="View Accounts")).to_have_count(0)

    snapshot["diagnosis"]["constraints"] = [
        {
            "code": "scratch_wait",
            "certainty": "observed",
            "evidence": [{"name": "waiting_heads", "value": 2, "unit": "streams"}],
        }
    ]
    expect(waiting).to_contain_text(
        "2 streams waiting for a read buffer", timeout=9_000
    )
    waiting.get_by_role("button", name="View Server").press("Enter")
    server_tab = page.get_by_role("tab", name="Server", exact=True)
    expect(server_tab).to_have_attribute("aria-selected", "true")
    expect(server_tab).to_be_focused()


def test_resource_long_unknown_value_is_contained_at_320(server, desktop):
    _, page = desktop
    page.set_viewport_size({"width": 320, "height": 844})
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["resource_summary"]["storage"]["data"]["backing"].update(
        configured=False, available=False
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    tab(page, "Server")
    value = fact(technical(page), "Host disk check")
    expect(value).to_have_text("Not set up (optional)")
    boxes = value.evaluate("""n=>{
        const box=x=>{
            const r=x.getBoundingClientRect();
            return {left:r.left,right:r.right,top:r.top,bottom:r.bottom};
        };
        return {label:box(n.previousElementSibling),
                value:box(n),row:box(n.parentElement)};
    }""")
    assert (
        boxes["label"]["right"] <= boxes["value"]["left"] + 1
        or boxes["label"]["bottom"] <= boxes["value"]["top"] + 1
    )
    assert boxes["value"]["left"] >= boxes["row"]["left"] - 1
    assert boxes["value"]["right"] <= boxes["row"]["right"] + 1
    assert_no_sideways_scroll(page)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_isolated_network_samples_are_visible_without_bridging_gaps(
    server, desktop, theme
):
    _, page = desktop
    page.add_init_script(f"localStorage.setItem('tgdrive.appearance','{theme}')")
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    now = snapshot["server"]["at"]
    snapshot["server"]["history"] = [
        {
            "at": now - 6,
            "sent_bytes_per_second": 1_000_000,
            "received_bytes_per_second": 500_000,
            "network_interface": "eth0",
        },
        {
            "at": now - 3,
            "sent_bytes_per_second": None,
            "received_bytes_per_second": None,
            "network_interface": "eth0",
        },
        {
            "at": now,
            "sent_bytes_per_second": 2_000_000,
            "received_bytes_per_second": 1_000_000,
            "network_interface": "eth0",
        },
    ]
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    chart = region(page, "Network")
    points = chart.locator(".pf-chart-single")
    expect(points).to_have_count(4)
    expect(chart.locator("polyline")).to_have_count(0)
    for point in points.all():
        shown = point.evaluate(
            "n => ({fill: getComputedStyle(n).backgroundColor,"
            " opacity: getComputedStyle(n).opacity,"
            " width: n.getBoundingClientRect().width})"
        )
        assert shown["width"] >= 4 and shown["opacity"] == "1"
        assert shown["fill"] != "rgba(0, 0, 0, 0)"
    page.screenshot(
        path=ARTIFACTS / f"final-isolated-points-{theme}.png", animations="disabled"
    )


@pytest.mark.parametrize("backing", ["verified", "not_set_up", "failed"])
def test_primary_storage_uses_verified_envelope_not_virtual_filesystem(
    server, desktop, backing
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    gib = 1024**3
    snapshot["server"]["disk"].update(
        available=True,
        total_bytes=1024 * gib,
        used_bytes=178 * gib,
        free_bytes=846 * gib,
    )
    capacity = snapshot["resource_summary"]["storage"]["data"]
    capacity["backing"].update(
        configured=backing != "not_set_up",
        available=backing == "verified",
        total_bytes=200 * gib,
        free_bytes=100 * gib,
    )
    failed = backing == "failed"
    capacity["effective"].update(
        available=not failed,
        total_bytes=None if failed else 200 * gib,
        free_bytes=None if failed else 100 * gib,
        headroom_bytes=None if failed else 45 * gib,
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    overview_disk = region(page, "Server disk")
    expected = {
        "verified": re.compile(r"100\s*GiB free"),
        "not_set_up": re.compile(r"846\s*GiB free"),
        "failed": "The disk check gave no answer",
    }[backing]
    expect(overview_disk).to_contain_text(expected)
    if failed:
        expect(overview_disk).not_to_contain_text("846")
        expect(status_banner(page)).to_contain_text("The disk check gave no answer")
    disk = region(tab(page, "Server"), "Disk")
    expect(disk).to_contain_text(
        {
            "verified": "100 GiB" + "free of 200 GiB",
            "not_set_up": "846 GiB" + "free of 1 TiB",
            "failed": "The disk check gave no answer",
        }[backing]
    )
    if backing != "not_set_up":
        expect(disk).not_to_contain_text("846")
    if failed:
        expect(disk.get_by_role("meter")).to_have_count(0)
    details = technical(page)
    expect(fact(details, "Free")).to_have_text("846 GiB")
    expect(fact(details, "Host disk check")).to_have_text(
        {"verified": "Working", "not_set_up": "Not set up (optional)"}.get(
            backing, "No answer"
        )
    )
    if backing == "verified":
        expect(fact(details, "Room for new files")).to_have_text("45 GiB")


@pytest.mark.parametrize(
    ("staging_reading", "reservations_available"),
    [
        ("verified", True),
        ("verified", False),
        ("failed_probe", True),
        ("missing", True),
        ("management_probe_failed", True),
    ],
)
def test_upload_headroom_respects_staging_capacity_sources(
    server, desktop, staging_reading, reservations_available
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    storage = snapshot["resource_summary"]["storage"]
    gib = 1024**3
    snapshot["management_stats"].pop("disk_capacity", None)
    snapshot["management_stats"].update(
        staging_reserved_bytes=2 * gib if reservations_available else None,
        staging_budget_bytes=8 * gib,
    )
    if staging_reading == "missing":
        del storage["cache"]
    elif staging_reading in {"failed_probe", "management_probe_failed"}:
        unavailable_capacity = {
            **storage["data"],
            "backing": {
                "configured": True,
                "available": False,
                "total_bytes": None,
                "free_bytes": None,
                "used_bytes": None,
            },
            "effective": {
                "available": False,
                "total_bytes": None,
                "free_bytes": None,
                "headroom_bytes": None,
            },
            "scope": "backing_unavailable",
        }
        if staging_reading == "management_probe_failed":
            snapshot["management_stats"]["disk_capacity"] = unavailable_capacity
        else:
            storage["cache"] = unavailable_capacity
    else:
        storage["cache"] = {
            **storage["data"],
            "backing": {**storage["data"]["backing"], "free_bytes": 12 * gib},
            "effective": {
                **storage["data"]["effective"],
                "free_bytes": 12 * gib,
                "headroom_bytes": 10 * gib,
            },
        }
    settings_calls = []
    page.route(
        "**/api/v1/settings",
        lambda route: (settings_calls.append(route.request.url), route.continue_()),
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    server_tab = tab(page, "Server")

    expect(region(server_tab, "Disk")).to_contain_text("30 GiB" + "free of 50 GiB")
    uploads = region(server_tab, "Upload space")
    if not reservations_available:
        expect(uploads).to_contain_text("Not measured")
        expect(uploads).to_contain_text("The last check of the upload space failed.")
        expect(uploads.get_by_text(LAST_CHECKED)).to_have_count(0)
    else:
        expect(uploads).to_contain_text("2 GiB" + "of 8 GiB")
        if staging_reading in {"failed_probe", "management_probe_failed"}:
            expect(uploads).to_contain_text(
                "The upload disk check gave no answer. New uploads wait."
            )
    details = technical(page)
    expect(fact(details, "Room for new files")).to_have_text("25 GiB")
    headroom = fact(details, "Room for uploads")
    if staging_reading == "verified":
        expect(headroom).to_have_text("10 GiB")
    else:
        expect(headroom).to_have_count(0)
    assert not settings_calls


@pytest.mark.parametrize(
    ("performance_reading", "reservations_reading"),
    [
        ("verified", "unavailable_reservations"),
        ("failed_probe", "unavailable_reservations"),
        ("failed_poll", "failed_poll"),
    ],
)
def test_upload_headroom_refresh_preserves_reservation_timestamp_on_failure(
    server, desktop, performance_reading, reservations_reading
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    storage = snapshot["resource_summary"]["storage"]
    gib = 1024**3
    checked_at = snapshot["reported_at"] - 7
    snapshot["management_stats"].update(
        staging_sampled_at=checked_at,
        staging_reserved_bytes=2 * gib,
        staging_budget_bytes=8 * gib,
        disk_capacity={
            **storage["cache"],
            "filesystem": {**storage["cache"]["filesystem"], "free_bytes": 72 * gib},
            "effective": {**storage["cache"]["effective"], "headroom_bytes": 18 * gib},
        },
    )
    refreshed = False

    def performance(route):
        if refreshed and performance_reading == "failed_poll":
            route.fulfill(status=503, json={"detail": ""})
        else:
            route.fulfill(json=snapshot)

    page.clock.install()
    page.route("**/api/v1/performance*", performance)
    page.goto(server.url + "/?view=performance")
    server_tab = tab(page, "Server")

    uploads = region(server_tab, "Upload space")
    expect(uploads).to_contain_text("2 GiB" + "of 8 GiB")
    details = technical(page)
    headroom = fact(details, "Room for uploads")
    filesystem_free = fact(details, "Free on the upload disk")
    expect(headroom).to_have_text("18 GiB")
    expect(filesystem_free).to_have_text("72 GiB")
    zone = page.request.get(server.url + "/api/config").json()["timezone"]
    previous_time = page.evaluate(
        """([at, zone]) => new Intl.DateTimeFormat(undefined,
            {timeStyle: 'short', timeZone: zone}).format(new Date(at * 1000))""",
        [checked_at, zone],
    )

    probe_available = performance_reading != "failed_probe"
    storage["cache"] = {
        **storage["cache"],
        "filesystem": {**storage["cache"]["filesystem"], "free_bytes": 63 * gib},
        "backing": {
            **storage["cache"]["backing"],
            "available": probe_available,
            "free_bytes": 30 * gib if probe_available else None,
        },
        "effective": {
            **storage["cache"]["effective"],
            "available": probe_available,
            "free_bytes": 30 * gib if probe_available else None,
            "headroom_bytes": 20 * gib if probe_available else None,
        },
    }
    if reservations_reading == "unavailable_reservations":
        snapshot["management_stats"].pop("disk_capacity", None)
        # A failed check has a newer time, which is not the last good one.
        snapshot["management_stats"].update(
            staging_reserved_bytes=None, staging_sampled_at=checked_at + 3600
        )
    refreshed = True
    with page.expect_response(lambda r: "/api/v1/performance?" in r.url):
        page.clock.fast_forward(5100)
    expect(uploads.get_by_text(LAST_CHECKED)).to_contain_text(previous_time)
    expect(uploads).not_to_contain_text("GiB")
    if performance_reading == "verified":
        expect(headroom).to_have_text("20 GiB")
    else:
        expect(headroom).to_have_count(0)
    if performance_reading == "failed_poll":
        expect(filesystem_free).to_have_count(0)
    else:
        expect(uploads).to_contain_text("Not measured")
        expect(filesystem_free).to_have_text("63 GiB")
        expect(fact(details, "Room for new files")).to_have_text("25 GiB")


@pytest.mark.parametrize(
    ("stale_target", "sample_age_seconds"),
    [("management", 0), ("performance", 0), ("performance", 6)],
    ids=["management-age", "performance-pending", "older-performance-sample"],
)
def test_upload_headroom_expires_with_refresh_pending(
    server, desktop, stale_target, sample_age_seconds
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    summary = snapshot["resource_summary"]
    summary["sampled_at"] = snapshot["server"]["at"] - sample_age_seconds
    storage = summary["storage"]
    gib = 1024**3
    snapshot["management_stats"].update(
        staging_sampled_at=snapshot["reported_at"] - 7,
        disk_sampled_at=snapshot["reported_at"]
        - (7 if stale_target == "management" else sample_age_seconds),
        staging_reserved_bytes=2 * gib,
        staging_budget_bytes=8 * gib,
        disk_capacity={
            **storage["cache"],
            "effective": {**storage["cache"]["effective"], "headroom_bytes": 18 * gib},
        },
    )
    if stale_target == "management":
        # When management disk_capacity expires, fall back to fresh cache storage.
        storage["cache"] = {
            **storage["cache"],
            "filesystem": {**storage["cache"]["filesystem"], "free_bytes": 63 * gib},
            "backing": {
                **storage["cache"]["backing"],
                "available": False,
                "free_bytes": None,
            },
            "effective": {
                "available": False,
                "total_bytes": None,
                "free_bytes": None,
                "headroom_bytes": None,
            },
        }
    refreshing = False
    held_requests = []

    def performance(route):
        if refreshing:
            held_requests.append(route)
        else:
            route.fulfill(json=snapshot)

    page.clock.install()
    page.route("**/api/v1/performance*", performance)
    page.goto(server.url + "/?view=performance")
    server_tab = tab(page, "Server")
    uploads = region(server_tab, "Upload space")
    expect(uploads).to_contain_text("2 GiB" + "of 8 GiB")
    details = technical(page)
    headroom = fact(details, "Room for uploads")
    filesystem_free = fact(details, "Free on the upload disk")
    expect(headroom).to_have_text("18 GiB")

    try:
        refreshing = True
        with page.expect_request("**/api/v1/performance*"):
            page.clock.fast_forward(5100)
        expect(headroom).to_have_text("18 GiB")
        if stale_target == "management":
            page.clock.fast_forward(3100)
            assert held_requests
            expect(headroom).to_have_count(0)
            expect(uploads.get_by_text(LAST_CHECKED)).to_be_visible()
            expect(uploads).not_to_contain_text("GiB")
            expect(filesystem_free).to_have_text("63 GiB")
        else:
            page.clock.fast_forward(10_100 - sample_age_seconds * 1000)
            assert held_requests
            expect(headroom).to_have_count(0)
            expect(filesystem_free).to_have_count(0)
            expect(uploads.get_by_text(LAST_CHECKED)).to_be_visible()
            expect(uploads).not_to_contain_text("GiB")
            # A successful response delayed past its deadline cannot revive the reading.
            page.clock.fast_forward(5300 + sample_age_seconds * 1000)
            storage["data"] = {
                **storage["data"],
                "effective": {
                    **storage["data"]["effective"],
                    "headroom_bytes": 26 * gib,
                },
            }
            summary["sampled_at"] = snapshot["server"]["at"]
            last_reading = page.get_by_text(re.compile("^Last reading "))
            previous_reading = last_reading.inner_text()
            snapshot["reported_at"] += 120
            held_requests.pop().fulfill(json=snapshot)
            expect(last_reading).not_to_have_text(previous_reading)
            disk = region(server_tab, "Disk")
            expect(disk).to_contain_text(WAITING_TEXT)
            expect(disk).not_to_contain_text("GiB")
            expect(fact(details, "Room for new files")).to_have_count(0)
            expect(headroom).to_have_count(0)
            expect(filesystem_free).to_have_count(0)
    finally:
        for route in held_requests:
            route.fulfill(status=503, json={"detail": "End of fixture"})


def test_live_speed_headlines_are_compact_without_rounding_to_false_zero(
    server, desktop
):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["server"]["network"].update(
        sent_bytes_per_second=11_702.375,
        received_bytes_per_second=1_024,
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    expect_network(page, "0.09", "<0.01")


@pytest.mark.parametrize("scope", ["host", "unavailable"])
def test_memory_scope_does_not_invent_a_container_limit(server, desktop, scope):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["resource_summary"]["memory"].update(
        scope=scope,
        limit_bytes=8 * 1024**3 if scope == "host" else None,
        used_bytes=2 * 1024**3 if scope == "host" else None,
        available_bytes=3 * 1024**3 if scope == "host" else None,
    )
    snapshot["server"]["memory"].update(cgroup_current=None, cgroup_limit=None)
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    memory = tile(page, "Memory")
    if scope == "host":
        expect(memory).to_contain_text("2 GiB" + "of 8 GiB")
    else:
        expect(reading(page, "Memory")).to_have_text(WAITING_TEXT)
        expect(memory).not_to_contain_text("GiB")
    memory.click()
    page.get_by_role("button", name="About Memory", exact=True).click()
    help_popup = page.get_by_role("dialog", name="About Memory", exact=True)
    expect(help_popup).to_contain_text(
        "Memory in use on the whole system. TGDrive's container has no limit"
        if scope == "host"
        else "This server names no limit"
    )
    expect(help_popup).not_to_contain_text("up to its limit")


def test_effective_memory_budget_is_not_a_container_hard_limit(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["resource_summary"]["memory"].update(
        scope="cgroup",
        used_bytes=256 * 1024**2,
        limit_bytes=8 * 1024**3,
        cgroup_limit_bytes=None,
        environment_total_bytes=8 * 1024**3,
        limit_source="proc_meminfo",
        available_bytes=3 * 1024**3,
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    memory = tile(page, "Memory")
    expect(memory).to_contain_text("256 MiB")
    expect(memory).not_to_contain_text("8 GiB")
    memory.click()
    page.get_by_role("button", name="About Memory", exact=True).click()
    expect(page.get_by_role("dialog", name="About Memory", exact=True)).to_contain_text(
        "This server names no limit"
    )
    page.keyboard.press("Escape")
    server_tab = tab(page, "Server")
    expect(region(server_tab, "Memory")).not_to_contain_text("8 GiB")
    details = technical(page)
    budget = fact(details, "Base for the limits")
    expect(budget).to_have_text("8 GiB")
    expect(budget.locator("..")).to_contain_text("The memory of this system")
    expect(details).not_to_contain_text("proc_meminfo")
    expect(region(server_tab, "Upload space")).to_be_visible()


@pytest.mark.parametrize(
    "width,theme", [(1536, "dark"), (820, "light"), (390, "light")]
)
def test_overview_library_and_server_resources_are_separate(
    server, desktop, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844 if width < 721 else 695})
    page.emulate_media(color_scheme=theme)
    login(page, server.url)
    management = page.request.get(server.url + "/api/v1/settings").json()
    management["stats"].update(
        files=17,
        folders=3,
        trashed_files=2,
        total_bytes=5 * 1024**2,
        trashed_bytes=2 * 1024,
        active_jobs=1,
        queued_jobs=2,
        failed_jobs=3,
    )
    page.route("**/api/v1/settings", lambda route: route.fulfill(json=management))
    page.goto(server.url + "/?view=storage")
    expect(
        page.get_by_role("heading", name="MongoDB catalog", exact=True)
    ).to_be_visible()
    for label in [
        "Temporary upload storage",
        "Current Transfers",
        "Start a new drive",
    ]:
        expect(page.get_by_role("heading", name=label, exact=True)).to_have_count(0)
    expect(page.locator(".start-new-drive")).to_have_count(0)
    files = region(page, "Your drive")
    expect(files).to_have_count(0)

    snapshot = measured_snapshot(page, server)
    snapshot["drive"] = {
        key: management["stats"][key]
        for key in ("files", "folders", "total_bytes", "trashed_files", "trashed_bytes")
    }
    snapshot["management_stats"].update(
        staging_reserved_bytes=1024**2,
        staging_budget_bytes=8 * 1024**2,
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    expect(files).to_contain_text(re.compile(r"5\s*MiB in Telegram"))
    expect(files.locator("dt")).to_have_text(["Files", "Folders", "In Trash"])
    expect(files.locator("dd")).to_have_text(["17", "3", "2", "2 KiB"])
    assert files.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert_no_sideways_scroll(page)
    trash = files.get_by_role("link", name="Open Trash", exact=True)
    trash.click()
    expect(page.get_by_role("heading", name="Trash", exact=True)).to_be_visible()
    page.go_back()
    expect(files).to_be_visible()
    server_tab = tab(page, "Server")
    expect(files).not_to_be_visible()
    uploads = region(server_tab, "Upload space")
    expect(uploads.get_by_role("meter", name="Upload space in use")).to_be_visible()
    expect(uploads).to_contain_text("1 MiB" + "of 8 MiB")


def test_management_statistics_do_not_poll_settings_from_performance(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    snapshot["drive"] = {"files": 17, "folders": 3, "total_bytes": 1024}
    snapshot["management_stats"].update(
        staging_reserved_bytes=1024**2, staging_budget_bytes=8 * 1024**2
    )
    settings_calls = []

    page.clock.install()
    page.route(
        "**/api/v1/settings",
        lambda route: (settings_calls.append(route.request.url), route.continue_()),
    )
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.goto(server.url + "/?view=performance")
    files = fact(region(page, "Your drive"), "Files")
    expect(files).to_have_text("17")
    assert not settings_calls
    uploads = region(tab(page, "Server"), "Upload space")
    expect(uploads).to_contain_text("1 MiB" + "of 8 MiB")
    assert not settings_calls
    snapshot["management_stats"].update(
        staging_reserved_bytes=2 * 1024**2, staging_budget_bytes=8 * 1024**2
    )
    with page.expect_response(lambda response: "/api/v1/performance?" in response.url):
        page.clock.fast_forward(5100)
    expect(uploads).to_contain_text("2 MiB" + "of 8 MiB")
    assert not settings_calls
    snapshot["drive"]["files"] = 23
    tab(page, "Overview")
    with page.expect_response(lambda response: "/api/v1/performance?" in response.url):
        page.clock.fast_forward(5100)
    expect(files).to_have_text("23")
    assert not settings_calls

    page.goto(server.url + "/?view=storage")
    expect(page.get_by_role("heading", name="Backups", exact=True)).to_be_visible()
    for _ in range(2):
        with page.expect_request(
            lambda request: request.url.endswith("/api/v1/status")
        ):
            page.clock.fast_forward(5100)
    assert not settings_calls


def test_failed_custom_history_range_does_not_retry_automatically(server, desktop):
    _, page = desktop
    login(page, server.url)
    snapshot = measured_snapshot(page, server)
    history_calls = []

    def fail_history(route):
        history_calls.append(route.request.url)
        route.fulfill(status=503, json={"detail": "History store unavailable"})

    page.clock.install()
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))
    page.route("**/api/v1/performance/history?*", fail_history)
    page.goto(server.url + "/?view=performance")
    time_range(page, "Custom range").click()
    history_calls.clear()
    page.get_by_role("button", name="Show Range", exact=True).click()
    error = region(page, "Network").get_by_role("alert")
    expect(error).to_contain_text("History store unavailable")
    expect(error).not_to_contain_text("Retrying automatically.")
    assert len(history_calls) == 1

    page.clock.fast_forward(15_100)
    assert len(history_calls) == 1


def test_preloads_cache_settings_link_opens_cache_section(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.goto(server.url + "/?view=preloads")
    link = page.get_by_role("link", name="Cache settings", exact=True)
    expect(link).to_have_attribute("href", "/?view=settings&section=cache")
    link.click()
    expect(
        page.get_by_role("heading", name="Cache and preloading", exact=True)
    ).to_be_visible()
    assert "section=cache" in page.url


@pytest.mark.parametrize(("width", "theme"), [(1536, "light"), (390, "dark")])
def test_speed_check_starts_shows_progress_and_names_the_slowest_part(
    server, desktop, width, theme
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": 844})
    login(page, server.url)
    set_appearance(page, theme)
    stage = {
        "label": "Writing to the temporary disk",
        "target": "80 MiB/s or more",
        "detail": "Uploads wait on this disk until Telegram has them.",
        "link": "https://example.invalid/docs",
    }
    report = {
        "summary": "The slowest part is “Writing to the temporary disk”.",
        "finished_at": "2026-12-28 10:00 UTC",
        "seconds": 60,
        "notes": [],
        "answers": [
            {
                "id": "video",
                "label": "Video without waiting",
                "result": "4K",
                "reason": "Needs 25 Mbps, you have 94 Mbps",
            }
        ],
        "stages": [
            {
                **stage,
                "id": "disk_write",
                "result": "12 MiB/s",
                "verdict": "problem",
                "advice": "Put CACHE_DIR on a faster disk.",
                "previous": {"result": "39 MiB/s", "better": False},
            },
            {
                **stage,
                "id": "telegram_upload",
                "label": "Server to Telegram",
                "result": "312 Mbps",
                "verdict": "good",
                "target": "40 Mbps or more",
                "detail": "",
                "advice": "",
                "speeds": [
                    {"label": "One account", "value": 43.8, "result": "43.8 Mbps"},
                    {"label": "All 11 accounts", "value": 312, "result": "312 Mbps"},
                ],
                "accounts": [
                    {"label": f"Account {number} (bot)", "result": "28 Mbps"}
                    for number in range(1, 12)
                ],
            },
            {
                **stage,
                "id": "memory",
                "label": "Free memory for TGDrive",
                "result": "900 MiB",
                "verdict": "good",
                "advice": "",
            },
        ],
    }
    state = {
        "phase": "idle",
        "step": "",
        "detail": "",
        "steps_done": 0,
        "steps": 0,
        "report": None,
    }
    started = []

    def check(route):
        if route.request.method == "POST":
            started.append(route.request.post_data_json)
            state.update(phase="running", step="Writing to the disk", steps=9)
        route.fulfill(json=state)

    # The bytes between browser and server use the real routes.
    page.route("**/api/v1/speedcheck", check)
    page.goto(server.url + "/?view=performance")
    page.get_by_role("tab", name="Speed check", exact=True).click()
    section = page.get_by_role("region", name="Speed check", exact=True)
    telegram = section.get_by_role("checkbox", name="Include Telegram")
    expect(telegram).to_be_checked()
    telegram.uncheck()
    section.get_by_role("button", name="Start check", exact=True).click()
    expect(section.get_by_role("status")).to_contain_text("Writing to the disk")
    expect(section.get_by_role("button", name="Stop check", exact=True)).to_be_visible()
    [body] = started
    assert body["telegram"] is False
    assert all(body["browser"][part] > 0 for part in body["browser"])
    assert set(body["browser"]) == {"answer_ms", "download_mbps", "upload_mbps"}

    state.update(phase="finished", report=report)
    results = section.get_by_role("group", name="Speed check results")
    # The first row of each part; the list of accounts is closed.
    parts = results.locator(".pf-card > ul > li")
    expect(parts).to_have_count(3)
    expect(section).to_contain_text(report["summary"].rstrip("."))
    disk = parts.filter(has_text=stage["label"])
    expect(disk).to_contain_text("Problem: " + stage["label"])
    expect(disk).to_contain_text("Worse: was 39 MiB/s")
    means = section.get_by_role("region", name="What this means for you")
    expect(means).to_contain_text("Needs 25 Mbps, you have 94 Mbps")
    expect(means).to_be_in_viewport()
    sent = parts.filter(has_text="Server to Telegram")
    expect(sent).to_contain_text("One account43.8 Mbps")
    expect(sent).to_contain_text("All 11 accounts312 Mbps")
    # All bars have one scale.
    widths = [bar.bounding_box()["width"] for bar in sent.locator("dd > span").all()]
    assert widths[0] / widths[1] == pytest.approx(43.8 / 312, abs=0.02)
    account = sent.get_by_text("Account 11 (bot)", exact=True)
    expect(account).to_be_hidden()
    sent.get_by_text("Each account").click()
    expect(account).to_be_visible()
    fixes = section.get_by_role("list", name="What to improve").get_by_role("listitem")
    expect(fixes).to_have_count(1)
    expect(fixes).to_contain_text("Put CACHE_DIR on a faster disk.")
    expect(
        fixes.get_by_role("link", name="How to improve: " + stage["label"])
    ).to_be_visible()
    expect(section.get_by_role("link", name="Save as Markdown")).to_be_visible()
    expect(
        section.get_by_role("button", name="Check again", exact=True)
    ).to_be_enabled()
    section.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=ARTIFACTS / f"speed-check-{width}-{theme}.png")

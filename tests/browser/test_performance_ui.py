"""Owner controls use real React pages and explicit HTTP boundary fixtures."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.support.browser_fixtures import ARTIFACTS, Server, expect, login
from tests.support.browser_fixtures import browser as browser_fixture
from tests.support.browser_fixtures import desktop as desktop_fixture
from tests.support.browser_fixtures import server as server_fixture

pytestmark = pytest.mark.e2e
browser, desktop, server = browser_fixture, desktop_fixture, server_fixture
MIB, GIB = 1024**2, 1024**3


def preferences():
    return {
        "revision": '"first-revision"',
        "timezone": "Asia/Kolkata",
        "auto_preload": True,
        "max_concurrent_transfers": 2,
        "upload_split_mib": 2000,
        "cache_disk_limit_bytes": None,
        "cache_memory_limit_bytes": None,
        "staging_limit_bytes": None,
        "protected_free_bytes": None,
        "auto_resource_limits": {
            "cache_disk_limit_bytes": 10 * GIB,
            "cache_memory_limit_bytes": 256 * MIB,
            "staging_limit_bytes": 16 * GIB,
        },
        "auto_free_space_reserve": {"minimum_bytes": GIB, "fraction": 0.05},
        "defaults": {
            "timezone": "Asia/Kolkata",
            "auto_preload": True,
            "max_concurrent_transfers": 2,
            "upload_split_mib": 2000,
            "cache_disk_limit_bytes": None,
            "cache_memory_limit_bytes": None,
            "staging_limit_bytes": None,
            "protected_free_bytes": None,
        },
    }


def cache_snapshot():
    return {
        "memory": {
            "bytes": 20 * MIB,
            "max_bytes": 256 * MIB,
            "effective_max_bytes": 128 * MIB,
            "hits": 120,
            "misses": 25,
        },
        "disk": {
            "available": True,
            "bytes": 100 * MIB,
            "max_bytes": 10 * GIB,
            "free_bytes": 20 * GIB,
            "min_free_bytes": GIB,
        },
        "pending_writes": 0,
        "files": [
            {
                "id": "movie-cache",
                "name": "A long shared movie filename.mkv",
                "size": 100 * MIB,
                "ready_bytes": 20 * MIB,
                "complete": False,
                "ready_ranges": [[0, 10 * MIB], [90 * MIB, 100 * MIB]],
            },
            {
                "id": "complete-cache",
                "name": "Complete movie.mkv",
                "size": 80 * MIB,
                "ready_bytes": 80 * MIB,
                "complete": True,
                "ready_ranges": [[0, 80 * MIB]],
            },
        ],
    }


def test_settings_save_converts_units_guards_revision_and_recovers_conflict(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    saved = preferences()
    patches = []
    reject = False

    def settings(route):
        if route.request.method == "PATCH":
            patches.append(route.request.post_data_json)
            assert route.request.headers["if-match"] == saved["revision"]
            if reject:
                route.fulfill(
                    status=409,
                    json={"detail": "Changed in another tab. Reload before saving."},
                )
                return
            saved.update(route.request.post_data_json)
            saved["revision"] = '"second-revision"'
        route.fulfill(json=saved)

    page.route("**/api/v1/settings/performance", settings)
    login(page, server.url + "/?view=settings&section=transfers")
    section = page.locator(".performance-settings")
    split = section.get_by_label("File split size (MiB)", exact=True)
    expect(split).to_have_value("2000")
    split.fill("1024")
    about = section.get_by_role(
        "button", name="About File split size (MiB)", exact=True
    )
    about.click()
    expect(
        page.get_by_role("dialog", name="About File split size (MiB)", exact=True)
    ).to_contain_text("divides files from 256 MiB between up to four bots")
    page.keyboard.press("Escape")
    expect(about).to_be_focused()
    page.get_by_role("link", name="Timezone", exact=True).click()
    section.get_by_label("Timezone", exact=True).fill("UTC")
    expect(section).to_contain_text("Changes in Transfer limits are not saved yet.")
    page.get_by_role("link", name="Transfer limits", exact=True).click()
    section.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(page.locator(".toast")).to_have_text("Performance settings saved.")
    assert patches == [{"upload_split_mib": 1024}]
    page.get_by_role("link", name="Timezone", exact=True).click()
    expect(section.get_by_label("Timezone", exact=True)).to_have_value("UTC")
    section.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(page.locator(".toast")).to_have_text("Performance settings saved.")
    assert patches[-1] == {"timezone": "UTC"}
    page.get_by_role("link", name="Transfer limits", exact=True).click()
    section.scroll_into_view_if_needed()
    page.screenshot(path=ARTIFACTS / "performance-settings-desktop.png")
    page.set_viewport_size({"width": 390, "height": 844})
    split.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=ARTIFACTS / "performance-settings-mobile.png")
    reject = True
    split.fill("512")
    section.get_by_role("button", name="Save Performance Settings", exact=True).click()
    expect(section.get_by_role("alert")).to_contain_text("another tab")
    expect(
        section.get_by_role("button", name="Save Performance Settings", exact=True)
    ).to_be_disabled()
    assert len(patches) == 3
    section.get_by_role("button", name="Reload Latest Settings", exact=True).click()
    expect(split).to_have_value("1024")


def test_resource_limits_keep_explicit_modes_drafts_and_reviewed_defaults(
    server, desktop
):
    _, page = desktop
    saved = preferences()
    patches = []
    fail_save = True

    def settings(route):
        if route.request.method == "PATCH":
            assert route.request.headers["if-match"] == saved["revision"]
            patches.append(route.request.post_data_json)
            if fail_save:
                route.fulfill(
                    status=503, json={"detail": "Synthetic resource save failed"}
                )
                return
            saved.update(route.request.post_data_json)
            saved["revision"] = '"resource-revision-' + str(len(patches)) + '"'
        route.fulfill(json=saved)

    page.route("**/api/v1/settings/performance", settings)
    login(page, server.url + "/?view=settings&section=cache")
    disk_mode = page.get_by_label("Media disk cache mode", exact=True)
    memory_mode = page.get_by_label("Media memory cache mode", exact=True)
    expect(disk_mode).to_be_visible()
    expect(memory_mode).to_be_visible()
    expect(disk_mode).to_have_value("automatic")
    expect(disk_mode.locator("option:checked")).to_have_text("Automatic: up to 10 GiB")
    disk_mode.select_option("custom")
    disk = page.get_by_label("Media disk cache (GiB)", exact=True)
    # An unusable value is explained at its field and never sent.
    save = page.get_by_role("button", name="Save Performance Settings", exact=True)
    save.click()
    expect(page.get_by_role("alert")).to_contain_text("must be a positive limit")
    expect(disk).to_be_focused()
    assert not patches
    disk.fill("2.5")
    expect(page.get_by_role("alert")).to_have_count(0)
    memory_mode.select_option("disabled")
    page.get_by_text("Advanced storage protection", exact=True).click()
    reserve_mode = page.get_by_label("Keep disk space free mode", exact=True)
    reserve_mode.select_option("none")
    save.click()
    expect(page.get_by_role("alert")).to_contain_text("Synthetic resource save failed")
    expect(disk).to_have_value(re.compile(r"^2\.5"))
    expect(memory_mode).to_have_value("disabled")
    expect(reserve_mode).to_have_value("none")
    fail_save = False
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/v1/settings/performance")
            and response.request.method == "PATCH"
        )
    ):
        save.click()
    assert patches[-1] == {
        "cache_disk_limit_bytes": int(2.5 * GIB),
        "cache_memory_limit_bytes": 0,
        "protected_free_bytes": 0,
    }
    expect(save).to_have_count(0)
    disk.fill("3")
    # Leaving the page keeps the change until Settings opens again.
    page.get_by_role("link", name="Preloads", exact=True).click()
    expect(page.get_by_role("heading", name="Preloads", level=1)).to_be_visible()
    page.get_by_role("link", name="Settings", exact=True).click()
    expect(disk).to_have_value(re.compile(r"^3"))
    page.get_by_role("button", name="Discard changes", exact=True).click()
    expect(disk).to_have_value(re.compile(r"^2\.5"))
    before_defaults = len(patches)
    page.get_by_role("button", name="Restore defaults", exact=True).click()
    expect(disk_mode).to_have_value("automatic")
    expect(memory_mode).to_have_value("automatic")
    expect(reserve_mode).to_have_value("automatic")
    assert len(patches) == before_defaults
    save.click()
    expect(save).to_have_count(0)
    assert patches[-1] == {
        "cache_disk_limit_bytes": None,
        "cache_memory_limit_bytes": None,
        "protected_free_bytes": None,
    }

    page.goto(server.url + "/?view=settings&section=transfers")
    staging_mode = page.get_by_label("Temporary upload storage mode", exact=True)
    expect(staging_mode).to_be_visible()
    staging_mode.select_option("custom")
    staging = page.get_by_label("Temporary upload storage (GiB)", exact=True)
    staging.fill("0")
    before_invalid = len(patches)
    save.click()
    expect(page.get_by_role("alert")).to_contain_text("must be a positive limit")
    assert len(patches) == before_invalid
    staging.fill("4")
    save.click()
    expect(save).to_have_count(0)
    assert patches[-1] == {"staging_limit_bytes": 4 * GIB}
    staging_mode.select_option("automatic")
    save.click()
    expect(save).to_have_count(0)
    assert patches[-1] == {"staging_limit_bytes": None}


def test_preload_inventory_cancel_and_scoped_eviction(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    data = {
        "active_jobs": 1,
        "max_background_jobs": 2,
        "cache": cache_snapshot(),
        "jobs": [
            {
                "id": "preparing-job",
                "file_id": "movie-cache",
                "name": "Preparing a movie.mkv",
                "state": "preparing",
                "mode": "manual",
                "bytes_done": 20 * MIB,
                "target_bytes": 100 * MIB,
                "size": 100 * MIB,
                "start": 0,
                "end": 100 * MIB,
            }
        ],
    }
    actions = []

    def handler(route):
        path = route.request.url.split("/api/v1/preloads", 1)[1]
        if route.request.method == "POST":
            actions.append((path, route.request.post_data_json))
            if path.endswith("/cancel"):
                data["jobs"][0]["state"] = "cancelled"
                data["active_jobs"] = 0
            else:
                file_id = route.request.post_data_json.get("file_id")
                data["cache"]["files"] = [
                    item
                    for item in data["cache"]["files"]
                    if file_id and item["id"] != file_id
                ]
            route.fulfill(json={"status": "ok"})
        else:
            route.fulfill(json=data)

    page.route("**/api/v1/preloads**", handler)
    login(page, server.url + "/?view=preloads")
    page.get_by_role(
        "button",
        name="Cancel preload of A long shared movie filename.mkv",
        exact=True,
    ).click()
    expect(
        page.get_by_role("status").filter(has_text="Preload cancelled").first
    ).to_be_visible()
    page.screenshot(path=ARTIFACTS / "preloads-desktop.png")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=ARTIFACTS / "preloads-mobile.png")
    page.get_by_role(
        "button",
        name="Evict cached bytes for A long shared movie filename.mkv",
        exact=True,
    ).click()
    page.get_by_role("button", name="Clear Cached Entry", exact=True).click()
    expect(
        page.get_by_text("A long shared movie filename.mkv", exact=True)
    ).to_have_count(0)
    page.get_by_role("button", name="Clear Cache", exact=True).click()
    page.get_by_role("button", name="Clear All Cache", exact=True).click()
    expect(page.get_by_text("No cache entries yet", exact=True)).to_be_visible()
    assert actions == [
        ("/preparing-job/cancel", {}),
        ("/clear", {"file_id": "movie-cache"}),
        ("/clear", {}),
    ]


def test_performance_real_samples_nullable_eta_and_mobile_tables(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    value = {
        "telegram": {
            "active": 2,
            "queued": 1,
            "max_queue": 256,
            "mean_activity_seconds": None,
            "estimates": True,
            "accounts": [
                {
                    "name": "Storage account with a deliberately long label",
                    "kind": "bot",
                    "uploads": 1,
                    "downloads": 1,
                    "combined_limit": 3,
                    "cooldown_seconds": 12,
                    "requests": None,
                }
            ],
            "queue": [
                {
                    "position": 1,
                    "priority": "demand",
                    "operation": "download",
                    "waiting_seconds": 2,
                    "estimated_wait_seconds": None,
                }
            ],
            "history": [
                {"at": 100, "active": 1, "queued": 0},
                {"at": 103, "active": 2, "queued": 1},
            ],
        },
        "cache": cache_snapshot(),
        "drive": {"files": 25, "folders": 3, "total_bytes": GIB},
        "server": {
            "at": 103,
            "memory": {"MemAvailable": 2 * GIB, "MemTotal": 4 * GIB},
            "process_peak_rss_bytes": 150 * MIB,
            "load_average": [0.1, 0.2, 0.3],
            "disk": {
                "free_bytes": 20 * GIB,
                "total_bytes": 40 * GIB,
                "used_bytes": 20 * GIB,
            },
            "staging_budget_bytes": 16 * GIB,
        },
    }
    value["traffic"] = {
        "at": 106,
        "requests": 5,
        "active": 1,
        "errors": 0,
        "started_at": 90,
        "download_bytes": 30 * MIB,
        "upload_bytes": 6 * MIB,
        "history": [
            {
                "at": at,
                "requests": 5,
                "active": 1,
                "errors": 0,
                "download_bytes": download * MIB,
                "upload_bytes": upload * MIB,
            }
            for at, download, upload in [(100, 0, 0), (103, 15, 3), (106, 30, 6)]
        ],
    }
    value["telegram"]["accounts"][0]["requests"] = {
        "active": 2,
        "queued": 1,
        "configured_limit": 8,
        "effective_limit": 4,
        "configured_parts_per_second": 24,
        "effective_parts_per_second": 12,
        "floods": 1,
        "failed": 1,
        "completed": 30,
        "bytes": 3 * MIB,
        "upload_bytes": MIB,
        "download_bytes": 2 * MIB,
    }
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=value))
    login(page, server.url + "/?view=performance")
    expect(page.get_by_role("region", name="Network", exact=True)).to_be_visible()
    page.get_by_role("tab", name="Telegram", exact=True).click()
    telegram = page.get_by_role("tabpanel", name="Telegram", exact=True)
    expect(telegram.get_by_role("img", name="Recent load over time")).to_be_visible()
    account = telegram.get_by_role(
        "region", name=value["telegram"]["accounts"][0]["name"], exact=True
    )
    account.get_by_text("Details", exact=True).click()
    row = telegram.get_by_role("table").get_by_role("row").nth(1)
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        # An unknown wait is said in words, never shown as a number.
        expect(row.get_by_role("cell")).to_have_text(
            ["1", "Download", "2 s", "not known"]
        )
        for reading in (
            "Paused, about 12 s",
            "2 of 3 busy",
            "Sent1 MiB",
            "Received2 MiB",
            "2 of 4",
            "1 waiting",
            "12 parts/s",
            "Slowed from 24",
        ):
            expect(account).to_contain_text(reading)
        for block in (account, telegram.get_by_role("table")):
            bounds = block.bounding_box()
            assert bounds is not None
            assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width
        assert account.evaluate("n=>n.scrollWidth<=n.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert page.locator(".workspace").evaluate("n=>n.scrollWidth<=n.clientWidth")
    page.screenshot(path=ARTIFACTS / "performance-load-mobile.png", full_page=True)


def test_copy_download_link_is_explicit_public_capability_and_prepare_is_scoped(
    server: Server, desktop: tuple[Any, Any], browser: Any
) -> None:
    context, page = desktop
    context.grant_permissions(["clipboard-read", "clipboard-write"])
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_label("Actions for sample.json", exact=True).click()
    page.get_by_role("button", name="Copy Download Link", exact=True).click()
    dialog = page.get_by_role("dialog", name="Copy Download Link", exact=True)
    expect(dialog).to_contain_text("Anyone with this link")
    page.evaluate("""() => {
        navigator.clipboard.write = navigator.clipboard.writeText = () =>
            Promise.reject(
                new DOMException("Clipboard permission denied", "NotAllowedError")
            );
    }""")
    with page.expect_response("**/api/v1/download-links") as response:
        dialog.get_by_role("button", name="Create and Copy Link", exact=True).click()
    link = response.value.json()
    # The website shows the short address, which survives moving the file.
    auth = parse_qs(urlsplit(link["url"]).query)["auth"][0]
    address = dialog.get_by_label("Download link", exact=True)
    expect(address).to_have_value(re.compile("auth=" + re.escape(auth)))
    url = address.input_value()
    assert parse_qs(urlsplit(url).query) == {
        "path": ["/" + link["path"].rsplit("/", 1)[-1]],
        "auth": [auth],
        "download": ["1"],
    }
    expect(dialog.get_by_role("alert")).to_contain_text(
        "Select and copy the download link above."
    )
    retries = []
    page.on(
        "request",
        lambda request: (
            retries.append(request.url)
            if request.url.endswith("/api/v1/download-links")
            else None
        ),
    )
    page.evaluate(
        "() => { delete navigator.clipboard.write; "
        "delete navigator.clipboard.writeText; }"
    )
    dialog.get_by_role("button", name="Copy Link", exact=True).click()
    expect(dialog.get_by_role("status")).to_have_text("Download link copied.")
    assert not retries
    assert page.evaluate("navigator.clipboard.readText()") == url
    zone = (
        page.request.get(server.url + "/api/config")
        .json()
        .get("timezone", "Asia/Kolkata")
    )
    expiry = page.evaluate(
        """({value, zone}) => {
            const date = new Date(value);
            const offset = new Intl.DateTimeFormat('en', {
                timeZone: zone, timeZoneName: 'longOffset'
            }).formatToParts(date).find(p=>p.type==='timeZoneName')
              .value.replace(/^GMT/,'UTC');
            return new Intl.DateTimeFormat(undefined, {
                dateStyle:'medium',timeStyle:'long',timeZone:zone
            }).formatToParts(date).map(part => part.type==='timeZoneName'
                ? offset : part.value).join('');
        }""",
        {"value": link["expires_at"], "zone": zone},
    )
    expect(dialog).to_contain_text("Expires " + expiry)
    public = browser.new_context()
    try:
        download = public.request.get(url)
        assert download.status == 200
        assert b'"count":3' in download.body()
    finally:
        public.close()
    dialog.get_by_role("button", name="Close Dialog", exact=True).click()
    prepared = []

    def prepare(route):
        prepared.append(route.request.post_data_json)
        route.fulfill(status=202, json={"id": "prepared", "state": "queued"})

    page.route("**/api/v1/preloads", prepare)
    page.get_by_label("Actions for sample.json", exact=True).click()
    page.get_by_role("button", name="Preload file", exact=True).click()
    dialog = page.get_by_role("dialog", name="Preload file", exact=True)
    expect(dialog).to_contain_text("Cached bytes may be removed when space is needed.")
    dialog.get_by_role("button", name="Preload file", exact=True).click()
    expect(dialog).not_to_be_visible()
    assert prepared == [{"path": link["path"]}]

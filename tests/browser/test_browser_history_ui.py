"""Recorded ranges and real-sample inspection in the production charts."""

from __future__ import annotations

import contextlib
import os
import re
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip("Set TGDRIVE_E2E=1 for Chromium checks", allow_module_level=True)

from tests.support import browser_fixtures as fixtures
from tests.support.browser_fixtures import expect, login

browser = fixtures.browser
desktop = fixtures.desktop
server = fixtures.server
pytestmark = pytest.mark.e2e


def history_result(start, end, *, empty=False):
    start, end = int(start // 60 * 60), int(end // 60 * 60)
    bucket = max(60, int((end - start + 359) // 360 // 60 + 1) * 60)
    samples = [
        {
            "at": at,
            "end_at": min(at + bucket, end),
            "cpu_percent": None if empty or index == 3 else 10 + index % 40,
            "cpu_scope": "cgroup",
            "memory_bytes": None if empty else 1024**3,
            "memory_limit_bytes": 8 * 1024**3,
            "received_bytes_per_second": None if empty or index == 3 else 1024**2,
            "sent_bytes_per_second": None if empty or index == 3 else 2 * 1024**2,
            "network_interface": "eth0",
            "coverage_seconds": {},
        }
        for index, at in enumerate(range(start, end, bucket))
    ]
    return {
        "start": start,
        "end": end,
        "bucket_seconds": bucket,
        "samples": samples,
        "retention_seconds": 31 * 86400,
        "earliest_at": None if empty else start,
        "tracked_since": start,
        "last_updated": end,
        "available": True,
        "totals": {
            "network_received_bytes": 5 * 1024**3,
            "network_sent_bytes": 2 * 1024**3,
            "http_download_bytes": 1024**3,
            "http_upload_bytes": 1024**2,
            "http_requests": 100,
            "http_errors": 0,
            "telegram_download_bytes": None,
            "telegram_upload_bytes": 3 * 1024**3,
        },
    }


def install_live_snapshot(page, server):
    login(page, server.url)
    snapshot = page.request.get(server.url + "/api/v1/performance").json()
    now = int(time.time())
    snapshot["server"]["cpu"] = {"percent": 70, "scope": "cgroup", "capacity_cores": 4}
    snapshot["server"]["history"] = [
        {
            **history_result(now - 300, now)["samples"][0],
            "at": now - (2 - index) * 3,
            "cpu_percent": 40 + index * 15,
        }
        for index in range(3)
    ]
    page.route("**/api/v1/performance*", lambda route: route.fulfill(json=snapshot))


def query_bounds(route):
    values = parse_qs(urlparse(route.request.url).query)
    return float(values["start"][0]), float(values["end"][0])


def network_chart(page, name="Network"):
    return page.get_by_role("region", name=name, exact=True)


def choose_chart(page, label):
    page.get_by_role("group", name="Readings, choose one for the chart").get_by_role(
        "button", name=re.compile("^" + label)
    ).click()
    return network_chart(page, label)


def time_range(page, name):
    return page.get_by_role("group", name="Time range").get_by_role(
        "button", name=name, exact=True
    )


def expect_range(page, name):
    expect(time_range(page, name)).to_have_attribute("aria-pressed", "true")


def query_span(url):
    values = parse_qs(urlparse(url).query)
    return float(values["end"][0]) - float(values["start"][0])


def test_history_interval_hover_keyboard_poll_and_persisted_selection(server, desktop):
    _, page = desktop
    install_live_snapshot(page, server)
    page.clock.install()
    requests = []

    def recorded(route):
        start, end = query_bounds(route)
        requests.append((start, end))
        route.fulfill(json=history_result(start, end))

    page.route("**/api/v1/performance/history?*", recorded)
    page.goto(server.url + "/?view=performance")
    ranges = page.get_by_role("group", name="Time range")
    expect_range(page, "Live, 5 minutes")
    cpu = choose_chart(page, "CPU")
    inspector = cpu.get_by_role("button", name="Inspect CPU samples")
    expect(inspector).to_be_visible()
    inspector.press("End")
    expect(cpu.get_by_role("status")).to_contain_text("70%")
    time_range(page, "Last hour").click()
    expect_range(page, "Last hour")
    # One missing bucket splits the recorded line.
    expect(cpu.locator('[data-series="cpu"] polyline')).to_have_count(2)
    memory = choose_chart(page, "Memory")
    expect(memory.get_by_role("button", name="Inspect Memory samples")).to_be_visible()
    page.get_by_role("button", name=re.compile("^Sent by server")).click()
    network = network_chart(page)
    network.get_by_role("button", name="Inspect Network samples").press("End")
    expect(network.get_by_role("status")).to_contain_text("Sent 16.78 Mbps")
    expect(network.locator(".pf-chart-tip")).to_contain_text("8.39 Mbps")
    totals = page.get_by_role("region", name="Total traffic", exact=True)
    expect(totals).to_contain_text("5 GiB")
    expect(totals).to_contain_text("Not counted yet")

    cpu = choose_chart(page, "CPU")
    inspector = cpu.get_by_role("button", name="Inspect CPU samples")
    plot = cpu.get_by_role("img", name="CPU over time", exact=True)
    cpu.scroll_into_view_if_needed()
    bounds = plot.bounding_box()
    page.mouse.move(bounds["x"] + bounds["width"] * 0.251, bounds["y"] + 10)
    tooltip = cpu.locator(".pf-chart-tip")
    # Nearest real bucket is index 15, not an interpolated 24.809 value.
    expect(tooltip).to_contain_text("25%")
    page.screenshot(path=fixtures.ARTIFACTS / "history-hover-desktop.png")
    page.mouse.move(0, 0)
    expect(tooltip).to_have_count(0)
    expect(cpu.get_by_role("status")).to_be_empty()
    inspector.focus()
    inspector.press("Home")
    expect(tooltip).to_contain_text("10%")
    page.mouse.move(bounds["x"] + bounds["width"] * 0.251, bounds["y"] + 10)
    page.mouse.move(0, 0)
    expect(tooltip).to_contain_text("10%")
    before = len(requests)
    with page.expect_response(
        lambda response: "/api/v1/performance/history?" in response.url
    ):
        page.clock.fast_forward(61000)
    expect_range(page, "Last hour")
    expect(inspector).to_be_visible()
    assert len(requests) > before
    page.reload()
    expect_range(page, "Last hour")
    expect(
        network_chart(page).get_by_role("button", name="Inspect Network samples")
    ).to_be_visible()
    assert requests[-1][1] - requests[-1][0] == 3600
    for tab in ["Speed check", "Server", "Telegram"]:
        page.get_by_role("tab", name=tab, exact=True).click()
        expect(ranges).not_to_be_visible()
    page.get_by_role("tab", name="Overview", exact=True).click()
    expect_range(page, "Last hour")
    page.set_viewport_size({"width": 390, "height": 844})
    ranges.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert ranges.bounding_box()["x"] + ranges.bounding_box()["width"] <= 382
    page.screenshot(path=fixtures.ARTIFACTS / "history-range-mobile.png")


def test_phone_tap_inspects_one_sample_and_tap_again_clears_it(server, browser):
    page = browser.new_page(
        viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True
    )
    try:
        install_live_snapshot(page, server)
        page.goto(server.url + "/?view=performance")
        cpu = choose_chart(page, "CPU")
        plot = cpu.get_by_role("button", name="Inspect CPU samples")
        plot.tap(position={"x": 2, "y": 20})
        tooltip = cpu.locator(".pf-chart-tip")
        expect(tooltip).to_contain_text("40%")
        expect(cpu.get_by_role("status")).to_contain_text("40%")
        bounds = tooltip.bounding_box()
        assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 390
        plot.tap(position={"x": 2, "y": 20})
        expect(tooltip).to_have_count(0)
        expect(cpu.get_by_role("slider")).to_have_count(0)
    finally:
        page.close()


def test_custom_history_is_absolute_utc_and_stale_fetch_cannot_replace_new_range(
    server, desktop
):
    _, page = desktop
    install_live_snapshot(page, server)
    page.clock.install()
    held = []
    requests = []
    fail = False

    def recorded(route):
        start, end = query_bounds(route)
        requests.append((start, end))
        if end - start == 86400:
            held.append(route)
        elif fail:
            route.fulfill(
                status=503, json={"detail": "Recorded history is unavailable"}
            )
        else:
            route.fulfill(json=history_result(start, end, empty=end - start > 86400))

    page.route("**/api/v1/performance/history?*", recorded)
    page.goto(server.url + "/?view=performance")
    ranges = page.get_by_role("group", name="Time range")
    time_range(page, "Last 24 hours").click()
    expect(page.get_by_text("Loading this range…", exact=False)).to_be_visible()
    time_range(page, "Last 7 days").click()
    network = network_chart(page)
    nothing = "Nothing was recorded at this time."
    expect(network).to_contain_text(nothing)
    assert held
    with contextlib.suppress(fixtures.playwright.Error):
        held[0].fulfill(json=history_result(*requests[-2]))
    expect_range(page, "Last 7 days")
    for label in ("CPU", "Memory"):
        expect(choose_chart(page, label)).to_contain_text(nothing)
    page.get_by_role("button", name=re.compile("^Sent by server")).click()
    expect(network).to_contain_text(nothing)
    time_range(page, "Custom range").click()
    page.set_viewport_size({"width": 320, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert ranges.bounding_box()["x"] + ranges.bounding_box()["width"] <= 312
    start = datetime.fromtimestamp(time.time() - 7200, UTC).strftime("%Y-%m-%dT%H:%M")
    end = datetime.fromtimestamp(time.time() - 3600, UTC).strftime("%Y-%m-%dT%H:%M")
    page.get_by_label("Start (UTC)", exact=True).fill(start)
    page.get_by_label("End (UTC)", exact=True).fill(end)
    page.get_by_role("button", name="Show Range", exact=True).click()
    expect(network.get_by_text(re.compile("^Showing .+ to "))).to_be_visible()
    inspect = network.get_by_role("button", name="Inspect Network samples")
    expect(inspect).to_be_visible()
    expected = tuple(
        datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp()
        for value in [start, end]
    )
    assert requests[-1] == expected
    count = len(requests)
    with page.expect_response(lambda response: "/api/v1/performance?" in response.url):
        page.clock.fast_forward(61000)
    assert len(requests) == count
    fail = True
    time_range(page, "Last hour").click()
    error = network.get_by_role("alert")
    expect(error).to_contain_text("Showing previously loaded history")
    fail = False
    page.clock.fast_forward(5100)
    expect(error).to_have_count(0)
    expect_range(page, "Last hour")


def test_recorded_history_page_uses_real_private_history_endpoint(server, desktop):
    _, page = desktop
    login(page, server.url + "/?view=performance")
    network = network_chart(page)
    with page.expect_response(
        lambda response: (
            "/api/v1/performance/history?" in response.url
            and query_span(response.url) == 3600
        )
    ) as recorded:
        time_range(page, "Last hour").click()
    assert recorded.value.ok
    expect(network).not_to_contain_text("Loading")
    expect(network.get_by_role("alert")).to_have_count(0)
    totals = page.get_by_role("region", name="Total traffic", exact=True)
    expect(totals.get_by_role("group", name="Whole server")).to_be_visible()
    end = int(time.time())
    response = page.request.get(
        server.url + f"/api/v1/performance/history?start={end - 3600}&end={end}"
    )
    assert response.status == 200
    value = response.json()
    assert value["available"] is True
    assert 0 < len(value["samples"]) <= 360
    assert value["bucket_seconds"] >= 60
    assert value["retention_seconds"] == 31 * 86400
    assert "network_received_bytes" in value["totals"]

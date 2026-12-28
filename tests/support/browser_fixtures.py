"""Shared Playwright fixtures and preview setup for offline browser tests."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

import pytest

from tests.support.frontend_dist import check_frontend_dist_fresh

if os.environ.get("TGDRIVE_E2E") != "1":
    pytest.skip(
        "Set TGDRIVE_E2E=1 to run real Chromium E2E tests", allow_module_level=True
    )

playwright = pytest.importorskip("playwright.sync_api")

expect = playwright.expect
ROOT = Path(__file__).resolve().parents[2]
if _dist_error := check_frontend_dist_fresh(ROOT):
    pytest.fail(_dist_error, pytrace=False)
PASSWORD = "offline browser test password"
CONTROL = {"x-fixture-control": "tgdrive-offline-browser-fixture"}
ARTIFACTS = Path(os.environ.get("TGDRIVE_E2E_ARTIFACTS", ROOT / "cache/browser-e2e"))


class Server:
    def __init__(self, url: str) -> None:
        self.url = url

    def control(self, path: str = "/state", *, method: str = "GET") -> dict[str, Any]:
        request = Request(  # noqa: S310 - fixture URL is a fixed loopback server
            self.url + "/__test__" + path, headers=CONTROL, method=method
        )
        with urlopen(request, timeout=5) as response:  # noqa: S310 - loopback test server
            return json.load(response)

    def wait_started(self, count: int) -> list[dict[str, Any]]:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            started = self.control()["started"]
            if len(started) >= count:
                return started
            time.sleep(0.05)
        pytest.fail(
            f"Expected {count} uploads to start; fixture state: {self.control()}"
        )

    def finish(self, transfer_id: str) -> None:
        self.control(f"/finish/{transfer_id}", method="POST")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log_path = tmp_path / "fixture.log"
    with log_path.open("wb") as log:
        process = subprocess.Popen(  # noqa: S603 - fixed local test process
            [
                sys.executable,
                "-m",
                "uvicorn",
                "tests.support.browser_transfer_app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=ROOT,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 15
            ready = False
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    with urlopen(url + "/health/ready", timeout=1) as response:  # noqa: S310
                        ready = response.status == 200
                except OSError:
                    pass
                if ready:
                    break
                time.sleep(0.05)
            assert ready, log_path.read_text(errors="replace")
            yield Server(url)
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as engine:
        # A slow PulseAudio server (WSLg's bridge took 5-20 s per AudioContext)
        # stalls every video open; tests need no sound output.
        chromium = engine.chromium.launch(
            headless=True,
            channel="chromium",
            env={**os.environ, "PULSE_SERVER": "unix:/nonexistent"},
        )
        yield chromium
        chromium.close()


@pytest.fixture
def desktop(browser: Any, request: pytest.FixtureRequest):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(viewport={"width": 1440, "height": 960})
    context.tracing.start(screenshots=True, snapshots=True, sources=True)
    page = context.new_page()
    page.set_default_timeout(10000)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    yield context, page
    if not page.is_closed():
        page.unroute_all(behavior="ignoreErrors")
    # GitHub rejects the whole evidence upload if one name has a character like ":".
    trace = re.sub(r"[^\w.\[\]-]+", "-", request.node.name)
    context.tracing.stop(path=ARTIFACTS / f"{trace}.zip")
    context.close()
    assert errors == [], f"Uncaught browser errors: {errors}"


def login(page: Any, url: str | None = None) -> None:
    if url:
        page.goto(url)
    expect(page.locator("#login-dialog")).to_be_visible()
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Log in", exact=True).click()
    expect(page.locator("#login-dialog")).not_to_be_visible()


def preview_dialog(page: Any):
    # Non-native files begin in a compact checking shell. Wait for supported
    # descriptors to expand before checking the full-window preview contract.
    dialog = page.locator("dialog.file-preview:not(.file-details)")
    expect(dialog).to_be_visible()
    expect(dialog).to_have_attribute("aria-labelledby", "preview-title")
    assert dialog.evaluate("element => element.matches(':modal')")
    expect(
        dialog.get_by_role("button", name="Close Preview", exact=True)
    ).to_be_visible()
    # A message about a video can offer the same download a second time.
    download = dialog.locator(".preview-download")
    expect(download).to_have_accessible_name("Download Original")
    expect(download).to_be_visible()
    # The entrance transform temporarily shrinks the full-window dialog.
    expect(dialog).to_have_css("transform", "none")
    metrics = dialog.evaluate("""element => {
      const rect=element.getBoundingClientRect();
      return {left:rect.left,top:rect.top,width:rect.width,height:rect.height,
        viewportWidth:innerWidth,viewportHeight:innerHeight};
    }""")
    assert abs(metrics["left"]) <= 1 and abs(metrics["top"]) <= 1
    assert abs(metrics["width"] - metrics["viewportWidth"]) <= 1
    assert abs(metrics["height"] - metrics["viewportHeight"]) <= 1
    assert download.bounding_box()["y"] < 100, (
        "Original download belongs in the top toolbar"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    return dialog


def serve_media(
    page: Any, payload: bytes, content_type: str = "video/x-matroska"
) -> None:
    def serve(route: Any) -> None:
        request = route.request
        headers = {"Accept-Ranges": "bytes", "Content-Type": content_type}
        if request.method == "HEAD":
            headers["Content-Length"] = str(len(payload))
            route.fulfill(status=200, headers=headers, body=b"")
            return
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers.get("range", ""))
        if match:
            start = int(match[1])
            end = min(int(match[2]) if match[2] else len(payload) - 1, len(payload) - 1)
            headers["Content-Range"] = f"bytes {start}-{end}/{len(payload)}"
            route.fulfill(status=206, headers=headers, body=payload[start : end + 1])
        else:
            route.fulfill(status=200, headers=headers, body=payload)

    page.route("**/file?*", serve)

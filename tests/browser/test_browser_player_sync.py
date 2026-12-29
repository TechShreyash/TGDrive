"""Late pictures, silent audio tracks and software decoding in the real player."""

import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.support.browser_fixtures import browser as browser
from tests.support.browser_fixtures import desktop as desktop
from tests.support.browser_fixtures import expect, login, serve_media
from tests.support.browser_fixtures import server as server

pytestmark = pytest.mark.e2e

SMOOTH_MESSAGE = re.compile("This device can.t play this video smoothly")


def make_video(path: Path, *arguments: str, size="640x360", seconds=8) -> bytes:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    subprocess.run(  # noqa: S603 - fixed self-generated media fixture
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={size}:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            str(seconds),
            "-map",
            "0:v",
            "-map",
            "1:a",
            *arguments,
            "-g",
            "24",
            str(path),
        ],
        check=True,
        timeout=60,
    )
    return path.read_bytes()


@contextmanager
def range_server(payload: bytes):
    """Large ranges sent through the test driver would compete with a slowed page."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):
            pass

        def do_GET(self):
            match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
            start = int(match[1]) if match else 0
            end = int(match[2]) if match and match[2] else len(payload) - 1
            body = payload[start : end + 1]
            self.send_response(206 if match else 200)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", "video/x-matroska")
            self.send_header("Content-Length", str(len(body)))
            if match:
                last = start + len(body) - 1
                self.send_header(
                    "Content-Range", f"bytes {start}-{last}/{len(payload)}"
                )
            self.end_headers()
            if self.command == "GET":
                try:
                    self.wfile.write(body)
                except OSError:
                    self.close_connection = True

        do_HEAD = do_GET

    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            """A seek closes its old connection, which is not a failure."""

    media = Server(("127.0.0.1", 0), Handler)
    media.daemon_threads = True
    threading.Thread(target=media.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{media.server_address[1]}/media"
    finally:
        media.shutdown()
        media.server_close()


def open_video(page, server, payload: bytes, seconds: int, media_url=None):
    if media_url:
        page.route("**/file?*", lambda route: route.continue_(url=media_url))
    else:
        serve_media(page, payload)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    page.wait_for_function(
        "end => document.querySelector('movi-player')?.duration > end",
        arg=seconds - 1,
    )
    return page.locator("movi-player")


def playback_report(page, player) -> str:
    player.hover()
    player.locator(".movi-settings-btn").click()
    player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    report = page.get_by_role("textbox", name="Playback Diagnostics").input_value()
    page.keyboard.press("Escape")
    return report


def test_slow_device_skips_then_pauses_then_says_so(server, desktop, tmp_path):
    context, page = desktop
    payload = make_video(
        tmp_path / "heavy.mkv",
        *("-c:v", "libx264", "-preset", "ultrafast", "-b:v", "5M", "-c:a", "eac3"),
        size="1920x1080",
        seconds=60,
    )
    with range_server(payload) as media_url:
        player = open_video(page, server, payload, 60, media_url)
        player.evaluate(
            """el => {
                const core = el.player;
                window.steps = [];
                const resync = core.resyncVideoToAudio;
                core.resyncVideoToAudio = function (reason) {
                    const result = resync.call(this, reason);
                    // A joint pause starts in the same task as the jump.
                    queueMicrotask(() => window.steps.push(core.getState()));
                    return result;
                };
            }"""
        )
        player.locator("button.movi-play-pause").click()
        page.wait_for_function(
            "() => document.querySelector('movi-player').currentTime > 1"
        )
        slow = context.new_cdp_session(page)
        notice = page.locator(".advanced-notice", has_text=SMOOTH_MESSAGE)
        # Slow the page down only until its picture falls behind. A fixed rate leaves
        # a slow machine waiting for pictures for minutes, between two corrections.
        steps = 0
        for rate in (2, 3, 4, 5):
            slow.send("Emulation.setCPUThrottlingRate", {"rate": rate})
            quiet_since = time.monotonic()
            while time.monotonic() - quiet_since < 6 and not notice.is_visible():
                page.wait_for_timeout(250)
                if (seen := page.evaluate("window.steps.length")) > steps:
                    steps, quiet_since = seen, time.monotonic()
        expect(notice).to_be_visible(timeout=40000)
        slow.send("Emulation.setCPUThrottlingRate", {"rate": 1})
        assert page.evaluate("window.steps") == ["playing", "buffering"]
        expect(notice.get_by_role("link", name="Download Original")).to_be_visible()

        # Playback stays available after TGDrive stops correcting it.
        page.wait_for_function(
            "start => document.querySelector('movi-player').currentTime > start + 1",
            arg=player.evaluate("el => el.currentTime"),
            timeout=20000,
        )
        notice.get_by_role("button", name="Dismiss playback notice").click()
        expect(notice).to_have_count(0)
        report = playback_report(page, player)
        assert "1 skipped ahead, 1 paused together, then stopped" in report
        assert "Picture behind sound: " in report


@pytest.mark.parametrize("second_track", [False, True])
def test_unplayable_audio_keeps_the_picture_and_names_the_codec(
    server, desktop, tmp_path, second_track
):
    _, page = desktop
    tracks = ("-c:a", "tta")
    if second_track:
        tracks = ("-map", "1:a", "-c:a:0", "tta", "-c:a:1", "aac")
        tracks += ("-metadata:s:a:1", "title=Stereo mix")
    payload = make_video(
        tmp_path / "silent.mkv",
        *("-c:v", "libx264", "-preset", "ultrafast", "-strict", "-2"),
        *tracks,
        seconds=12,
    )
    player = open_video(page, server, payload, 12)
    notice = page.locator(
        ".advanced-notice", has_text=re.compile("TTA audio can.t be played")
    )
    expect(notice).to_be_visible()
    expect(notice.get_by_role("link", name="Download Original")).to_be_visible()
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        """() => document.querySelector('movi-player').player.videoRenderer
            .getLastPresentedTime() > 1.5"""
    )
    expect(page.locator(".advanced-state")).to_have_count(0)
    if not second_track:
        expect(notice.get_by_role("button", name="Use")).to_have_count(0)
        report = playback_report(page, player)
        assert "Audio codec: tta (cannot be played here)" in report
        return

    notice.get_by_role("button", name="Use Stereo mix", exact=True).click()
    expect(notice).to_have_count(0)
    # Sound and picture continue together from the same place.
    page.wait_for_function(
        """() => {
            const core = document.querySelector('movi-player').player;
            const sound = core.audioRenderer.getAudioClock();
            return core.getState() === 'playing' && sound > 2.5 &&
                Math.abs(sound - core.videoRenderer.currentTime) < 0.25;
        }"""
    )


@pytest.mark.parametrize("depth", ["yuv420p", "yuv420p10le"])
def test_hevc_plays_in_software_and_warns_from_1080p(server, desktop, tmp_path, depth):
    _, page = desktop
    payload = make_video(
        tmp_path / "hevc.mkv",
        *("-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none"),
        *("-pix_fmt", depth, "-c:a", "aac"),
        size="1920x1080",
        seconds=6,
    )
    player = open_video(page, server, payload, 6)
    if not player.evaluate("el => el.player.isSoftwareDecoding()"):
        pytest.skip("This browser decodes HEVC in hardware.")
    expect(page.locator(".advanced-notice", has_text=SMOOTH_MESSAGE)).to_be_visible()
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        """() => document.querySelector('movi-player').player.videoRenderer
            .getLastPresentedTime() > 0.4""",
        timeout=20000,
    )
    report = playback_report(page, player)
    assert "Video codec: hevc" in report
    assert "Video decoding: Software" in report

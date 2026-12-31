"""Integrated chapters and truthful decoded-readiness regression coverage."""

from __future__ import annotations

import base64
import hashlib
import re
import shutil
import struct
import subprocess
from pathlib import Path
from statistics import median
from typing import Any
from urllib.parse import urlencode, urlsplit

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    ROOT,
    Server,
    expect,
    login,
    serve_media,
)
from tests.support.browser_fixtures import browser as browser
from tests.support.browser_fixtures import desktop as desktop
from tests.support.browser_fixtures import server as server
from tests.support.browser_helpers import (
    assert_readable,
    available_processors,
    skip_if_sound_is_late,
    start_sound_clock,
    wait_for_opening_picture,
)

pytestmark = pytest.mark.e2e


# Opening shows a picture from the middle of the clip, so a late picture alone does
# not prove playback. It must also be close to the current playback position.
PICTURE_IS_PLAYING = """(element => {
    const time = element.currentTime;
    const picture = element.player.videoRenderer.getLastPresentedTime();
    return element.player.getState() === "playing" && time > 0.25 &&
        Math.abs(time - picture) < 0.5;
})"""


@pytest.mark.parametrize("clipboard", ["allowed", "blocked"])
def test_playback_diagnostics_copy_or_select_without_file_identity(
    server, desktop, clipboard
):
    _, page = desktop
    page.set_viewport_size(
        {"width": 390 if clipboard == "blocked" else 1536, "height": 844}
    )
    page.add_init_script(
        "window.blockDiagnosticsClipboard = "
        + ("true" if clipboard == "blocked" else "false")
    )
    page.add_init_script("""(() => {
      Object.defineProperty(navigator, "clipboard", {value: {
        writeText: text => {
          if (window.blockDiagnosticsClipboard) {
            return Promise.reject(new DOMException("Denied", "NotAllowedError"));
          }
          window.copiedDiagnostics = text;
          return Promise.resolve();
        }
      }});
    })()""")
    serve_media(page, (ROOT / "tests/fixtures/multitrack.mkv").read_bytes())
    held = []
    opening_blocked = True

    def hold_opening(route):
        if opening_blocked:
            held.append(route)
        else:
            route.fallback()

    page.route("**/file?*", hold_opening)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    with page.expect_request("**/file?*"):
        page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    expect(page.get_by_text("Opening video…", exact=True)).to_be_visible()
    assert held
    opening_blocked = False
    for route in held:
        route.fallback()

    player = page.locator("movi-player")
    page.wait_for_function("() => document.querySelector('movi-player')?.duration > 0")
    player.locator(".movi-settings-btn").click()
    action = player.get_by_role("button", name="Playback Diagnostics", exact=True)
    action.press("Enter")
    dialog = page.get_by_role("dialog", name="Playback Diagnostics", exact=True)
    field = dialog.get_by_role("textbox", name="Playback Diagnostics", exact=True)
    expect(field).to_be_focused()
    report = field.input_value()
    assert field.evaluate("node => node.selectionEnd - node.selectionStart") == len(
        report
    )
    expect(dialog.get_by_role("link", name="Report Playback Issue")).to_have_attribute(
        "href", "https://github.com/TechShreyash/TGDrive/issues/new"
    )
    dialog.get_by_role("button", name="Copy Report", exact=True).click()
    if clipboard == "blocked":
        expect(dialog.get_by_role("status")).to_contain_text(
            "Clipboard access is unavailable"
        )
        # The dialog opens inside the video preview, which is dark in every theme.
        assert_readable(dialog.get_by_role("heading", name="Playback Diagnostics"))
        assert_readable(dialog.get_by_role("status"))
        page.screenshot(path=ARTIFACTS / "playback-diagnostics-fallback.png")
        field.press("Escape")
        expect(dialog).to_have_count(0)
        expect(player).to_be_visible()
    else:
        expect(
            page.get_by_text("Playback diagnostics copied.", exact=True)
        ).to_be_visible()
        assert report == page.evaluate("window.copiedDiagnostics")
    for label in (
        "Build",
        "Mode",
        "Player state",
        "Player message",
        "Container",
        "Video codec",
        "Position",
        "Rate",
        "Buffered time ranges",
    ):
        assert label + ":" in report
    assert re.search(r"Build: [\d.]+ \([A-Za-z0-9_-]+\)", report)
    assert "Matroska" in report
    assert re.search(r"^Player setup: [0-9.]+ s$", report, re.MULTILINE)
    opening = re.search(
        r"^Media opening and preparation: ([0-9.]+) s$", report, re.MULTILINE
    )
    assert opening and float(opening[1]) > 0
    assert "multitrack.mkv" not in report and server.url not in report
    assert "auth=" not in report and "path=" not in report


def test_playback_report_from_a_share_link_leaves_out_private_details(
    server: Server, desktop: tuple[Any, Any], browser: Any
) -> None:
    _, owner = desktop
    login(owner, server.url)
    folder = server.control()["seed"]["preview_folder"]
    share = owner.request.post(server.url + "/api/v1/shares", data={"path": folder})
    assert share.ok, share.text()
    auth = share.json()["auth"]
    folder_id = folder.rsplit("/", 1)[-1]
    with browser.new_context() as guest:
        page = guest.new_page()
        page.goto(
            server.url + "/?" + urlencode({"path": "/share_" + folder_id, "auth": auth})
        )
        page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
        page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
        player = page.locator("movi-player")
        # A player that is still opening takes a failure back once it is ready.
        expect(page.locator(".advanced-video")).to_have_attribute(
            "data-phase", "ready", timeout=30000
        )
        # The report also carries the last failure, so make the player report one.
        player.evaluate("el => el.dispatchEvent(new Event('error'))")
        expect(page.get_by_role("alert")).to_contain_text("The video could not play")
        # The healthy player soon goes on, so its message is no place to click.
        player.locator(".movi-settings-btn").click()
        player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
        dialog = page.get_by_role("dialog", name="Playback Diagnostics", exact=True)
        report = dialog.get_by_role(
            "textbox", name="Playback Diagnostics"
        ).input_value()
        assert ": The video could not play" in report
        for private in (
            "multitrack",
            server.url,
            urlsplit(server.url).netloc,
            auth,
            folder_id,
            "auth=",
            "path=",
        ):
            assert private not in report


@pytest.mark.parametrize("action", ["continue", "retry"])
def test_playback_diagnostics_retains_or_resets_startup_after_interruption(
    server, desktop, action
):
    _, page = desktop
    serve_media(page, (ROOT / "tests/fixtures/multitrack.mkv").read_bytes())
    held = []
    opening_blocked = True

    def hold_opening(route):
        if opening_blocked:
            held.append(route)
        else:
            route.fallback()

    page.route("**/file?*", hold_opening)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    with page.expect_request("**/file?*"):
        page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    expect(page.get_by_text("Opening video…", exact=True)).to_be_visible()
    assert held

    player = page.locator("movi-player")
    dialog = page.get_by_role("dialog", name="Playback Diagnostics", exact=True)
    field = dialog.get_by_role("textbox", name="Playback Diagnostics")
    player.locator(".movi-settings-btn").click()
    player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    assert re.search(
        r"Media opening and preparation: [0-9.]+ s \(in progress\)",
        field.input_value(),
    )
    dialog.get_by_role("button", name="Close Dialog").click()

    player.evaluate("el => el.dispatchEvent(new Event('error'))")
    expect(page.get_by_role("alert")).to_contain_text("The video could not play")
    page.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    report = field.input_value()
    interrupted = re.search(
        r"Media opening and preparation: ([0-9.]+) s \(interrupted\)", report
    )
    assert interrupted
    assert "Problem during startup: The video could not play." in report
    dialog.get_by_role("button", name="Close Dialog").click()

    opening_blocked = False
    if action == "retry":
        page.get_by_role("button", name="Try again", exact=True).click()
    else:
        for route in held:
            route.fallback()

    page.wait_for_function("() => document.querySelector('movi-player')?.duration > 0")
    expect(page.get_by_role("alert")).to_have_count(0)
    player.locator(".movi-settings-btn").click()
    player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    report = field.input_value()
    completed = re.search(
        r"^Media opening and preparation: ([0-9.]+) s$", report, re.MULTILINE
    )
    assert completed
    if action == "retry":
        assert "Problem during startup:" not in report
    else:
        assert "Problem during startup: The video could not play." in report
        assert float(completed[1]) > float(interrupted[1])


def test_buffering_keeps_render_delay_seen_before_the_player_holds(server, desktop):
    _, page = desktop
    serve_media(page, (ROOT / "tests/fixtures/multitrack.mkv").read_bytes())
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function(
        """() => document.querySelector('movi-player')?.player?.getSource()
            ?.isFullyCached()"""
    )
    wait_for_opening_picture(page)
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        f"() => {PICTURE_IS_PLAYING}(document.querySelector('movi-player'))"
    )
    player.evaluate("""el => {
        const core = el.player;
        const renderer = core.videoRenderer;
        const getHealth = core.getRenderHealth.bind(core);
        let deadlineMissedAt = performance.now();
        core.getRenderHealth = () => ({
            ...getHealth(), presentationDeadlineMissedAtMs: deadlineMissedAt,
        });
        core.deliveryStarved = () => false;
        renderer.stopPresentationLoop();
        const stopPresentation = renderer.stopPresentationLoop.bind(renderer);
        renderer.stopPresentationLoop = () => {
            deadlineMissedAt = undefined;
            stopPresentation();
        };
        renderer.startPresentationLoop = () => {};
        el.dispatchEvent(new Event('waiting'));
    }""")
    expect(
        page.get_by_text("This browser is taking longer to display video frames.")
    ).to_be_visible()
    assert (
        player.evaluate(
            "el => el.player.getRenderHealth().presentationDeadlineMissedAtMs"
        )
        is None
    )
    player.locator(".movi-settings-btn").click()
    player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    report = page.get_by_role("textbox", name="Playback Diagnostics").input_value()
    assert "Browser rendering delay at wait start: Observed" in report


def _play_to_middle(page: Any, name: str) -> dict[str, float]:
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name=name, exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("() => document.querySelector('movi-player')?.duration > 4")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        "() => document.querySelector('movi-player').currentTime > 2.5",
        timeout=10000,
    )
    return player.evaluate("""el => {
        const health = el.player.getRenderHealth();
        return {
            time: el.currentTime,
            frames: health.framesPresented,
            expected: health.sourceFps * el.currentTime,
            frame: el.player.videoRenderer.getLastPresentedTime(),
        };
    }""")


def test_foreground_playback_stays_in_sync_when_animation_callbacks_are_slow(
    server, desktop
):
    context, page = desktop
    page.add_init_script("""(() => {
        window.requestAnimationFrame = callback =>
            window.setTimeout(() => callback(performance.now()), 180);
        window.cancelAnimationFrame = id => window.clearTimeout(id);
    })()""")
    media = (ROOT / "tests/fixtures/multitrack.mkv").read_bytes()
    serve_media(page, media)
    login(page, server.url)
    cadence = _play_to_middle(page, "multitrack.mkv")
    if cadence["frames"] < cadence["expected"] * 0.75 and available_processors() < 4:
        # The same video with normal callbacks tells whether they are the reason.
        page.close()
        normal = context.new_page()
        serve_media(normal, media)
        normal.goto(server.url)
        # Another name, because the first one now resumes where it stopped.
        usual = _play_to_middle(normal, "movtext-subtitles.mp4")
        if usual["frames"] < usual["expected"] * 0.75:
            pytest.skip(
                f"This machine with {available_processors():g} processors draws only "
                f"{usual['frames'] / usual['expected']:.0%} of the pictures normally"
            )
    assert cadence["frames"] >= cadence["expected"] * 0.75, cadence
    assert abs(cadence["time"] - cadence["frame"]) < 0.25, cadence
    player = page.locator("movi-player")
    player.locator("button.movi-play-pause").click()
    expect(player).to_have_js_property("paused", True)


def test_hidden_video_keeps_playing_audio_without_a_picture_wait(server, desktop):
    _, page = desktop
    serve_media(page, (ROOT / "tests/fixtures/multitrack.mkv").read_bytes())
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    wait_for_opening_picture(page)
    player.locator("button.movi-play-pause").click()
    # Hide the page in the same callback that sees playback, so a slow test
    # runner cannot let most of this five-second clip play in between.
    started = page.wait_for_function(f"""() => {{
        const element = document.querySelector("movi-player");
        if (!{PICTURE_IS_PLAYING}(element)) return null;
        Object.defineProperty(document, "visibilityState", {{
            configurable: true, get: () => "hidden",
        }});
        Object.defineProperty(document, "hidden", {{
            configurable: true, get: () => true,
        }});
        document.dispatchEvent(new Event("visibilitychange"));
        return {{time: element.currentTime}};
    }}""").json_value()["time"]
    assert started < 2, "Too little of the clip is left to test hidden playback"
    page.wait_for_function(
        "start => document.querySelector('movi-player').currentTime > start + 2.5",
        arg=started,
    )
    assert page.locator('.advanced-state[data-phase="buffering"]').count() == 0

    hidden_position = page.evaluate("""() => {
        const position = document.querySelector("movi-player").currentTime;
        delete document.visibilityState;
        delete document.hidden;
        document.dispatchEvent(new Event("visibilitychange"));
        return position;
    }""")
    page.wait_for_function(
        """position => document.querySelector('movi-player')?.player?.videoRenderer
            .getLastPresentedTime() >= position""",
        arg=hidden_position,
    )


def test_unsupported_original_has_a_report_and_original_download(server, desktop):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    name = "unsupported-msmpeg4.wmv"
    page.get_by_role("button", name=name, exact=True).dblclick()
    expect(page.get_by_role("alert")).to_contain_text(
        "codec is unsupported on this device",
        timeout=15000,
    )
    page.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    report = page.get_by_role("textbox", name="Playback Diagnostics").input_value()
    assert "Player state: error" in report
    assert "codec is unsupported" in report and name not in report
    page.keyboard.press("Escape")
    with page.expect_download() as result:
        page.locator(".advanced-state").get_by_role(
            "link", name="Download Original", exact=True
        ).click()
    assert (
        Path(result.value.path()).read_bytes()
        == (ROOT / "tests/fixtures" / name).read_bytes()
    )


def test_chapters_belong_to_autohiding_player_controls(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    metadata = tmp_path / "chapters.txt"
    metadata.write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=2000\n"
        "title=Opening\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=2000\nEND=5000\n"
        "title=Second chapter\n"
    )
    output = tmp_path / "chapters.mkv"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg, "The media browser tests require FFmpeg"
    subprocess.run(  # noqa: S603 - fixed self-generated local media
        [
            ffmpeg,
            "-v",
            "error",
            "-i",
            str(ROOT / "tests/fixtures/multitrack.mkv"),
            "-i",
            str(metadata),
            "-map",
            "0",
            "-map_metadata",
            "1",
            "-c",
            "copy",
            str(output),
        ],
        check=True,
    )
    payload = output.read_bytes()

    serve_media(page, payload)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    chapter = player.locator(".movi-chapter-pill")
    expect(chapter).to_be_visible(timeout=30000)
    assert chapter.evaluate("el=>!!el.closest('.movi-controls-bar')")
    expect(page.locator("details.advanced-chapters")).to_have_count(0)
    expect(player.locator(".advanced-chapters")).to_have_count(0)
    player.evaluate("""element => {
      element.__previewFrameReads = 0;
      element.player.getPreviewFrame = async () => {
        element.__previewFrameReads++;
        return null;
      };
    }""")
    chapter.click()
    panel = player.get_by_role("region", name="Chapters", exact=True)
    expect(panel).to_be_visible()
    expect(panel.locator(".movi-timeline-noframe")).to_have_count(2)
    expect(panel.locator("img")).to_have_count(0)
    expect(
        panel.get_by_role("button", name="Second chapter 0:02", exact=True)
    ).to_be_visible()
    page.screenshot(path=ARTIFACTS / "chapters-integrated-desktop.png", full_page=False)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    expect(panel).to_be_visible()
    page.screenshot(path=ARTIFACTS / "chapters-integrated-mobile.png", full_page=False)
    assert player.evaluate("element => element.__previewFrameReads") == 0
    panel.get_by_role("button", name="Second chapter 0:02", exact=True).click()
    expect(panel).to_be_visible()
    page.wait_for_function(
        "()=>document.querySelector('movi-player')?.currentTime>=1.9"
    )
    panel.locator(".movi-timeline-close").click()
    expect(panel).not_to_be_visible()
    page.set_viewport_size({"width": 1440, "height": 960})
    player.hover()
    player.locator("button.movi-play-pause").click()
    page.mouse.move(0, 0)
    page.wait_for_function("""() => document.querySelector('movi-player')?.shadowRoot
      .querySelector('.movi-controls-container')?.classList.contains('movi-controls-hidden')""")
    assert chapter.evaluate("el=>!!el.closest('.movi-controls-hidden')")


@pytest.mark.parametrize("output_latency", [0.0, 0.5])
def test_seek_waits_for_delayed_decoded_audio_without_fake_buffer_percentage(
    server: Server, desktop: tuple[Any, Any], output_latency: float
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        "()=>document.querySelector('movi-player')?.currentTime>0.25"
    )
    player.evaluate(
        """(el,latency)=>{
      // Hold real software-decoded PCM until the test checks the waiting state.
      const renderer=el.player.audioRenderer, render=renderer.renderPCM.bind(renderer);
      if(latency)renderer.expectedStartLead=()=>latency;
      let holding=true, pending=[];
      renderer.renderPCM=frame=>holding
        ?pending.push({...frame,planes:frame.planes.map(plane=>plane.slice())})
        :render(frame);
      window.delayedAudio={samples:[],events:[]};
      window.delayedAudio.timer=setInterval(()=>window.delayedAudio.samples.push({
        time:el.currentTime,audio:renderer.getBufferedDuration(),
        state:el.player.getState(),frames:el.player.videoRenderer.getQueueSize()
      }),50);
      el.addEventListener('seeking',()=>window.delayedAudio.events.push('seeking'));
      window.delayedAudio.release=()=>{
        holding=false;for(const frame of pending)render(frame);pending=[];
      };
      el.currentTime=2;
    }""",
        output_latency,
    )
    status = page.locator(".advanced-state")
    # The message waits a moment by design, and a busy machine adds to that.
    expect(status).to_be_visible(timeout=5000)
    page.wait_for_function(
        """() => window.delayedAudio.samples.filter(
            sample => sample.audio === 0 && sample.frames > 0
        ).length >= 10"""
    )
    expect(status).not_to_contain_text("% buffered")
    expect(status).not_to_contain_text("s ahead")
    indicator = status.get_by_role("progressbar", name="Loading video")
    expect(indicator).to_be_visible()
    assert indicator.get_attribute("value") is None
    # Actual HTTP delivery remains distinct from the deliberately held audio.
    expect(status).to_contain_text("received")
    assert status.bounding_box()["height"] < 120
    expect(status.locator("p")).to_have_count(0)
    assert player.evaluate("el=>el.player.getSource().getNetworkStats().totalBytes>0")
    expect(status).to_contain_text("Loading this part…")
    # Wait feedback never intercepts the controls or offers an early reload.
    expect(status.get_by_role("button", name="Try again")).to_have_count(0)
    page.screenshot(path=ARTIFACTS / "seek-waiting-for-real-audio.png", full_page=False)
    page.evaluate("window.delayedAudio.release()")
    page.wait_for_function(
        "()=>document.querySelector('movi-player')?.currentTime>2.15"
    )
    expect(status).to_have_count(0)
    result = page.evaluate(
        "clearInterval(window.delayedAudio.timer);window.delayedAudio"
    )
    blocked = [
        sample
        for sample in result["samples"]
        if sample["audio"] == 0 and sample["frames"] > 0
    ]
    assert len(blocked) >= 10
    assert all(abs(sample["time"] - 2) < 0.05 for sample in blocked)
    assert result["events"] == ["seeking"], (
        "Audio refill must not re-seek to the old target"
    )
    player.hover()
    player.locator(".movi-settings-btn").click()
    player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
    report = page.get_by_role("textbox", name="Playback Diagnostics").input_value()
    assert "Last playback wait: Seeking ended after " in report
    assert "Wait started at: 2.00 s" in report


@pytest.mark.parametrize("mode", ["video-only", "muted", "audio-off", "dropping-audio"])
def test_seek_audio_exceptions_do_not_deadlock(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path, mode: str
) -> None:
    _, page = desktop
    if mode == "video-only":
        ffmpeg = shutil.which("ffmpeg")
        assert ffmpeg
        output = tmp_path / "video-only.mkv"
        subprocess.run(  # noqa: S603 - self-generated local fixture
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                str(ROOT / "tests/fixtures/multitrack.mkv"),
                "-map",
                "0:v:0",
                "-c",
                "copy",
                "-an",
                str(output),
            ],
            check=True,
        )
        serve_media(page, output.read_bytes())
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        "()=>document.querySelector('movi-player')?.currentTime>0.25"
    )
    player.evaluate(
        """(el,mode)=>{
      el.player.audioRenderer.expectedStartLead=()=>0.5;
      if(mode==='muted'||mode==='dropping-audio')el.muted=true;
      if(mode==='audio-off')el.player.disableAudio=true;
      if(mode==='dropping-audio')el.player.audioRenderer.isDroppingAudio=()=>true;
      window.exceptionSeeks=0;el.addEventListener('seeking',()=>window.exceptionSeeks++);
      el.currentTime=2;
    }""",
        mode,
    )
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>2.2")
    expect(page.locator(".advanced-state")).to_have_count(0)
    assert page.evaluate("window.exceptionSeeks") == 1


@pytest.mark.parametrize("early_wait", [False, True], ids=["watchdog", "waiting-event"])
def test_frozen_picture_holds_audio_and_recovers_on_real_frames(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path, early_wait: bool
) -> None:
    _, page = desktop
    media = tmp_path / "frozen.mkv"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    # Once a file is decoded to its end, a missing picture means that only sound is
    # left. So the video must be too long for that during this test.
    subprocess.run(  # noqa: S603 - fixed self-generated local media
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "120",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "24",
            "-c:a",
            "eac3",
            str(media),
        ],
        check=True,
        timeout=60,
    )
    serve_media(page, media.read_bytes())
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        """() => {
            const el = document.querySelector('movi-player');
            return el?.currentTime > 0.3 && el.player.videoRenderer.getQueueSize() > 0;
        }""",
        timeout=20000,
    )
    # A wait of the start must not count as the wait for the frozen picture.
    status = page.locator(".advanced-state")
    expect(status).to_have_count(0)
    player.evaluate(
        """(el, earlyWait)=>{
      // Withhold decoded pictures without intercepting the engine's refill recovery.
      const renderer=el.player.videoRenderer;
      // Keep one decoded picture pending for the early event. An empty renderer
      // after a full file read can legitimately be treated as an audio-only tail.
      if(earlyWait)renderer.stopPresentationLoop();
      const frames=renderer.frameQueue.splice(earlyWait ? 1 : 0);
      const queueFrame=renderer.queueFrame.bind(renderer);
      renderer.queueFrame=frame=>frames.push(frame);
      window.releaseVideoFrames=()=>{
        renderer.queueFrame=queueFrame;
        for(const frame of frames.splice(0))queueFrame(frame);
      };
      // Movi's quality totals include dropped frames and can reset on refill.
      window.presentedSinceFreeze=0;
      const presented=()=>{
        window.presentedSinceFreeze++;
        el.requestVideoFrameCallback(presented);
      };
      el.requestVideoFrameCallback(presented);
      if(earlyWait)el.dispatchEvent(new Event('waiting'));
    }""",
        early_wait,
    )
    expect(status).to_be_visible(timeout=6000)
    expect(status).to_contain_text("received")
    assert status.bounding_box()["height"] < 120
    expect(status.locator("p")).to_have_count(0)
    expect(status).not_to_contain_text("%")
    assert page.evaluate("window.presentedSinceFreeze") == 0
    playback_clocks = """el=>({
        state: el.player.getState(),
        time: el.currentTime,
        audioTime: el.player.audioRenderer.audioContext.currentTime,
        audioState: el.player.audioRenderer.audioContext.state
    })"""
    # If Movi briefly exited an earlier refill into "playing", AdvancedVideo
    # intentionally waits 700 ms for a frame before holding again (holding
    # immediately would deadlock refill recovery).
    page.wait_for_function(
        "() => document.querySelector('movi-player')?.player?.getState() "
        "=== 'buffering'",
        timeout=3000,
    )
    held = player.evaluate(playback_clocks)
    assert held["state"] == "buffering"
    page.wait_for_timeout(300)
    after_hold = player.evaluate(playback_clocks)
    assert after_hold["audioState"] == "suspended"
    assert player.evaluate("el=>!el.paused"), "Buffering must preserve play intent"
    assert abs(after_hold["time"] - held["time"]) < 0.1
    assert abs(after_hold["audioTime"] - held["audioTime"]) < 0.1
    expect(page.locator(".advanced-player-host")).to_have_attribute("aria-busy", "true")
    assert page.evaluate("window.presentedSinceFreeze") == 0
    # The existing refill path must restart presentation and sound together.
    page.evaluate("window.releaseVideoFrames()")
    expect(status).to_have_count(0, timeout=5000)
    assert page.evaluate("window.presentedSinceFreeze") > 0
    assert player.evaluate(playback_clocks)["audioState"] == "running"
    expect(page.locator(".advanced-player-host")).to_have_attribute(
        "aria-busy", "false"
    )


def test_sparse_video_frames_do_not_stall_playback(server, desktop, tmp_path):
    _, page = desktop
    media = tmp_path / "sparse.mp4"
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
            "testsrc2=size=160x90:rate=1/3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "9",
            "-c:v",
            "libx264",
            "-g",
            "1",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(media),
        ],
        check=True,
    )
    serve_media(page, media.read_bytes(), "video/mp4")
    login(page, server.url)
    poster = page.evaluate(
        "()=>document.createElement('canvas').toDataURL('image/jpeg').split(',')[1]"
    )
    page.route(
        "**/api/v1/poster?*",
        lambda route: route.fulfill(
            body=base64.b64decode(poster), content_type="image/jpeg"
        ),
    )
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>8")
    player.evaluate("""el=>{
        window.sparseVideoStates=[];
        window.sparseVideoBuffering=false;
        el.addEventListener('statechange',event=>{
            if (event.detail === 'playing' || window.sparseVideoStates.length)
                window.sparseVideoStates.push(event.detail);
        });
        new MutationObserver(()=>{
            if (window.sparseVideoStates.length &&
                document.querySelector('.advanced-state[data-phase="buffering"]'))
                window.sparseVideoBuffering=true;
        }).observe(document.body, {
            childList:true,subtree:true,attributeFilter:['data-phase']
        });
    }""")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player').currentTime>1.5")
    expect(page.locator('.advanced-state[data-phase="seeking"]')).to_have_count(
        0, timeout=500
    )
    page.wait_for_function(
        """()=>{const el=document.querySelector('movi-player');
        return el.currentTime>6.2 &&
            el.getVideoPlaybackQuality().totalVideoFrames>=3}""",
        timeout=11000,
    )
    expect(page.locator(".advanced-state")).to_have_count(0)
    assert "seeking" not in player.evaluate("()=>window.sparseVideoStates")
    assert not player.evaluate("()=>window.sparseVideoBuffering")


def test_pitch_preserving_speed_tracks_presented_picture(server, desktop, tmp_path):
    _, page = desktop
    media = tmp_path / "sync-cues.mp4"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    # Six tones align with matching picture flashes at source seconds 1 to 6.
    cue = "gte(t,1)*lt(t,7)*lt(mod(t,1),0.16)"
    subprocess.run(  # noqa: S603 - fixed self-generated local media
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x180:r=30:d=8",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc=exprs='if({cue},0.30*sin(2*PI*997*t),0)':s=48000:d=8",
            "-vf",
            f"drawbox=color=white:t=fill:enable='{cue}'",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(media),
        ],
        check=True,
    )
    serve_media(page, media.read_bytes(), "video/mp4")
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).press("Enter")
    player = page.locator("movi-player")
    page.wait_for_function("() => document.querySelector('movi-player')?.duration > 7")
    player.evaluate("""element => {
        element.playbackRate = 1.5;
        const probe = window.cueProbe = { pictures: [], tones: [], ended: false };
        function frame(time, metadata) {
            probe.pictures.push({ time, mediaTime: metadata.mediaTime });
            if (!probe.ended) element.requestVideoFrameCallback(frame);
        }
        element.requestVideoFrameCallback(frame);
        let samples;
        function sample(time) {
            if (probe.ended) return;
            if (!element.paused) {
                element.player.getAudioLevels(12);
                const analyser = element.player.audioRenderer?._analyser;
                if (analyser) {
                    samples ??= new Float32Array(analyser.fftSize);
                    analyser.getFloatTimeDomainData(samples);
                    const rms = Math.sqrt(samples.reduce(
                        (total, sample) => total + sample ** 2, 0) / samples.length);
                    if (rms > 0.035 && time - (probe.tones.at(-1) ?? -Infinity) > 420)
                        probe.tones.push(time);
                }
            }
            requestAnimationFrame(sample);
        }
        requestAnimationFrame(sample);
        element.addEventListener("ended", () => { probe.ended = true; },
            { once: true });
    }""")
    start_sound_clock(page)
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("() => window.cueProbe.ended", timeout=20000)
    skip_if_sound_is_late(page)
    probe = page.evaluate("() => window.cueProbe")
    assert len(probe["tones"]) == 6
    errors = []
    for cue_time, tone_time in enumerate(probe["tones"], start=1):
        presented = min(
            probe["pictures"], key=lambda picture: abs(picture["time"] - tone_time)
        )
        errors.append(abs(presented["mediaTime"] - cue_time))
    assert median(errors) < 0.08, errors


@pytest.mark.parametrize("playing", [False, True])
def test_hevc_capability_never_replaces_the_custom_player(
    server: Server, desktop: tuple[Any, Any], playing: bool
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    if playing:
        player.locator("button.movi-play-pause").click()
        page.wait_for_function(
            "()=>document.querySelector('movi-player').currentTime>0.25"
        )
    player.evaluate("""el=>{
      window.originalCustomPlayer=el;
      HTMLMediaElement.prototype.canPlayType=()=>"probably";
      el.player.getMediaInfo=()=>({formatName:'mov,mp4',tracks:[{
        type:'video',codecString:'hvc1.1.6.L150.b0'
      }]});
      el.dispatchEvent(new Event('canplay'));
      el.dispatchEvent(new Event('progress'));
    }""")
    # Exercise observer ticks as well as readiness; native support cannot opt out
    # of the custom demux/decoder/render pipeline or replace its feature state.
    page.wait_for_timeout(1500)
    assert player.evaluate("el=>el===window.originalCustomPlayer&&el.engine==='wasm'")
    assert player.evaluate("el=>el.paused") is not playing
    expect(player.locator("button.movi-play-pause")).to_have_count(1)


def test_http_window_is_sized_before_loading_and_keeps_received_bytes(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    page.add_init_script("Object.defineProperty(navigator,'deviceMemory',{get:()=>8})")
    original = (ROOT / "tests/fixtures/movtext-subtitles.mp4").read_bytes()
    padding = 40 * 1024**2 - len(original)
    payload = original + struct.pack(">I4s", padding, b"free") + bytes(padding - 8)
    serve_media(page, payload, "video/mp4")
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>5")
    page.wait_for_function("""()=>{
      const s=document.querySelector('movi-player')?.player?.getSource();
      return s?.bufferSize===40*1024**2 && s.isFullyCached();
    }""")
    result = page.locator("movi-player").evaluate("""async el=>{
      const s=el.player.getSource(),bytes=s.dataView||s.fallbackBuffer;
      const hash=await crypto.subtle.digest('SHA-256',bytes.slice(0,s.getKnownSize()));
      return {size:s.bufferSize,start:s.getBufferedStart(),
        head:Array.from(bytes.slice(0,64)),
        digest:Array.from(new Uint8Array(hash),
          b=>b.toString(16).padStart(2,'0')).join('')
      }
    }""")
    assert result["size"] == len(payload)
    assert result["start"] == 0
    assert result["head"] == list(payload[:64])
    assert result["digest"] == hashlib.sha256(payload).hexdigest()


def test_time_buffer_survives_network_loss_and_ten_second_skips(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    media = tmp_path / "long-video.mp4"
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
            "testsrc2=size=640x360:rate=24",
            "-t",
            "180",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "18",
            "-g",
            "48",
            "-movflags",
            "+faststart",
            str(media),
        ],
        check=True,
    )
    payload = media.read_bytes()
    serve_media(page, payload, "video/mp4")
    login(page, server.url)
    # Isolate playback read-ahead from the separate representative-poster seek.
    poster = page.evaluate(
        "()=>document.createElement('canvas').toDataURL('image/jpeg').split(',')[1]"
    )
    page.route(
        "**/api/v1/poster?*",
        lambda route: route.fulfill(
            body=base64.b64decode(poster), content_type="image/jpeg"
        ),
    )
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function(
        "()=>document.querySelector('movi-player')?.duration>170", timeout=30000
    )
    assert player.get_attribute("postertime") is None
    player.locator("button.movi-play-pause").click()
    page.wait_for_function(
        """()=>{
      const p=document.querySelector('movi-player')?.player,s=p?.getSource();
      return s?.playbackPrefetchHeld && p.getBufferEndTime()>65;
    }""",
        timeout=30000,
    )
    coverage = player.evaluate("""el=>({
      time:el.currentTime,end:el.player.getBufferEndTime(),
      queued:el.player.videoRenderer.getQueueSize(),
      bytes:el.player.getSource().getNetworkStats().totalBytes,
      goal:el.player.getSource().playbackAheadBytes
    })""")
    assert coverage["end"] - coverage["time"] > 60
    assert coverage["queued"] < 150  # Source buffering must not decode 90s of frames.
    assert coverage["bytes"] < len(payload)
    failed_requests: list[str] = []

    def offline(route: Any) -> None:
        failed_requests.append(route.request.url)
        route.abort("internetdisconnected")

    page.route("**/file?*", offline)
    # Two forward skips use the prefetched compressed bytes during an outage.
    player.evaluate("el=>{el.currentTime=10}")
    page.wait_for_function("()=>document.querySelector('movi-player').currentTime>10.2")
    player.evaluate("el=>{el.currentTime=20}")
    page.wait_for_function("()=>document.querySelector('movi-player').currentTime>20.2")
    assert failed_requests == []
    expect(page.get_by_role("alert")).to_have_count(0)

    # Reconnect and seek beyond the retained window. The renderer must paint
    # the new position and keep playing without waiting for the old range.
    page.unroute("**/file?*", offline)
    assert player.evaluate("el => el.player.getBufferEndTime()") < 150
    player.evaluate("el => { el.currentTime = 155; }")
    page.wait_for_function(
        """() => {
            const el = document.querySelector('movi-player');
            return !el.paused && el.player.videoRenderer.getLastPresentedTime() > 155.5;
        }""",
        timeout=15000,
    )


def test_video_only_backpressure_does_not_search_ahead_for_nonexistent_audio(
    server: Server, desktop: tuple[Any, Any], tmp_path: Path
) -> None:
    _, page = desktop
    media = tmp_path / "video-only.mkv"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    subprocess.run(  # noqa: S603 - fixed self-generated media fixture
        [
            ffmpeg,
            "-v",
            "error",
            "-i",
            str(ROOT / "tests/fixtures/multitrack.mkv"),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-an",
            str(media),
        ],
        check=True,
        timeout=30,
    )
    serve_media(page, media.read_bytes())
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player').currentTime>0.25")
    player.evaluate("""el=>{
      const p=el.player,d=p.videoDecoder,r=p.videoRenderer,m=p.demuxer;
      if(p.trackManager.getActiveAudioTrack())throw Error('Fixture must be video-only');
      const read=m.readPacket.bind(m),size=r.getQueueSize.bind(r);
      window.pressuredReads=0;
      const eof=p.eofReached,stash=p._videoAheadStash,bytes=p._videoAheadStashBytes;
      const pending=p.pendingPrebufferPackets;
      p.eofReached=false;p._videoAheadStash=[];p._videoAheadStashBytes=0;
      p.pendingPrebufferPackets=[];
      m.readPacket=async()=>{window.pressuredReads++;return {
        streamIndex:p.trackManager.getActiveVideoTrack().id,
        timestamp:el.currentTime+5,dts:el.currentTime+5,duration:1/30,
        data:new Uint8Array([0]),keyframe:false,isIdr:false
      }};
      Object.defineProperty(d,'queueSize',{configurable:true,get:()=>160});
      r.getQueueSize=()=>100;
      window.releasePressure=()=>{
        delete d.queueSize;r.getQueueSize=size;m.readPacket=read;
        p.eofReached=eof;p._videoAheadStash=stash;p._videoAheadStashBytes=bytes;
        p.pendingPrebufferPackets=pending};
    }""")
    page.wait_for_timeout(500)
    assert page.evaluate("window.pressuredReads") <= 1
    player.evaluate("()=>window.releasePressure()")
    page.wait_for_function("()=>document.querySelector('movi-player').currentTime>0.9")


@pytest.mark.parametrize("failure", ["reconnecting", "error"])
def test_playback_recovers_without_a_stale_error_panel(
    server: Server, desktop: tuple[Any, Any], failure: str
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.evaluate(
        """(el,failure)=>{
          if(failure==='reconnecting')el.dispatchEvent(new CustomEvent('errordisplay',{
            detail:{title:'Reconnecting…',message:'Retrying automatically…'}
          }));
          else el.dispatchEvent(new Event('error'));
        }""",
        failure,
    )
    if failure == "error":
        expect(page.get_by_role("alert")).to_contain_text("The video could not play")
    else:
        expect(page.get_by_role("alert")).to_have_count(0)
    # Genuine playback events/frames clear a temporary failure automatically.
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>0.3")
    expect(page.get_by_role("alert")).to_have_count(0)
    expect(page.locator(".advanced-state")).to_have_count(0)


def test_try_again_restores_position_without_starting_a_paused_video(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.evaluate("el=>{window.originalPlayer=el;el.currentTime=1.5}")
    page.wait_for_function(
        "()=>Math.abs(document.querySelector('movi-player').currentTime-1.5)<0.1"
        "&&!document.querySelector('movi-player').seeking"
    )
    player.evaluate("el=>el.dispatchEvent(new Event('error'))")
    page.get_by_role("button", name="Try again", exact=True).click()
    page.wait_for_function(
        "()=>{const el=document.querySelector('movi-player');"
        "return el&&el!==window.originalPlayer&&el.duration>4"
        "&&Math.abs(el.currentTime-1.5)<0.1&&!el.seeking}"
    )
    assert player.evaluate("el=>el.paused") is True
    expect(page.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("network", ["growing", "stalled", "unavailable"])
def test_retry_tracks_delivery_stalls_and_bounds_decode_waits(server, desktop, network):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    player = page.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.evaluate("el=>el.pause()")
    wait_for_opening_picture(page)
    expect(page.locator(".advanced-player-host")).to_have_attribute(
        "aria-busy", "false"
    )
    page.clock.install()
    player.evaluate(
        """(el,network)=>{
      const core=el.player, source=core.getSource(), began=performance.now();
      core.pictureRunwaySeconds=()=>0;
      source.getNetworkStats=()=>network==='unavailable'?{}:{
        totalBytes:1000+(network==='growing'?performance.now()-began:0),
        currentSpeed:network==='growing'?1000:0
      };
      el.dispatchEvent(new Event('seeking'));
    }""",
        network,
    )
    page.clock.run_for(17000)
    retry = page.get_by_role("button", name="Try again", exact=True)
    if network == "growing":
        expect(retry).to_have_count(0)
        page.clock.run_for(46000)
    expect(retry).to_be_visible()
    # Another seek gets its own wait even when the phase was already seeking.
    player.evaluate("el=>el.dispatchEvent(new Event('seeking'))")
    page.clock.run_for(1000)
    expect(retry).to_have_count(0)
    player.evaluate("el=>el.dispatchEvent(new Event('error'))")
    expect(retry).to_be_visible()

"""Video preview chrome stays consistent with the real playback state."""

from __future__ import annotations

import base64
import hashlib
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    ROOT,
    Server,
    expect,
    login,
    preview_dialog,
    serve_media,
)
from tests.support.browser_fixtures import browser as browser
from tests.support.browser_fixtures import desktop as desktop
from tests.support.browser_fixtures import server as server
from tests.support.browser_helpers import (
    assert_readable,
    wait_for_opening_picture,
)

pytestmark = pytest.mark.e2e


def _seed_position(
    page: Any, server: Server, item_id: str, position_seconds: float = 1.5
) -> str:
    url = server.url + f"/api/v1/files/{item_id}/progress?kind=video"
    begin = page.request.post(
        server.url + f"/api/v1/files/{item_id}/progress/session?kind=video",
        data={
            "expected_generation": page.request.get(
                server.url + f"/api/v1/files/{item_id}/progress/session?kind=video"
            ).json()["generation"]
        },
    )
    assert begin.ok, begin.text()
    saved = page.request.put(
        url,
        data={
            "session_id": begin.json()["session_id"],
            "sequence": 1,
            "position_seconds": position_seconds,
            "duration_seconds": 5.0,
            "final": True,
        },
    )
    assert saved.ok, saved.text()
    return url


@pytest.mark.parametrize("name", ["movtext-subtitles.mp4", "software-mpeg4.wmv"])
def test_default_player_paints_a_new_picture_during_paused_seek(server, desktop, name):
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.route("**/api/v1/poster?*", lambda route: route.fulfill(status=204))
    page.get_by_role("button", name=name, exact=True).dblclick()
    player = preview_dialog(page).locator("movi-player")
    expect(player).to_have_attribute("engine", "wasm")
    page.evaluate("""() => {
        window.pausedPicture = () => {
            const player = document.querySelector("movi-player");
            const source = player?.getCanvas();
            if (!source?.width || !source.height || !player.paused || player.seeking)
                return null;
            const sample = document.createElement("canvas");
            sample.width = sample.height = 16;
            const context = sample.getContext("2d");
            context.drawImage(source, 0, 0, 16, 16);
            const pixels = context.getImageData(0, 0, 16, 16).data;
            return pixels.some((value, index) => index % 4 !== 3 && value > 32)
                ? sample.toDataURL() : null;
        };
    }""")
    before = page.wait_for_function(
        "() => window.pausedPicture()", timeout=30000
    ).json_value()
    target = player.evaluate("element => element.duration * 0.75")
    player.evaluate(
        "async (element, time) => { await element.player.seek(time); }", target
    )
    page.wait_for_function(
        """({before, target}) => {
            const player = document.querySelector("movi-player");
            const picture = window.pausedPicture();
            return picture && picture !== before &&
                Math.abs(player.currentTime - target) < 0.15;
        }""",
        arg={"before": before, "target": target},
        timeout=15000,
    )
    assert player.evaluate("element => element.paused")


@pytest.mark.parametrize(
    "width,height,fullscreen", [(1536, 695, False), (390, 844, True)]
)
def test_latest_paused_seek_paints_its_own_frame_and_remains_silent(
    server, desktop, tmp_path, width, height, fullscreen
):
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    media = tmp_path / "marked-frames.mp4"
    subprocess.run(  # noqa: S603 - fixed self-generated local media
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=160x90:r=24:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=green:s=160x90:r=24:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=160x90:r=24:d=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-filter_complex",
            "[0:v][1:v][2:v]concat=n=3:v=1:a=0[marked]",
            "-map",
            "[marked]",
            "-map",
            "3:a",
            "-c:v",
            "libx264",
            "-g",
            "12",
            "-c:a",
            "aac",
            "-shortest",
            "-movflags",
            "faststart",
            str(media),
        ],
        check=True,
        timeout=30,
    )
    serve_media(page, media.read_bytes(), "video/mp4")
    page.route("**/api/v1/poster?*", lambda route: route.fulfill(status=204))
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    player = preview_dialog(page).locator("movi-player")
    page.wait_for_function("""() => {
        const el = document.querySelector("movi-player");
        return el?.duration > 2.9 && el.getCanvas()?.width && el.paused && !el.seeking;
    }""")
    if fullscreen:
        preview_dialog(page).get_by_role(
            "button", name="Enter Fullscreen", exact=True
        ).click()
        page.wait_for_function("() => Boolean(document.fullscreenElement)")
        expect(player).to_have_js_property("paused", True)
    player.evaluate("""el => {
        const core = el.player;
        const decoder = core.videoDecoder;
        const flush = decoder.flush.bind(decoder);
        const hold = new Promise(resolve => { window.finishOlderSeek = resolve; });
        decoder.flush = async (...args) => {
            decoder.flush = flush;
            await flush(...args);
            window.olderSeekHeld = true;
            await hold;
        };
        const audio = core.audioRenderer;
        const context = audio.audioContext;
        const analyser = context.createAnalyser();
        const samples = new Float32Array(analyser.fftSize);
        audio.gainNode.connect(analyser);
        window.pausedSoundPeak = 0;
        const verifySilence = () => {
            if (context.state === "running") {
                analyser.getFloatTimeDomainData(samples);
                for (const sample of samples)
                    window.pausedSoundPeak = Math.max(
                        window.pausedSoundPeak, Math.abs(sample)
                    );
            }
            requestAnimationFrame(verifySilence);
        };
        requestAnimationFrame(verifySilence);
        window.markedFrame = () => {
            const canvas = document.createElement("canvas");
            canvas.width = canvas.height = 1;
            const context = canvas.getContext("2d");
            context.drawImage(el.getCanvas(), 0, 0, 1, 1);
            const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
            return {
                r, g, b, time: el.currentTime, paused: el.paused, seeking: el.seeking,
            };
        };
        window.firstSeek = core.seek(0.35);
    }""")
    page.wait_for_function("() => window.olderSeekHeld")
    player.evaluate("""async el => {
        const middle = el.player.seek(1.35);
        await new Promise(resolve => setTimeout(resolve, 25));
        const latest = el.player.seek(2.35);
        await Promise.all([middle, latest]);
    }""")
    latest = page.wait_for_function(
        """() => {
        const f = window.markedFrame();
        return f.paused && !f.seeking && Math.abs(f.time - 2.35) < 0.13 &&
            f.b > f.r + 80 && f.b > f.g + 80 && f;
    }""",
        timeout=15000,
    ).json_value()
    page.evaluate("async () => { window.finishOlderSeek(); await window.firstSeek; }")
    # Give a late flush or presentation callback time to update the actual canvas.
    page.wait_for_timeout(400)
    assert page.evaluate("window.markedFrame()") == latest
    assert page.evaluate("window.pausedSoundPeak") < 0.003
    page.screenshot(
        path=ARTIFACTS / f"latest-paused-seek-{width}.png", animations="disabled"
    )


def test_video_stored_poster_is_sharp_and_released_when_preview_closes(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    image = page.evaluate("""()=>{
        const canvas=document.createElement('canvas');
        canvas.width=1600; canvas.height=900;
        const context=canvas.getContext('2d');
        context.fillStyle='#1c74bb'; context.fillRect(0,0,1600,900);
        return canvas.toDataURL('image/jpeg').split(',')[1];
    }""")
    page.route(
        "**/api/v1/poster?*",
        lambda route: route.fulfill(
            body=base64.b64decode(image), content_type="image/jpeg"
        ),
    )
    page.evaluate("""()=>{
        window.releasedVideoPosters=[];
        const revoke=URL.revokeObjectURL.bind(URL);
        URL.revokeObjectURL=url=>{window.releasedVideoPosters.push(url);revoke(url)};
    }""")
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    poster = player.locator(".movi-poster-overlay")
    expect(poster).to_be_visible()
    expect(poster).to_have_js_property("naturalWidth", 1600)
    assert poster.evaluate("image=>getComputedStyle(image).objectFit") == "contain"
    assert player.evaluate("element=>element.paused&&element.currentTime<0.1")
    assert player.get_attribute("postertime") is None
    source = poster.get_attribute("src")
    assert source and source.startswith("blob:")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    player.evaluate("""element=>{
        window.storedPosterBeforeRetry=element;
        element.dispatchEvent(new Event('error'));
    }""")
    dialog.get_by_role("button", name="Try again", exact=True).click()
    page.wait_for_function("""()=>{
        const player=document.querySelector('movi-player');
        return player&&player!==window.storedPosterBeforeRetry&&player.duration>4;
    }""")
    expect(poster).to_be_visible()
    expect(poster).to_have_js_property("naturalWidth", 1600)
    assert player.evaluate("element=>element.paused&&element.currentTime<0.1")
    assert page.evaluate("url=>window.releasedVideoPosters.includes(url)", source)
    source = poster.get_attribute("src")
    assert source and source.startswith("blob:")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>0.5")
    expect(poster).to_be_hidden()
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    page.wait_for_function("url=>window.releasedVideoPosters.includes(url)", arg=source)


def test_video_missing_poster_decodes_representative_frame_without_watching(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    # Chromium can lose requests that start while a first route is being added.
    page.route("**/api/v1/poster?*", lambda route: route.fulfill(status=204))
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    file = page.get_by_role("button", name="movtext-subtitles.mp4", exact=True)
    row = page.locator(".file-row").filter(has=file)
    item_id = row.get_attribute("data-item-id")
    assert item_id
    # Track player requests after the file list finishes loading its own thumbnail.
    # Only rows in view load one, and these files can come in any order.
    row.scroll_into_view_if_needed()
    expect(row.locator(".file-list-thumbnail img")).to_be_visible(timeout=30000)
    thumbnails: list[str] = []
    page.on(
        "request",
        lambda request: (
            thumbnails.append(request.url)
            if "/api/v1/thumbnail?" in request.url
            and parse_qs(urlsplit(request.url).query)
            .get("path", [""])[0]
            .rsplit("/", 1)[-1]
            == item_id
            else None
        ),
    )
    position_url = _seed_position(page, server, item_id)
    file.dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    # The fixture starts with a color test pattern; inspect the video canvas,
    # not metadata readiness or the play button drawn over a black surface.
    page.wait_for_function(
        """()=>{
          const player=document.querySelector('movi-player');
          const source=player?.getCanvas();
          if (!source?.width||!source.height||!player.paused||player.seeking
              ||player.currentTime>=0.1) return false;
          const sample=document.createElement('canvas');
          sample.width=sample.height=16;
          const context=sample.getContext('2d');
          context.drawImage(source,0,0,16,16);
          const pixels=context.getImageData(0,0,16,16).data;
          return pixels.some((value,index)=>index%4!==3&&value>32);
        }""",
        timeout=30000,
    )
    assert player.evaluate("element=>element.paused&&element.currentTime<0.1")
    expect(player).to_have_attribute("postertime", "50%")
    assert thumbnails == []
    expect(player.locator(".movi-poster-overlay")).to_be_hidden()
    # A bookmark in the first two seconds does not offer resume.
    expect(
        dialog.get_by_role("button", name="Continue from 0:01", exact=True)
    ).to_have_count(0)
    dialog.get_by_role("button", name="Close Preview", exact=True).click()
    assert page.request.get(position_url).json()["progress"]["position_seconds"] == 1.5

    file.dblclick()
    player = preview_dialog(page).locator("movi-player")
    page.wait_for_function("""()=>{
        const player=document.querySelector('movi-player');
        return player?.player.hasPicture&&!player.seeking&&player.currentTime<0.1;
    }""")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("""()=>{
        const player=document.querySelector('movi-player');
        return player.currentTime>0.5&&player.currentTime<1.5;
    }""")


def test_late_stored_poster_still_covers_an_untouched_video(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    image = page.evaluate("""()=>{
        const canvas=document.createElement('canvas');
        canvas.width=1600; canvas.height=900;
        canvas.getContext('2d').fillRect(0,0,1600,900);
        return canvas.toDataURL('image/jpeg').split(',')[1];
    }""")
    posters: list[Any] = []
    media: list[Any] = []
    page.route("**/api/v1/poster?*", lambda route: posters.append(route))
    page.route("**/file?*", lambda route: media.append(route))
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    player = preview_dialog(page).locator("movi-player")
    # The player no longer waits for its picture.
    expect(player).to_be_attached(timeout=30000)
    page.wait_for_timeout(600)
    assert len(posters) == 1
    posters[0].fulfill(body=base64.b64decode(image), content_type="image/jpeg")
    poster = player.locator(".movi-poster-overlay")
    expect(poster).to_be_visible()
    expect(poster).to_have_js_property("naturalWidth", 1600)
    assert player.get_attribute("postertime") is None

    page.unroute("**/file?*")
    for route in media:
        route.continue_()
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    assert player.evaluate("element=>element.paused&&element.currentTime<0.1")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>0.5")
    expect(poster).to_be_hidden()


@pytest.mark.parametrize("name", ["movtext-subtitles.mp4", "multitrack.mkv"])
def test_video_bytes_are_requested_once_while_the_player_loads(
    server: Server, desktop: tuple[Any, Any], name: str
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    engine: list[Any] = []
    asked: list[str] = []
    page.route("**/*.wasm", lambda route: engine.append(route))

    def note(request: Any) -> None:
        if "/file?" in request.url:
            asked.append(request.headers.get("range", request.method))

    page.on("request", note)
    page.get_by_role("button", name=name, exact=True).dblclick()
    player = preview_dialog(page).locator("movi-player")
    expect(player).to_be_attached(timeout=30000)
    # The engine has not arrived yet, but the video has been requested.
    assert len(asked) == 1 and asked[0].startswith("bytes=0-"), asked
    for route in engine:
        route.continue_()
    page.unroute("**/*.wasm")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>0")
    assert "HEAD" not in asked
    assert sum(value.startswith("bytes=0-") for value in asked) == 1, asked
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>0.3")


@pytest.mark.parametrize("name", ["movtext-subtitles.mp4", "multitrack.mkv"])
def test_failed_video_offers_the_browser_player_only_where_it_can_help(
    server: Server, desktop: tuple[Any, Any], name: str
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name=name, exact=True).dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    # A player that is still opening reports itself ready afterwards.
    wait_for_opening_picture(page)
    link = dialog.get_by_role("link", name="Open in browser player", exact=True)
    expect(link).to_have_count(0)
    player.evaluate("element=>element.dispatchEvent(new Event('error'))")
    expect(dialog.get_by_role("button", name="Try again", exact=True)).to_be_visible()
    if name.endswith(".mkv"):
        expect(link).to_have_count(0)
        return
    with page.expect_popup() as opened:
        link.click()
    popup = opened.value
    expect(popup.get_by_role("heading", name=name, exact=True)).to_be_visible()
    popup.wait_for_function("()=>document.querySelector('#video-player').duration>4")


def test_closing_preview_cancels_pending_stored_poster_lookup(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.route("**/api/v1/poster?*", lambda route: None)
    with page.expect_request("**/api/v1/poster?*"):
        page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    dialog = preview_dialog(page)
    with page.expect_event(
        "requestfailed", predicate=lambda request: "/api/v1/poster?" in request.url
    ):
        dialog.get_by_role("button", name="Close Preview", exact=True).click()
    expect(page.locator("movi-player")).to_have_count(0)


@pytest.mark.parametrize("action", ["play", "resume", "seek"])
def test_representative_seek_yields_to_early_user_intent(
    server: Server, desktop: tuple[Any, Any], action: str
) -> None:
    _, page = desktop
    page.add_init_script("""(()=>{
        document.addEventListener('loadedmetadata', event=>{
            const player=event.target;
            if (player.tagName!=='MOVI-PLAYER'||player.__posterFlushHeld) return;
            player.__posterFlushHeld=true;
            const decoder=player.player.videoDecoder;
            const flush=decoder.flush.bind(decoder);
            const gate=new Promise(resolve=>{window.releasePosterFlush=resolve});
            let held=false;
            decoder.flush=async(...args)=>{
                const result=await flush(...args);
                if (!held) {
                    held=true;
                    player.dataset.posterFlushWaiting='true';
                    await gate;
                }
                return result;
            };
        },true);
    })()""")
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.route("**/api/v1/poster?*", lambda route: route.fulfill(status=204))
    file = page.get_by_role("button", name="movtext-subtitles.mp4", exact=True)
    item_id = file.locator("xpath=ancestor::*[@data-item-id][1]").get_attribute(
        "data-item-id"
    )
    assert item_id
    saved_position = 2.5 if action == "resume" else 1.5
    position_url = _seed_position(page, server, item_id, saved_position)
    file.dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    expect(player).to_have_attribute("data-poster-flush-waiting", "true")
    assert (
        page.request.get(position_url).json()["progress"]["position_seconds"]
        == saved_position
    )
    if action == "play":
        player.locator("button.movi-play-pause").click()
        page.wait_for_function("""()=>{
            const player=document.querySelector('movi-player');
            return !player.paused&&player.currentTime>0.2&&player.currentTime<1;
        }""")
    elif action == "resume":
        player.locator("button.movi-play-pause").click()
        page.wait_for_function("""()=>{
            const player=document.querySelector('movi-player');
            return !player.paused&&player.currentTime>=2.5&&player.currentTime<3.2;
        }""")
    else:
        player.evaluate(
            "async element=>{await element.pause();await element.player.seek(2)}"
        )
        page.wait_for_function("""()=>{
            const player=document.querySelector('movi-player');
            return player.paused&&!player.seeking&&Math.abs(player.currentTime-2)<0.1;
        }""")
    page.evaluate("window.releasePosterFlush()")
    if action == "seek":
        assert player.evaluate(
            "element=>element.paused&&Math.abs(element.currentTime-2)<0.1"
        )
    else:
        assert player.evaluate("element=>!element.paused")


def test_playing_video_does_not_poll_or_display_a_stale_server_queue(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    diagnostics: list[str] = []

    def queued(route: Any) -> None:
        diagnostics.append(route.request.url)
        route.fulfill(json={"queue": {"position": 7, "estimated_wait_seconds": 60}})

    page.route("**/api/v1/file-status?*", queued)
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    # Other preview types still show an actual provider queue while they wait.
    held: list[Any] = []
    page.route("**/file?*", lambda route: held.append(route))
    page.get_by_role("button", name="sample.png", exact=True).dblclick()
    image = preview_dialog(page)
    expect(image.get_by_role("status")).to_contain_text(
        "Waiting for Telegram capacity · About 60 seconds"
    )
    assert diagnostics
    page.unroute("**/file?*")
    held[0].continue_()
    expect(image.locator(".preview-surface img")).to_have_js_property(
        "naturalWidth", 16
    )
    expect(image.get_by_text("Waiting for Telegram", exact=False)).to_have_count(0)
    diagnostics.clear()
    page.wait_for_timeout(3000)
    assert diagnostics == [], "A picture that arrived needs no more status requests"
    image.get_by_role("button", name="Close Preview", exact=True).click()
    expect(image).to_have_count(0)
    diagnostics.clear()

    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>0")
    expect(dialog.locator(".advanced-state")).to_have_count(0, timeout=30000)
    expect(dialog.locator(".preview-limit")).to_have_count(0)
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>0.5")
    diagnostics.clear()
    # Real playback advances beyond the former diagnostic polling interval.
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>3")
    assert diagnostics == []
    expect(dialog.get_by_text("Waiting for Telegram", exact=False)).to_have_count(0)


@pytest.mark.parametrize("close_while_waiting", [False, True])
def test_image_preview_retries_busy_capacity_and_cancels_on_close(
    server: Server, desktop: tuple[Any, Any], close_while_waiting: bool
) -> None:
    _, page = desktop
    media_requests: list[str] = []

    def busy_file(route: Any) -> None:
        media_requests.append(route.request.url)
        # The browser asks for a picture before React puts it on the page. React
        # asks once more if it failed by then, which happens on a slow machine.
        page.locator(".preview-surface img").wait_for(state="attached")
        route.fulfill(
            status=503,
            headers={"Retry-After": "3"},
            json={"code": "TELEGRAM_QUEUE_FULL", "detail": "Telegram is busy"},
        )

    page.route("**/file?*", busy_file)
    page.route(
        "**/api/v1/file-status?*",
        lambda route: route.fulfill(
            json={
                "queue": None,
                "phase": "retry_wait",
                "code": "TELEGRAM_QUEUE_FULL",
                "retry_after": 3,
            }
        ),
    )
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.clock.install()
    page.get_by_role("button", name="sample.png", exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.get_by_role("status")).to_contain_text("will retry automatically")
    assert len(media_requests) == 1
    expect(dialog.get_by_text("Preview Unavailable", exact=True)).to_have_count(0)
    if close_while_waiting:
        dialog.get_by_role("button", name="Close Preview", exact=True).click()
        page.clock.run_for(10000)
        assert len(media_requests) == 1
        return

    page.clock.run_for(1000)
    assert len(media_requests) == 1
    page.clock.run_for(2500)
    expect(dialog.get_by_role("status")).to_contain_text("will retry automatically")
    assert len(media_requests) == 2
    page.clock.run_for(3500)
    expect(dialog.get_by_role("button", name="Try again", exact=True)).to_be_visible()
    expect(dialog.get_by_role("alert")).to_contain_text("waiting queue is full")
    assert len(media_requests) == 3
    page.clock.run_for(10000)
    assert len(media_requests) == 3


@pytest.mark.parametrize("width,height", [(1536, 695), (820, 1180), (390, 844)])
def test_video_header_fullscreen_download_and_close_stay_reachable(
    server: Server, desktop: tuple[Any, Any], width: int, height: int
) -> None:
    _, page = desktop
    page.set_viewport_size({"width": width, "height": height})
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    file_button = page.get_by_role("button", name="multitrack.mkv", exact=True)
    file_button.dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    # No status shows for the first moment, so wait for the player itself.
    expect(player).to_be_visible()
    expect(dialog.locator(".advanced-state")).to_have_count(0, timeout=30000)
    fullscreen = dialog.get_by_role("button", name="Enter Fullscreen", exact=True)
    fullscreen.click()
    page.wait_for_function(
        "()=>document.fullscreenElement===document.querySelector('movi-player')"
    )
    expect(player).to_be_focused()
    # Exiting the player returns keyboard focus to its visible toolbar action.
    page.evaluate("document.exitFullscreen()")
    page.wait_for_function("()=>!document.fullscreenElement")
    expect(fullscreen).to_be_focused()
    expect(dialog.get_by_role("heading", name="multitrack.mkv")).to_be_visible()
    expect(dialog.locator(".preview-file-meta")).to_contain_text("MKV ·")
    download = dialog.get_by_role("link", name="Download Original", exact=True)
    close = dialog.get_by_role("button", name="Close Preview", exact=True)
    if width <= 720:
        expect(dialog.locator(".preview-file-date")).to_be_hidden()
        for action in (fullscreen, download, close):
            expect(action).to_be_in_viewport(ratio=1)
            bounds = action.bounding_box()
            assert bounds is not None
            assert bounds["width"] >= 44 and bounds["height"] >= 44
    else:
        expect(dialog.locator(".preview-file-date")).to_be_visible()
    header = dialog.locator(".preview-header").bounding_box()
    assert header and header["height"] <= 54
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path=ARTIFACTS / f"video-preview-header-{width}.png")
    page.evaluate("Object.defineProperty(document,'fullscreenEnabled',{value:false})")
    fullscreen.click()
    assert_readable(dialog.get_by_text("Fullscreen is not available in this browser."))
    with page.expect_download() as result:
        download.click()
    assert hashlib.sha256(Path(result.value.path()).read_bytes()).digest() == (
        hashlib.sha256((ROOT / "tests/fixtures/multitrack.mkv").read_bytes()).digest()
    )
    close.click()
    expect(dialog).to_have_count(0)
    expect(file_button).to_be_focused()
    expect(page.locator("movi-player")).to_have_count(0)


def _open_settings(player: Any, *, touch: bool) -> Any:
    if not touch:
        player.hover()
    settings = player.locator("button.movi-settings-btn")
    if not settings.is_visible():
        more = player.locator("button.movi-more-btn")
        more.tap() if touch else more.click()
    settings.tap() if touch else settings.click()
    menu = player.locator(".movi-settings-menu")
    expect(menu).to_be_visible()
    return menu


def test_video_uses_original_even_when_the_media_api_advertises_an_alternate(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.route(
        "**/api/v1/media?*",
        lambda route: route.fulfill(
            json={"variants": [{"id": "fixture-alt", "label": "720p"}]}
        ),
    )
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).press("Enter")
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).press("Enter")
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>4")
    expect(dialog.locator(".preview-quality")).to_have_count(0)
    menu = _open_settings(player, touch=False)
    expect(menu.locator('.movi-settings-row[data-page="quality"]')).to_be_hidden()
    expect(menu.get_by_role("button", name="Play compatible version")).to_have_count(0)
    assert not any(
        "/api/v1/media?" in url or "/api/v1/playback/" in url for url in requests
    )
    ranges = [url for url in requests if "/file?" in url]
    assert ranges and all("quality=" not in url for url in ranges)

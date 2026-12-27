"""Enhanced MKV/MP4/ASF/WMV playback, captions, startup, and worker CSP."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

import pytest

from tests.support.browser_fixtures import (
    ARTIFACTS,
    ROOT,
    Server,
    expect,
    login,
    preview_dialog,
)

pytestmark = pytest.mark.e2e
pytest_plugins = ("tests.support.browser_fixtures",)


def test_enhanced_mkv_real_audio_subtitles_and_local_assets(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    requests: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.add_init_script("""window.cspViolations=[];
      document.addEventListener('securitypolicyviolation',event=>{
        window.cspViolations.push(event.violatedDirective+':'+event.blockedURI+':'+event.sourceFile+':'+event.lineNumber);
      });""")
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="sample.json", exact=True).dblclick()
    expect(page.get_by_role("dialog").locator("pre")).to_be_visible()
    assert not any("element.slim-" in url or ".wasm" in url for url in requests)
    page.get_by_role("button", name="Close Preview", exact=True).click()
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    preview_dialog(page)
    player = page.locator("movi-player")
    expect(player).to_be_visible(timeout=30000)
    expect(page.locator(".advanced-tracks")).to_have_count(0)
    player.hover()
    audio_button = player.get_by_role("button", name="Audio Track", exact=True)
    expect(audio_button).to_be_visible(timeout=30000)
    audio_button.click()
    audio_items = player.locator(".movi-audio-track-item[data-track-id]")
    expect(audio_items).to_have_count(2)
    tracks = player.evaluate(
        "element=>element.player.getAudioTracks().map(t=>({id:t.id,codec:t.codec}))"
    )
    assert all(track["codec"] == "eac3" for track in tracks)
    second_audio = player.locator(
        f'.movi-audio-track-item[data-track-id="{tracks[1]["id"]}"]'
    )
    second_audio.click()
    expect(second_audio).to_have_class("movi-audio-track-item movi-audio-track-active")
    assert (
        player.evaluate("element=>element.player.trackManager.getActiveAudioTrack().id")
        == tracks[1]["id"]
    )
    player.get_by_role("button", name="Subtitles/Captions", exact=True).click()
    subtitle_items = player.locator(".movi-subtitle-track-item[data-track-id]")
    expect(subtitle_items).to_have_count(2)
    subtitle = player.evaluate("element=>element.player.getSubtitleTracks()[0].id")
    subtitle_item = player.locator(
        f'.movi-subtitle-track-item[data-track-id="{subtitle}"]'
    )
    subtitle_item.click()
    expect(subtitle_item).to_have_class(
        "movi-subtitle-track-item movi-subtitle-track-active"
    )
    player.locator("button.movi-play-pause").click()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if player.evaluate("element=>element.currentTime") > 0.25:
            break
        page.wait_for_timeout(200)
    assert player.evaluate("element=>element.currentTime") > 0.25
    assert (
        player.evaluate(
            "element=>element.player.trackManager.getActiveSubtitleTrack().id"
        )
        == subtitle
    )
    expect(player.locator(".movi-subtitle-line").first).to_contain_text(
        "TGDrive subtitle", timeout=15000
    )
    audio_deadline = time.monotonic() + 2
    audio_active = False
    while time.monotonic() < audio_deadline:
        audio_active = player.evaluate(
            "element=>element.player.getAudioLevels(8)?.some(value=>value>0)"
        )
        if audio_active:
            break
        page.wait_for_timeout(100)
    assert audio_active is True
    with page.expect_download() as result:
        page.get_by_role("link", name="Download Original", exact=True).click()
    assert (
        Path(result.value.path()).read_bytes()
        == (ROOT / "tests/fixtures/multitrack.mkv").read_bytes()
    )
    desktop_viewport = page.viewport_size
    assert desktop_viewport is not None
    page.set_viewport_size({"width": 390, "height": 844})
    player.hover()
    settings_button = player.get_by_role("button", name="Settings", exact=True)
    expect(settings_button).to_be_visible()
    expect(player.locator("button.movi-more-btn")).not_to_be_visible()
    settings_button.click()
    settings_menu = player.locator(".movi-settings-menu")
    expect(settings_menu).to_be_visible()
    settings_menu.locator('.movi-settings-row[data-page="audio"]').click()
    first_audio = settings_menu.locator(
        f'.movi-audio-track-item[data-track-id="{tracks[0]["id"]}"]'
    )
    first_audio.click()
    page.wait_for_function(
        "id=>document.querySelector('movi-player').player.trackManager"
        ".getActiveAudioTrack()?.id===id",
        arg=tracks[0]["id"],
    )
    expect(settings_menu).not_to_be_visible()
    settings_button.click()
    settings_menu.locator('.movi-settings-row[data-page="subtitles"]').click()
    subtitles_off = settings_menu.locator(
        '.movi-subtitle-track-item[data-track-id="null"]'
    )
    subtitles_off.click()
    page.wait_for_function(
        "()=>!document.querySelector('movi-player').player.trackManager"
        ".getActiveSubtitleTrack()"
    )
    expect(page.locator(".advanced-tracks")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert not page.evaluate("window.cspViolations"), page.evaluate(
        "({violations:window.cspViolations,styles:[...document.querySelectorAll('style')].map(s=>({id:s.id,text:s.textContent.slice(0,100)}))})"
    )
    assert not [
        url
        for url in requests
        if url.startswith(("http://", "https://")) and not url.startswith(server.url)
    ]
    # WebKit screenshot preparation inserts an inline stylesheet.
    page.screenshot(path=ARTIFACTS / "enhanced-mobile.png")
    page.set_viewport_size(desktop_viewport)
    page.screenshot(path=ARTIFACTS / "enhanced-desktop.png")
    page.get_by_role("button", name="Close Preview", exact=True).click()
    expect(player).to_have_count(0)


def test_mp4_movtext_real_cues_seek_track_switch_off_and_original(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    requests: list[str] = []
    csp: list[str] = []
    page.on("request", lambda request: requests.append(request.url))
    page.on(
        "console",
        lambda message: (
            csp.append(message.text)
            if "content security policy" in message.text.lower()
            else None
        ),
    )
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="movtext-subtitles.mp4", exact=True).dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    expect(player).to_be_visible(timeout=30000)
    expect(dialog.locator(".advanced-state")).to_have_count(0, timeout=30000)
    tracks = player.evaluate(
        "element=>element.player.getSubtitleTracks().map(track=>({id:track.id,codec:track.codec}))"
    )
    assert len(tracks) == 2 and all(track["codec"] == "mov_text" for track in tracks)

    def select_subtitle(identity: int | None) -> None:
        player.hover()
        value = "null" if identity is None else str(identity)
        option = player.locator(f'.movi-subtitle-track-item[data-track-id="{value}"]')
        if not option.is_visible():
            player.get_by_role("button", name="Subtitles/Captions", exact=True).click()
        expect(option).to_be_visible()
        option.click()

    select_subtitle(tracks[0]["id"])
    player.locator("button.movi-play-pause").click()
    cue = player.locator(".tgdrive-movtext-cue")
    expect(cue).to_have_text("TGDrive MP4 first cue", timeout=15000)
    expect(cue).to_be_visible()
    page.wait_for_function(
        "()=>document.querySelector('movi-player').player.getRenderHealth().framesPresented>=3",
        timeout=15000,
    )
    player.evaluate("element=>element.pause()")
    player.evaluate("async element=>{await element.player.seek(4.5);}")
    expect(cue).to_have_text("TGDrive MP4 second cue", timeout=15000)
    assert cue.is_visible()
    select_subtitle(None)
    expect(player.locator(".tgdrive-movtext-renderer")).to_have_count(0)

    select_subtitle(tracks[1]["id"])
    player.evaluate("async element=>{await element.player.seek(0.5);}")
    cue = player.locator(".tgdrive-movtext-cue")
    expect(cue).to_have_text("हिंदी <img src=x onerror=alert(1)>", timeout=15000)
    expect(cue.locator("img,script,a")).to_have_count(0)
    player.evaluate("async element=>{await element.player.seek(4.5);}")
    expect(cue).to_have_text("TGDrive दूसरी पंक्ति", timeout=15000)
    with page.expect_download() as original:
        dialog.get_by_role("link", name="Download Original", exact=True).click()
    assert (
        hashlib.sha256(Path(original.value.path()).read_bytes()).digest()
        == hashlib.sha256(
            (ROOT / "tests/fixtures/movtext-subtitles.mp4").read_bytes()
        ).digest()
    )
    assert csp == []
    assert all(
        request.startswith(server.url + "/") or request.startswith("blob:")
        for request in requests
    )
    page.keyboard.press("Escape")
    expect(page.locator("dialog.file-preview")).to_have_count(0)


@pytest.mark.parametrize("play_during_open", [False, True])
def test_enhanced_video_delayed_startup_shows_status_and_recovers(
    server: Server, desktop: tuple[Any, Any], play_during_open: bool
) -> None:
    _, page = desktop
    pending: list[Any] = []
    holding = True

    def hold_media(route: Any) -> None:
        if holding and route.request.method == "GET":
            pending.append(route)
        else:
            route.continue_()

    page.route("**/file?*", hold_media)
    try:
        login(page, server.url)
        page.get_by_role("button", name="Preview samples", exact=True).dblclick()
        page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
        dialog = preview_dialog(page)
        status = dialog.locator(".advanced-state")
        expect(status).to_be_visible(timeout=30000)
        expect(status.locator('[role="status"]')).to_be_visible()
        deadline = time.monotonic() + 20
        while not pending and time.monotonic() < deadline:
            page.wait_for_timeout(50)
        assert pending, "The test must hold an actual media GET, not simulate readiness"
        player = dialog.locator("movi-player")
        expect(player).to_be_visible(timeout=30000)
        player_host = dialog.locator(".advanced-player-host")
        expect(player_host).not_to_have_attribute("inert", "")
        expect(player_host).not_to_have_attribute("aria-hidden", "true")
        expect(player.locator("button.movi-play-pause")).to_be_visible()
        assert player.evaluate("element=>element.closest('[inert]')===null")
        expect(
            dialog.get_by_role("button", name="Start Playback", exact=True)
        ).to_have_count(0)
        expect(
            dialog.get_by_role("button", name="Use Compatibility Playback", exact=True)
        ).to_have_count(0)
        expect(dialog.locator(".preview-surface > video")).to_have_count(0)
        progress = status.get_by_role("progressbar", name="Loading video")
        expect(progress).to_be_visible()
        assert progress.evaluate("element=>!element.hasAttribute('value')"), (
            "Unknown duration must not manufacture a loading percentage"
        )
        expect(
            status.get_by_role("button", name="Try again", exact=True)
        ).to_be_visible(timeout=22000)
        expect(
            dialog.get_by_role("link", name="Download Original", exact=True)
        ).to_be_visible()
        page.screenshot(path=ARTIFACTS / "video-startup-delayed.png", full_page=False)
        page.set_viewport_size({"width": 390, "height": 844})
        preview_dialog(page)
        expect(status).to_be_visible()
        expect(
            status.get_by_role("button", name="Try again", exact=True)
        ).to_be_visible()
        page.screenshot(
            path=ARTIFACTS / "video-startup-delayed-mobile.png", full_page=False
        )
        if play_during_open:
            player.locator("button.movi-play-pause").click()
            expect(status).to_contain_text("Opening video…")
        holding = False
        for route in pending:
            route.continue_()
        pending.clear()
        expect(status).to_have_count(0, timeout=30000)
        expect(player_host).not_to_have_attribute("inert", "")
        expect(player_host).not_to_have_attribute("aria-hidden", "true")
        assert player.evaluate("element=>element.closest('[inert]')===null")
        if not play_during_open:
            assert player.evaluate("element=>element.paused"), (
                "Readiness must not force autoplay"
            )
            player.locator("button.movi-play-pause").click()
        deadline = time.monotonic() + 15
        while (
            player.evaluate("element=>element.currentTime") <= 0.25
            and time.monotonic() < deadline
        ):
            page.wait_for_timeout(100)
        assert player.evaluate("element=>element.currentTime") > 0.25
        page.screenshot(path=ARTIFACTS / "video-startup-ready.png", full_page=False)
        dialog.get_by_role("button", name="Close Preview", exact=True).click()
        expect(player).to_have_count(0)
    finally:
        holding = False
        for route in pending:
            route.continue_()
        page.unroute("**/file?*", hold_media)


def test_decoder_worker_data_frames_do_not_allow_external_connections_or_scripts(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    external_attempts = []
    page.route(
        "https://not-tgdrive.invalid/**",
        lambda route: (external_attempts.append(True), route.abort()),
    )
    login(page, server.url)
    result = page.evaluate("""async () => {
      const canvas=document.createElement('canvas');
      canvas.width=4;canvas.height=3;
      const context=canvas.getContext('2d');
      context.fillStyle='#ef315f';context.fillRect(0,0,4,3);
      const frame=canvas.toDataURL('image/jpeg');
      const code=`self.onmessage=async event=>{
        try{
          const response=await fetch(event.data);
          const image=await createImageBitmap(await response.blob());
          const result={width:image.width,height:image.height};image.close();
          self.postMessage(result);
        }catch(error){self.postMessage({error:String(error)});}
      };`;
      const url=URL.createObjectURL(new Blob([code],{type:'text/javascript'}));
      const worker=new Worker(url);
      try{
        const decoded=await new Promise((resolve,reject)=>{
          worker.onmessage=event=>resolve(event.data);
          worker.onerror=event=>reject(Error(event.message));
          worker.postMessage(frame);
        });
        let externalBlocked=false;
        try{await fetch('https://not-tgdrive.invalid/forbidden');}
        catch{externalBlocked=true;}
        const script=document.createElement('script');
        script.src='data:text/javascript,window.__unexpectedDataScript=true';
        const scriptBlocked=await new Promise(resolve=>{
          script.onerror=()=>resolve(true);script.onload=()=>resolve(false);
          document.head.append(script);
        });
        script.remove();
        return {decoded,externalBlocked,scriptBlocked,
          scriptExecuted:window.__unexpectedDataScript===true};
      }finally{worker.terminate();URL.revokeObjectURL(url);}
    }""")
    assert result["decoded"] == {"width": 4, "height": 3}
    assert result["externalBlocked"] and result["scriptBlocked"]
    assert not result["scriptExecuted"]
    assert external_attempts == []


def test_supported_asf_wmv_software_decode_has_real_frames_pixels_seek_and_original(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    console_csp = []
    page.on(
        "console",
        lambda message: (
            console_csp.append(message.text)
            if "content security policy" in message.text.lower()
            else None
        ),
    )
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="software-mpeg4.wmv", exact=True).dblclick()
    dialog = preview_dialog(page)
    player = dialog.locator("movi-player")
    expect(player).to_be_visible(timeout=30000)
    expect(dialog.locator(".advanced-state")).to_have_count(0, timeout=30000)
    player.hover()
    player.locator("button.movi-play-pause").click()
    deadline = time.monotonic() + 15
    state = None
    while time.monotonic() < deadline:
        state = player.evaluate("""element=>({
          time:element.currentTime,paused:element.paused,
          frames:element.player.getRenderHealth().framesPresented,
          codec:element.player.getStats()['Video Codec'],
          decoder:element.player.getStats()['Video Decoder']})""")
        if state["time"] > 0.3 and state["frames"] >= 3 and not state["paused"]:
            break
        page.wait_for_timeout(100)
    assert state and state["frames"] >= 3 and state["time"] > 0.3, state
    assert state["codec"] == "mpeg4" and "Software" in state["decoder"]
    player.evaluate("element=>element.pause()")
    canvases = [
        canvas for canvas in player.locator("canvas").all() if canvas.is_visible()
    ]
    canvas = max(canvases, key=lambda item: item.evaluate("e=>e.width*e.height"))
    pixels = page.evaluate(
        """async values=>{
      const blob=new Blob([new Uint8Array(values)],{type:'image/png'});
      const image=await createImageBitmap(blob);
      const canvas=document.createElement('canvas');canvas.width=64;canvas.height=64;
      const context=canvas.getContext('2d');context.drawImage(image,0,0,64,64);
      image.close();const rgba=context.getImageData(0,0,64,64).data;
      const colors=new Set();let brightest=0;
      for(let i=0;i<rgba.length;i+=4){
        colors.add(rgba[i]+','+rgba[i+1]+','+rgba[i+2]);
        brightest=Math.max(brightest,rgba[i],rgba[i+1],rgba[i+2]);
      }
      return {colors:colors.size,brightest};
    }""",
        list(canvas.screenshot()),
    )
    assert pixels["colors"] > 64 and pixels["brightest"] > 150, pixels
    player.evaluate(
        "async element=>{await element.pause();await element.player.seek(0.7);}"
    )
    deadline = time.monotonic() + 10
    position = None
    while time.monotonic() < deadline:
        position = player.evaluate(
            "element=>({time:element.currentTime,seeking:element.seeking})"
        )
        if abs(position["time"] - 0.7) < 0.25 and not position["seeking"]:
            break
        page.wait_for_timeout(100)
    assert position is not None
    assert abs(position["time"] - 0.7) < 0.25 and not position["seeking"]
    with page.expect_download() as result:
        dialog.get_by_role("link", name="Download Original", exact=True).click()
    assert (
        hashlib.sha256(Path(result.value.path()).read_bytes()).digest()
        == hashlib.sha256(
            (ROOT / "tests/fixtures/software-mpeg4.wmv").read_bytes()
        ).digest()
    )
    assert console_csp == []


def test_actual_unavailable_wmv_codec_stays_in_custom_player_with_original_download(
    server: Server, desktop: tuple[Any, Any]
) -> None:
    _, page = desktop
    login(page, server.url)
    page.get_by_role("button", name="Preview samples", exact=True).dblclick()
    page.get_by_role("button", name="unsupported-msmpeg4.wmv", exact=True).dblclick()
    dialog = preview_dialog(page)
    expect(dialog.locator("movi-player")).to_be_visible(timeout=30000)
    expect(dialog.get_by_role("alert")).to_contain_text(
        "codec is unsupported on this device", timeout=30000
    )
    # Another try cannot add a codec, so the notice offers the original.
    notice = dialog.locator(".advanced-state")
    expect(notice.get_by_role("button", name="Try again", exact=True)).to_have_count(0)
    assert dialog.evaluate("element => element.matches(':modal')")
    expect(dialog.locator(".preview-surface > video")).to_have_count(0)
    with page.expect_download() as result:
        notice.get_by_role("link", name="Download Original", exact=True).click()
    assert (
        hashlib.sha256(Path(result.value.path()).read_bytes()).digest()
        == hashlib.sha256(
            (ROOT / "tests/fixtures/unsupported-msmpeg4.wmv").read_bytes()
        ).digest()
    )

"""Integration coverage for enhanced MKV playback across a real range wait."""

import base64
import re
import shutil
import subprocess
import time

import pytest

from tests.support.browser_fixtures import browser as browser
from tests.support.browser_fixtures import desktop as desktop
from tests.support.browser_fixtures import expect, login, serve_media
from tests.support.browser_fixtures import server as server

pytestmark = pytest.mark.e2e


@pytest.mark.parametrize(
    "refill_timing",
    ["delayed-pause", "stale-wait", "user-pause", "connection-reset", "server-error"],
)
def test_mkv_range_refill_keeps_wait_visible_until_frames_present(
    server, desktop, tmp_path, refill_timing
):
    _, page = desktop
    media = tmp_path / "range-refill.mkv"
    dimensions = "1920x1080" if refill_timing == "server-error" else "640x360"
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
            f"testsrc2=size={dimensions}:rate=24",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "14",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-b:v",
            "10M",
            "-minrate",
            "10M",
            "-maxrate",
            "10M",
            "-bufsize",
            "10M",
            "-x264-params",
            "nal-hrd=cbr",
            "-g",
            "24",
            "-c:a",
            "eac3",
            "-cluster_time_limit",
            "1000",
            "-cues_to_front",
            "1",
            str(media),
        ],
        check=True,
        timeout=30,
    )
    payload = media.read_bytes()
    serve_media(page, payload)
    held = []
    range_starts = []
    range_times = []
    blocked = True

    def hold_after_first_range(route):
        match = re.match(r"bytes=(\d+)-", route.request.headers.get("range", ""))
        if match:
            range_starts.append(int(match[1]))
            range_times.append(time.monotonic())
        if blocked and match and int(match[1]) >= 4 * 1024 * 1024:
            held.append(route)
        else:
            route.fallback()

    page.route("**/file?*", hold_after_first_range)
    if refill_timing == "user-pause":
        page.route(
            "**/api/v1/file-status?*",
            lambda route: route.fulfill(
                json={"phase": "waiting_for_telegram" if blocked else None}
            ),
        )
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
    page.get_by_role("button", name="multitrack.mkv", exact=True).dblclick()
    page.wait_for_function("()=>document.querySelector('movi-player')?.duration>13")
    player = page.locator("movi-player")
    if refill_timing == "stale-wait":
        player.evaluate("el=>{el.playbackRate=1.5}")
    player.locator("button.movi-play-pause").click()
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>0.4")
    status_selector = (
        '.advanced-state[data-phase="buffering"]'
        if refill_timing in {"delayed-pause", "stale-wait"}
        else '.advanced-state[data-phase="buffering"],'
        ' .advanced-state[data-phase="seeking"]'
    )
    status = page.locator(status_selector)
    page.wait_for_function("()=>document.querySelector('movi-player')?.currentTime>2")
    assert held, "Playback must be waiting on an actual HTTP range"
    interrupted_at = int(held[0].request.headers["range"].split("=")[1].split("-")[0])
    missing_from = interrupted_at / len(payload) * 14
    # A slow machine can also stop for its own decoding without waiting on the
    # network, or enter a recovery seek while waiting on the held range.
    # deliveryStarved() is true only while a read is parked on the held HTTP range.
    page.wait_for_function(
        """selector => {
            const el = document.querySelector('movi-player');
            return Boolean(
                el?.player?.deliveryStarved()
                && document.querySelector(selector)
            );
        }""",
        arg=status_selector,
        timeout=30000,
    )

    if refill_timing in {"connection-reset", "server-error"}:
        range_starts.clear()
        range_times.clear()
        interrupted_time = time.monotonic()
        if refill_timing == "server-error":
            held[0].fulfill(
                status=503,
                headers={"Retry-After": "8"},
                body="Temporary server error",
            )
            expect(status).to_contain_text(
                "The server returned an error while delivering video data."
            )
        else:
            held[0].abort("connectionreset")
        blocked = False
        for route in held[1:]:
            route.fallback()
        # Present frames that need the missing bytes without a manual retry.
        # The report keeps the newest waits only, and a slow machine soon has more
        # of them, so the server error is looked up as soon as pictures return.
        page.wait_for_function(
            """(after) => {
                const el = document.querySelector('movi-player');
                if (!(el?.player?.videoRenderer.getLastPresentedTime() > after))
                    return false;
                if (after < 8) el.pause();
                return true;
            }""",
            arg=missing_from + 0.2 if refill_timing == "server-error" else 8,
            timeout=20000,
        )
        assert range_starts[0] == interrupted_at
        expect(status).to_have_count(0)
        if refill_timing == "server-error":
            assert range_times[0] - interrupted_time >= 7.9
            assert (
                player.evaluate(
                    "el => el.player.trackManager.getActiveVideoTrack().height"
                )
                == 1080
            )
            player.hover()
            player.locator(".movi-settings-btn").click()
            player.get_by_role(
                "button", name="Playback Diagnostics", exact=True
            ).click()
            report = page.get_by_role(
                "textbox", name="Playback Diagnostics"
            ).input_value()
            assert "Video dimensions: 1920 \N{MULTIPLICATION SIGN} 1080" in report
            assert "Last reported problem: The server returned an error" in report
            waits = re.findall(
                r"(?:Last|Previous) playback wait: "
                r"(Buffering|Seeking) ended after (\d+\.\d+) s",
                report,
            )
            assert waits, report
            # Loaded video may still play during the outage, and the recovery seek can
            # be a wait of its own, so only a part of the 8 seconds is certain.
            assert sum(float(elapsed) for _, elapsed in waits) >= 2, report
            assert "Wait started at: " in report
            assert "Decoded video ahead at wait start: " in report
            assert re.search(
                r"Range response during (?:previous )?wait: HTTP 503", report
            )
        return

    if refill_timing == "user-pause":
        expect(status).to_contain_text("Waiting for a Telegram download slot.")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        player.locator(".movi-settings-btn").click()
        player.get_by_role("button", name="Playback Diagnostics", exact=True).click()
        dialog = page.get_by_role("dialog", name="Playback Diagnostics", exact=True)
        dialog.get_by_role("button", name="Copy Report", exact=True).click()
        expect(
            page.get_by_text("Playback diagnostics copied.", exact=True)
        ).to_be_visible()
        report = page.evaluate("navigator.clipboard.readText()")
        assert re.search(
            r"Last playback wait: (?:Buffering|Seeking) in progress for ", report
        )
        assert "Audio context: suspended" in report
        assert "Player message: Waiting for a Telegram download slot." in report
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        player.locator("button.movi-play-pause").click()
        expect(player).to_have_js_property("paused", True)
        paused = player.evaluate("el => el.currentTime")
        blocked = False
        for route in held:
            route.fallback()
        page.wait_for_timeout(750)
        assert abs(player.evaluate("el => el.currentTime") - paused) < 0.1
        expect(player).to_have_js_property("paused", True)
        assert (
            player.evaluate("el => el.player.audioRenderer.audioContext.state")
            == "suspended"
        )
        player.locator("button.movi-play-pause").click()
        page.wait_for_function(
            "time => document.querySelector('movi-player')?.currentTime > time + 0.5",
            arg=paused,
            timeout=12000,
        )
        expect(status).to_have_count(0)
        return

    player.evaluate(
        """(el, timing)=>{
      const core=el.player;
      let presented=0;
      const frame=()=>{presented++;el.requestVideoFrameCallback(frame)};
      el.requestVideoFrameCallback(frame);
      const observer=new MutationObserver(()=>{
        if(document.querySelector('.advanced-state'))return;
        window.framesWhenWaitCleared=presented;
        observer.disconnect();
      });
      observer.observe(document.body,{childList:true,subtree:true});

      if(timing==="delayed-pause"){
        const audio=core.audioRenderer;
        const play=audio.play.bind(audio);
        audio.play=async(...args)=>{
          // Give the compatibility pause event time to arrive during the refill.
          await new Promise(resolve=>setTimeout(resolve,240));
          return play(...args);
        };
        return;
      }

      window.refillStates=[];
      el.addEventListener("statechange",event=>{
        if(!presented)window.refillStates.push(event.detail);
      });

      // Let exactly one wait scheduled during the network stall fall due immediately
      // after the real renderer restart. Respect cancellation of the original timer.
      const schedule=window.setTimeout;
      const cancel=window.clearTimeout;
      let stale;
      window.setTimeout=(callback,delay,...args)=>{
        if(delay!==700 || core.getState()!=="buffering")
          return schedule(callback,delay,...args);
        window.setTimeout=schedule;
        const run=()=>callback(...args);
        stale={id:schedule(run,15000),run};
        window.staleWaitArmed=true;
        return stale.id;
      };
      window.clearTimeout=id=>{
        if(id===stale?.id){
          stale=undefined;
          window.clearTimeout=cancel;
        }
        return cancel(id);
      };
      const renderer=core.videoRenderer;
      const start=renderer.startPresentationLoop;
      renderer.startPresentationLoop=function(...args){
        renderer.startPresentationLoop=start;
        schedule(()=>{
          if(stale){
            const {id,run}=stale;
            cancel(id);
            window.clearTimeout=cancel;
            run();
          }
          if(core.getState()==="playing")start.apply(renderer,args);
        },180);
      };
    }""",
        refill_timing,
    )
    if refill_timing == "stale-wait":
        page.wait_for_function("()=>window.staleWaitArmed")
    blocked = False
    for route in held:
        route.fallback()
    expect(page.locator(".advanced-state")).to_have_count(0, timeout=12000)
    assert page.evaluate("window.framesWhenWaitCleared") > 0
    if refill_timing == "stale-wait":
        states = page.evaluate("window.refillStates")
        assert "playing" in states
        assert "buffering" not in states[states.index("playing") + 1 :], states

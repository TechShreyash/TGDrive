import { describe, expect, it } from "vitest";
import {
    PlaybackStatusEngine,
    codecError,
    codecName,
    initialVideoLoadState,
    isCodecError,
    playbackDeliveryStatus,
    playbackFileStatusUrl,
    playbackWaitMessage,
    videoIsAdvancing,
    videoLoadTransition,
    videoWaitAllowsRetry,
    type VideoBufferSnapshot,
    type VideoLoadState,
} from "./PlaybackStatusEngine";

function makeBuffer(
    overrides: Partial<VideoBufferSnapshot> = {},
): VideoBufferSnapshot {
    return {
        ranges: [{ start: 0, end: 30 }],
        received: 1024,
        bytesPerSecond: 512,
        measured: true,
        decodedSeconds: 0.5,
        deliveryWaiting: false,
        decodeBound: false,
        softwareDecoding: false,
        ...overrides,
    };
}

describe("PlaybackStatusEngine startup timing and load transitions", () => {
    it("transitions load phases without requiring autoplay and keeps startup waits distinct from playback stalls", () => {
        const opening = videoLoadTransition(
            initialVideoLoadState,
            "engine-loaded",
        );
        expect(opening).toEqual({ phase: "opening", ready: false });
        expect(videoLoadTransition(opening, "trackschange")).toEqual({
            phase: "preparing",
            ready: false,
        });
        expect(videoLoadTransition(initialVideoLoadState, "waiting")).toEqual({
            phase: "preparing",
            ready: false,
        });
        expect(videoLoadTransition(initialVideoLoadState, "pause")).toEqual(
            initialVideoLoadState,
        );

        const ready: VideoLoadState = { phase: "ready", ready: true };
        for (const event of [
            "loadedmetadata",
            "loadeddata",
            "canplay",
            "ready",
        ] as const) {
            expect(videoLoadTransition(initialVideoLoadState, event)).toEqual(
                ready,
            );
        }
        const buffering = videoLoadTransition(ready, "waiting");
        expect(buffering).toEqual({ phase: "buffering", ready: true });
        const seeking = videoLoadTransition(buffering, "seeking");
        expect(seeking).toEqual({ phase: "seeking", ready: true });
        expect(videoLoadTransition(seeking, "seeked")).toEqual(ready);
        expect(videoLoadTransition(buffering, "pause")).toEqual(ready);
        expect(videoLoadTransition(buffering, "playing")).toEqual(ready);
        expect(videoLoadTransition(buffering, "ended")).toEqual(ready);
        expect(videoLoadTransition(ready, "trackschange")).toBe(ready);
        expect(videoLoadTransition(ready, "loadstart")).toEqual({
            phase: "opening",
            ready: false,
        });
    });

    it("tracks startup timing, preserves startup problems across recovery, and clears them on reset", () => {
        let nowMs = 1000;
        const engine = new PlaybackStatusEngine({ now: () => nowMs });
        engine.reset();
        expect(engine.startup).toEqual({ startedAtMs: 1000 });

        nowMs = 1250;
        engine.recordOpening();
        nowMs = 1400;
        engine.recordOpening();
        expect(engine.startup?.openingAtMs).toBe(1250);

        nowMs = 1600;
        engine.recordStartupReconnect();
        expect(engine.startup?.problem).toBe(
            "The video connection was interrupted.",
        );

        nowMs = 2000;
        engine.setPlaybackError("The video could not play.");
        expect(engine.startup).toEqual({
            startedAtMs: 1000,
            openingAtMs: 1250,
            interruptedAtMs: 2000,
            problem: "The video could not play.",
        });

        nowMs = 2600;
        engine.clearPlaybackError();
        engine.transition("loadedmetadata");
        expect(engine.state).toEqual({ phase: "ready", ready: true });
        expect(engine.startup).toEqual({
            startedAtMs: 1000,
            openingAtMs: 1250,
            interruptedAtMs: undefined,
            endedAtMs: 2600,
            problem: "The video could not play.",
        });

        nowMs = 3000;
        engine.reset();
        expect(engine.state).toEqual(initialVideoLoadState);
        expect(engine.startup).toEqual({ startedAtMs: 3000 });
    });
});

describe("PlaybackStatusEngine wait history and render-stall evidence", () => {
    it("preserves render-deadline evidence across presentation clock cancellation and clears it on newer progress or expiry", () => {
        let nowMs = 1000;
        const engine = new PlaybackStatusEngine({ now: () => nowMs });
        engine.reset();
        engine.transition("loadedmetadata");
        engine.recordPlaybackProgress(1100);

        // Render deadline missed while playing, then PresentationClock.cancel() clears it.
        nowMs = 1500;
        engine.recordRenderDeadline(1500);

        nowMs = 2200;
        engine.beginWait(
            "buffering",
            makeBuffer({ presentationDeadlineMissedAtMs: undefined }),
            {
                positionSeconds: 5,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
        );
        expect(engine.transfer?.renderContended).toBe(true);
        expect(engine.lastWait?.buffer?.renderContended).toBe(true);

        // Advancing frame after the old stall prevents stale evidence from firing a new wait.
        nowMs = 2400;
        engine.transition("playing");
        engine.clearPendingWaitIndicators();
        engine.recordPlaybackProgress(2400);

        nowMs = 2700;
        engine.beginWait(
            "buffering",
            makeBuffer({ presentationDeadlineMissedAtMs: undefined }),
            {
                positionSeconds: 6,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
        );
        expect(engine.transfer?.renderContended).toBe(false);

        // Evidence older than 1500 ms expires even without new playback progress.
        nowMs = 3000;
        engine.transition("playing");
        engine.clearPendingWaitIndicators();
        engine.recordRenderDeadline(3000);
        nowMs = 4600;
        engine.beginWait(
            "buffering",
            makeBuffer({ presentationDeadlineMissedAtMs: undefined }),
            {
                positionSeconds: 7,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
        );
        expect(engine.transfer?.renderContended).toBe(false);
    });

    it("tracks wait history across buffering, seeks, and recovery with relative seek bytes", () => {
        let nowMs = 1000;
        const engine = new PlaybackStatusEngine({ now: () => nowMs });
        engine.reset();
        engine.transition("loadedmetadata");

        nowMs = 2000;
        engine.beginWait(
            "buffering",
            makeBuffer({ received: 4000, httpFailure: 503 }),
            {
                positionSeconds: 10,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
        );
        expect(engine.lastWait).toMatchObject({
            phase: "buffering",
            startedAtMs: 2000,
            positionSeconds: 10,
            httpFailure: 503,
            seekAttempt: 0,
        });
        expect(engine.previousWait).toBeNull();

        // Continuing the same buffering wait does not push it into previousWait.
        nowMs = 2500;
        engine.recordBufferProgress(
            makeBuffer({ received: 5000 }),
            true,
            nowMs,
        );
        expect(engine.previousWait).toBeNull();

        // Starting a seek moves the buffering wait into previousWait and baselines received bytes.
        nowMs = 3000;
        engine.beginSeek(5000, false, nowMs);
        nowMs = 3700;
        engine.beginWait("seeking", makeBuffer({ received: 6500 }), {
            positionSeconds: 45,
            offline: false,
            delivery: null,
            expectingVideo: true,
        });
        expect(engine.previousWait).toMatchObject({
            phase: "buffering",
            startedAtMs: 2000,
            endedAtMs: 3700,
            httpFailure: 503,
        });
        expect(engine.lastWait).toMatchObject({
            phase: "seeking",
            startedAtMs: 3700,
            positionSeconds: 45,
            seekAttempt: 1,
        });
        expect(engine.transfer?.received).toBe(1500);

        // A second seek during an active seeking wait preserves its own waitSample and ends the previous wait.
        nowMs = 4000;
        engine.beginSeek(6500, true, nowMs);
        nowMs = 4700;
        engine.beginWait("seeking", makeBuffer({ received: 7200 }), {
            positionSeconds: 80,
            offline: false,
            delivery: null,
            expectingVideo: true,
        });
        expect(engine.previousWait).toMatchObject({
            phase: "seeking",
            startedAtMs: 3700,
            endedAtMs: 4700,
            seekAttempt: 1,
        });
        expect(engine.lastWait).toMatchObject({
            phase: "seeking",
            startedAtMs: 4700,
            positionSeconds: 80,
            seekAttempt: 2,
            buffer: { received: 2200 },
        });

        nowMs = 5500;
        engine.transition("seeked");
        expect(engine.lastWait?.endedAtMs).toBe(5500);
    });

    it("tracks wait activity with cumulative bytes without false progress from relative transfer baselines", () => {
        expect(videoIsAdvancing(12, 12.25, false, false)).toBe(true);
        expect(videoIsAdvancing(12, 12 + 1 / 120, false, false)).toBe(true);
        expect(videoIsAdvancing(12, 12, false, false)).toBe(false);
        expect(videoIsAdvancing(12, 12.25, true, false)).toBe(false);
        expect(videoIsAdvancing(12, 12.25, false, true)).toBe(false);
        expect(videoIsAdvancing(12, 90, false, false)).toBe(false);
        expect(videoIsAdvancing(Number.NaN, 12, false, false)).toBe(false);
        expect(videoWaitAllowsRetry(1000, 14000)).toBe(false);
        expect(videoWaitAllowsRetry(15000, 15000)).toBe(true);
        expect(videoWaitAllowsRetry(0, 59999)).toBe(false);
        expect(videoWaitAllowsRetry(0, 60000)).toBe(true);
        expect(videoWaitAllowsRetry(0, 0)).toBe(false);

        let nowMs = 1000;
        const engine = new PlaybackStatusEngine({ now: () => nowMs });
        const snapshots: number[] = [];
        const unsubscribe = engine.subscribe(() =>
            snapshots.push(engine.getSnapshot().waitSeconds),
        );
        engine.reset(nowMs);
        engine.transition("loadedmetadata", nowMs);

        // Baseline seek at 9000 cumulative bytes, then enter wait at 9000 cumulative bytes.
        nowMs = 2000;
        engine.beginSeek(9000, false, nowMs, {
            received: 9000,
            decodedSeconds: 0.5,
            currentTime: 20,
        });
        nowMs = 2700;
        engine.beginWait(
            "seeking",
            makeBuffer({ received: 9400, decodedSeconds: 0.5 }),
            {
                positionSeconds: 20,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
            nowMs,
        );
        expect(engine.transfer?.received).toBe(400);

        // Sampling at 9400 cumulative bytes (no new data since beginWait) must NOT extend idle activity.
        nowMs = 17700;
        expect(
            engine.sampleWaitClock(
                {
                    received: 9400,
                    decodedSeconds: 0.5,
                    currentTime: 20,
                    paused: false,
                    seeking: true,
                },
                nowMs,
            ),
        ).toEqual({ waitSeconds: 15, slow: true });

        // Resetting wait clock on a new seek resets waitSeconds and slow.
        engine.beginSeek(9400, false, nowMs, {
            received: 9400,
            decodedSeconds: 0.5,
            currentTime: 30,
        });
        expect(engine.waitSeconds).toBe(0);
        expect(engine.slow).toBe(false);

        // Growing cumulative bytes keep slow=false until 60s total wait.
        nowMs = 32700;
        expect(
            engine.sampleWaitClock(
                {
                    received: 9600,
                    decodedSeconds: 0.5,
                    currentTime: 30,
                    paused: false,
                    seeking: true,
                },
                nowMs,
            ),
        ).toEqual({ waitSeconds: 15, slow: false });

        nowMs = 77700;
        expect(
            engine.sampleWaitClock(
                {
                    received: 9700,
                    decodedSeconds: 0.5,
                    currentTime: 30,
                    paused: false,
                    seeking: true,
                },
                nowMs,
            ),
        ).toEqual({ waitSeconds: 60, slow: true });
        expect(snapshots.length).toBeGreaterThan(0);
        unsubscribe();
    });
});

describe("PlaybackStatusEngine diagnostics and wait copy", () => {
    it("parses authorized file-status URLs and Telegram queue delivery phases", () => {
        const origin = "https://drive.example";
        expect(
            playbackFileStatusUrl(
                "/file?path=%2Fid&auth=share&request_id=viewer&preview=1",
                origin,
            ),
        ).toBe("/api/v1/file-status?path=%2Fid&request_id=viewer&auth=share");
        expect(
            playbackFileStatusUrl(
                "https://other.example/file?path=id&request_id=viewer",
                origin,
            ),
        ).toBeNull();
        expect(playbackDeliveryStatus({ phase: "waiting_for_telegram" })).toBe(
            "telegram-queue",
        );
        expect(
            playbackDeliveryStatus({
                phase: "retry_wait",
                code: "TELEGRAM_QUEUE_FULL",
                retry_after: 3,
            }),
        ).toBe("telegram-busy");
        expect(
            playbackDeliveryStatus({
                phase: "retry_wait",
                code: "TELEGRAM_QUEUE_FULL",
                retry_after: 0,
            }),
        ).toBeNull();
        expect(playbackDeliveryStatus({ phase: "receiving" })).toBeNull();

        const buffer = makeBuffer({
            ranges: [{ start: 2, end: 12 }],
            decodeBound: true,
            softwareDecoding: true,
            renderContended: false,
        });
        const wait = {
            offline: false,
            delivery: null,
            bufferingWithoutError: true,
            buffer,
        };
        expect(playbackWaitMessage({ ...wait, position: 1 })).toBeNull();
        expect(playbackWaitMessage({ ...wait, position: 4 })).toContain(
            "decoding",
        );
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: { ...buffer, deliveryWaiting: true },
            }),
        ).toBeNull();
        expect(
            playbackWaitMessage({ ...wait, position: 4, offline: true }),
        ).toContain("offline");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                missing: "Restore it from a backup.",
                buffer: { ...buffer, httpFailure: 404 },
            }),
        ).toBe("Restore it from a backup.");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                delivery: "telegram-queue",
            }),
        ).toBe("Waiting for a Telegram download slot.");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: { ...buffer, httpFailure: 503 },
            }),
        ).toBe("The server returned an error while delivering video data.");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: {
                    ...buffer,
                    decodeBound: false,
                    renderContended: true,
                },
            }),
        ).toBe("This browser is taking longer to display video frames.");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                bufferingWithoutError: false,
                buffer: {
                    ...buffer,
                    decodeBound: false,
                    renderContended: true,
                },
            }),
        ).toBeNull();
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: {
                    ...buffer,
                    decodeBound: false,
                    renderContended: false,
                },
            }),
        ).toBe("Waiting for the next video frame…");
        expect(
            playbackWaitMessage({
                ...wait,
                position: 4,
                buffer: { ...buffer, httpFailure: 408 },
            }),
        ).toBeNull();
    });

    it("formats complete playback diagnostics in-process without DOM access", () => {
        let nowMs = 1000;
        const engine = new PlaybackStatusEngine({
            now: () => nowMs,
            isoTimestamp: () => "2026-12-18T00:00:00.000Z",
            appVersion: "2.3.0",
            buildId: "build123",
        });
        engine.reset(nowMs);
        nowMs = 1250;
        engine.recordOpening(nowMs);
        nowMs = 1500;
        engine.setPlaybackError("The video could not play.", nowMs);

        const interruptedReport = engine.formatReport(null, {
            offline: false,
            delivery: null,
            expectingVideo: false,
        });
        expect(interruptedReport).toContain("Build: 2.3.0 (build123)");
        expect(interruptedReport).toContain(
            "Captured at: 2026-12-18T00:00:00.000Z",
        );
        expect(interruptedReport).toContain("Player state: error");
        expect(interruptedReport).toContain("Player setup: 0.25 s");
        expect(interruptedReport).toContain(
            "Media opening and preparation: 0.25 s (interrupted)",
        );
        expect(interruptedReport).toContain(
            "Problem during startup: The video could not play.",
        );

        nowMs = 2000;
        engine.clearPlaybackError(nowMs);
        engine.transition("loadedmetadata", nowMs);
        engine.recordFrame(12.34);
        engine.recordRenderDeadline(2400);
        nowMs = 2500;
        engine.beginWait(
            "buffering",
            makeBuffer({
                ranges: [{ start: 10, end: 25 }],
                received: 4096,
                bytesPerSecond: 1024,
                decodedSeconds: 0.2,
                softwareDecoding: true,
                httpFailure: 503,
            }),
            {
                positionSeconds: 12,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
            nowMs,
        );
        nowMs = 3100;
        engine.beginSeek(4096, false, nowMs);
        engine.beginWait(
            "seeking",
            makeBuffer({ ranges: [{ start: 20, end: 35 }], received: 5120 }),
            {
                positionSeconds: 22,
                offline: false,
                delivery: null,
                expectingVideo: true,
            },
            nowMs,
        );

        nowMs = 4100;
        const fullReport = engine.formatReport(
            {
                formatName: "matroska,webm",
                videoCodec: "hev1.1.6.L150",
                videoWidth: 1920,
                videoHeight: 1080,
                audioCodec: "opus",
                currentTime: 22.5,
                playbackRate: 1.5,
                framesPresented: 312,
                audioContextState: "running",
                buffer: makeBuffer({
                    ranges: [{ start: 20, end: 35 }],
                    received: 5120,
                    bytesPerSecond: 2048,
                    softwareDecoding: true,
                    renderContended: true,
                }),
            },
            {
                offline: false,
                delivery: null,
                expectingVideo: true,
                positionSeconds: 22.5,
            },
            nowMs,
        );
        expect(fullReport).toContain("Media opening and preparation: 0.75 s");
        expect(fullReport).toContain("Container: Matroska / WebM");
        expect(fullReport).toContain("Video codec: hev1");
        expect(fullReport).toContain("Video dimensions: 1920 × 1080");
        expect(fullReport).toContain("Video decoding: Software");
        expect(fullReport).toContain("Audio codec: opus");
        expect(fullReport).toContain("Position: 22.50 s");
        expect(fullReport).toContain("Rate: 1.50×");
        expect(fullReport).toContain(
            "Last playback wait: Seeking in progress for 1.00 s",
        );
        expect(fullReport).toContain(
            "Previous playback wait: Buffering ended after 0.60 s at 12.00 s",
        );
        expect(fullReport).toContain(
            "Range response during previous wait: HTTP 503",
        );
        expect(fullReport).toContain("Last presented frame: 12.34 s");
        expect(fullReport).toContain(
            "Frames presented since seek or reset: 312",
        );
        expect(fullReport).toContain(
            "Delivery: 5120 bytes received, 2048 bytes/s",
        );
        expect(fullReport).toContain("Browser rendering delay: Observed");
        expect(fullReport).toContain("Audio context: running");
    });
});

describe("codec names", () => {
    it("names known codecs and never repeats text from the file", () => {
        expect(codecName("hvc1.2.4.L150")).toBe("HEVC (H.265)");
        expect(codecName("pcm_s24le")).toBe("PCM");
        expect(codecName("<b>my-secret</b>")).toBeUndefined();
        expect(codecName("constructor")).toBeUndefined();
        expect(codecError("wmv3")).toContain("This video uses WMV 9.");
        expect(codecError("my-secret")).not.toContain("my-secret");
        expect(isCodecError(codecError("wmv3"))).toBe(true);
        expect(isCodecError(codecError())).toBe(true);
        expect(isCodecError("The video could not play.")).toBe(false);
    });

    it("separates unknown and missing codecs and reports corrections", () => {
        const report = new PlaybackStatusEngine().formatReport(
            {
                videoCodec: "my-secret",
                pictureBehindSeconds: 0.04,
                pictureSync: {
                    worstSeconds: 2.914,
                    skips: 1,
                    pauses: 1,
                    stopped: true,
                },
                buffer: makeBuffer(),
            },
            { offline: false, delivery: null, expectingVideo: true },
        );
        expect(report).toContain("Video codec: Unknown");
        expect(report).not.toContain("my-secret");
        expect(report).toContain("Audio codec: Unavailable");
        expect(report).toContain("Video decoding: Browser");
        expect(report).toContain("Picture behind sound: 0.04 s, most 2.91 s");
        expect(report).toContain(
            "Picture corrections: 1 skipped ahead, 1 paused together, then stopped",
        );
    });
});

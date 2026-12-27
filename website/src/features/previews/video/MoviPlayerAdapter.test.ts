import { afterEach, describe, expect, it, vi } from "vitest";
import type { MoviElement, SubtitleRenderer } from "movi-player/element/slim";
import type { PinnedMoviCore } from "./moviPlayerContracts";
import {
    MoviPlayerAdapter,
    catchUpPicture,
    decodesHeavyVideoInSoftware,
    holdVideoForBuffering,
    installMoviStyles,
    pictureLagSeconds,
    readMoviDiagnosticsMedia,
    unavailableVideoCodec,
    unplayableAudio,
    videoBufferSnapshot,
    videoHasChapters,
    videoResumeTime,
    videoSourceMemoryBudgetMiB,
} from "./MoviPlayerAdapter";

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe("MoviPlayerAdapter CSP addStyles hook", () => {
    it("intercepts style insertion into adoptedStyleSheets, strips @import, and stays idempotent", () => {
        class FakeShadowRoot {
            #sheets: CSSStyleSheet[] = [];
            get adoptedStyleSheets() {
                return this.#sheets;
            }
            set adoptedStyleSheets(value: CSSStyleSheet[]) {
                this.#sheets = value;
            }
            host = { tagName: "MOVI-PLAYER" };
            querySelector = vi.fn(() => null);
        }
        class FakeStyleElement {
            textContent: string | null = "";
        }
        class FakeStyleSheet {
            css = "";
            replaceSync(text: string) {
                this.css = text;
            }
        }
        vi.stubGlobal("ShadowRoot", FakeShadowRoot);
        vi.stubGlobal("HTMLStyleElement", FakeStyleElement);
        vi.stubGlobal("CSSStyleSheet", FakeStyleSheet);

        const shadow = new FakeShadowRoot();
        const originalAddStyles = vi.fn(function (target: ShadowRoot) {
            const font = target.querySelector("style[data-movi-font]");
            expect(font).toBe(shadow.host);
            const style = new FakeStyleElement();
            style.textContent =
                '@import url("https://fonts.example/css"); .movi-btn{color:#fff}';
            target.appendChild(style as unknown as Node);
        });

        class FakeMoviElement {
            addStyles(target: ShadowRoot) {
                originalAddStyles(target);
            }
        }

        installMoviStyles(
            FakeMoviElement as unknown as typeof MoviElement,
            ".custom-focus{outline:none}",
        );
        installMoviStyles(
            FakeMoviElement as unknown as typeof MoviElement,
            ".custom-focus{outline:none}",
        );

        const instance = new FakeMoviElement();
        instance.addStyles(shadow as unknown as ShadowRoot);

        expect(originalAddStyles).toHaveBeenCalledOnce();
        expect(shadow.adoptedStyleSheets).toHaveLength(2);
        expect(
            (shadow.adoptedStyleSheets[0] as unknown as FakeStyleSheet).css,
        ).toBe(" .movi-btn{color:#fff}");
        expect(
            (shadow.adoptedStyleSheets[1] as unknown as FakeStyleSheet).css,
        ).toContain(".custom-focus{outline:none}");
    });

    it("rejects unexpected non-style elements and missing adoptedStyleSheets support", () => {
        class FakeShadowRoot {
            #sheets: CSSStyleSheet[] = [];
            get adoptedStyleSheets() {
                return this.#sheets;
            }
            set adoptedStyleSheets(value: CSSStyleSheet[]) {
                this.#sheets = value;
            }
            host = {};
            querySelector = vi.fn(() => null);
        }
        class FakeStyleElement {
            textContent: string | null = "";
        }
        class FakeStyleSheet {
            replaceSync() {}
        }
        vi.stubGlobal("ShadowRoot", FakeShadowRoot);
        vi.stubGlobal("HTMLStyleElement", FakeStyleElement);
        vi.stubGlobal("CSSStyleSheet", FakeStyleSheet);

        class BadStyleMoviElement {
            addStyles(shadow: ShadowRoot) {
                shadow.appendChild({ tagName: "SCRIPT" } as unknown as Node);
            }
        }
        installMoviStyles(BadStyleMoviElement as unknown as typeof MoviElement);
        expect(() =>
            new BadStyleMoviElement().addStyles(
                new FakeShadowRoot() as unknown as ShadowRoot,
            ),
        ).toThrow("Unexpected enhanced-player style content.");

        vi.stubGlobal("ShadowRoot", class UnsupportedShadow {});
        class UnsupportedElement {
            addStyles() {}
        }
        expect(() =>
            installMoviStyles(
                UnsupportedElement as unknown as typeof MoviElement,
            ),
        ).toThrow("Enhanced playback is unavailable in this browser.");
    });
});

describe("MoviPlayerAdapter buffering hold and codec/buffer inspection", () => {
    function makeEngine(state = "playing"): PinnedMoviCore {
        return {
            getState: () => state as ReturnType<PinnedMoviCore["getState"]>,
            getBindAV: () => true,
            hasPicture: true,
            isAudioOnly: () => false,
            isPastVideoEnd: () => false,
            isBackgrounded: false,
            isPiPActive: false,
            eofReached: false,
            _eofFlushRequested: true,
            _eofFlushSeq: 1,
            _eofFlushSettledSeq: 1,
            videoDecoder: { queueSize: 0 },
            videoRenderer: {
                getQueueSize: () => 0,
                getHeadFrameTime: () => -1,
                currentTime: 10,
                stopPresentationLoop: vi.fn(),
            },
            audioRenderer: {
                suspendForBuffering: vi.fn(),
                getAudioClock: () => 12,
                audioContext: { state: "running" },
            },
            clock: { pause: vi.fn() },
            stateManager: { setState: vi.fn() },
            cancelBlackFrameWatchdog: vi.fn(),
            wasPlayingBeforeRebuffer: false,
            _bufferingEntryTime: 0,
            _bufferingSelfInflicted: true,
            _bufferingSupplyIsFine: true,
            _soundCarryingAlone: true,
            _lastSeekResumeAt: 0,
            _lastRateChangeAt: 0,
            hasAudioThatCanPlay: () => true,
            resyncVideoToAudio: vi.fn(async () => {}),
            getChapters: () => [],
            getVideoTracks: () => [],
            getMediaInfo: () => null,
            getRenderHealth: () => null,
            pictureRunwaySeconds: () => 0,
            deliveryStarved: () => false,
            isDecodeBound: () => false,
            isSoftwareDecoding: () => false,
            trackManager: {
                getActiveVideoTrack: () => null,
                getActiveAudioTrack: () => null,
                getTracks: () => [],
                getActiveSubtitleTrack: () => null,
            },
            seek: vi.fn(async () => {}),
            on: vi.fn(),
            off: vi.fn(),
            resetClockToStartForPoster: vi.fn(),
            getPreviewFrame: vi.fn(async () => null),
            stopPreviewFill: vi.fn(),
            isPreviewGenerating: false,
            initPreviewPipeline: vi.fn(async () => {}),
        };
    }

    it("measures how late the picture is", () => {
        expect(pictureLagSeconds(makeEngine(), 1, 1 / 24, 10000)).toBe(2);
    });

    it("does not call a picture late before the next one is due", () => {
        const core = makeEngine();
        core.videoRenderer.getHeadFrameTime = () => 15;
        expect(pictureLagSeconds(core, 1, 5, 10000)).toBe(0);
        core.videoRenderer.getHeadFrameTime = () => -1;
        expect(pictureLagSeconds(core, 1, 5, 10000)).toBe(0);
    });

    it("cannot judge the picture while paused, hidden, silent, sped up or just after a seek", () => {
        const lag = (
            overrides: Partial<PinnedMoviCore>,
            rate = 1,
            state = "playing",
        ) =>
            pictureLagSeconds(
                { ...makeEngine(state), ...overrides },
                rate,
                1 / 24,
                10000,
            );
        expect(lag({}, 1, "paused")).toBeNull();
        expect(lag({}, 1, "buffering")).toBeNull();
        expect(lag({}, 1.5)).toBeNull();
        expect(lag({ isBackgrounded: true })).toBeNull();
        expect(lag({ isAudioOnly: () => true })).toBeNull();
        expect(lag({ hasAudioThatCanPlay: () => false })).toBeNull();
        expect(lag({ _lastSeekResumeAt: 9000 })).toBeNull();
        expect(lag({ _lastRateChangeAt: 7000 })).toBeNull();
        expect(lag({ isBackgrounded: true, isPiPActive: true })).toBe(2);
    });

    it("holds sound for a catch-up only when asked", async () => {
        const skipped = makeEngine();
        catchUpPicture(skipped, 2000, false);
        expect(skipped.resyncVideoToAudio).toHaveBeenCalledOnce();
        expect(
            skipped.audioRenderer.suspendForBuffering,
        ).not.toHaveBeenCalled();

        let state = "playing";
        const held = makeEngine();
        held.getState = () => state as ReturnType<PinnedMoviCore["getState"]>;
        held.stateManager.setState = (next) => (state = next);
        catchUpPicture(held, 2000, true);
        expect(held.audioRenderer.suspendForBuffering).toHaveBeenCalledOnce();
        await Promise.resolve();
        // Once for the hold, and once for the jump that restarts painting.
        expect(held.videoRenderer.stopPresentationLoop).toHaveBeenCalledTimes(
            2,
        );
    });

    it("warns about software HEVC only from 1080p", () => {
        const heavy = (codec: string, height: number, software = true) => {
            const core = makeEngine();
            core.isSoftwareDecoding = () => software;
            core.trackManager.getActiveVideoTrack = () => ({
                codec,
                width: 0,
                height,
            });
            return decodesHeavyVideoInSoftware(core);
        };
        expect(heavy("hevc", 1080)).toBe(true);
        expect(heavy("hvc1.2.4.L150", 2160)).toBe(true);
        expect(heavy("hevc", 720)).toBe(false);
        expect(heavy("hevc", 1080, false)).toBe(false);
        expect(heavy("h264", 1080)).toBe(false);
    });

    it("offers a different audio codec that has not failed yet", () => {
        const core = makeEngine();
        const tracks = [
            { id: 0, type: "video", codec: "h264" },
            { id: 1, type: "audio", codec: "tta" },
            { id: 2, type: "audio", codec: "tta", label: "Commentary" },
            { id: 3, type: "audio", codec: "alac", language: "eng" },
            { id: 4, type: "audio", codec: "aac" },
        ];
        core.trackManager.getTracks = () => tracks;
        expect(unplayableAudio(core)).toBeNull();
        core.unplayableAudioTrack = tracks[1];
        expect(unplayableAudio(core)).toEqual({
            trackId: 1,
            codec: "tta",
            alternative: { id: 3, label: "ENG" },
        });
        expect(
            unplayableAudio(core, new Set(["tta", "alac"]))?.alternative,
        ).toEqual({ id: 4, label: "Track 4" });
        expect(
            unplayableAudio(core, new Set(["tta", "alac", "aac"]))?.alternative,
        ).toBeNull();
    });

    it("holds scheduled audio and clock when playing with bound picture", () => {
        const core = makeEngine();
        holdVideoForBuffering(core, 2000);
        expect(core.stateManager.setState).toHaveBeenCalledWith("buffering");
        expect(core.clock.pause).toHaveBeenCalledOnce();
        expect(core.audioRenderer.suspendForBuffering).toHaveBeenCalledOnce();
        expect(core.videoRenderer.stopPresentationLoop).toHaveBeenCalledOnce();
        expect(core.cancelBlackFrameWatchdog).toHaveBeenCalledOnce();
        expect(core.wasPlayingBeforeRebuffer).toBe(true);
        expect(core._bufferingEntryTime).toBe(2000);
        expect(core._soundCarryingAlone).toBe(false);
        expect(core._bufferingSelfInflicted).toBe(false);
        expect(core._bufferingSupplyIsFine).toBe(false);
    });

    it("does not change paused, seeking, buffering, ended, or error playback intent", () => {
        for (const state of [
            "paused",
            "seeking",
            "buffering",
            "ended",
            "error",
        ]) {
            const core = makeEngine(state);
            holdVideoForBuffering(core, 2000);
            expect(core.clock.pause).not.toHaveBeenCalled();
            expect(core.wasPlayingBeforeRebuffer).toBe(false);
        }
    });

    it("does not hold hidden, audio-only, un-bound, no-picture, past-end, or fully drained EOF playback", () => {
        for (const overrides of [
            { isBackgrounded: true },
            { getBindAV: () => false },
            { hasPicture: false },
            { isAudioOnly: () => true },
            { isPastVideoEnd: () => true },
            { eofReached: true },
        ]) {
            const core = { ...makeEngine(), ...overrides };
            holdVideoForBuffering(core, 2000);
            expect(core.clock.pause).not.toHaveBeenCalled();
        }
    });

    it("still holds a frozen PiP picture or EOF with pictures left to decode", () => {
        for (const overrides of [
            { isBackgrounded: true, isPiPActive: true },
            { eofReached: true, videoDecoder: { queueSize: 2 } },
            { eofReached: true, _eofFlushSettledSeq: 0 },
            { eofReached: true, _eofFlushRequested: false },
        ]) {
            const core = { ...makeEngine(), ...overrides };
            holdVideoForBuffering(core, 2000);
            expect(core.clock.pause).toHaveBeenCalledOnce();
        }
    });

    it("extracts typed diagnostics media and buffer snapshots without leaking Movi internals", () => {
        const element = {
            duration: 120,
            currentTime: 45,
            playbackRate: 1.5,
            buffered: { length: 1, start: () => 40, end: () => 80 },
            player: {
                getMediaInfo: () => ({
                    formatName: "matroska,webm",
                    tracks: [],
                }),
                trackManager: {
                    getActiveVideoTrack: () => ({
                        codec: "hvc1.1.6.L150",
                        width: 1920,
                        height: 1080,
                    }),
                    getActiveAudioTrack: () => ({ codec: "opus" }),
                },
                getRenderHealth: () => ({
                    hostContended: true,
                    framesPresented: 90,
                    presentationDeadlineMissedAtMs: 1234,
                }),
                pictureRunwaySeconds: () => 0.75,
                deliveryStarved: () => false,
                isDecodeBound: () => true,
                isSoftwareDecoding: () => true,
                audioRenderer: { audioContext: { state: "running" } },
                getSource: () => ({
                    getNetworkStats: () => ({
                        totalBytes: 4194304,
                        currentSpeed: 524288,
                    }),
                    lastRangeHttpStatus: 503,
                }),
            },
        };
        const snapshot = videoBufferSnapshot(
            element as unknown as Parameters<typeof videoBufferSnapshot>[0],
        );
        expect(snapshot).toEqual({
            ranges: [{ start: 40, end: 80 }],
            received: 4194304,
            bytesPerSecond: 524288,
            measured: true,
            decodedSeconds: 0.75,
            deliveryWaiting: false,
            httpFailure: 503,
            decodeBound: true,
            presentationDeadlineMissedAtMs: 1234,
            softwareDecoding: true,
        });
        expect(
            readMoviDiagnosticsMedia(
                element as unknown as Parameters<
                    typeof readMoviDiagnosticsMedia
                >[0],
            ),
        ).toEqual({
            formatName: "matroska,webm",
            videoCodec: "hvc1.1.6.L150",
            videoWidth: 1920,
            videoHeight: 1080,
            audioCodec: "opus",
            audioUnplayable: false,
            currentTime: 45,
            playbackRate: 1.5,
            framesPresented: 90,
            audioContextState: "running",
            buffer: snapshot,
        });
    });

    it("detects rejected video decoders, bounds memory budget, chapters, and resume time", () => {
        const tracks = [{ type: "video", codec: "msmpeg4v3" }];
        expect(
            unavailableVideoCodec({
                ...makeEngine(),
                videoDecoder: { queueSize: 0, configured: false },
                getMediaInfo: () => ({ tracks }),
            }),
        ).toBe("msmpeg4v3");
        expect(
            unavailableVideoCodec({
                ...makeEngine(),
                videoDecoder: { queueSize: 0, configured: true },
                getMediaInfo: () => ({ tracks }),
            }),
        ).toBeNull();
        expect(
            unavailableVideoCodec({
                ...makeEngine(),
                videoDecoder: { queueSize: 0 },
                getMediaInfo: () => ({ tracks }),
            }),
        ).toBeNull();
        expect(unavailableVideoCodec(null)).toBeNull();
        for (const mediaTracks of [
            [{ type: "audio", codec: "aac" }],
            [{ type: "video", codec: "mjpeg", isAttachedPic: true }],
        ]) {
            expect(
                unavailableVideoCodec({
                    ...makeEngine(),
                    videoDecoder: { queueSize: 0, configured: false },
                    getMediaInfo: () => ({ tracks: mediaTracks }),
                }),
            ).toBeNull();
        }

        for (const [memory, ceiling] of [
            [0.25, 32],
            [0.5, 32],
            [1, 64],
            [2, 128],
            [4, 256],
            [8, 512],
            [16, 512],
        ]) {
            expect(videoSourceMemoryBudgetMiB(memory)).toBe(ceiling);
        }
        for (const invalid of [
            undefined,
            0,
            -1,
            Number.NaN,
            Number.POSITIVE_INFINITY,
        ]) {
            expect(videoSourceMemoryBudgetMiB(invalid)).toBe(128);
        }

        expect(
            videoHasChapters(
                [
                    { start: 0 },
                    { start: 12.5 },
                    { start: Number.NaN },
                    { start: 40 },
                ],
                30,
            ),
        ).toBe(true);
        expect(videoHasChapters([], 30)).toBe(false);
        expect(videoHasChapters([{ start: -1 }, { start: 40 }], 30)).toBe(
            false,
        );
        expect(videoHasChapters([{ start: Number.NaN }], 30)).toBe(false);
        expect(videoHasChapters([{ start: 12 }], Number.NaN)).toBe(true);

        expect(videoResumeTime(37.5)).toBe(37.5);
        expect(videoResumeTime(37.5, 0)).toBe(37.5);
        expect(videoResumeTime(37.5, Number.NaN)).toBe(37.5);
        expect(videoResumeTime(37.5, 80)).toBe(37.5);
        expect(videoResumeTime(37.5, 30)).toBe(29.9);
        expect(videoResumeTime(37.5, 0.05)).toBe(0);
        expect(videoResumeTime(-1, 30)).toBe(0);
        expect(videoResumeTime(Number.NaN, 30)).toBe(0);
        expect(videoResumeTime(Number.POSITIVE_INFINITY, 30)).toBe(0);
    });

    it("evaluates picture expectation across audio-only, video tail, cover art, and hidden PiP", () => {
        const adapter = new MoviPlayerAdapter();
        let audioOnly = false;
        let pastVideoEnd = false;
        let pip = false;
        let mediaInfo: { formatName?: string } | null = { formatName: "mp4" };
        let videoTracks: { isAttachedPic?: boolean }[] = [
            { isAttachedPic: false },
        ];
        adapter.attachElement({
            player: {
                getMediaInfo: () => mediaInfo,
                isAudioOnly: () => audioOnly,
                isPastVideoEnd: () => pastVideoEnd,
                get isPiPActive() {
                    return pip;
                },
                getVideoTracks: () => videoTracks,
            },
        } as unknown as MoviElement);

        expect(adapter.isExpectingVideo(false)).toBe(true);
        expect(adapter.isExpectingVideo(true)).toBe(false);
        pip = true;
        expect(adapter.isExpectingVideo(true)).toBe(true);
        audioOnly = true;
        expect(adapter.isExpectingVideo(false)).toBe(false);
        audioOnly = false;
        pastVideoEnd = true;
        expect(adapter.isExpectingVideo(false)).toBe(false);
        pastVideoEnd = false;
        videoTracks = [{ isAttachedPic: true }];
        expect(adapter.isExpectingVideo(false)).toBe(false);
        videoTracks = [{ isAttachedPic: false }];
        mediaInfo = null;
        expect(adapter.isExpectingVideo(false)).toBe(false);
    });

    it("merges, clamps, and reports buffer ranges without leaking percentage estimates", () => {
        const makeSnapshot = (
            ranges: [number, number][],
            duration = 100,
            totalBytes = 4194304,
            currentSpeed = 524288,
        ) =>
            videoBufferSnapshot({
                duration,
                currentTime: 45,
                buffered: {
                    length: ranges.length,
                    start: (index) => ranges[index]![0],
                    end: (index) => ranges[index]![1],
                },
                player: {
                    getSource: () => ({
                        getNetworkStats: () => ({ totalBytes, currentSpeed }),
                    }),
                },
            });

        const disjoint = makeSnapshot([
            [0, 10],
            [40, 60],
        ]);
        expect(disjoint.ranges).toEqual([
            { start: 0, end: 10 },
            { start: 40, end: 60 },
        ]);
        expect(disjoint).not.toHaveProperty("percent");
        expect(disjoint).not.toHaveProperty("ahead");

        expect(
            makeSnapshot([
                [40, 60],
                [50, 120],
                [90, 80],
                [Number.NaN, 3],
            ]).ranges,
        ).toEqual([{ start: 40, end: 100 }]);

        const unknownStats = makeSnapshot(
            [[0, 100]],
            100,
            Number.NaN,
            Number.POSITIVE_INFINITY,
        );
        expect(unknownStats.measured).toBe(false);
        expect(unknownStats.received).toBe(0);
        expect(unknownStats.bytesPerSecond).toBe(0);
    });
});

describe("MoviPlayerAdapter subtitle and attempt lifecycle", () => {
    it("mounts MovTextRenderer for mov_text/tx3g, swaps it off on other codecs, and cleans up on dispose", () => {
        let activeSubtitle: { id: number; codec: string } | null = {
            id: 2,
            codec: "mov_text",
        };
        const installedRenderers: (SubtitleRenderer | null)[] = [];
        const removed = vi.fn();
        const cancelledFrames: number[] = [];
        let frameRequestId = 0;

        const fakeElement = Object.assign(new EventTarget(), {
            player: {
                trackManager: {
                    getActiveSubtitleTrack: () => activeSubtitle,
                },
            },
            setSubtitleRenderer: vi.fn((renderer: SubtitleRenderer | null) => {
                installedRenderers.push(renderer);
            }),
            setAttribute: vi.fn(),
            remove: removed,
            requestVideoFrameCallback: vi.fn(() => ++frameRequestId),
            cancelVideoFrameCallback: vi.fn((id: number) =>
                cancelledFrames.push(id),
            ),
        }) as unknown as MoviElement;

        vi.stubGlobal("URL", {
            createObjectURL: vi.fn(() => "blob:poster-1"),
            revokeObjectURL: vi.fn(),
        });

        const adapter = new MoviPlayerAdapter();
        adapter.attachElement(fakeElement);
        adapter.setPoster(new Blob(["jpeg"]));
        expect(adapter.hasPoster).toBe(true);

        adapter.syncSubtitleRenderer();
        expect(installedRenderers).toHaveLength(1);
        expect(installedRenderers[0]).toBeTruthy();

        // Calling again while still mov_text reuses the same renderer instance.
        adapter.syncSubtitleRenderer();
        expect(installedRenderers).toHaveLength(1);

        // Switching to SRT clears and destroys the MovTextRenderer.
        activeSubtitle = { id: 3, codec: "srt" };
        adapter.syncSubtitleRenderer();
        expect(installedRenderers).toHaveLength(2);
        expect(installedRenderers[1]).toBeNull();

        // Switching back to tx3g mounts a new MovTextRenderer, which dispose cleans up.
        activeSubtitle = { id: 4, codec: "tx3g" };
        adapter.syncSubtitleRenderer();
        expect(installedRenderers).toHaveLength(3);
        expect(installedRenderers[2]).toBeTruthy();

        adapter.observeFrames(() => {});
        const beforeDispose = vi.fn();
        adapter.dispose(beforeDispose);
        expect(beforeDispose).toHaveBeenCalledOnce();
        expect(installedRenderers[3]).toBeNull();
        expect(cancelledFrames).toEqual([1]);
        expect(removed).toHaveBeenCalledOnce();
        expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:poster-1");
        expect(adapter.disposed).toBe(true);
    });

    it("owns representative poster seek guard, buffer bar sync, and event helpers", () => {
        const core = {
            resetClockToStartForPoster: vi.fn(),
            seek: vi.fn(async () => {}),
            on: vi.fn(),
            off: vi.fn(),
        };
        const bar = {
            title: "",
            style: { left: "", width: "" },
        };
        const element = Object.assign(new EventTarget(), {
            duration: 100,
            player: core,
            removeAttribute: vi.fn(),
            shadowRoot: {
                querySelector: vi.fn(() => bar),
            },
        });
        const originalReset = core.resetClockToStartForPoster;
        const adapter = new MoviPlayerAdapter();
        adapter.attachElement(element as unknown as MoviElement);

        const detach = adapter.guardRepresentativePosterSeek();
        core.resetClockToStartForPoster();
        expect(originalReset).toHaveBeenCalledOnce();
        detach();
        expect(core.resetClockToStartForPoster).toBe(originalReset);

        const detachSeek = adapter.guardRepresentativePosterSeek();
        element.dispatchEvent(new Event("seeking"));
        core.resetClockToStartForPoster();
        expect(originalReset).toHaveBeenCalledOnce();
        expect(element.removeAttribute).toHaveBeenCalledWith("postertime");
        detachSeek();

        const detachPlay = adapter.guardRepresentativePosterSeek();
        element.dispatchEvent(new Event("play"));
        expect(core.seek).toHaveBeenCalledExactlyOnceWith(0);
        detachPlay();

        adapter.syncBufferProgressBar({
            ranges: [{ start: 20, end: 50 }],
            received: 1024,
            bytesPerSecond: 512,
            measured: true,
            decodedSeconds: 0,
            deliveryWaiting: false,
            decodeBound: false,
            softwareDecoding: false,
        });
        expect(bar.title).toBe("Loaded video (approximate)");
        expect(bar.style.left).toBe("20%");
        expect(bar.style.width).toBe("30%");

        expect(
            MoviPlayerAdapter.isReconnectEvent(
                new CustomEvent("errordisplay", {
                    detail: { title: "Reconnecting…" },
                }),
            ),
        ).toBe(true);
        expect(
            MoviPlayerAdapter.isReconnectEvent(
                new CustomEvent("errordisplay", { detail: { title: "Fatal" } }),
            ),
        ).toBe(false);
        expect(
            MoviPlayerAdapter.seekEventTarget(
                new CustomEvent("seeking", { detail: 42.5 }),
            ),
        ).toBe(42.5);
        expect(
            MoviPlayerAdapter.stateChangePhase(
                new CustomEvent("statechange", { detail: "buffering" }),
            ),
        ).toBe("buffering");
    });
});

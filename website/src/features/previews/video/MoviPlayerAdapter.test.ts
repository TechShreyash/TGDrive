import { afterEach, describe, expect, it, vi } from "vitest";
import type { MoviElement, SubtitleRenderer } from "movi-player/element/slim";
import {
    MoviPlayerAdapter,
    holdVideoForBuffering,
    installMoviStyles,
    readMoviDiagnosticsMedia,
    unavailableVideoCodec,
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
    function makeEngine(state = "playing") {
        return {
            getState: () => state,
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
                stopPresentationLoop: vi.fn(),
            },
            audioRenderer: {
                suspendForBuffering: vi.fn(),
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
        };
    }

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

    it("does not hold paused, audio-only, backgrounded non-PiP, or fully drained EOF playback", () => {
        for (const overrides of [
            { getState: () => "paused" },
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
            currentTime: 45,
            playbackRate: 1.5,
            framesPresented: 90,
            audioContextState: "running",
            buffer: snapshot,
        });
    });

    it("detects rejected video decoders, bounds memory budget, chapters, and resume time", () => {
        expect(
            unavailableVideoCodec({
                videoDecoder: { configured: false },
                getMediaInfo: () => ({
                    tracks: [{ type: "video", codec: "msmpeg4v3" }],
                }),
            }),
        ).toBe("msmpeg4v3");
        expect(
            unavailableVideoCodec({
                videoDecoder: { configured: false },
                getMediaInfo: () => ({
                    tracks: [
                        { type: "video", codec: "mjpeg", isAttachedPic: true },
                    ],
                }),
            }),
        ).toBeNull();
        expect(videoSourceMemoryBudgetMiB(0.5)).toBe(32);
        expect(videoSourceMemoryBudgetMiB(4)).toBe(256);
        expect(videoSourceMemoryBudgetMiB(undefined)).toBe(128);
        expect(videoHasChapters([{ start: 12.5 }, { start: 40 }], 30)).toBe(
            true,
        );
        expect(videoHasChapters([{ start: 40 }], 30)).toBe(false);
        expect(videoResumeTime(37.5, 30)).toBe(29.9);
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
});

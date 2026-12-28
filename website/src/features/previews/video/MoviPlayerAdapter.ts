import type { MoviElement, MoviPlayer } from "movi-player/element/slim";
import wasmUrl from "movi-player/movi.wasm?url";
import advancedStyles from "./AdvancedVideo.css?inline";
import MovTextRenderer, { isMovTextCodec } from "./MovTextRenderer";
import type {
    PlaybackDiagnosticsMedia,
    VideoBufferSnapshot,
} from "./PlaybackStatusEngine";
import { attachVideoGestures } from "./videoPlayerGestures";
import { installVideoPlayerPip } from "./videoPlayerPip";
import {
    attachVideoPresentation,
    installVideoPresentation,
    refreshVideoActions,
    videoFramePeriod,
} from "./videoPlayerPresentation";
import { attachVideoStoryboard } from "./videoStoryboard";
import {
    pinnedMoviCore,
    pinnedMoviElement,
    pinnedMoviPrototype,
    type PinnedMoviCore,
    type PinnedMoviSource,
} from "./moviPlayerContracts";
import {
    PictureSyncGuard,
    type PictureLag,
    type PictureSyncAction,
} from "./pictureSync";

const styledPrototypes = new WeakSet<object>();

/** Fetch the engine while the player's own script is still on its way. */
export function preloadVideoEngine(): void {
    const id = "video-engine-preload";
    if (document.getElementById(id)) return;
    const link = document.createElement("link");
    link.id = id;
    link.rel = "preload";
    link.as = "fetch";
    // The player asks with same-origin credentials, which this must match.
    link.crossOrigin = "anonymous";
    link.href = wasmUrl;
    document.head.append(link);
}

/** Compatibility adapter for pinned 0.4.1: retain strict style CSP and local fonts. */
export function installMoviStyles(
    constructor: typeof MoviElement,
    extraStyles = advancedStyles,
): void {
    const prototype = pinnedMoviPrototype(constructor);
    if (styledPrototypes.has(prototype)) return;
    const original = prototype.addStyles;
    if (
        typeof original !== "function" ||
        typeof ShadowRoot === "undefined" ||
        !("adoptedStyleSheets" in ShadowRoot.prototype)
    ) {
        throw new Error("Enhanced playback is unavailable in this browser.");
    }
    prototype.addStyles = function (shadow: ShadowRoot) {
        const sheets: CSSStyleSheet[] = [];
        // The library writes its static stylesheet and optional Google-font import
        // through these two methods. Never insert either inline stylesheet in the DOM.
        const target = {
            querySelector(selector: string) {
                return selector === "style[data-movi-font]"
                    ? shadow.host
                    : shadow.querySelector(selector);
            },
            appendChild(node: Node) {
                if (!(node instanceof HTMLStyleElement)) {
                    throw new Error(
                        "Unexpected enhanced-player style content.",
                    );
                }
                const sheet = new CSSStyleSheet();
                sheet.replaceSync(
                    (node.textContent || "").replace(/@import[^;]+;/g, ""),
                );
                sheets.push(sheet);
                return node;
            },
        };
        original.call(this, target as unknown as ShadowRoot);
        const focus = new CSSStyleSheet();
        focus.replaceSync(
            "button:focus-visible,input:focus-visible,select:focus-visible,[tabindex]:focus-visible{outline:2px solid #b9c6ff!important;outline-offset:3px!important}" +
                extraStyles,
        );
        shadow.adoptedStyleSheets = [
            ...shadow.adoptedStyleSheets,
            ...sheets,
            focus,
        ];
    };
    styledPrototypes.add(prototype);
}

/** A coarse device hint, not a measurement of currently free browser memory. */
export function videoSourceMemoryBudgetMiB(deviceMemoryGiB?: number): number {
    if (
        deviceMemoryGiB === undefined ||
        !Number.isFinite(deviceMemoryGiB) ||
        deviceMemoryGiB <= 0
    ) {
        return 128;
    }
    // About 1/16 of reported RAM, bounded to 32–512 MiB. Decoders, GPU
    // surfaces, WASM, transport and the rest of the application need room too.
    return Math.min(512, Math.max(32, Math.floor(deviceMemoryGiB * 64)));
}

/** Only real container chapters should expose the player's chapter timeline. */
export function videoHasChapters(
    chapters: { start: number }[],
    duration: number,
): boolean {
    return chapters.some(
        (chapter) =>
            Number.isFinite(chapter.start) &&
            chapter.start >= 0 &&
            (!Number.isFinite(duration) ||
                duration <= 0 ||
                chapter.start < duration),
    );
}

/** Saved positions can come from a longer rendition; never seek past its end. */
export function videoResumeTime(time: number, duration?: number): number {
    const target = Number.isFinite(time) ? Math.max(0, time) : 0;
    return duration !== undefined && Number.isFinite(duration) && duration > 0
        ? Math.min(target, Math.max(0, duration - 0.1))
        : target;
}

/** Whether playing sound should currently be accompanied by moving pictures. */
function playingWithPicture(player: PinnedMoviCore): boolean {
    if (
        player.getState() !== "playing" ||
        !player.getBindAV() ||
        !player.hasPicture ||
        player.isAudioOnly() ||
        player.isPastVideoEnd() ||
        (player.isBackgrounded && !player.isPiPActive)
    ) {
        return false;
    }
    // A fully drained video can leave a soundtrack tail with no next picture to await.
    return !(
        player.eofReached &&
        player._eofFlushRequested &&
        player._eofFlushSettledSeq === player._eofFlushSeq &&
        player.videoDecoder.queueSize === 0 &&
        player.videoRenderer.getQueueSize() === 0
    );
}

const SEEK_SETTLE_MS = 2000;
const RATE_SETTLE_MS = 4000;

/** Seconds the picture is behind the sound, or null when the two cannot be compared. */
export function pictureLagSeconds(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
    playbackRate: number,
    framePeriodSeconds: number,
    now: number,
): number | null {
    const player = pinnedMoviCore(core);
    if (
        !player ||
        !playingWithPicture(player) ||
        !player.hasAudioThatCanPlay() ||
        Math.abs(playbackRate - 1) > 0.01 ||
        now - player._lastSeekResumeAt < SEEK_SETTLE_MS ||
        now - player._lastRateChangeAt < RATE_SETTLE_MS
    ) {
        return null;
    }
    const sound = player.audioRenderer.getAudioClock();
    const picture = player.videoRenderer.currentTime;
    if (!(sound >= 0) || !(picture > 0)) return null;
    // The next picture may simply not be due yet, as in a slideshow.
    if (player.videoRenderer.getHeadFrameTime() >= sound) return 0;
    const heldFor = framePeriodSeconds > 0.25 ? framePeriodSeconds : 0;
    return Math.max(0, sound - picture - heldFor);
}

/** Pinned Movi 0.4.1 adapter: a frozen picture must also hold sound and the clock. */
export function holdVideoForBuffering(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
    now: number,
): void {
    const player = pinnedMoviCore(core);
    if (!player || !playingWithPicture(player)) return;
    player.cancelBlackFrameWatchdog();
    player._soundCarryingAlone = false;
    player.wasPlayingBeforeRebuffer = true;
    player._bufferingEntryTime = now;
    player._bufferingSelfInflicted = false;
    player._bufferingSupplyIsFine = false;
    player.stateManager.setState("buffering");
    player.clock.pause();
    player.audioRenderer.suspendForBuffering();
    player.videoRenderer.stopPresentationLoop();
}

/** Jump the picture to the sound. With `hold`, both wait until pictures are ready. */
export function catchUpPicture(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
    now: number,
    hold: boolean,
): void {
    const player = pinnedMoviCore(core);
    if (!player) return;
    const caughtUp = player.resyncVideoToAudio("TGDrive picture guard");
    if (hold) holdVideoForBuffering(player, now);
    void caughtUp
        .then(() => {
            // The jump restarts painting. While held, let pictures queue instead.
            if (hold && player.getState() === "buffering")
                player.videoRenderer.stopPresentationLoop();
        })
        .catch(() => {});
}

const HEAVY_SOFTWARE_CODEC = /^(?:hevc|h265|hev1|hvc1)/i;

/** HEVC at 1080p or above is too slow for most devices without a hardware decoder. */
export function decodesHeavyVideoInSoftware(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
): boolean {
    const player = pinnedMoviCore(core);
    const track = player?.trackManager.getActiveVideoTrack();
    return (
        player?.isSoftwareDecoding() === true &&
        HEAVY_SOFTWARE_CODEC.test(track?.codec ?? "") &&
        ((track?.width ?? 0) >= 1920 || (track?.height ?? 0) >= 1080)
    );
}

export type UnplayableAudio = {
    trackId: number;
    codec: string | undefined;
    alternative: { id: number; label: string } | null;
};

/** The silent audio track, and another one worth trying. */
export function unplayableAudio(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
    failedCodecs: ReadonlySet<string> = new Set(),
): UnplayableAudio | null {
    const player = pinnedMoviCore(core);
    const silent = player?.unplayableAudioTrack;
    if (!player || !silent) return null;
    const tracks = player.trackManager
        .getTracks()
        .filter((track) => track.type === "audio");
    const other = tracks.find(
        (track) =>
            track.id !== silent.id &&
            track.codec !== silent.codec &&
            !failedCodecs.has(track.codec ?? ""),
    );
    return {
        trackId: silent.id,
        codec: silent.codec,
        alternative: other
            ? {
                  id: other.id,
                  label:
                      other.label ||
                      other.language?.toUpperCase() ||
                      "Track " + (tracks.indexOf(other) + 1),
              }
            : null,
    };
}

/** Read-only adapter for pinned Movi 0.4.1, after decoder initialization settles.
 * That version can announce ready even when its software decoder rejected a codec.
 * Missing adapter fields are inconclusive; never guess from a filename or a timer.
 */
export function unavailableVideoCodec(
    core: MoviPlayer | PinnedMoviCore | null | undefined,
): string | null {
    const player = pinnedMoviCore(core);
    if (player?.videoDecoder?.configured !== false) return null;
    const video = player
        .getMediaInfo?.()
        ?.tracks?.find(
            (track) => track.type === "video" && !track.isAttachedPic,
        );
    if (!video) return null;
    return video.codec && /^[a-z0-9_.-]{1,48}$/i.test(video.codec)
        ? video.codec
        : "unknown";
}

export type BufferSnapshotTarget = {
    duration: number;
    currentTime: number;
    buffered: TimeRanges;
    player?: {
        getSource?: () => PinnedMoviSource | null;
        pictureRunwaySeconds?: () => number;
        deliveryStarved?: () => boolean;
        isDecodeBound?: () => boolean;
        getRenderHealth?: () => {
            hostContended: boolean;
            presentationDeadlineMissedAtMs?: number;
        } | null;
        isSoftwareDecoding?: () => boolean;
    } | null;
};

/** Movi's source-window time ranges are estimates, not decoded readiness. */
export function videoBufferSnapshot(
    player: BufferSnapshotTarget,
): VideoBufferSnapshot {
    const duration = player.duration;
    const bounded = Number.isFinite(duration) && duration > 0;
    const ranges: VideoBufferSnapshot["ranges"] = [];
    for (let index = 0; index < player.buffered.length; index++) {
        const start = Math.max(0, player.buffered.start(index));
        const rawEnd = player.buffered.end(index);
        const end = bounded ? Math.min(duration, rawEnd) : rawEnd;
        if (Number.isFinite(start) && Number.isFinite(end) && end > start) {
            ranges.push({ start, end });
        }
    }
    ranges.sort((left, right) => left.start - right.start);
    const merged: typeof ranges = [];
    for (const range of ranges) {
        const last = merged.at(-1);
        if (last && range.start <= last.end) {
            last.end = Math.max(last.end, range.end);
        } else {
            merged.push({ ...range });
        }
    }
    const source = player.player?.getSource?.() ?? null;
    const stats = source?.getNetworkStats?.();
    const positive = (value: number | undefined) =>
        value !== undefined && Number.isFinite(value) && value > 0 ? value : 0;
    return {
        ranges: merged,
        received: positive(stats?.totalBytes),
        bytesPerSecond: positive(stats?.currentSpeed),
        measured:
            Number.isFinite(stats?.totalBytes) &&
            (stats?.totalBytes ?? -1) >= 0,
        decodedSeconds: positive(player.player?.pictureRunwaySeconds?.()),
        deliveryWaiting: player.player?.deliveryStarved?.() === true,
        ...(source?.lastRangeHttpStatus
            ? { httpFailure: source.lastRangeHttpStatus }
            : {}),
        ...(source?.invalidRangeResponse ? { invalidRangeResponse: true } : {}),
        decodeBound: player.player?.isDecodeBound?.() === true,
        presentationDeadlineMissedAtMs:
            player.player?.getRenderHealth?.()?.presentationDeadlineMissedAtMs,
        softwareDecoding: player.player?.isSoftwareDecoding?.() === true,
    };
}

function bufferTarget(element: MoviElement): BufferSnapshotTarget {
    return {
        duration: element.duration,
        currentTime: element.currentTime,
        buffered: element.buffered,
        player: pinnedMoviCore(element.player),
    };
}

export function readMoviDiagnosticsMedia(
    player: MoviElement | null,
): PlaybackDiagnosticsMedia | null {
    if (!player) return null;
    const core = pinnedMoviCore(player.player);
    const tracks = core?.trackManager;
    const video = tracks?.getActiveVideoTrack();
    const audio = tracks?.getActiveAudioTrack();
    const health = core?.getRenderHealth();
    return {
        formatName: core?.getMediaInfo()?.formatName,
        videoCodec: video?.codec,
        videoWidth: video?.width,
        videoHeight: video?.height,
        audioCodec: audio?.codec,
        audioUnplayable: Boolean(core?.unplayableAudioTrack),
        currentTime: player.currentTime,
        playbackRate: player.playbackRate,
        framesPresented: health?.framesPresented,
        audioContextState: core?.audioRenderer?.audioContext?.state,
        buffer: videoBufferSnapshot(bufferTarget(player)),
    };
}

export type MountMoviPlayerOptions = {
    name: string;
    size: number;
    startAt?: number;
    posterBlob?: Blob | null;
    representativePoster?: boolean;
    storyboardUrl: string;
    openDiagnostics: () => void;
    deviceMemoryGiB?: number;
};

/** Runtime session adapter isolating pinned Movi 0.4.1 element internals and lifecycle. */
export class MoviPlayerAdapter {
    readonly #controller = new AbortController();
    readonly #cleanups: (() => void)[] = [];
    #disposed = false;
    #element: MoviElement | null = null;
    #posterUrl: string | undefined;
    #frameId: number | undefined;
    #subtitleRenderer: MovTextRenderer | null = null;
    #pictureLag: number | null = null;
    readonly #pictureGuard = new PictureSyncGuard();
    readonly #failedAudioCodecs = new Set<string>();

    static isReconnectEvent(event?: Event): boolean {
        if (event?.type !== "errordisplay" || !(event instanceof CustomEvent)) {
            return false;
        }
        const detail: unknown = event.detail;
        return (
            typeof detail === "object" &&
            detail !== null &&
            "title" in detail &&
            detail.title === "Reconnecting…"
        );
    }

    static seekEventTarget(event: Event): number | null {
        if (!(event instanceof CustomEvent)) return null;
        const target: unknown = event.detail;
        return typeof target === "number" && Number.isFinite(target)
            ? target
            : null;
    }

    static stateChangePhase(event: Event): string | undefined {
        if (!(event instanceof CustomEvent)) return undefined;
        return typeof event.detail === "string" ? event.detail : undefined;
    }

    static isTimelineEvent(event: Event): boolean {
        return event
            .composedPath()
            .some(
                (node) =>
                    node instanceof Element &&
                    node.matches(".movi-progress-bar, [part~=progress-bar]"),
            );
    }

    static isSeekIntentEvent(event: Event): boolean {
        const path = event.composedPath();
        const timeline = MoviPlayerAdapter.isTimelineEvent(event);
        const key =
            event instanceof KeyboardEvent &&
            ["ArrowLeft", "ArrowRight", "Home", "End", "j", "l"].includes(
                event.key,
            ) &&
            !path.some(
                (node) =>
                    node instanceof Element &&
                    node.matches(
                        "input, textarea, select, [contenteditable], [role=menu]",
                    ),
            );
        return timeline || key;
    }

    get signal(): AbortSignal {
        return this.#controller.signal;
    }

    get disposed(): boolean {
        return this.#disposed;
    }

    get hasPoster(): boolean {
        return this.#posterUrl !== undefined;
    }

    get element(): MoviElement | null {
        return this.#element;
    }

    coreState(): string | null {
        return pinnedMoviCore(this.#element?.player)?.getState() ?? null;
    }

    currentTime(): number {
        return this.#element?.currentTime ?? 0;
    }

    duration(): number {
        return this.#element?.duration ?? 0;
    }

    paused(): boolean {
        return this.#element?.paused ?? true;
    }

    seeking(): boolean {
        return this.#element?.seeking ?? false;
    }

    ended(): boolean {
        return this.#element?.ended ?? false;
    }

    isConnected(): boolean {
        return this.#element?.isConnected ?? false;
    }

    isActiveElement(): boolean {
        return (
            this.#element !== null && document.activeElement === this.#element
        );
    }

    focus(): void {
        this.#element?.focus({ preventScroll: true });
    }

    play(): Promise<void> {
        return this.#element ? this.#element.play() : Promise.resolve();
    }

    setSrc(url: string): void {
        if (this.#element) this.#element.src = url;
    }

    setStartAt(seconds: number): void {
        this.#element?.setAttribute("startat", String(seconds));
    }

    clearPosterTime(): void {
        this.#element?.removeAttribute("postertime");
    }

    syncFullscreen(
        hostParent: Element | null | undefined,
        fullscreenElement: Element | null,
    ): ShadowRoot | null {
        const element = this.#element;
        if (!element) return null;
        element.setHostFullscreen(fullscreenElement === hostParent);
        return fullscreenElement === element
            ? element.shadowRoot || null
            : null;
    }

    waitClockSample(): {
        received: number;
        decodedSeconds: number;
        currentTime: number;
        paused: boolean;
        seeking: boolean;
    } | null {
        const element = this.#element;
        if (!element) return null;
        return {
            received: this.bufferSnapshot()?.received ?? 0,
            decodedSeconds:
                pinnedMoviCore(element.player)?.pictureRunwaySeconds() ?? 0,
            currentTime: element.currentTime,
            paused: element.paused,
            seeking: element.seeking,
        };
    }

    listenForSeek(onSeeked: () => void, onError: () => void): () => void {
        const core = pinnedMoviCore(this.#element?.player);
        if (!core) return () => {};
        core.on("seeked", onSeeked);
        core.on("error", onError);
        return () => {
            core.off("seeked", onSeeked);
            core.off("error", onError);
        };
    }

    seek(time: number): Promise<void> {
        const core = pinnedMoviCore(this.#element?.player);
        return core
            ? core.seek(time)
            : Promise.reject(new Error("Player is not ready."));
    }

    /** Pinned Movi's representative poster reset must not undo a newer user seek. */
    guardRepresentativePosterSeek(): () => void {
        const element = this.#element;
        const core = pinnedMoviCore(element?.player);
        if (!element || !core) return () => {};
        let pending = true;
        let superseded = false;
        const reset = core.resetClockToStartForPoster;
        const guardedReset = () => {
            pending = false;
            if (!superseded) reset.call(core);
        };
        const complete = () => {
            pending = false;
            core.off("seekcomplete", complete);
        };
        const seeking = () => {
            if (!pending) return;
            superseded = true;
            element.removeAttribute("postertime");
        };
        const play = () => {
            if (!pending) return;
            seeking();
            // Play replaces an unfinished representative seek with the real start.
            void core.seek(0).catch(() => {});
        };
        core.resetClockToStartForPoster = guardedReset;
        core.on("seekcomplete", complete);
        element.addEventListener("seeking", seeking);
        element.addEventListener("play", play);
        return () => {
            element.removeEventListener("seeking", seeking);
            element.removeEventListener("play", play);
            core.off("seekcomplete", complete);
            if (core.resetClockToStartForPoster === guardedReset) {
                core.resetClockToStartForPoster = reset;
            }
        };
    }

    mount(
        constructor: typeof MoviElement,
        host: HTMLElement,
        options: MountMoviPlayerOptions,
    ): MoviElement {
        installMoviStyles(constructor);
        installVideoPresentation(constructor);
        const element = document.createElement("movi-player");
        this.attachElement(element, options);
        element.setAttribute("wasmurl", wasmUrl);
        element.setAttribute("engine", "wasm");
        element.setAttribute("sw", "auto");
        // This ceiling is separate from decoded pictures. The source allocates
        // gradually toward its bitrate-aware time goal, rather than reserving
        // the entire device budget for every video.
        element.setAttribute(
            "buffersize",
            String(videoSourceMemoryBudgetMiB(options.deviceMemoryGiB)),
        );
        element.setAttribute("persist", "");
        element.setAttribute("controls", "");
        element.setAttribute("subtitlepicker", "");
        element.setAttribute("playsinline", "");
        element.setAttribute("preload", "metadata");
        element.setAttribute("theme", "dark");
        element.setAttribute("themecolor", "#647dff");
        element.setAttribute("fastseek", "keys gestures");
        element.setAttribute("controlslist", "notimeline nospinner");
        element.setAttribute("role", "group");
        element.setAttribute(
            "aria-label",
            "Enhanced video player for " + options.name,
        );
        if (options.startAt !== undefined) {
            element.setAttribute("startat", String(options.startAt));
        } else if (options.posterBlob) {
            this.setPoster(options.posterBlob);
        } else if (options.representativePoster) {
            element.setAttribute("postertime", "50%");
        }
        host.append(element);
        return element;
    }

    attachElement(
        element: MoviElement,
        options?: Pick<
            MountMoviPlayerOptions,
            "openDiagnostics" | "storyboardUrl"
        >,
    ): void {
        this.#element = element;
        if (options) {
            this.#cleanups.push(
                attachVideoPresentation(element, options.openDiagnostics),
                installVideoPlayerPip(element),
                attachVideoGestures(element),
                attachVideoStoryboard(element, options.storyboardUrl),
            );
        }
    }

    setPoster(blob: Blob): void {
        if (!this.#element) return;
        if (this.#posterUrl) URL.revokeObjectURL(this.#posterUrl);
        this.#posterUrl = URL.createObjectURL(blob);
        this.#element.setAttribute("posterfit", "contain");
        this.#element.setAttribute("poster", this.#posterUrl);
    }

    listen(
        target: EventTarget,
        type: string,
        listener: EventListener,
        capture = false,
    ): void {
        target.addEventListener(type, listener, {
            capture,
            signal: this.#controller.signal,
        });
    }

    listenPlayer(type: string, listener: EventListener, capture = false): void {
        if (!this.#element) return;
        this.listen(this.#element, type, listener, capture);
    }

    observeFrames(
        observe: (now: number, mediaTime: number | undefined) => void,
    ): void {
        const element = this.#element;
        if (!element) return;
        const next = (now: number, metadata: unknown) => {
            if (this.#disposed) return;
            const mediaTime =
                typeof metadata === "object" &&
                metadata !== null &&
                "mediaTime" in metadata &&
                typeof metadata.mediaTime === "number"
                    ? metadata.mediaTime
                    : undefined;
            observe(now, mediaTime);
            if (!this.#disposed) {
                this.#frameId = element.requestVideoFrameCallback(next);
            }
        };
        this.#frameId = element.requestVideoFrameCallback(next);
    }

    onDispose(cleanup: () => void): void {
        this.#cleanups.push(cleanup);
    }

    abortRequests(): void {
        this.#controller.abort();
    }

    syncSubtitleRenderer(): void {
        const element = this.#element;
        if (!element || this.#disposed) return;
        const track = element.player?.trackManager.getActiveSubtitleTrack();
        if (isMovTextCodec(track?.codec)) {
            if (!this.#subtitleRenderer) {
                this.#subtitleRenderer = new MovTextRenderer();
                element.setSubtitleRenderer(this.#subtitleRenderer);
            }
        } else {
            this.clearSubtitleRenderer();
        }
    }

    clearSubtitleRenderer(): void {
        if (!this.#subtitleRenderer) return;
        this.#element?.setSubtitleRenderer(null);
        this.#subtitleRenderer.destroy();
        this.#subtitleRenderer = null;
    }

    syncChapters(): void {
        const element = this.#element;
        if (!element || this.#disposed) return;
        const hasChapters = videoHasChapters(
            element.player?.getChapters() || [],
            element.duration,
        );
        // Only real chapters get a strip.
        const controls = hasChapters ? "nospinner" : "notimeline nospinner";
        if (element.getAttribute("controlslist") !== controls) {
            element.setAttribute("controlslist", controls);
        }
        refreshVideoActions(element);
    }

    syncBufferProgressBar(snapshot: VideoBufferSnapshot): void {
        const element = this.#element;
        if (!element || this.#disposed) return;
        // Pinned Movi 0.4.1 can leave this documented CSS part at zero while
        // paused, even with a ready buffer. Paint its own public TimeRanges,
        // including the seek origin, instead of converting server byte offsets.
        const bar = element.shadowRoot?.querySelector<HTMLElement>(
            '[part~="progress-buffer"]',
        );
        const range = snapshot.ranges[0]; // This engine exposes one contiguous source window.
        if (bar && Number.isFinite(element.duration) && element.duration > 0) {
            bar.title = "Loaded video (approximate)";
            bar.style.left =
                (range ? (range.start / element.duration) * 100 : 0) + "%";
            bar.style.width =
                (range
                    ? ((range.end - range.start) / element.duration) * 100
                    : 0) + "%";
        }
    }

    bufferSnapshot(): VideoBufferSnapshot | undefined {
        return this.#element
            ? videoBufferSnapshot(bufferTarget(this.#element))
            : undefined;
    }

    diagnosticsMedia(): PlaybackDiagnosticsMedia | null {
        const media = readMoviDiagnosticsMedia(this.#element);
        return (
            media && {
                ...media,
                pictureBehindSeconds: this.#pictureLag ?? undefined,
                pictureSync: this.#pictureGuard.summary,
            }
        );
    }

    unavailableVideoCodec(): string | null {
        return unavailableVideoCodec(this.#element?.player);
    }

    /** Check sound against picture and correct a late picture. */
    guardPictureSync(now: number): PictureSyncAction | null {
        const element = this.#element;
        if (!element || this.#disposed) return null;
        const refilling =
            !element.paused &&
            !element.seeking &&
            ["buffering", "paused"].includes(this.coreState() ?? "");
        const lag: PictureLag = refilling
            ? "waiting"
            : pictureLagSeconds(
                  element.player,
                  element.playbackRate,
                  this.framePeriodSeconds(),
                  now,
              );
        this.#pictureLag = typeof lag === "number" ? lag : null;
        const action = this.#pictureGuard.observe(lag, now);
        if (action === "skip" || action === "pause")
            catchUpPicture(element.player, now, action === "pause");
        return action;
    }

    decodesHeavyVideoInSoftware(): boolean {
        return decodesHeavyVideoInSoftware(this.#element?.player);
    }

    unplayableAudio(): UnplayableAudio | null {
        const silent = unplayableAudio(
            this.#element?.player,
            this.#failedAudioCodecs,
        );
        if (silent?.codec) this.#failedAudioCodecs.add(silent.codec);
        return silent;
    }

    selectAudioTrack(id: number): void {
        if (this.#element) pinnedMoviElement(this.#element).pickAudioTrack(id);
    }

    holdForBuffering(now: number): void {
        holdVideoForBuffering(this.#element?.player, now);
    }

    framePeriodSeconds(): number {
        return videoFramePeriod(
            this.#element ? pinnedMoviElement(this.#element) : null,
        );
    }

    expectedFrameMs(): number {
        return (
            (1000 * this.framePeriodSeconds()) /
            (this.#element?.playbackRate || 1)
        );
    }

    isHiddenWithoutPiP(hidden: boolean): boolean {
        return hidden && !pinnedMoviCore(this.#element?.player)?.isPiPActive;
    }

    isExpectingVideo(hidden: boolean): boolean {
        if (this.isHiddenWithoutPiP(hidden)) return false;
        const core = pinnedMoviCore(this.#element?.player);
        if (!core?.getMediaInfo()) return false;
        return (
            !core.isAudioOnly() &&
            !core.isPastVideoEnd() &&
            core.getVideoTracks().some((track) => !track.isAttachedPic)
        );
    }

    dispose(beforeTeardown: () => void = () => {}): void {
        if (this.#disposed) return;
        this.#disposed = true;
        this.#controller.abort();
        if (this.#frameId !== undefined) {
            this.#element?.cancelVideoFrameCallback(this.#frameId);
        }
        try {
            beforeTeardown();
        } finally {
            try {
                this.clearSubtitleRenderer();
                for (const cleanup of this.#cleanups) cleanup();
            } finally {
                this.#element?.remove();
                if (this.#posterUrl) URL.revokeObjectURL(this.#posterUrl);
            }
        }
    }
}

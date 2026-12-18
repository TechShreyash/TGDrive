import { version } from "../../../../package.json";
import { fileRequestStatusUrl } from "../fileRequestStatus";

export type VideoLoadPhase =
    "player" | "opening" | "preparing" | "ready" | "buffering" | "seeking";

export type VideoLoadState = {
    phase: VideoLoadPhase;
    ready: boolean;
};

export type VideoLoadEvent =
    | "reset"
    | "engine-loaded"
    | "loadstart"
    | "trackschange"
    | "loadedmetadata"
    | "loadeddata"
    | "canplay"
    | "ready"
    | "playing"
    | "waiting"
    | "seeking"
    | "seeked"
    | "pause"
    | "ended";

export type VideoBufferSnapshot = {
    ranges: { start: number; end: number }[];
    received: number;
    bytesPerSecond: number;
    measured: boolean;
    decodedSeconds: number;
    deliveryWaiting: boolean;
    httpFailure?: number;
    invalidRangeResponse?: boolean;
    decodeBound: boolean;
    renderContended?: boolean;
    presentationDeadlineMissedAtMs?: number;
    softwareDecoding: boolean;
};

export type PlaybackStartup = {
    startedAtMs: number;
    openingAtMs?: number;
    interruptedAtMs?: number;
    endedAtMs?: number;
    problem?: string;
};

export type PlaybackWait = {
    phase: "buffering" | "seeking";
    startedAtMs: number;
    endedAtMs?: number;
    positionSeconds?: number;
    seekAttempt: number;
    problem?: string;
    httpFailure?: number;
    buffer?: VideoBufferSnapshot;
};

export type PlaybackDeliveryStatus = "telegram-queue" | "telegram-busy";

export type PlaybackWaitContext = {
    offline: boolean;
    delivery: PlaybackDeliveryStatus | null;
    expectingVideo: boolean;
    positionSeconds?: number;
};

export type PlaybackDiagnosticsMedia = {
    formatName?: string;
    videoCodec?: string;
    videoWidth?: number;
    videoHeight?: number;
    audioCodec?: string;
    currentTime?: number;
    playbackRate?: number;
    framesPresented?: number;
    audioContextState?: string;
    buffer?: VideoBufferSnapshot;
};

export type PlaybackStatusView = {
    phase: VideoLoadPhase | "error";
    copy: string | null;
    errorMessage: string;
    explanation: string;
};

const formats: Record<string, string> = {
    matroska: "Matroska / WebM",
    webm: "WebM",
    mov: "MP4 / QuickTime",
    mp4: "MP4",
    avi: "AVI",
    asf: "ASF",
    flv: "FLV",
    mpeg: "MPEG",
    mpegts: "MPEG-TS",
    ogg: "Ogg",
};

const phaseCopy: Record<Exclude<VideoLoadPhase, "ready">, string> = {
    player: "Initializing video engine…",
    opening: "Opening video…",
    preparing: "Preparing media tracks…",
    buffering: "Waiting for video data…",
    seeking: "Loading this part…",
};

export const codecError =
    "This video’s codec is unsupported on this device. Download the original to open it in a video app.";

export const initialVideoLoadState: VideoLoadState = {
    phase: "player",
    ready: false,
};

/** Metadata readiness and playback intent are distinct: opening never needs autoplay. */
export function videoLoadTransition(
    state: VideoLoadState,
    event: VideoLoadEvent,
): VideoLoadState {
    switch (event) {
        case "reset":
            return initialVideoLoadState;
        case "engine-loaded":
        case "loadstart":
            return { phase: "opening", ready: false };
        case "trackschange":
            return state.ready ? state : { phase: "preparing", ready: false };
        case "loadedmetadata":
        case "loadeddata":
        case "canplay":
        case "ready":
        case "playing":
            return state.phase === "ready"
                ? state
                : { phase: "ready", ready: true };
        case "waiting":
            return state.ready
                ? { phase: "buffering", ready: true }
                : { phase: "preparing", ready: false };
        case "seeking":
            return state.ready
                ? { phase: "seeking", ready: true }
                : { phase: "preparing", ready: false };
        case "seeked":
        case "pause":
        case "ended":
            return state.ready ? { phase: "ready", ready: true } : state;
    }
}

/** Advancing pictures clear a stale buffering event; a seek jump is not playback. */
export function videoIsAdvancing(
    previous: number,
    current: number,
    paused: boolean,
    seeking: boolean,
    maxStep = 2,
): boolean {
    return (
        !paused &&
        !seeking &&
        Number.isFinite(previous) &&
        Number.isFinite(current) &&
        current - previous > 0 &&
        current - previous < maxStep
    );
}

/** Bytes alone do not prove that a decoder can make playback usable. */
export function videoWaitAllowsRetry(idleMs: number, waitMs: number): boolean {
    return idleMs >= 15000 || waitMs >= 60000;
}

export function playbackFileStatusUrl(source: string, origin: string) {
    const url = new URL(source, origin);
    const path = url.searchParams.get("path");
    const requestId = url.searchParams.get("request_id");
    if (
        url.origin !== origin ||
        url.pathname !== "/file" ||
        !path ||
        !requestId
    )
        return null;
    return fileRequestStatusUrl(path, requestId, url.searchParams.get("auth"));
}

export function playbackDeliveryStatus(status: {
    phase?: unknown;
    code?: unknown;
    retry_after?: unknown;
}): PlaybackDeliveryStatus | null {
    if (
        status.phase === "retry_wait" &&
        status.code === "TELEGRAM_QUEUE_FULL" &&
        typeof status.retry_after === "number" &&
        status.retry_after > 0
    )
        return "telegram-busy";
    return status.phase === "waiting_for_telegram" ? "telegram-queue" : null;
}

export function playbackWaitMessage({
    offline,
    delivery,
    buffer,
    bufferingWithoutError,
    position,
}: {
    offline: boolean;
    delivery: PlaybackDeliveryStatus | null;
    buffer: VideoBufferSnapshot | null;
    bufferingWithoutError: boolean;
    position?: number;
}): string | null {
    if (offline) return "This browser is offline. Check your connection.";
    if (delivery === "telegram-busy")
        return "TGDrive’s Telegram download queue is full. Try again shortly.";
    if (delivery === "telegram-queue")
        return "Waiting for a Telegram download slot.";
    if (buffer?.httpFailure === 401 || buffer?.httpFailure === 403)
        return "TGDrive refused access to this video. Check your sign-in or sharing link.";
    if (buffer?.httpFailure === 404)
        return "TGDrive could not find this video.";
    if (buffer?.httpFailure === 429)
        return "The server is limiting video requests.";
    if (buffer?.httpFailure && buffer.httpFailure >= 500)
        return "The server returned an error while delivering video data.";
    if (buffer?.invalidRangeResponse)
        return "The server returned an invalid video byte range.";
    if (
        !bufferingWithoutError ||
        !buffer ||
        buffer.deliveryWaiting ||
        buffer.httpFailure !== undefined ||
        position === undefined ||
        !buffer.ranges.some(
            ({ start, end }) => start <= position && end > position + 0.25,
        )
    )
        return null;
    if (buffer.renderContended)
        return "This browser is taking longer to display video frames.";
    if (buffer.decodeBound)
        return "Video decoding is falling behind on this device.";
    return "Waiting for the next video frame…";
}

function knownCodec(value: string | undefined): string | undefined {
    if (!value) return;
    const name = value.toLowerCase().split(".")[0];
    return /^(?:avc[13]|hev1|hvc1|vp09|av01|mp4a|av1|h26[345]|hevc|vp[689]|mpeg[124](?:video)?|theora|vc1|wmv[123]|aac|ac3|eac3|dts|truehd|opus|vorbis|flac|mp[23]|alac|pcm_[suf][0-9]{1,2}(?:le|be))$/.test(
        name,
    )
        ? name
        : undefined;
}

function seconds(value: number | undefined): string {
    return value != null && Number.isFinite(value) && value >= 0
        ? value.toFixed(2) + " s"
        : "Unavailable";
}

function describeWait(wait: PlaybackWait, nowMs: number): string {
    const label = wait.phase === "seeking" ? "Seeking" : "Buffering";
    const duration = seconds(
        ((wait.endedAtMs ?? nowMs) - wait.startedAtMs) / 1000,
    );
    return wait.endedAtMs === undefined
        ? label + " in progress for " + duration
        : label + " ended after " + duration;
}

export type PlaybackStatusEngineOptions = {
    now?: () => number;
    isoTimestamp?: () => string;
    appVersion?: string;
    buildId?: string;
};

export type PlaybackLoadUpdate = {
    state: VideoLoadState;
    seekAttempt: number;
    context?: PlaybackWaitContext;
    initialSample?: {
        received?: number;
        decodedSeconds?: number;
        currentTime?: number;
    };
    nowMs?: number;
};

const RENDER_EVIDENCE_WINDOW_MS = 1500;

/** Pure in-process engine for playback phase, startup timing, waits, and diagnostics. */
export class PlaybackStatusEngine {
    readonly #now: () => number;
    readonly #isoTimestamp: () => string;
    readonly #appVersion: string;
    readonly #buildId: string | undefined;
    #state: VideoLoadState = initialVideoLoadState;
    #seekAttempt = 0;
    #startup: PlaybackStartup | undefined = undefined;
    #playbackError = "";
    #lastError: string | undefined = undefined;
    #transfer: VideoBufferSnapshot | null = null;
    #lastWait: PlaybackWait | null = null;
    #previousWait: PlaybackWait | null = null;
    #lastDiagnosticFrame: number | undefined = undefined;
    #pendingWaitStartBuffer: VideoBufferSnapshot | undefined = undefined;
    #renderDelayObservedAtMs = -Infinity;
    #renderEvidenceSinceMs = 0;
    #renderDelayAtWaitStart = false;
    #latestProgressAt = 0;
    #waitReceivedFrom = 0;
    #lastTransferAt = 0;
    #waitClockBeganMs = 0;
    #waitClockActivityMs = 0;
    #waitClockReceived = 0;
    #waitClockDecoded = 0;
    #waitClockTime = 0;
    #waitSeconds = 0;
    #slow = false;

    constructor(options: PlaybackStatusEngineOptions = {}) {
        this.#now = options.now ?? (() => performance.now());
        this.#isoTimestamp =
            options.isoTimestamp ?? (() => new Date().toISOString());
        this.#appVersion = options.appVersion ?? version;
        this.#buildId = options.buildId;
    }

    get state(): VideoLoadState {
        return this.#state;
    }

    get seekAttempt(): number {
        return this.#seekAttempt;
    }

    get startup(): PlaybackStartup | undefined {
        return this.#startup;
    }

    get playbackError(): string {
        return this.#playbackError;
    }

    get transfer(): VideoBufferSnapshot | null {
        return this.#transfer;
    }

    get lastWait(): PlaybackWait | null {
        return this.#lastWait;
    }

    get previousWait(): PlaybackWait | null {
        return this.#previousWait;
    }

    get waitSeconds(): number {
        return this.#waitSeconds;
    }

    get slow(): boolean {
        return this.#slow;
    }

    reset(nowMs = this.#now()): void {
        this.#state = initialVideoLoadState;
        this.#seekAttempt = 0;
        this.#playbackError = "";
        this.#lastError = undefined;
        this.#transfer = null;
        this.#startup = { startedAtMs: nowMs };
        this.#lastWait = null;
        this.#previousWait = null;
        this.#lastDiagnosticFrame = undefined;
        this.#pendingWaitStartBuffer = undefined;
        this.#renderDelayObservedAtMs = -Infinity;
        this.#renderEvidenceSinceMs = nowMs;
        this.#renderDelayAtWaitStart = false;
        this.#latestProgressAt = 0;
        this.#waitReceivedFrom = 0;
        this.#lastTransferAt = 0;
        this.resetWaitClock(undefined, nowMs);
    }

    recordOpening(nowMs = this.#now()): void {
        if (this.#startup) this.#startup.openingAtMs ??= nowMs;
    }

    recordStartupReconnect(): void {
        if (this.#startup && this.#startup.endedAtMs === undefined) {
            this.#startup.problem ??= "The video connection was interrupted.";
        }
    }

    recordFrame(mediaTime?: number): void {
        if (mediaTime != null && Number.isFinite(mediaTime)) {
            this.#lastDiagnosticFrame = mediaTime;
        }
    }

    recordRenderDeadline(missedAtMs?: number): void {
        if (missedAtMs !== undefined && Number.isFinite(missedAtMs)) {
            this.#renderDelayObservedAtMs = Math.max(
                this.#renderDelayObservedAtMs,
                missedAtMs,
            );
        }
    }

    markRenderEvidenceBoundary(nowMs = this.#now()): void {
        this.#renderEvidenceSinceMs = nowMs;
    }

    recordPlaybackProgress(nowMs = this.#now()): void {
        this.#latestProgressAt = nowMs;
    }

    clearPendingWaitIndicators(): void {
        this.#renderDelayAtWaitStart = false;
    }

    beginSeek(
        receivedBytes: number,
        isContinuingSeek: boolean,
        nowMs = this.#now(),
    ): void {
        this.#renderEvidenceSinceMs = nowMs;
        this.#renderDelayAtWaitStart = false;
        if (!isContinuingSeek) this.#waitReceivedFrom = receivedBytes;
        this.#latestProgressAt = 0;
    }

    incrementSeekAttempt(
        nowMs = this.#now(),
        initialSample?: {
            received?: number;
            decodedSeconds?: number;
            currentTime?: number;
        },
    ): number {
        this.#seekAttempt += 1;
        this.resetWaitClock(initialSample, nowMs);
        return this.#seekAttempt;
    }

    setTransfer(sample: VideoBufferSnapshot | null): void {
        if (sample)
            this.recordRenderDeadline(sample.presentationDeadlineMissedAtMs);
        this.#transfer = sample;
    }

    recordProgressSample(
        sample: VideoBufferSnapshot,
        waitingForVideo: boolean,
        context?: PlaybackWaitContext,
        nowMs = this.#now(),
    ): boolean {
        return this.recordBufferProgress(
            sample,
            waitingForVideo,
            nowMs,
            context,
        );
    }

    setWaitStartBuffer(sample: VideoBufferSnapshot): void {
        this.#pendingWaitStartBuffer = sample;
    }

    syncLoadState({
        state,
        seekAttempt,
        context,
        initialSample,
        nowMs = this.#now(),
    }: PlaybackLoadUpdate): void {
        const changed =
            state.phase !== this.#state.phase ||
            state.ready !== this.#state.ready ||
            seekAttempt !== this.#seekAttempt;
        this.#state = state;
        this.#seekAttempt = seekAttempt;
        if (changed) this.resetWaitClock(initialSample, nowMs);
        this.#syncWaitAndStartup(context, nowMs);
    }

    recordBufferProgress(
        sample: VideoBufferSnapshot,
        waitingForVideo: boolean,
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
    ): boolean {
        this.recordRenderDeadline(sample.presentationDeadlineMissedAtMs);
        if (!waitingForVideo || nowMs - this.#lastTransferAt < 500)
            return false;
        this.#lastTransferAt = nowMs;
        this.#transfer = {
            ...sample,
            renderContended: this.#renderDelayAtWaitStart,
            received: Math.max(0, sample.received - this.#waitReceivedFrom),
        };
        if (context) this.#syncWaitAndStartup(context, nowMs);
        return true;
    }

    beginWait(
        kind: "buffering" | "seeking",
        sample: VideoBufferSnapshot,
        context: PlaybackWaitContext,
        nowMs = this.#now(),
    ): VideoLoadState {
        if (kind === "buffering") {
            this.recordRenderDeadline(sample.presentationDeadlineMissedAtMs);
            this.#renderDelayAtWaitStart ||=
                this.#renderDelayObservedAtMs >=
                    Math.max(
                        this.#latestProgressAt,
                        this.#renderEvidenceSinceMs,
                    ) &&
                nowMs - this.#renderDelayObservedAtMs <=
                    RENDER_EVIDENCE_WINDOW_MS;
        }
        const waitSample: VideoBufferSnapshot = {
            ...sample,
            renderContended: this.#renderDelayAtWaitStart,
            received: Math.max(0, sample.received - this.#waitReceivedFrom),
        };
        this.#lastTransferAt = nowMs;
        this.#transfer = waitSample;
        this.#pendingWaitStartBuffer = waitSample;
        return this.transition(
            kind === "seeking" ? "seeking" : "waiting",
            nowMs,
            context,
        );
    }

    setPlaybackError(
        message: string,
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
    ): void {
        this.#playbackError = message;
        this.#syncWaitAndStartup(context, nowMs);
    }

    clearPlaybackError(
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
    ): void {
        if (!this.#playbackError) return;
        this.#playbackError = "";
        this.#syncWaitAndStartup(context, nowMs);
    }

    transition(
        event: VideoLoadEvent,
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
        initialSample?: {
            received?: number;
            decodedSeconds?: number;
            currentTime?: number;
        },
    ): VideoLoadState {
        const previousPhase = this.#state.phase;
        this.#state = videoLoadTransition(this.#state, event);
        if (this.#state.phase !== previousPhase) {
            this.resetWaitClock(initialSample, nowMs);
        }
        this.#syncWaitAndStartup(context, nowMs);
        return this.#state;
    }

    syncExternalContext(
        context: PlaybackWaitContext,
        nowMs = this.#now(),
    ): void {
        this.#syncWaitAndStartup(context, nowMs);
    }

    resetWaitClock(
        initialSample?: {
            received?: number;
            decodedSeconds?: number;
            currentTime?: number;
        },
        nowMs = this.#now(),
    ): void {
        this.#waitClockBeganMs = nowMs;
        this.#waitClockActivityMs = nowMs;
        this.#waitClockReceived = initialSample?.received ?? 0;
        this.#waitClockDecoded = initialSample?.decodedSeconds ?? 0;
        this.#waitClockTime = initialSample?.currentTime ?? 0;
        this.#waitSeconds = 0;
        this.#slow = false;
    }

    sampleWaitClock(
        sample: {
            received: number;
            decodedSeconds: number;
            currentTime: number;
            paused: boolean;
            seeking: boolean;
        } | null,
        nowMs = this.#now(),
    ): { waitSeconds: number; slow: boolean } {
        if (this.#state.phase === "ready") {
            this.#waitSeconds = 0;
            this.#slow = false;
            return { waitSeconds: 0, slow: false };
        }
        if (sample) {
            if (sample.received > this.#waitClockReceived)
                this.#waitClockActivityMs = nowMs;
            if (
                sample.decodedSeconds > this.#waitClockDecoded ||
                videoIsAdvancing(
                    this.#waitClockTime,
                    sample.currentTime,
                    sample.paused,
                    sample.seeking,
                )
            ) {
                this.#waitClockActivityMs = nowMs;
            }
            this.#waitClockReceived = sample.received;
            this.#waitClockDecoded = sample.decodedSeconds;
            this.#waitClockTime = sample.currentTime;
        }
        this.#waitSeconds = Math.max(
            0,
            Math.floor((nowMs - this.#waitClockBeganMs) / 1000),
        );
        this.#slow = videoWaitAllowsRetry(
            nowMs - this.#waitClockActivityMs,
            nowMs - this.#waitClockBeganMs,
        );
        return { waitSeconds: this.#waitSeconds, slow: this.#slow };
    }

    statusView(context: PlaybackWaitContext): PlaybackStatusView {
        const waitMessage = this.#resolveWaitMessage(context);
        const copy =
            this.#state.phase !== "ready"
                ? (waitMessage ?? phaseCopy[this.#state.phase])
                : null;
        const errorMessage =
            this.#playbackError === codecError
                ? codecError
                : this.#playbackError && (waitMessage ?? this.#playbackError);
        return {
            phase: this.#playbackError ? "error" : this.#state.phase,
            copy,
            errorMessage,
            explanation: errorMessage || copy || "No current playback wait.",
        };
    }

    formatReport(
        media: PlaybackDiagnosticsMedia | null,
        context: PlaybackWaitContext,
        nowMs = this.#now(),
    ): string {
        const { phase, copy, errorMessage, explanation } =
            this.statusView(context);
        const activeWaitSeconds = errorMessage || copy ? this.#waitSeconds : 0;
        const lastProblem =
            this.#lastWait?.problem ??
            this.#previousWait?.problem ??
            this.#lastError;
        const format = media?.formatName?.split(",")[0];
        const buffer = media?.buffer;
        const ranges = buffer?.ranges.slice(-8);
        const rate = media?.playbackRate;
        const waitPosition = this.#lastWait?.positionSeconds;
        const waitRange = this.#lastWait?.buffer?.ranges.find(
            ({ start, end }) =>
                waitPosition !== undefined &&
                start <= waitPosition &&
                end >= waitPosition,
        );
        const estimatedAhead =
            waitPosition === undefined
                ? undefined
                : waitRange
                  ? waitRange.end - waitPosition
                  : 0;
        const startup = this.#startup;
        const startupEndMs =
            startup?.endedAtMs ?? startup?.interruptedAtMs ?? nowMs;
        const startupStatus =
            startup?.endedAtMs !== undefined
                ? ""
                : startup?.interruptedAtMs !== undefined
                  ? " (interrupted)"
                  : " (in progress)";

        return [
            "TGDrive playback diagnostics",
            "Build: " +
                this.#appVersion +
                (this.#buildId ? " (" + this.#buildId + ")" : ""),
            "Captured at: " + this.#isoTimestamp(),
            "Mode: Original",
            "Player state: " + phase,
            "Player message: " + explanation,
            ...(lastProblem && lastProblem !== explanation
                ? ["Last reported problem: " + lastProblem]
                : []),
            ...(activeWaitSeconds > 0
                ? ["Current wait: " + seconds(activeWaitSeconds)]
                : []),
            ...(startup
                ? [
                      "Player setup: " +
                          seconds(
                              ((startup.openingAtMs ?? startupEndMs) -
                                  startup.startedAtMs) /
                                  1000,
                          ) +
                          (startup.openingAtMs === undefined
                              ? startupStatus
                              : ""),
                      ...(startup.openingAtMs !== undefined
                          ? [
                                "Media opening and preparation: " +
                                    seconds(
                                        (startupEndMs - startup.openingAtMs) /
                                            1000,
                                    ) +
                                    startupStatus,
                            ]
                          : []),
                      ...(startup.problem
                          ? ["Problem during startup: " + startup.problem]
                          : []),
                  ]
                : []),
            "Container: " +
                (format && Object.hasOwn(formats, format)
                    ? formats[format]
                    : "Unavailable"),
            "Video codec: " + (knownCodec(media?.videoCodec) ?? "Unavailable"),
            ...(media?.videoWidth && media.videoHeight
                ? [
                      `Video dimensions: ${media.videoWidth} × ${media.videoHeight}`,
                  ]
                : []),
            ...(buffer?.softwareDecoding ? ["Video decoding: Software"] : []),
            "Audio codec: " + (knownCodec(media?.audioCodec) ?? "Unavailable"),
            "Position: " + seconds(media?.currentTime),
            "Rate: " +
                (rate && Number.isFinite(rate)
                    ? rate.toFixed(2) + "×"
                    : "Unavailable"),
            "Last playback wait: " +
                (this.#lastWait
                    ? describeWait(this.#lastWait, nowMs)
                    : "None observed"),
            ...(this.#lastWait
                ? ["Wait started at: " + seconds(waitPosition)]
                : []),
            ...(this.#lastWait?.httpFailure
                ? [
                      "Range response during wait: HTTP " +
                          this.#lastWait.httpFailure,
                  ]
                : []),
            ...(this.#lastWait?.buffer
                ? [
                      "Estimated source video ahead at wait start: " +
                          seconds(estimatedAhead),
                      "Decoded video ahead at wait start: " +
                          seconds(this.#lastWait.buffer.decodedSeconds),
                      ...(this.#lastWait.buffer.deliveryWaiting
                          ? ["Delivery wait at start: Reported"]
                          : []),
                      ...(this.#lastWait.buffer.decodeBound
                          ? ["Decoder wait at start: Reported"]
                          : []),
                      ...(this.#lastWait.buffer.renderContended
                          ? ["Browser rendering delay at wait start: Observed"]
                          : []),
                  ]
                : []),
            ...(this.#previousWait
                ? [
                      "Previous playback wait: " +
                          describeWait(this.#previousWait, nowMs) +
                          " at " +
                          seconds(this.#previousWait.positionSeconds),
                      ...(this.#previousWait.httpFailure
                          ? [
                                "Range response during previous wait: HTTP " +
                                    this.#previousWait.httpFailure,
                            ]
                          : []),
                  ]
                : []),
            "Buffered time ranges: " +
                (ranges?.length
                    ? ranges
                          .map(
                              ({ start, end }) =>
                                  seconds(start) + "–" + seconds(end),
                          )
                          .join(", ")
                    : "Unavailable"),
            "Last presented frame: " + seconds(this.#lastDiagnosticFrame),
            ...(media?.framesPresented !== undefined &&
            Number.isFinite(media.framesPresented)
                ? [
                      "Frames presented since seek or reset: " +
                          media.framesPresented,
                  ]
                : []),
            ...(buffer?.measured
                ? [
                      "Delivery: " +
                          buffer.received +
                          " bytes received, " +
                          buffer.bytesPerSecond +
                          " bytes/s",
                  ]
                : []),
            ...(buffer?.deliveryWaiting ? ["Delivery wait: Reported"] : []),
            ...(buffer?.httpFailure
                ? ["Last range response: HTTP " + buffer.httpFailure]
                : []),
            ...(buffer?.decodeBound ? ["Decoder wait: Reported"] : []),
            ...(buffer?.renderContended
                ? ["Browser rendering delay: Observed"]
                : []),
            ...(media?.audioContextState &&
            ["running", "suspended", "closed", "interrupted"].includes(
                media.audioContextState,
            )
                ? ["Audio context: " + media.audioContextState]
                : []),
        ].join("\n");
    }

    #resolveWaitMessage(context: PlaybackWaitContext): string | null {
        return playbackWaitMessage({
            offline: context.offline,
            delivery: context.delivery,
            buffer: this.#transfer,
            bufferingWithoutError:
                !this.#playbackError && context.expectingVideo,
            position: context.positionSeconds,
        });
    }

    #syncWaitAndStartup(
        context: PlaybackWaitContext | undefined,
        nowMs: number,
    ): void {
        const waitMessage = context ? this.#resolveWaitMessage(context) : null;
        const errorMessage =
            this.#playbackError === codecError
                ? codecError
                : this.#playbackError
                  ? (waitMessage ?? this.#playbackError)
                  : "";
        if (errorMessage) this.#lastError = errorMessage;

        const startup = this.#startup;
        if (startup && startup.endedAtMs === undefined) {
            const problem = errorMessage || waitMessage;
            if (problem) startup.problem = problem;
            if (this.#state.ready) {
                startup.endedAtMs = nowMs;
            } else if (this.#playbackError) {
                startup.interruptedAtMs ??= nowMs;
            } else {
                startup.interruptedAtMs = undefined;
            }
        }

        const phase = this.#state.phase;
        const previous = this.#lastWait;
        if (
            this.#playbackError ||
            (phase !== "buffering" && phase !== "seeking")
        ) {
            if (previous && previous.endedAtMs === undefined) {
                this.#lastWait = { ...previous, endedAtMs: nowMs };
            }
            this.#pendingWaitStartBuffer = undefined;
            return;
        }

        const continuing =
            previous !== null &&
            previous.endedAtMs === undefined &&
            (phase !== "seeking" ||
                (previous.phase === "seeking" &&
                    previous.seekAttempt === this.#seekAttempt));
        if (!continuing && previous) {
            this.#previousWait = {
                ...previous,
                endedAtMs: previous.endedAtMs ?? nowMs,
            };
        }
        const startBuffer = this.#pendingWaitStartBuffer;
        this.#pendingWaitStartBuffer = undefined;
        const wait: PlaybackWait = continuing
            ? previous
            : {
                  phase,
                  seekAttempt: this.#seekAttempt,
                  startedAtMs: nowMs,
                  positionSeconds: context?.positionSeconds,
                  buffer: startBuffer ?? this.#transfer ?? undefined,
              };
        this.#lastWait = {
            ...wait,
            problem: waitMessage ?? wait.problem,
            httpFailure: this.#transfer?.httpFailure ?? wait.httpFailure,
        };
    }
}

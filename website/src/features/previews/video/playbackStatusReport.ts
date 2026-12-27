import { version } from "../../../../package.json";
import { fileRequestStatusUrl } from "../fileRequestStatus";
import type { PictureSyncSummary } from "./pictureSync";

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
    /** The server's advice about a video that Telegram no longer has. */
    missing?: string | null;
    expectingVideo: boolean;
    positionSeconds?: number;
};

export type PlaybackDiagnosticsMedia = {
    formatName?: string;
    videoCodec?: string;
    videoWidth?: number;
    videoHeight?: number;
    audioCodec?: string;
    audioUnplayable?: boolean;
    pictureBehindSeconds?: number;
    pictureSync?: PictureSyncSummary;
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

const CODEC_ERROR_ENDING =
    "codec is unsupported on this device. Download the original to open it in a video app.";

/** Names come from a fixed list; a file cannot put its own text in a message. */
export function codecError(codec?: string): string {
    const name = codecName(codec);
    return name
        ? `This video uses ${name}. That ${CODEC_ERROR_ENDING}`
        : `This video’s ${CODEC_ERROR_ENDING}`;
}

export function isCodecError(message: string): boolean {
    return message.endsWith(CODEC_ERROR_ENDING);
}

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
    missing,
    buffer,
    bufferingWithoutError,
    position,
}: {
    offline: boolean;
    delivery: PlaybackDeliveryStatus | null;
    missing?: string | null;
    buffer: VideoBufferSnapshot | null;
    bufferingWithoutError: boolean;
    position?: number;
}): string | null {
    if (offline) return "This browser is offline. Check your connection.";
    if (missing) return missing;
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

export function resolvePlaybackErrorMessage(
    playbackError: string,
    waitMessage: string | null,
): string {
    if (isCodecError(playbackError)) return playbackError;
    return playbackError ? (waitMessage ?? playbackError) : "";
}

export function resolvePlaybackStatusView(
    state: VideoLoadState,
    playbackError: string,
    waitMessage: string | null,
): PlaybackStatusView {
    const copy =
        state.phase !== "ready"
            ? (waitMessage ?? phaseCopy[state.phase])
            : null;
    const errorMessage = resolvePlaybackErrorMessage(
        playbackError,
        waitMessage,
    );
    return {
        phase: playbackError ? "error" : state.phase,
        copy,
        errorMessage,
        explanation: errorMessage || copy || "No current playback wait.",
    };
}

const codecNames: Record<string, string> = {
    avc1: "H.264",
    avc3: "H.264",
    h264: "H.264",
    h263: "H.263",
    hev1: "HEVC (H.265)",
    hvc1: "HEVC (H.265)",
    h265: "HEVC (H.265)",
    hevc: "HEVC (H.265)",
    vvc: "VVC (H.266)",
    h266: "VVC (H.266)",
    av01: "AV1",
    av1: "AV1",
    vp6: "VP6",
    vp6f: "VP6",
    vp8: "VP8",
    vp9: "VP9",
    vp09: "VP9",
    mpeg1video: "MPEG-1",
    mpeg2video: "MPEG-2",
    mpeg4: "MPEG-4",
    msmpeg4v1: "Microsoft MPEG-4",
    msmpeg4v2: "Microsoft MPEG-4",
    msmpeg4v3: "Microsoft MPEG-4",
    wmv1: "WMV 7",
    wmv2: "WMV 8",
    wmv3: "WMV 9",
    vc1: "VC-1",
    theora: "Theora",
    flv1: "Sorenson Spark",
    rv30: "RealVideo",
    rv40: "RealVideo",
    prores: "ProRes",
    dnxhd: "DNxHD",
    mjpeg: "Motion JPEG",
    aac: "AAC",
    mp4a: "AAC",
    ac3: "AC-3",
    eac3: "E-AC-3",
    dts: "DTS",
    truehd: "TrueHD",
    mlp: "MLP",
    opus: "Opus",
    vorbis: "Vorbis",
    flac: "FLAC",
    alac: "ALAC",
    mp2: "MP2",
    mp3: "MP3",
    wavpack: "WavPack",
    tta: "TTA",
    wmav1: "WMA",
    wmav2: "WMA",
    wmapro: "WMA Pro",
    wmalossless: "WMA Lossless",
    adpcm_g722: "G.722",
    cook: "RealAudio",
};

function knownCodec(value: string | undefined): string | undefined {
    const name = value?.toLowerCase().split(".")[0];
    if (!name) return;
    return Object.hasOwn(codecNames, name) ||
        /^pcm_[suf][0-9]{1,2}(?:le|be)$/.test(name)
        ? name
        : undefined;
}

/** A readable codec name, or undefined for anything outside the fixed list. */
export function codecName(value: string | undefined): string | undefined {
    const codec = knownCodec(value);
    return codec && (codecNames[codec] ?? "PCM");
}

function reportCodec(value: string | undefined): string {
    return knownCodec(value) ?? (value ? "Unknown" : "Unavailable");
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

export function formatPlaybackDiagnosticsReport({
    appVersion = version,
    buildId,
    capturedAtIso,
    view,
    waitSeconds,
    lastProblem,
    startup,
    lastWait,
    previousWait,
    lastDiagnosticFrame,
    media,
    nowMs,
}: {
    appVersion?: string;
    buildId?: string;
    capturedAtIso: string;
    view: PlaybackStatusView;
    waitSeconds: number;
    lastProblem?: string;
    startup?: PlaybackStartup;
    lastWait: PlaybackWait | null;
    previousWait: PlaybackWait | null;
    lastDiagnosticFrame?: number;
    media: PlaybackDiagnosticsMedia | null;
    nowMs: number;
}): string {
    const activeWaitSeconds = view.errorMessage || view.copy ? waitSeconds : 0;
    const format = media?.formatName?.split(",")[0];
    const buffer = media?.buffer;
    const ranges = buffer?.ranges.slice(-8);
    const rate = media?.playbackRate;
    const waitPosition = lastWait?.positionSeconds;
    const waitRange = lastWait?.buffer?.ranges.find(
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
        "Build: " + appVersion + (buildId ? " (" + buildId + ")" : ""),
        "Captured at: " + capturedAtIso,
        "Mode: Original",
        "Player state: " + view.phase,
        "Player message: " + view.explanation,
        ...(lastProblem && lastProblem !== view.explanation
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
                      (startup.openingAtMs === undefined ? startupStatus : ""),
                  ...(startup.openingAtMs !== undefined
                      ? [
                            "Media opening and preparation: " +
                                seconds(
                                    (startupEndMs - startup.openingAtMs) / 1000,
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
        "Video codec: " + reportCodec(media?.videoCodec),
        ...(media?.videoWidth && media.videoHeight
            ? [`Video dimensions: ${media.videoWidth} × ${media.videoHeight}`]
            : []),
        ...(buffer
            ? [
                  "Video decoding: " +
                      (buffer.softwareDecoding ? "Software" : "Browser"),
              ]
            : []),
        "Audio codec: " +
            reportCodec(media?.audioCodec) +
            (media?.audioUnplayable ? " (cannot be played here)" : ""),
        ...(media?.pictureSync
            ? [
                  "Picture behind sound: " +
                      seconds(media.pictureBehindSeconds) +
                      ", most " +
                      seconds(media.pictureSync.worstSeconds),
                  "Picture corrections: " +
                      media.pictureSync.skips +
                      " skipped ahead, " +
                      media.pictureSync.pauses +
                      " paused together" +
                      (media.pictureSync.stopped ? ", then stopped" : ""),
              ]
            : []),
        "Position: " + seconds(media?.currentTime),
        "Rate: " +
            (rate && Number.isFinite(rate)
                ? rate.toFixed(2) + "×"
                : "Unavailable"),
        "Last playback wait: " +
            (lastWait ? describeWait(lastWait, nowMs) : "None observed"),
        ...(lastWait ? ["Wait started at: " + seconds(waitPosition)] : []),
        ...(lastWait?.httpFailure
            ? ["Range response during wait: HTTP " + lastWait.httpFailure]
            : []),
        ...(lastWait?.buffer
            ? [
                  "Estimated source video ahead at wait start: " +
                      seconds(estimatedAhead),
                  "Decoded video ahead at wait start: " +
                      seconds(lastWait.buffer.decodedSeconds),
                  ...(lastWait.buffer.deliveryWaiting
                      ? ["Delivery wait at start: Reported"]
                      : []),
                  ...(lastWait.buffer.decodeBound
                      ? ["Decoder wait at start: Reported"]
                      : []),
                  ...(lastWait.buffer.renderContended
                      ? ["Browser rendering delay at wait start: Observed"]
                      : []),
              ]
            : []),
        ...(previousWait
            ? [
                  "Previous playback wait: " +
                      describeWait(previousWait, nowMs) +
                      " at " +
                      seconds(previousWait.positionSeconds),
                  ...(previousWait.httpFailure
                      ? [
                            "Range response during previous wait: HTTP " +
                                previousWait.httpFailure,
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
        "Last presented frame: " + seconds(lastDiagnosticFrame),
        ...(media?.framesPresented !== undefined &&
        Number.isFinite(media.framesPresented)
            ? ["Frames presented since seek or reset: " + media.framesPresented]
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

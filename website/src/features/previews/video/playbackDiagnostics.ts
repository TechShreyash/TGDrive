import type { MoviElement } from "movi-player/element/slim";
import { version } from "../../../../package.json";
import { fileRequestStatusUrl } from "../fileRequestStatus";
import type { VideoBufferSnapshot } from "./videoPlaybackStatus";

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

function knownCodec(value: string | undefined): string | undefined {
    if (!value) return;
    const name = value.toLowerCase().split(".")[0];
    return /^(?:avc[13]|hev1|hvc1|vp09|av01|mp4a|av1|h26[345]|hevc|vp[689]|mpeg[124](?:video)?|theora|vc1|wmv[123]|aac|ac3|eac3|dts|truehd|opus|vorbis|flac|mp[23]|alac|pcm_[suf][0-9]{1,2}(?:le|be))$/.test(
        name,
    )
        ? name
        : undefined;
}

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

function seconds(value: number | undefined) {
    return value != null && Number.isFinite(value) && value >= 0
        ? value.toFixed(2) + " s"
        : "Unavailable";
}

function describeWait(wait: PlaybackWait) {
    const label = wait.phase === "seeking" ? "Seeking" : "Buffering";
    const duration = seconds(
        ((wait.endedAtMs ?? performance.now()) - wait.startedAtMs) / 1000,
    );
    return wait.endedAtMs === undefined
        ? label + " in progress for " + duration
        : label + " ended after " + duration;
}

export function playbackDiagnostics({
    player,
    buffer,
    lastFrame,
    startup,
    lastWait,
    previousWait,
    lastProblem,
    phase,
    explanation,
    waitSeconds,
}: {
    player: MoviElement | null;
    buffer?: VideoBufferSnapshot;
    lastFrame?: number;
    startup?: PlaybackStartup;
    lastWait: PlaybackWait | null;
    previousWait: PlaybackWait | null;
    lastProblem?: string;
    phase: string;
    explanation: string;
    waitSeconds: number;
}): string {
    const build = Array.from(document.scripts)
        .map(
            (script) =>
                script
                    .getAttribute("src")
                    ?.match(
                        /^\/(?:assets|static)\/index-([a-z0-9_-]{6,24})\.js$/i,
                    )?.[1],
        )
        .find(Boolean);
    const engine = player?.player;
    const format = engine?.getMediaInfo()?.formatName?.split(",")[0];
    const tracks = engine?.trackManager;
    const video = tracks?.getActiveVideoTrack();
    const health = engine?.getRenderHealth();
    const audio = engine as
        | {
              audioRenderer?: { audioContext?: { state?: string } };
          }
        | null
        | undefined;
    const audioState = audio?.audioRenderer?.audioContext?.state;
    const ranges = buffer?.ranges.slice(-8);
    const rate = player?.playbackRate;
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
        startup?.endedAtMs ?? startup?.interruptedAtMs ?? performance.now();
    const startupStatus =
        startup?.endedAtMs !== undefined
            ? ""
            : startup?.interruptedAtMs !== undefined
              ? " (interrupted)"
              : " (in progress)";
    return [
        "TGDrive playback diagnostics",
        "Build: " + version + (build ? " (" + build + ")" : ""),
        "Captured at: " + new Date().toISOString(),
        "Mode: Original",
        "Player state: " + phase,
        "Player message: " + explanation,
        ...(lastProblem && lastProblem !== explanation
            ? ["Last reported problem: " + lastProblem]
            : []),
        ...(waitSeconds > 0 ? ["Current wait: " + seconds(waitSeconds)] : []),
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
        "Video codec: " + (knownCodec(video?.codec) ?? "Unavailable"),
        ...(video?.width && video.height
            ? [`Video dimensions: ${video.width} × ${video.height}`]
            : []),
        ...(buffer?.softwareDecoding ? ["Video decoding: Software"] : []),
        "Audio codec: " +
            (knownCodec(tracks?.getActiveAudioTrack()?.codec) ?? "Unavailable"),
        "Position: " + seconds(player?.currentTime),
        "Rate: " +
            (rate && Number.isFinite(rate)
                ? rate.toFixed(2) + "×"
                : "Unavailable"),
        "Last playback wait: " +
            (lastWait ? describeWait(lastWait) : "None observed"),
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
                      describeWait(previousWait) +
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
        "Last presented frame: " + seconds(lastFrame),
        ...(health && Number.isFinite(health.framesPresented)
            ? [
                  "Frames presented since seek or reset: " +
                      health.framesPresented,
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
        ...(audioState &&
        ["running", "suspended", "closed", "interrupted"].includes(audioState)
            ? ["Audio context: " + audioState]
            : []),
    ].join("\n");
}

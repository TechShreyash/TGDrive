import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import type { MoviElement } from "movi-player/element/slim";
import { watchFileRequestStatus } from "../fileRequestStatus";
import {
    playbackDiagnostics,
    playbackDeliveryStatus,
    playbackFileStatusUrl,
    playbackWaitMessage,
    type PlaybackDeliveryStatus,
    type PlaybackStartup,
    type PlaybackWait,
} from "./playbackDiagnostics";

export type VideoLoadState = {
    phase:
        "player" | "opening" | "preparing" | "ready" | "buffering" | "seeking";
    ready: boolean;
};
type VideoLoadEvent =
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
/** Movi's source-window time ranges are estimates, not decoded readiness. */
export function videoBufferSnapshot(player: {
    duration: number;
    currentTime: number;
    buffered: TimeRanges;
    player?: {
        getSource?: () => unknown;
        pictureRunwaySeconds?: () => number;
        deliveryStarved?: () => boolean;
        isDecodeBound?: () => boolean;
        getRenderHealth?: () => {
            hostContended: boolean;
            presentationDeadlineMissedAtMs?: number;
        } | null;
        isSoftwareDecoding?: () => boolean;
    } | null;
}): VideoBufferSnapshot {
    const duration = player.duration;
    const bounded = Number.isFinite(duration) && duration > 0;
    const ranges: VideoBufferSnapshot["ranges"] = [];
    for (let index = 0; index < player.buffered.length; index++) {
        const start = Math.max(0, player.buffered.start(index));
        const rawEnd = player.buffered.end(index);
        const end = bounded ? Math.min(duration, rawEnd) : rawEnd;
        if (Number.isFinite(start) && Number.isFinite(end) && end > start)
            ranges.push({ start, end });
    }
    ranges.sort((left, right) => left.start - right.start);
    const merged: typeof ranges = [];
    for (const range of ranges) {
        const last = merged.at(-1);
        if (last && range.start <= last.end)
            last.end = Math.max(last.end, range.end);
        else merged.push({ ...range });
    }
    const source = player.player?.getSource?.() as {
        getNetworkStats?: () => { totalBytes?: number; currentSpeed?: number };
        lastRangeHttpStatus?: number;
        invalidRangeResponse?: boolean;
    } | null;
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
const phaseCopy = {
    player: "Initializing video engine…",
    opening: "Opening video…",
    preparing: "Preparing media tracks…",
    buffering: "Waiting for video data…",
    seeking: "Loading this part…",
};
/** Bytes alone do not prove that a decoder can make playback usable. */
export function videoWaitAllowsRetry(idleMs: number, waitMs: number) {
    return idleMs >= 15000 || waitMs >= 60000;
}
export const codecError =
    "This video’s codec is unsupported on this device. Download the original to open it in a video app.";

export function usePlaybackStatus(
    source: string,
    state: VideoLoadState,
    seekAttempt: number,
    activePlayer: RefObject<MoviElement | null>,
) {
    const [slow, setSlow] = useState(false);
    const [waitSeconds, setWaitSeconds] = useState(0);
    const [showStatus, setShowStatus] = useState(false);
    const [playbackError, setPlaybackError] = useState("");
    const [transfer, setTransfer] = useState<VideoBufferSnapshot | null>(null);
    const startup = useRef<PlaybackStartup | undefined>(undefined);
    const lastError = useRef<string | undefined>(undefined);
    const lastWait = useRef<PlaybackWait | null>(null);
    const waitStartBuffer = useRef<VideoBufferSnapshot | undefined>(undefined);
    const previousWait = useRef<PlaybackWait | null>(null);
    const lastDiagnosticFrame = useRef<number | undefined>(undefined);
    const diagnosticContext = useRef({
        phase: "player",
        explanation: "",
        waitSeconds: 0,
    });
    const [offline, setOffline] = useState(() => navigator.onLine === false);
    useEffect(() => {
        const update = () => setOffline(navigator.onLine === false);
        window.addEventListener("offline", update);
        window.addEventListener("online", update);
        return () => {
            window.removeEventListener("offline", update);
            window.removeEventListener("online", update);
        };
    }, []);
    const statusUrl = playbackFileStatusUrl(source, window.location.origin);
    const waiting =
        !offline &&
        ((Boolean(playbackError) && playbackError !== codecError) ||
            (showStatus &&
                state.phase !== "ready" &&
                state.phase !== "player"));
    const statusScope = useMemo(
        () => ({ statusUrl }),
        [statusUrl, waiting, state.phase, seekAttempt],
    );
    const [statusSample, setStatusSample] = useState<{
        scope: typeof statusScope;
        delivery: PlaybackDeliveryStatus;
    } | null>(null);
    useEffect(() => {
        if (!statusUrl || !waiting) return;
        return watchFileRequestStatus(
            statusUrl,
            (status) => {
                const delivery = status ? playbackDeliveryStatus(status) : null;
                setStatusSample(
                    delivery ? { scope: statusScope, delivery } : null,
                );
            },
            2500,
        );
    }, [waiting, statusUrl, statusScope]);
    useEffect(() => {
        setShowStatus(false);
        if (state.phase === "ready") return;
        // Short startup work stays quiet. Playback waits are already debounced below.
        const timer = window.setTimeout(
            () => setShowStatus(true),
            state.ready ? 0 : 500,
        );
        return () => clearTimeout(timer);
    }, [state.phase, state.ready, source]);
    useEffect(() => {
        setWaitSeconds(0);
        setSlow(false);
        if (state.phase === "ready") return;
        const began = performance.now();
        let activityAt = began;
        let received = activePlayer.current
            ? videoBufferSnapshot(activePlayer.current).received
            : 0;
        let time = activePlayer.current?.currentTime ?? 0;
        let decoded = 0;
        const timer = window.setInterval(() => {
            const now = performance.now();
            const player = activePlayer.current;
            if (player) {
                const sample = videoBufferSnapshot(player);
                if (sample.received > received) activityAt = now;
                if (
                    sample.decodedSeconds > decoded ||
                    videoIsAdvancing(
                        time,
                        player.currentTime,
                        player.paused,
                        player.seeking,
                    )
                ) {
                    activityAt = now;
                }
                received = sample.received;
                decoded = sample.decodedSeconds;
                time = player.currentTime;
            }
            setWaitSeconds(Math.floor((now - began) / 1000));
            setSlow(videoWaitAllowsRetry(now - activityAt, now - began));
        }, 1000);
        return () => clearInterval(timer);
    }, [state.phase, source, seekAttempt]);
    const core = activePlayer.current?.player;
    const expectingVideo =
        state.phase === "buffering" &&
        core?.getVideoTracks().some((track) => !track.isAttachedPic) &&
        !core.isAudioOnly() &&
        !core.isPastVideoEnd() &&
        (!document.hidden || core.isPiPActive);
    const waitMessage = playbackWaitMessage({
        offline,
        delivery:
            statusSample?.scope === statusScope ? statusSample.delivery : null,
        buffer: transfer,
        bufferingWithoutError: !playbackError && expectingVideo === true,
        position: activePlayer.current?.currentTime,
    });
    const copy =
        state.phase !== "ready"
            ? (waitMessage ?? phaseCopy[state.phase])
            : null;
    const errorMessage =
        playbackError === codecError
            ? codecError
            : playbackError && (waitMessage ?? playbackError);
    useEffect(() => {
        if (errorMessage) lastError.current = errorMessage;
        const startupAttempt = startup.current;
        if (startupAttempt && startupAttempt.endedAtMs === undefined) {
            const problem = errorMessage || waitMessage;
            if (problem) startupAttempt.problem = problem;
            if (state.ready) {
                startupAttempt.endedAtMs = performance.now();
            } else if (playbackError) {
                startupAttempt.interruptedAtMs ??= performance.now();
            } else {
                startupAttempt.interruptedAtMs = undefined;
            }
        }
        const phase = state.phase;
        const previous = lastWait.current;
        if (playbackError || (phase !== "buffering" && phase !== "seeking")) {
            if (previous && previous.endedAtMs === undefined)
                lastWait.current = {
                    ...previous,
                    endedAtMs: performance.now(),
                };
            return;
        }

        const continuing =
            previous !== null &&
            previous.endedAtMs === undefined &&
            (phase !== "seeking" ||
                (previous.phase === "seeking" &&
                    previous.seekAttempt === seekAttempt));
        if (!continuing && previous)
            previousWait.current = {
                ...previous,
                endedAtMs: previous.endedAtMs ?? performance.now(),
            };
        const player = activePlayer.current;
        const startBuffer = waitStartBuffer.current;
        waitStartBuffer.current = undefined;
        const wait: PlaybackWait = continuing
            ? previous
            : {
                  phase,
                  seekAttempt,
                  startedAtMs: performance.now(),
                  positionSeconds: player?.currentTime,
                  buffer:
                      startBuffer ??
                      (player ? videoBufferSnapshot(player) : undefined),
              };
        lastWait.current = {
            ...wait,
            problem: waitMessage ?? wait.problem,
            httpFailure: transfer?.httpFailure ?? wait.httpFailure,
        };
    }, [
        state.phase,
        state.ready,
        seekAttempt,
        playbackError,
        errorMessage,
        waitMessage,
        transfer,
        activePlayer,
    ]);
    diagnosticContext.current = {
        phase: playbackError ? "error" : state.phase,
        explanation: errorMessage || copy || "No current playback wait.",
        waitSeconds: playbackError || copy ? waitSeconds : 0,
    };

    return {
        copy,
        errorMessage,
        playbackError,
        setPlaybackError,
        transfer,
        setTransfer,
        showStatus,
        waitSeconds,
        slow,
        recordWaitStart(sample: VideoBufferSnapshot) {
            waitStartBuffer.current = sample;
            setTransfer(sample);
        },
        resetStatus() {
            waitStartBuffer.current = undefined;
            startup.current = { startedAtMs: performance.now() };
            lastWait.current = null;
            previousWait.current = null;
            lastError.current = undefined;
            lastDiagnosticFrame.current = undefined;
            setPlaybackError("");
            setTransfer(null);
        },
        recordOpening() {
            if (startup.current)
                startup.current.openingAtMs ??= performance.now();
        },
        recordStartupReconnect() {
            const startupAttempt = startup.current;
            if (startupAttempt && startupAttempt.endedAtMs === undefined)
                startupAttempt.problem ??=
                    "The video connection was interrupted.";
        },
        recordFrame(mediaTime?: number) {
            if (mediaTime != null && Number.isFinite(mediaTime))
                lastDiagnosticFrame.current = mediaTime;
        },
        captureReport() {
            const player = activePlayer.current;
            return playbackDiagnostics({
                player,
                buffer: player ? videoBufferSnapshot(player) : undefined,
                lastFrame: lastDiagnosticFrame.current,
                startup: startup.current,
                lastWait: lastWait.current,
                previousWait: previousWait.current,
                lastProblem:
                    lastWait.current?.problem ??
                    previousWait.current?.problem ??
                    lastError.current,
                ...diagnosticContext.current,
            });
        },
    };
}

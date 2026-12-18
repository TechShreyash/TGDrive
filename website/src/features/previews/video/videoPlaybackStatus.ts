import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { watchFileRequestStatus } from "../fileRequestStatus";
import {
    PlaybackStatusEngine,
    playbackDeliveryStatus,
    playbackFileStatusUrl,
    type PlaybackDeliveryStatus,
    type VideoBufferSnapshot,
    type VideoLoadState,
} from "./PlaybackStatusEngine";
import type { MoviPlayerAdapter } from "./MoviPlayerAdapter";

export {
    codecError,
    initialVideoLoadState,
    videoIsAdvancing,
    videoLoadTransition,
    videoWaitAllowsRetry,
    type VideoBufferSnapshot,
    type VideoLoadState,
} from "./PlaybackStatusEngine";
export { videoBufferSnapshot } from "./MoviPlayerAdapter";

function currentBuildId(): string | undefined {
    return Array.from(document.scripts)
        .map(
            (script) =>
                script
                    .getAttribute("src")
                    ?.match(
                        /^\/(?:assets|static)\/index-([a-z0-9_-]{6,24})\.js$/i,
                    )?.[1],
        )
        .find(Boolean);
}

export function usePlaybackStatus(
    source: string,
    state: VideoLoadState,
    seekAttempt: number,
    activeAdapter: RefObject<MoviPlayerAdapter | null>,
) {
    const engine = useMemo(
        () => new PlaybackStatusEngine({ buildId: currentBuildId() }),
        [],
    );
    const [, refresh] = useState(0);
    const [showStatus, setShowStatus] = useState(false);
    const [offline, setOffline] = useState(() => navigator.onLine === false);
    const [statusSample, setStatusSample] =
        useState<PlaybackDeliveryStatus | null>(null);
    const statusUrl = playbackFileStatusUrl(source, window.location.origin);
    const statusPolling =
        Boolean(statusUrl) && !offline && state.phase !== "ready";
    const stateRef = useRef(state);
    stateRef.current = state;
    const offlineRef = useRef(offline);
    offlineRef.current = offline;
    const statusSampleRef = useRef(statusSample);
    statusSampleRef.current = statusSample;
    const currentContext = (
        phase: VideoLoadState["phase"] = stateRef.current.phase,
    ) => {
        const adapter = activeAdapter.current;
        return {
            offline: offlineRef.current,
            delivery: statusSampleRef.current,
            expectingVideo:
                phase === "buffering" &&
                adapter?.isExpectingPicture(document.hidden) === true,
            positionSeconds: adapter?.currentTime(),
        };
    };
    const context = currentContext();

    useEffect(() => {
        const update = () => setOffline(navigator.onLine === false);
        window.addEventListener("offline", update);
        window.addEventListener("online", update);
        return () => {
            window.removeEventListener("offline", update);
            window.removeEventListener("online", update);
        };
    }, []);

    useEffect(() => {
        engine.reset();
        refresh((revision) => revision + 1);
    }, [engine, source]);

    useEffect(() => {
        if (!statusUrl || !statusPolling) {
            setStatusSample(null);
            return;
        }
        return watchFileRequestStatus(
            statusUrl,
            (status) => {
                setStatusSample(status ? playbackDeliveryStatus(status) : null);
            },
            2500,
        );
    }, [statusUrl, statusPolling]);

    useEffect(() => {
        setShowStatus(false);
        if (state.phase === "ready") return;
        const timer = window.setTimeout(
            () => setShowStatus(true),
            state.ready ? 0 : 500,
        );
        return () => clearTimeout(timer);
    }, [state.phase, state.ready, source]);

    useEffect(() => {
        const player = activeAdapter.current;
        engine.syncLoadState({
            state,
            seekAttempt,
            context,
            initialSample: player
                ? {
                      received: engine.transfer?.received ?? 0,
                      decodedSeconds:
                          player.waitClockSample()?.decodedSeconds ?? 0,
                      currentTime: player.currentTime() ?? 0,
                  }
                : undefined,
        });
        refresh((revision) => revision + 1);
    }, [engine, state, seekAttempt, offline, statusSample, activeAdapter]);

    useEffect(() => {
        if (state.phase === "ready") return;
        const timer = window.setInterval(() => {
            engine.sampleWaitClock(
                activeAdapter.current?.waitClockSample() ?? null,
            );
            refresh((revision) => revision + 1);
        }, 1000);
        return () => clearInterval(timer);
    }, [engine, state.phase, source, seekAttempt, activeAdapter]);

    const status = engine.statusView(context);
    return {
        copy: state.phase !== "ready" ? status.copy : null,
        errorMessage: status.errorMessage,
        playbackError: engine.playbackError,
        setPlaybackError(message: string) {
            engine.setPlaybackError(message, undefined, currentContext());
            refresh((revision) => revision + 1);
        },
        transfer: engine.transfer,
        setTransfer(sample: VideoBufferSnapshot | null) {
            engine.setTransfer(sample);
            refresh((revision) => revision + 1);
        },
        showStatus,
        waitSeconds: engine.waitSeconds,
        slow: engine.slow,
        recordWaitStart(
            sample: VideoBufferSnapshot,
            kind?: "buffering" | "seeking",
        ) {
            const waitKind =
                kind ??
                (stateRef.current.phase === "seeking"
                    ? "seeking"
                    : "buffering");
            engine.beginWait(waitKind, sample, currentContext(waitKind));
            refresh((revision) => revision + 1);
        },
        recordSeek(isContinuing: boolean) {
            const received =
                activeAdapter.current?.bufferSnapshot()?.received ?? 0;
            engine.beginSeek(received, isContinuing);
        },
        recordProgressSample(
            sample: VideoBufferSnapshot,
            waitingForVideo: boolean,
        ) {
            const changed = engine.recordProgressSample(
                sample,
                waitingForVideo,
                currentContext(),
            );
            if (changed) refresh((revision) => revision + 1);
            return changed;
        },
        recordRenderDeadline(missedAtMs?: number) {
            engine.recordRenderDeadline(missedAtMs);
        },
        recordPlaybackProgress() {
            engine.recordPlaybackProgress();
        },
        clearPendingWaitIndicators() {
            engine.clearPendingWaitIndicators();
        },
        markRenderEvidenceBoundary() {
            engine.markRenderEvidenceBoundary();
        },
        resetStatus() {
            engine.reset();
            refresh((revision) => revision + 1);
        },
        recordOpening() {
            engine.recordOpening();
        },
        recordStartupReconnect() {
            engine.recordStartupReconnect();
        },
        recordFrame(mediaTime?: number) {
            engine.recordFrame(mediaTime);
        },
        captureReport() {
            return engine.formatReport(
                activeAdapter.current?.diagnosticsMedia() ?? null,
                currentContext(),
            );
        },
    };
}

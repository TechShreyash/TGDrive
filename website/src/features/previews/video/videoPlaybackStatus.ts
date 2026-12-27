import {
    useEffect,
    useMemo,
    useRef,
    useState,
    useSyncExternalStore,
    type RefObject,
} from "react";
import { FILE_MISSING } from "../../shares/shareOutcome";
import { watchFileRequestStatus } from "../fileRequestStatus";
import {
    PlaybackStatusEngine,
    isCodecError,
    playbackDeliveryStatus,
    playbackFileStatusUrl,
    type PlaybackDeliveryStatus,
    type VideoBufferSnapshot,
    type VideoLoadEvent,
    type VideoLoadPhase,
} from "./PlaybackStatusEngine";
import type { MoviPlayerAdapter } from "./MoviPlayerAdapter";

export {
    codecError,
    codecName,
    isCodecError,
    videoIsAdvancing,
    type VideoBufferSnapshot,
    type VideoLoadState,
} from "./PlaybackStatusEngine";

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
    activeAdapter: RefObject<MoviPlayerAdapter | null>,
) {
    const engine = useMemo(
        () => new PlaybackStatusEngine({ buildId: currentBuildId() }),
        [],
    );
    const snapshot = useSyncExternalStore(engine.subscribe, engine.getSnapshot);
    const [startupShowStatus, setStartupShowStatus] = useState(false);
    const [offline, setOffline] = useState(() => navigator.onLine === false);
    const [statusSample, setStatusSample] =
        useState<PlaybackDeliveryStatus | null>(null);
    const [missing, setMissing] = useState<string | null>(null);

    const stateRef = useRef(snapshot.state);
    stateRef.current = snapshot.state;
    const offlineRef = useRef(offline);
    offlineRef.current = offline;
    const statusSampleRef = useRef(statusSample);
    statusSampleRef.current = statusSample;
    const missingRef = useRef(missing);
    missingRef.current = missing;

    const currentContext = useMemo(
        () =>
            (phase: VideoLoadPhase = stateRef.current.phase) => {
                const adapter = activeAdapter.current;
                return {
                    offline: offlineRef.current,
                    delivery: statusSampleRef.current,
                    missing: missingRef.current,
                    expectingVideo:
                        phase === "buffering" &&
                        adapter?.isExpectingVideo(document.hidden) === true,
                    positionSeconds: adapter?.currentTime(),
                };
            },
        [activeAdapter],
    );

    const showStatus =
        snapshot.state.phase === "ready"
            ? false
            : snapshot.state.ready
              ? true
              : startupShowStatus;
    const statusUrl = playbackFileStatusUrl(source, window.location.origin);
    const statusPolling =
        Boolean(statusUrl) &&
        !offline &&
        ((Boolean(snapshot.playbackError) &&
            !isCodecError(snapshot.playbackError)) ||
            (showStatus &&
                snapshot.state.phase !== "ready" &&
                snapshot.state.phase !== "player"));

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
    }, [engine, source]);

    useEffect(() => {
        if (!statusUrl || !statusPolling) {
            setStatusSample(null);
            setMissing(null);
            return;
        }
        return watchFileRequestStatus(
            statusUrl,
            (status) => {
                setStatusSample(status ? playbackDeliveryStatus(status) : null);
                setMissing(
                    status?.code === FILE_MISSING
                        ? (status.detail ?? null)
                        : null,
                );
            },
            2500,
        );
    }, [statusUrl, statusPolling]);

    useEffect(() => {
        setStartupShowStatus(false);
        if (snapshot.state.ready) return;
        // Short startup work stays quiet. Playback waits are already debounced.
        const timer = window.setTimeout(() => setStartupShowStatus(true), 500);
        return () => clearTimeout(timer);
    }, [snapshot.state.ready, source, snapshot.resetGeneration]);

    useEffect(() => {
        engine.syncExternalContext(currentContext());
    }, [engine, offline, statusSample, missing, currentContext]);

    const waitingActive = snapshot.state.phase !== "ready";
    useEffect(() => {
        if (!waitingActive) return;
        const timer = window.setInterval(() => {
            engine.sampleWaitClock(
                activeAdapter.current?.waitClockSample() ?? null,
            );
        }, 1000);
        return () => clearInterval(timer);
    }, [engine, waitingActive, activeAdapter]);

    const actions = useMemo(
        () => ({
            transition(event: VideoLoadEvent) {
                return engine.transition(
                    event,
                    undefined,
                    currentContext(),
                    activeAdapter.current?.waitClockSample() ?? undefined,
                );
            },
            setPlaybackError(message: string) {
                if (!message) {
                    engine.clearPlaybackError(undefined, currentContext());
                    return;
                }
                engine.setPlaybackError(message, undefined, currentContext());
            },
            setTransfer(sample: VideoBufferSnapshot | null) {
                engine.setTransfer(sample);
            },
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
            },
            recordSeek(isContinuing: boolean) {
                const sample = activeAdapter.current?.waitClockSample();
                const received =
                    sample?.received ??
                    activeAdapter.current?.bufferSnapshot()?.received ??
                    0;
                engine.beginSeek(
                    received,
                    isContinuing,
                    undefined,
                    sample ?? undefined,
                );
            },
            recordBufferProgress(
                sample: VideoBufferSnapshot,
                waitingForVideo: boolean,
            ) {
                return engine.recordBufferProgress(
                    sample,
                    waitingForVideo,
                    undefined,
                    currentContext(),
                );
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
        }),
        [engine, activeAdapter, currentContext],
    );

    const status = engine.statusView(currentContext());
    return {
        state: snapshot.state,
        copy: snapshot.state.phase !== "ready" ? status.copy : null,
        errorMessage: status.errorMessage,
        playbackError: snapshot.playbackError,
        transfer: snapshot.transfer,
        showStatus,
        waitSeconds: snapshot.waitSeconds,
        slow: snapshot.slow,
        ...actions,
    };
}

import {
    useCallback,
    useEffect,
    useLayoutEffect,
    useMemo,
    useRef,
    useState,
} from "react";
import { createPortal } from "react-dom";
import {
    Copy,
    Download,
    ExternalLink,
    LoaderCircle,
    Play,
    RefreshCw,
    RotateCcw,
    X,
} from "lucide-react";
import { Button, Group, Textarea } from "@mantine/core";
import { formatBytes } from "../../../shared/types";
import { Modal } from "../../../shared/components";
import {
    MoviPlayerAdapter,
    preloadVideoEngine,
    videoResumeTime,
    type UnplayableAudio,
} from "./MoviPlayerAdapter";
import {
    codecError,
    codecName,
    isCodecError,
    usePlaybackStatus,
    videoIsAdvancing,
} from "./videoPlaybackStatus";
import { installVideoOpening, openVideoEarly } from "./videoOpening";
import { loadVideoPoster } from "./videoPoster";
import {
    createReaderProgress,
    type ReaderProgress,
    type ReaderProgressMode,
} from "../ReaderProgress";
import {
    formatVideoTime,
    savedVideoResumeTime,
    videoSaveIntervalMs,
} from "./videoProgressHelpers";
import "./AdvancedVideo.css";

export default function AdvancedVideo({
    fileId,
    progressMode,
    src,
    downloadUrl,
    posterUrl,
    storyboardUrl,
    size,
    name,
    playback,
    browserPlayerUrl,
    onPlaybackFailure,
    onPlaybackReady,
}: {
    fileId: string;
    progressMode: ReaderProgressMode | null;
    src: string;
    downloadUrl: string;
    posterUrl: string;
    storyboardUrl: string;
    size: number;
    name: string;
    playback: { current: { time: number; playing: boolean } | null };
    /** The page with the browser's own player, for formats it may play. */
    browserPlayerUrl?: string;
    onPlaybackFailure?: (signal: AbortSignal) => Promise<void>;
    onPlaybackReady?: () => void;
}) {
    const host = useRef<HTMLDivElement>(null);
    const loadedPoster = useRef<{ url: string; blob: Blob } | null>(null);
    const activeAdapter = useRef<MoviPlayerAdapter | null>(null);
    const restorePlayerFocus = useRef(false);
    const [attempt, setAttempt] = useState(0);
    const source = useMemo(() => {
        const url = new URL(src, window.location.origin);
        if (url.origin === window.location.origin && url.pathname === "/file")
            url.searchParams.set("request_id", crypto.randomUUID());
        return url.href;
        // oxlint-disable-next-line react-hooks/exhaustive-deps -- attempt intentionally triggers a fresh request_id on retry
    }, [src, attempt]);
    const [diagnosticsText, setDiagnosticsText] = useState("");
    const [copyResult, setCopyResult] = useState<
        "copied" | "unavailable" | null
    >(null);
    const {
        state,
        copy,
        errorMessage,
        playbackError,
        setPlaybackError,
        transition,
        resetStatus,
        recordOpening,
        recordStartupReconnect,
        recordWaitStart,
        recordBufferProgress,
        recordSeek,
        recordRenderDeadline,
        recordPlaybackProgress,
        clearPendingWaitIndicators,
        markRenderEvidenceBoundary,
        recordFrame,
        captureReport,
        setTransfer,
        transfer,
        showStatus,
        waitSeconds,
        slow,
    } = usePlaybackStatus(source, activeAdapter);
    const openDiagnostics = useCallback(() => {
        setCopyResult(null);
        setDiagnosticsText(captureReport());
    }, [captureReport]);
    const copyReport = async () => {
        try {
            await navigator.clipboard.writeText(diagnosticsText);
            setCopyResult("copied");
        } catch {
            setCopyResult("unavailable");
        }
    };
    const [smoothNotice, setSmoothNotice] = useState<
        "none" | "shown" | "dismissed"
    >("none");
    const [silentAudio, setSilentAudio] = useState<UnplayableAudio | null>(
        null,
    );
    const [dismissedAudio, setDismissedAudio] = useState<number | null>(null);
    const [continueTime, setContinueTime] = useState<number | null>(null);
    /** The saved position this video opened at, until it is watched. */
    const [resumedAt, setResumedAt] = useState<number | null>(null);
    const [progressNotice, setProgressNotice] = useState("");
    const [progressAttempt, setProgressAttempt] = useState(0);
    const [progressDecision, setProgressDecision] = useState<
        "pending" | "ready" | "choice" | "failed"
    >("pending");
    const decision = useRef(progressDecision);
    const decide = (value: typeof progressDecision) => {
        decision.current = value;
        setProgressDecision(value);
    };
    const manualPosition = useRef(false);
    const knownPosition = useRef<number | null>(null);
    const scopeNeedsChoice = useRef(false);
    const previousProgressMode = useRef(progressMode);
    const resumeAppliedAdapter = useRef<MoviPlayerAdapter | null>(null);
    const seekSavedPosition = useRef<
        ((time: number, play: boolean) => Promise<boolean>) | null
    >(null);
    const flushProgress = useRef<(() => void) | null>(null);
    const cancelSavedSeek = useRef<(() => void) | null>(null);
    const progressGeneration = useRef(0);
    const readerProgress = useRef<ReaderProgress<"video"> | null>(null);
    /** Saving stopped or failed, so its notice stays until a save succeeds. */
    const progressProblem = useRef(false);
    const progressAccess = useRef(progressMode);
    progressAccess.current = progressMode;
    const progressActive = useRef(false);
    const hasStartedWatching = useRef(false);
    const playbackHasStarted = useRef(false);
    const closingPosition = useRef<
        (() => { time: number; duration: number } | null) | null
    >(null);
    const handleProgressProblem = (message: string) => {
        progressProblem.current = Boolean(message);
        setProgressNotice(message);
    };
    const closingSnapshot = () => {
        const saved = closingPosition.current?.();
        return saved
            ? {
                  position_seconds: saved.time,
                  duration_seconds: saved.duration,
              }
            : undefined;
    };
    const observeProgressActivation = (explicit = false) => {
        readerProgress.current?.observeActivation(explicit);
    };
    const acceptCurrentProgress = (manual = false) => {
        if (manual) {
            manualPosition.current = true;
            knownPosition.current = null;
        }
        scopeNeedsChoice.current = false;
        decide("ready");
        setContinueTime(null);
        if (!progressProblem.current) setProgressNotice("");
        if (
            playbackHasStarted.current ||
            (manual && progressAccess.current !== "server")
        )
            void readerProgress.current?.start();
        flushProgress.current?.();
    };
    const finalizeProgress = () => {
        const progress = readerProgress.current;
        if (!progress) return;
        progress.close(closingSnapshot());
        readerProgress.current = null;
    };
    useEffect(() => {
        hasStartedWatching.current = false;
        playbackHasStarted.current = false;
        manualPosition.current = false;
        scopeNeedsChoice.current = false;
        previousProgressMode.current = progressAccess.current;
        knownPosition.current = null;
        resumeAppliedAdapter.current = null;
    }, [fileId]);
    useEffect(() => {
        const controller = new AbortController();
        progressGeneration.current++;
        progressActive.current = true;
        const changedScope = Boolean(
            progressMode &&
            progressMode !== "unavailable" &&
            previousProgressMode.current &&
            previousProgressMode.current !== "unavailable" &&
            previousProgressMode.current !== progressMode,
        );
        if (progressMode && progressMode !== "unavailable")
            previousProgressMode.current = progressAccess.current;
        if (changedScope) manualPosition.current = false;
        scopeNeedsChoice.current ||= changedScope;
        knownPosition.current = null;
        progressProblem.current = false;
        decide("pending");
        resumeAppliedAdapter.current = null;
        setContinueTime(null);
        setResumedAt(null);
        const progress = createReaderProgress({
            fileId,
            kind: "video",
            mode: progressMode,
            onProblem: handleProgressProblem,
        });
        readerProgress.current = progress;
        if (progressMode === "server") {
            if (manualPosition.current) {
                acceptCurrentProgress();
            } else {
                setProgressNotice("Checking saved video position…");
                void progress
                    .load(controller.signal)
                    .then((saved) => {
                        if (controller.signal.aborted || manualPosition.current)
                            return;
                        setProgressNotice("");
                        knownPosition.current = saved?.position_seconds ?? null;
                        if (saved && saved.position_seconds > 0)
                            setContinueTime(saved.position_seconds);
                        else if (scopeNeedsChoice.current) decide("choice");
                        else acceptCurrentProgress();
                    })
                    .catch(() => {
                        if (
                            !controller.signal.aborted &&
                            !manualPosition.current
                        ) {
                            decide("failed");
                            setProgressNotice(
                                "Saved video progress is unavailable. Playback still works; your saved position is unchanged.",
                            );
                        }
                    });
            }
        } else if (progressMode === "share" || progressMode === "demo") {
            setProgressNotice("");
            void progress
                .load(controller.signal)
                .then((saved) => {
                    if (controller.signal.aborted) return;
                    const position =
                        saved && saved.position_seconds > 0
                            ? saved.position_seconds
                            : null;
                    knownPosition.current = position;
                    if (!manualPosition.current && position !== null)
                        setContinueTime(position);
                    else if (scopeNeedsChoice.current) decide("choice");
                    else acceptCurrentProgress();
                })
                .catch(() => {});
        } else
            setProgressNotice(
                progressMode === null
                    ? "Checking video resume access…"
                    : "Video resume access could not be checked. Playback still works; reopen the video to check again.",
            );
        return () => {
            progressActive.current = false;
            controller.abort();
            cancelSavedSeek.current?.();
            // oxlint-disable-next-line react-hooks/exhaustive-deps -- monotonic counter ref invalidates in-flight resume seeks on cleanup
            progressGeneration.current++;
            if (readerProgress.current === progress)
                readerProgress.current = null;
            progress.close(closingSnapshot());
            decision.current = "pending";
        };
    }, [fileId, progressMode, progressAttempt]);
    useEffect(() => {
        const adapter = activeAdapter.current;
        const duration = adapter?.duration() ?? 0;
        const saved =
            continueTime ??
            (!hasStartedWatching.current ? knownPosition.current : null);
        if (
            saved === null ||
            !state.ready ||
            !adapter ||
            !(duration > 0) ||
            manualPosition.current ||
            resumeAppliedAdapter.current === adapter
        )
            return;
        const target = savedVideoResumeTime(saved, duration);
        if (target === 0) {
            if (scopeNeedsChoice.current) decide("choice");
            else acceptCurrentProgress();
        } else if (hasStartedWatching.current) {
            decide("choice");
        } else {
            resumeAppliedAdapter.current = adapter;
            const generation = progressGeneration.current;
            void seekSavedPosition.current?.(target, false).then((applied) => {
                if (
                    activeAdapter.current !== adapter ||
                    progressGeneration.current !== generation ||
                    !applied ||
                    manualPosition.current
                )
                    return;
                acceptCurrentProgress();
                if (!hasStartedWatching.current) setResumedAt(target);
            });
        }
    }, [continueTime, state.ready, attempt]);
    const waitingForVideo = useRef(true);
    waitingForVideo.current = state.phase !== "ready";
    const [visible, setVisible] = useState(!document.hidden);
    /** Whether the player shows its picture above the seek bar. */
    const [atTimeline, setAtTimeline] = useState(false);
    const [statusSurface, setStatusSurface] = useState<ShadowRoot | null>(null);
    useEffect(() => {
        const update = () => setVisible(!document.hidden);
        document.addEventListener("visibilitychange", update);
        return () => document.removeEventListener("visibilitychange", update);
    }, []);
    useEffect(() => {
        const update = () => {
            setStatusSurface(
                activeAdapter.current?.syncFullscreen(
                    host.current?.parentElement,
                    document.fullscreenElement,
                ) ?? null,
            );
        };
        document.addEventListener("fullscreenchange", update);
        return () => document.removeEventListener("fullscreenchange", update);
    }, []);
    useEffect(() => {
        const playerAdapter = new MoviPlayerAdapter();
        activeAdapter.current = playerAdapter;
        let accessCheck: AbortController | undefined;
        let failed = false;
        let codecRejected = false;
        let usable = false;
        let mounted = false;
        let lastPlayback: {
            time: number;
            playing: boolean;
            duration: number;
        } | null = null;
        let watchStarted = false;
        let progressSeek = false;
        let progressSeekTarget: number | null = null;
        let userSeek = false;
        let cancelProgressSeek: (() => void) | undefined;
        let representativePoster = false;
        // Closing the preview can move an ended engine back to paused.
        let finished = false;
        let lastSavedAt = -Infinity;
        let previousTime = Number.NaN;
        let latestProgressAt = 0;
        let hasPresentedFrame = false;
        const expectedFrameMs = () => playerAdapter.expectedFrameMs();
        let posterSeekGuarded = false;
        const isHiddenWithoutPiP = () =>
            playerAdapter.isHiddenWithoutPiP(document.hidden);
        const expectsPicture = () =>
            playerAdapter.isExpectingVideo(document.hidden);
        const updateChapters = () => {
            if (!mounted || playerAdapter.disposed) return;
            playerAdapter.syncChapters();
        };
        const updateSubtitleRenderer = () => {
            if (!mounted || playerAdapter.disposed) return;
            playerAdapter.syncSubtitleRenderer();
        };
        let resume: {
            source: { time: number; playing: boolean };
            target: number;
            positionApplied: boolean;
            playRequested: boolean;
        } | null = null;
        let waitingTimer: number | undefined;
        let pendingSeek = false;
        let pendingWait: "waiting" | "seeking" = "waiting";
        setCopyResult(null);
        setSilentAudio(null);
        resetStatus();
        const clearWaiting = () => {
            clearTimeout(waitingTimer);
            waitingTimer = undefined;
            clearPendingWaitIndicators();
        };
        const recover = () => {
            if (!failed || codecRejected) return;
            failed = false;
            setPlaybackError("");
        };
        const fail = (event?: Event) => {
            if (playerAdapter.disposed) return;
            // Movi retries dropped connections itself. A reconnect is a wait, not a
            // permanent error, and playback can recover without the user's help.
            if (MoviPlayerAdapter.isReconnectEvent(event)) {
                recordStartupReconnect();
                recover();
                waiting("waiting");
                return;
            }
            if (!playerAdapter.disposed && !failed) {
                failed = true;
                clearWaiting();
                const snapshot = playerAdapter.bufferSnapshot();
                if (snapshot) setTransfer(snapshot);
                setPlaybackError(
                    "The video could not play. Try again, or download it to watch on your device.",
                );
                if (onPlaybackFailure && !accessCheck) {
                    // A failed player load can already have aborted its own media requests.
                    const controller = new AbortController();
                    accessCheck = controller;
                    playerAdapter.onDispose(() => controller.abort());
                    void onPlaybackFailure(controller.signal);
                }
            }
        };
        const updateStartPosition = () => {
            if (!resume || !mounted || resume.positionApplied) return;
            resume.target = videoResumeTime(
                resume.target,
                playerAdapter.duration(),
            );
            // Movi emits ready/loadEnd before its initializer performs its startup seek.
            // Updating startat here clamps the owned seek without racing a second seek.
            playerAdapter.setStartAt(resume.target);
        };
        const observeResumePosition = () => {
            if (!usable || !resume || !mounted || resume.positionApplied)
                return;
            if (Math.abs(playerAdapter.currentTime() - resume.target) > 0.05)
                return;
            resume.positionApplied = true;
            if (playback.current === resume.source) playback.current = null;
        };
        const savePosition = (force = false) => {
            // Startup seeks must not overwrite a Continue offer that was never used.
            if (
                !watchStarted ||
                !lastPlayback ||
                decision.current !== "ready" ||
                progressSeek ||
                (resume && !resume.positionApplied)
            )
                return;
            const now = performance.now();
            if (
                !force &&
                now - lastSavedAt < videoSaveIntervalMs(progressAccess.current)
            )
                return;
            const time =
                finished || playerAdapter.ended() ? 0 : lastPlayback.time;
            void readerProgress.current?.save({
                position_seconds: time,
                duration_seconds: lastPlayback.duration,
            });
            lastSavedAt = now;
        };
        const startWatching = (played = false) => {
            if (!progressActive.current) return;
            watchStarted = true;
            setResumedAt(null);
            const firstWatch = !hasStartedWatching.current;
            hasStartedWatching.current = true;
            if (played) {
                playbackHasStarted.current = true;
                observeProgressActivation();
            }
            if (
                played &&
                manualPosition.current &&
                decision.current === "pending" &&
                !progressSeek &&
                !playerAdapter.seeking()
            )
                acceptCurrentProgress(true);
            if (!played) {
                acceptCurrentProgress(true);
            }
            if (
                firstWatch &&
                decision.current === "ready" &&
                !progressProblem.current &&
                progressAccess.current !== null &&
                progressAccess.current !== "unavailable"
            )
                setProgressNotice("");
            if (decision.current === "ready" && playbackHasStarted.current)
                void readerProgress.current?.start();
            finished = false;
            if (decision.current === "ready") setContinueTime(null);
        };
        const rememberPlayback = () => {
            const currentTime = playerAdapter.currentTime();
            const duration = playerAdapter.duration();
            if (
                ((representativePoster || playerAdapter.hasPoster) &&
                    !watchStarted) ||
                !usable ||
                !mounted ||
                !playerAdapter.coreState() ||
                playerAdapter.coreState() === "error" ||
                !Number.isFinite(currentTime) ||
                currentTime < 0
            )
                return;
            lastPlayback = {
                time: videoResumeTime(currentTime, duration),
                playing: !playerAdapter.paused(),
                duration,
            };
            if (!playerAdapter.seeking() && !playerAdapter.paused())
                savePosition();
        };
        const flushPosition = () => {
            rememberPlayback();
            savePosition(true);
        };
        flushProgress.current = flushPosition;
        const seekSaved = async (time: number, play: boolean) => {
            if (
                !mounted ||
                !playerAdapter.coreState() ||
                playerAdapter.disposed ||
                playerAdapter.signal.aborted
            )
                return false;
            cancelProgressSeek?.();
            progressSeek = true;
            progressSeekTarget = time;
            if (!watchStarted) playerAdapter.setStartAt(time);
            playerAdapter.clearPosterTime();
            const applied = await new Promise<boolean>((resolve) => {
                let done = false;
                let removeListeners = () => {};
                const finish = (success: boolean) => {
                    if (done) return;
                    done = true;
                    removeListeners();
                    playerAdapter.signal.removeEventListener("abort", abort);
                    if (cancelProgressSeek === abort) {
                        cancelProgressSeek = undefined;
                        progressSeek = false;
                        progressSeekTarget = null;
                    }
                    if (cancelSavedSeek.current === abort)
                        cancelSavedSeek.current = null;
                    resolve(success);
                };
                const complete = () => {
                    if (Math.abs(playerAdapter.currentTime() - time) < 0.05)
                        finish(true);
                };
                const failSeek = () => {
                    if (done) return;
                    if (!playerAdapter.disposed) {
                        manualPosition.current = false;
                        resumeAppliedAdapter.current = null;
                        decide("failed");
                        setProgressNotice(
                            "The saved position could not be reached. Seek to choose a position or try again.",
                        );
                    }
                    finish(false);
                };
                const abort = () => finish(false);
                cancelProgressSeek = abort;
                cancelSavedSeek.current = abort;
                removeListeners = playerAdapter.listenForSeek(
                    complete,
                    failSeek,
                );
                playerAdapter.signal.addEventListener("abort", abort, {
                    once: true,
                });
                void playerAdapter
                    .seek(videoResumeTime(time, playerAdapter.duration()))
                    .catch(failSeek);
            });
            if (
                !applied ||
                playerAdapter.disposed ||
                activeAdapter.current !== playerAdapter
            )
                return false;
            // Starting over is a choice, unlike the seek to a saved position.
            if (time === 0) startWatching();
            if (play) await playerAdapter.play().catch(() => {});
            return true;
        };
        seekSavedPosition.current = seekSaved;
        const snapshotClosingPosition = () => {
            if (
                !watchStarted ||
                decision.current !== "ready" ||
                progressSeek ||
                (resume && !resume.positionApplied)
            )
                return null;
            const currentTime = playerAdapter.currentTime();
            const duration = playerAdapter.duration();
            if (
                usable &&
                playerAdapter.isConnected() &&
                playerAdapter.coreState() !== null &&
                playerAdapter.coreState() !== "error" &&
                Number.isFinite(currentTime) &&
                Number.isFinite(duration) &&
                duration > 0
            ) {
                return {
                    time:
                        finished || playerAdapter.ended()
                            ? 0
                            : videoResumeTime(currentTime, duration),
                    duration,
                };
            }
            return lastPlayback
                ? {
                      time: finished ? 0 : lastPlayback.time,
                      duration: lastPlayback.duration,
                  }
                : null;
        };
        closingPosition.current = snapshotClosingPosition;
        const closeProgress = (event: Event) => {
            rememberPlayback();
            readerProgress.current?.pagehide(
                (event as PageTransitionEvent).persisted,
                closingSnapshot(),
            );
            playbackHasStarted.current = false;
        };
        const onVisibilityChange = () => {
            markRenderEvidenceBoundary();
            if (document.hidden) {
                flushPosition();
            } else {
                previousTime = Number.NaN;
                latestProgressAt = performance.now();
                recordPlaybackProgress();
            }
        };
        playerAdapter.listen(document, "visibilitychange", onVisibilityChange);
        playerAdapter.listen(window, "pagehide", closeProgress);
        const updateBuffer = () => {
            if (!mounted || playerAdapter.disposed || failed) return;
            const sample = playerAdapter.bufferSnapshot();
            if (!sample) return;
            // Source counters include repeat/seek reads. They describe delivery to this
            // player, never whole-file completion or how many pictures can be decoded.
            recordBufferProgress(sample, waitingForVideo.current);
            playerAdapter.syncBufferProgressBar(sample);
        };
        const ready = (
            event:
                | "loadedmetadata"
                | "loadeddata"
                | "canplay"
                | "ready"
                | "playing",
        ) => {
            if (playerAdapter.disposed || codecRejected) return;
            if (
                failed &&
                (event === "loadedmetadata" || event === "loadeddata")
            )
                return;
            if (event === "canplay" || event === "ready") {
                const codec = playerAdapter.unavailableVideoCodec();
                if (codec) {
                    failed = true;
                    codecRejected = true;
                    clearWaiting();
                    setPlaybackError(codecError(codec));
                    return;
                }
            }
            recover();
            if (!usable) onPlaybackReady?.();
            usable = true;
            updateBuffer();
            updateChapters();
            updateSubtitleRenderer();
            const engineState = playerAdapter.coreState();
            if (
                event !== "playing" &&
                (engineState === "buffering" || engineState === "seeking")
            ) {
                waiting("waiting");
                return;
            }
            if (
                mounted &&
                !playerAdapter.paused() &&
                expectsPicture() &&
                !hasPresentedFrame
            ) {
                // Movi reports an internal paused state while refilling before it presents frames.
                waiting("waiting");
                return;
            }
            clearWaiting();
            pendingSeek = false;
            transition(event);

            updateStartPosition();
            if (resume && mounted && !resume.playRequested) {
                resume.playRequested = true;
                // During initialization play() queues intent until Movi's startat seek
                // completes. Fresh previews and previously paused videos stay paused.
                if (resume.source.playing)
                    void playerAdapter.play().catch(() => {});
            }
            observeResumePosition();
            rememberPlayback();
        };
        const waiting = (kind: "waiting" | "seeking") => {
            if (playerAdapter.disposed || failed) return;
            if (!usable) {
                transition("trackschange");
                return;
            }
            if (kind === "waiting" && mounted) {
                if (playerAdapter.paused()) return;
                recordRenderDeadline(
                    playerAdapter.bufferSnapshot()
                        ?.presentationDeadlineMissedAtMs,
                );
            }
            if (kind === "seeking" && mounted) {
                recordSeek(pendingSeek);
                pendingSeek = true;
                previousTime = Number.NaN;
                latestProgressAt = 0;
                hasPresentedFrame = false;
            }
            pendingWait = pendingSeek ? "seeking" : kind;
            if (waitingTimer !== undefined) return;
            waitingTimer = window.setTimeout(() => {
                waitingTimer = undefined;
                if (playerAdapter.disposed || failed || !mounted) return;
                const now = performance.now();
                if (pendingWait === "waiting") {
                    if (
                        playerAdapter.paused() ||
                        (isHiddenWithoutPiP() &&
                            playerAdapter.coreState() === "playing") ||
                        now - latestProgressAt <
                            Math.max(500, expectedFrameMs())
                    )
                        return;
                }
                const sample = playerAdapter.bufferSnapshot();
                if (!sample) return;
                if (pendingWait === "waiting") {
                    playerAdapter.holdForBuffering(now);
                }
                recordWaitStart(
                    sample,
                    pendingWait === "waiting" ? "buffering" : "seeking",
                );
                hasPresentedFrame = false;
            }, 700);
        };
        const settle = (event: "pause" | "seeked" | "ended") => {
            if (playerAdapter.disposed || failed) return;
            if (event === "ended") finished = true;
            if (event !== "seeked") markRenderEvidenceBoundary();
            clearWaiting();
            if (event !== "seeked") pendingSeek = false;
            transition(event);
            rememberPlayback();
            if (!playerAdapter.seeking()) savePosition(true);
        };
        // Trying again starts with the poster that the first attempt loaded.
        let storedPoster =
            loadedPoster.current?.url === posterUrl
                ? loadedPoster.current.blob
                : null;
        // A late poster still helps, but only while the video is untouched.
        const showStoredPoster = () => {
            if (
                !storedPoster ||
                !mounted ||
                resume ||
                watchStarted ||
                progressSeek ||
                posterSeekGuarded ||
                manualPosition.current ||
                resumeAppliedAdapter.current === playerAdapter ||
                !playerAdapter.paused()
            )
                return;
            representativePoster = false;
            playerAdapter.clearPosterTime();
            playerAdapter.setPoster(storedPoster);
        };
        if (!playback.current && !storedPoster)
            void loadVideoPoster(posterUrl, playerAdapter.signal).then(
                (poster) => {
                    storedPoster = poster;
                    loadedPoster.current = poster && {
                        url: posterUrl,
                        blob: poster,
                    };
                    if (!playerAdapter.disposed) showStoredPoster();
                },
            );
        preloadVideoEngine();
        openVideoEarly(source, size, playerAdapter.signal);
        void import("movi-player/element/slim")
            .then(({ MoviElement, HttpSource }) => {
                if (playerAdapter.disposed || !host.current) return;
                installVideoOpening(HttpSource);
                const saved = playback.current;
                if (saved) {
                    resume = {
                        source: saved,
                        target: videoResumeTime(saved.time),
                        positionApplied: false,
                        playRequested: false,
                    };
                } else if (
                    !storedPoster &&
                    size > 0 &&
                    size <= 4 * 1024 * 1024
                ) {
                    // A small file fits the opening range. A remote midpoint
                    // outside it can occupy the demuxer while the viewer plays.
                    representativePoster = true;
                }
                playerAdapter.mount(MoviElement, host.current, {
                    name,
                    size,
                    startAt: resume?.target,
                    posterBlob: storedPoster,
                    representativePoster,
                    storyboardUrl,
                    openDiagnostics,
                    deviceMemoryGiB: (
                        navigator as Navigator & { deviceMemory?: number }
                    ).deviceMemory,
                });
                mounted = true;
                const listen = (type: string, callback: EventListener) => {
                    playerAdapter.listenPlayer(type, callback);
                };
                listen("loadstart", () => {
                    codecRejected = false;
                    recover();
                    usable = false;
                    hasPresentedFrame = false;
                    markRenderEvidenceBoundary();
                    clearWaiting();
                    setTransfer(null);
                    transition("loadstart");
                });
                listen("trackschange", () => {
                    updateChapters();
                    transition("trackschange");
                });
                // TrackManager emits this synchronously before choosing the decoder.
                // Install the public extension in time to receive raw MP4 text packets.
                listen("subtitletrackchange", updateSubtitleRenderer);
                listen("loadedmetadata", () => {
                    if (representativePoster && !posterSeekGuarded) {
                        posterSeekGuarded = true;
                        playerAdapter.onDispose(
                            playerAdapter.guardRepresentativePosterSeek(),
                        );
                    }
                    ready("loadedmetadata");
                });
                listen("loadeddata", () => ready("loadeddata"));
                listen("canplay", () => ready("canplay"));
                listen("playing", () => ready("playing"));
                listen("play", () => {
                    if (representativePoster) playerAdapter.clearPosterTime();
                    startWatching(true);
                    // A playing state is an intent; watch actual presented frames below.
                    latestProgressAt = performance.now();
                    recordPlaybackProgress();
                });
                listen("waiting", () => waiting("waiting"));
                listen("stalled", () => waiting("waiting"));
                listen("seeking", (event) => {
                    const target = MoviPlayerAdapter.seekEventTarget(event);
                    const duration = playerAdapter.duration();
                    const owned =
                        target !== null &&
                        ((progressSeekTarget !== null &&
                            Math.abs(target - progressSeekTarget) < 0.05) ||
                            (resume &&
                                !resume.positionApplied &&
                                Math.abs(target - resume.target) < 0.05) ||
                            (!manualPosition.current &&
                                resumeAppliedAdapter.current ===
                                    playerAdapter &&
                                knownPosition.current !== null &&
                                Math.abs(
                                    target -
                                        savedVideoResumeTime(
                                            knownPosition.current,
                                            duration,
                                        ),
                                ) < 0.05));
                    if (target !== null && (userSeek || !owned)) {
                        if (userSeek && playbackHasStarted.current)
                            observeProgressActivation(true);
                        cancelProgressSeek?.();
                        manualPosition.current = true;
                        knownPosition.current = null;
                        playerAdapter.setStartAt(target);
                        if (resume && !resume.positionApplied) {
                            resume.positionApplied = true;
                            resume.playRequested = true;
                            if (playback.current === resume.source)
                                playback.current = null;
                        }
                    }
                    waiting("seeking");
                });
                listen("seeked", () => {
                    const currentTime = playerAdapter.currentTime();
                    const duration = playerAdapter.duration();
                    const restoring =
                        progressSeek ||
                        (resume && !resume.positionApplied) ||
                        (!manualPosition.current &&
                            resumeAppliedAdapter.current === playerAdapter &&
                            knownPosition.current !== null &&
                            Math.abs(
                                currentTime -
                                    savedVideoResumeTime(
                                        knownPosition.current,
                                        duration,
                                    ),
                            ) < 0.05);
                    observeResumePosition();
                    if (
                        !restoring &&
                        usable &&
                        mounted &&
                        (currentTime > 0 || watchStarted || userSeek)
                    )
                        startWatching();
                    userSeek = false;
                    rememberPlayback();
                    settle("seeked");
                    // A new position can be available before its audio/video refill is ready.
                    // Keep the actual engine wait visible instead of treating seeked as play.
                    if (playerAdapter.coreState() === "buffering")
                        waiting("waiting");
                    else pendingSeek = false;
                });
                const observeProgress = () => {
                    if (!mounted || playerAdapter.disposed) return;
                    observeResumePosition();
                    rememberPlayback();
                    updateBuffer();
                    const currentTime = playerAdapter.currentTime();
                    const paused = playerAdapter.paused();
                    const seeking = playerAdapter.seeking();
                    if (usable && !expectsPicture()) {
                        if (
                            videoIsAdvancing(
                                previousTime,
                                currentTime,
                                paused,
                                seeking,
                            )
                        ) {
                            recover();
                            pendingSeek = false;
                            latestProgressAt = performance.now();
                            recordPlaybackProgress();
                            clearWaiting();
                            transition("playing");
                        }
                        previousTime = currentTime;
                    }
                    if (
                        usable &&
                        expectsPicture() &&
                        !paused &&
                        !seeking &&
                        currentTime < playerAdapter.duration() - 0.1 &&
                        latestProgressAt > 0 &&
                        performance.now() - latestProgressAt >
                            Math.max(1250, expectedFrameMs())
                    )
                        waiting("waiting");
                };
                listen("timeupdate", observeProgress);
                listen("progress", observeProgress);
                listen("durationchange", updateStartPosition);
                listen("pause", () => {
                    // Movi may announce its internal refill pause while play is requested.
                    if (playerAdapter.paused()) settle("pause");
                });
                listen("ended", () => settle("ended"));
                listen("statechange", (event) => {
                    const phase = MoviPlayerAdapter.stateChangePhase(event);
                    if (
                        phase === "ready" ||
                        (phase === "paused" && playerAdapter.duration() > 0)
                    )
                        ready("ready");
                    else if (phase === "playing") {
                        if (!hasPresentedFrame) {
                            // Give the restarted renderer a fresh frame deadline.
                            clearWaiting();
                            latestProgressAt = performance.now();
                            recordPlaybackProgress();
                        }
                        ready("playing");
                    } else if (phase === "buffering" || phase === "seeking") {
                        // An internal startup seek may explicitly suppress the seek event.
                        waiting("waiting");
                    } else if (phase === "paused") settle("pause");
                });
                listen("error", fail);
                listen("errordisplay", fail);
                transition("engine-loaded");
                const seekIntent = (event: Event) => {
                    if (!MoviPlayerAdapter.isSeekIntentEvent(event)) return;
                    userSeek = true;
                    manualPosition.current = true;
                    cancelProgressSeek?.();
                };
                playerAdapter.listenPlayer("pointerdown", seekIntent, true);
                playerAdapter.listenPlayer("keydown", seekIntent, true);
                playerAdapter.syncFullscreen(
                    host.current.parentElement,
                    document.fullscreenElement,
                );
                if (restorePlayerFocus.current) {
                    restorePlayerFocus.current = false;
                    playerAdapter.focus();
                }
                recordOpening();
                playerAdapter.setSrc(source);
                playerAdapter.observeFrames((_now, mediaTime) => {
                    if (!mounted || playerAdapter.disposed) return;
                    recordFrame(mediaTime);
                    const paused = playerAdapter.paused();
                    const seeking = playerAdapter.seeking();
                    // The first presented frame starts the next deadline, even after a seek.
                    if (
                        !Number.isFinite(previousTime) &&
                        Number.isFinite(mediaTime) &&
                        !paused &&
                        !seeking
                    ) {
                        latestProgressAt = performance.now();
                        recordPlaybackProgress();
                    }
                    // A clock jump or prefetched source range is not proof of moving pictures.
                    // Reset at every seek and require successive presented frames instead.
                    if (
                        !codecRejected &&
                        videoIsAdvancing(
                            previousTime,
                            mediaTime ?? Number.NaN,
                            paused,
                            seeking,
                            Math.max(
                                2,
                                playerAdapter.framePeriodSeconds() * 1.5,
                            ),
                        )
                    ) {
                        recover();
                        hasPresentedFrame = true;
                        pendingSeek = false;
                        latestProgressAt = performance.now();
                        recordPlaybackProgress();
                        clearWaiting();
                        transition("playing");
                    }
                    previousTime = mediaTime ?? Number.NaN;
                });
                const checkDevice = () => {
                    if (!usable || failed || playerAdapter.disposed) return;
                    const action = playerAdapter.guardPictureSync(
                        performance.now(),
                    );
                    // A correction restarts the wait for the next picture.
                    if (action === "skip" || action === "pause")
                        latestProgressAt = performance.now();
                    if (
                        action === "stop" ||
                        playerAdapter.decodesHeavyVideoInSoftware()
                    )
                        setSmoothNotice((shown) =>
                            shown === "none" ? "shown" : shown,
                        );
                    const silent = playerAdapter.unplayableAudio();
                    setSilentAudio((shown) =>
                        shown?.trackId === silent?.trackId ? shown : silent,
                    );
                };
                const progressTimer = window.setInterval(() => {
                    observeProgress();
                    checkDevice();
                }, 250);
                playerAdapter.onDispose(() => clearInterval(progressTimer));
            })
            .catch((event) => {
                playerAdapter.abortRequests();
                fail(event);
            });
        return () => {
            playerAdapter.dispose(() => {
                clearWaiting();
                flushPosition();
                if (flushProgress.current === flushPosition)
                    flushProgress.current = null;
                if (seekSavedPosition.current === seekSaved)
                    seekSavedPosition.current = null;
                if (closingPosition.current === snapshotClosingPosition)
                    closingPosition.current = null;
                if (mounted) {
                    restorePlayerFocus.current ||=
                        playerAdapter.isActiveElement();
                    const currentTime = playerAdapter.currentTime();
                    const duration = playerAdapter.duration();
                    const paused = playerAdapter.paused();
                    if (
                        finished ||
                        ((representativePoster || playerAdapter.hasPoster) &&
                            !watchStarted)
                    )
                        playback.current = null;
                    else if (
                        lastPlayback &&
                        (!playerAdapter.coreState() ||
                            playerAdapter.coreState() === "error")
                    )
                        playback.current = lastPlayback;
                    else if (resume && !resume.positionApplied)
                        playback.current = {
                            time: resume.target,
                            playing: usable ? !paused : resume.source.playing,
                        };
                    else if (usable && Number.isFinite(currentTime))
                        playback.current = {
                            time: videoResumeTime(currentTime, duration),
                            playing: !paused,
                        };
                }
            });
            if (activeAdapter.current === playerAdapter)
                activeAdapter.current = null;
        };
    }, [
        fileId,
        source,
        posterUrl,
        storyboardUrl,
        size,
        name,
        playback,
        attempt,
        onPlaybackFailure,
        onPlaybackReady,
        openDiagnostics,
        clearPendingWaitIndicators,
        markRenderEvidenceBoundary,
        recordBufferProgress,
        recordFrame,
        recordOpening,
        recordPlaybackProgress,
        recordRenderDeadline,
        recordSeek,
        recordStartupReconnect,
        recordWaitStart,
        resetStatus,
        setPlaybackError,
        setTransfer,
        transition,
    ]);
    useLayoutEffect(
        () => () => {
            // Capture before custom-element disconnection resets its clock to zero.
            finalizeProgress();
            progressActive.current = false;
        },
        [fileId],
    );
    const loadingStatus =
        playbackError || (copy && showStatus) ? (
            <div
                className={
                    "advanced-state " +
                    (playbackError
                        ? "advanced-state-error"
                        : "advanced-state-buffering")
                }
                data-phase={state.phase}
                data-hidden={!visible}
                data-behind-picture={atTimeline}
                data-error={Boolean(playbackError)}
            >
                <div className="advanced-state-content">
                    <div
                        role={playbackError ? "alert" : "status"}
                        aria-live="polite"
                        aria-atomic="true"
                    >
                        {playbackError ? (
                            <>
                                <h3>Can’t play this video</h3>
                                <p>{errorMessage}</p>
                            </>
                        ) : (
                            <div className="advanced-wait-label">
                                <span
                                    role="progressbar"
                                    aria-label="Loading video"
                                >
                                    <LoaderCircle
                                        size={18}
                                        aria-hidden="true"
                                    />
                                </span>
                                <span>{copy}</span>
                                {state.ready && waitSeconds > 0 && (
                                    <span className="advanced-wait-elapsed">
                                        {waitSeconds}s
                                    </span>
                                )}
                            </div>
                        )}
                    </div>
                    {!playbackError && transfer?.measured && (
                        <div className="advanced-transfer" aria-live="off">
                            <div className="advanced-transfer-network">
                                <span>
                                    {formatBytes(transfer.received)} received
                                    {state.phase === "seeking"
                                        ? " for this seek"
                                        : ""}
                                </span>
                                {transfer.bytesPerSecond > 0 && (
                                    <span>
                                        {formatBytes(transfer.bytesPerSecond)}/s
                                    </span>
                                )}
                            </div>
                        </div>
                    )}
                    {(slow || playbackError) && (
                        <div className="advanced-state-actions">
                            {isCodecError(playbackError) ? (
                                <a href={downloadUrl} download>
                                    <Download size={16} aria-hidden="true" />{" "}
                                    Download Original
                                </a>
                            ) : (
                                <button
                                    type="button"
                                    onClick={() =>
                                        setAttempt((value) => value + 1)
                                    }
                                >
                                    <RefreshCw size={16} aria-hidden="true" />{" "}
                                    Try again
                                </button>
                            )}
                            <button type="button" onClick={openDiagnostics}>
                                <Copy size={16} aria-hidden="true" /> Playback
                                Diagnostics
                            </button>
                            {playbackError && browserPlayerUrl && (
                                <a
                                    href={browserPlayerUrl}
                                    target="_blank"
                                    rel="noopener"
                                >
                                    <ExternalLink
                                        size={16}
                                        aria-hidden="true"
                                    />{" "}
                                    Open in browser player
                                </a>
                            )}
                        </div>
                    )}
                </div>
            </div>
        ) : null;
    const continueButton =
        progressDecision === "choice" && state.ready && !playbackError ? (
            <div className="advanced-state-actions advanced-continue">
                {continueTime !== null &&
                    savedVideoResumeTime(
                        continueTime,
                        activeAdapter.current?.duration() ?? 0,
                    ) > 0 && (
                        <button
                            type="button"
                            onClick={() => {
                                const adapter = activeAdapter.current;
                                if (!adapter) return;
                                adapter.focus();
                                const target = savedVideoResumeTime(
                                    continueTime,
                                    adapter.duration(),
                                );
                                manualPosition.current = true;
                                observeProgressActivation(true);
                                resumeAppliedAdapter.current = adapter;
                                decide("pending");
                                setContinueTime(null);
                                const generation = progressGeneration.current;
                                void seekSavedPosition
                                    .current?.(target, true)
                                    .then((applied) => {
                                        if (
                                            applied &&
                                            progressGeneration.current ===
                                                generation &&
                                            activeAdapter.current === adapter
                                        )
                                            acceptCurrentProgress(true);
                                    });
                            }}
                        >
                            <Play size={16} aria-hidden="true" /> Continue from{" "}
                            {formatVideoTime(
                                savedVideoResumeTime(
                                    continueTime,
                                    activeAdapter.current?.duration() ?? 0,
                                ),
                            )}
                        </button>
                    )}
                <button
                    type="button"
                    onClick={() => {
                        observeProgressActivation(true);
                        activeAdapter.current?.focus();
                        acceptCurrentProgress(true);
                    }}
                >
                    Keep playing from here
                </button>
            </div>
        ) : null;
    const startOver = () => {
        const adapter = activeAdapter.current;
        if (!adapter) return;
        adapter.focus();
        manualPosition.current = true;
        observeProgressActivation(true);
        const generation = progressGeneration.current;
        void seekSavedPosition.current?.(0, false).then((applied) => {
            // Save the beginning now, also if the video is closed unwatched.
            if (applied && progressGeneration.current === generation)
                void readerProgress.current?.start();
        });
    };
    const resumedNotice = resumedAt !== null &&
        progressDecision === "ready" &&
        !playbackError && (
            <div className="advanced-resumed">
                <span role="status">
                    Resumed at {formatVideoTime(resumedAt)}
                </span>
                <button type="button" onClick={startOver}>
                    <RotateCcw size={16} aria-hidden="true" /> Start over
                </button>
            </div>
        );
    const deviceNotice = (
        message: string,
        dismissLabel: string,
        dismiss: () => void,
        alternative?: { id: number; label: string } | null,
    ) => (
        <div className="advanced-notice">
            <p role="status">{message}</p>
            <div className="advanced-notice-actions">
                {alternative && (
                    <button
                        type="button"
                        onClick={() => {
                            activeAdapter.current?.focus();
                            activeAdapter.current?.selectAudioTrack(
                                alternative.id,
                            );
                        }}
                    >
                        Use {alternative.label}
                    </button>
                )}
                <a href={downloadUrl} download>
                    Download Original
                </a>
                <button
                    type="button"
                    className="advanced-notice-dismiss"
                    aria-label={dismissLabel}
                    title={dismissLabel}
                    onClick={() => {
                        activeAdapter.current?.focus();
                        dismiss();
                    }}
                >
                    <X size={16} aria-hidden="true" />
                </button>
            </div>
        </div>
    );
    const notices = !playbackError && (
        <>
            {smoothNotice === "shown" &&
                deviceNotice(
                    "This device can’t play this video smoothly.",
                    "Dismiss playback notice",
                    () => setSmoothNotice("dismissed"),
                )}
            {silentAudio &&
                silentAudio.trackId !== dismissedAudio &&
                deviceNotice(
                    `This video’s ${codecName(silentAudio.codec) ?? "unknown"} audio can’t be played here, so there is no sound.`,
                    "Dismiss sound notice",
                    () => setDismissedAudio(silentAudio.trackId),
                    silentAudio.alternative,
                )}
        </>
    );
    const overlays = (
        <>
            {loadingStatus}
            {continueButton}
            {resumedNotice}
            <div className="advanced-notices">
                {notices}
                {progressNotice && (
                    <p className="advanced-progress-notice" role="status">
                        {progressNotice}
                        {progressDecision === "failed" &&
                            progressMode !== null &&
                            progressMode !== "unavailable" && (
                                <button
                                    type="button"
                                    className="text-button"
                                    onClick={() => {
                                        activeAdapter.current?.focus();
                                        setProgressAttempt(
                                            (value) => value + 1,
                                        );
                                    }}
                                >
                                    Retry saved position
                                </button>
                            )}
                    </p>
                )}
            </div>
        </>
    );
    return (
        <div className="advanced-video" data-phase={state.phase}>
            <div
                ref={host}
                className="advanced-player-host"
                aria-busy={state.phase !== "ready" && !playbackError}
                onPointerMove={(event) =>
                    setAtTimeline(
                        MoviPlayerAdapter.isTimelineEvent(event.nativeEvent),
                    )
                }
                onPointerLeave={() => setAtTimeline(false)}
            />
            {statusSurface ? createPortal(overlays, statusSurface) : overlays}
            {diagnosticsText && (
                <Modal
                    title="Playback Diagnostics"
                    description="Copy the report or take a screenshot to share with TGDrive maintainers."
                    onClose={() => setDiagnosticsText("")}
                >
                    <Textarea
                        aria-label="Playback Diagnostics"
                        readOnly
                        autosize
                        minRows={6}
                        maxRows={16}
                        value={diagnosticsText}
                        onFocus={(event) => event.currentTarget.select()}
                    />
                    <Group mt="md">
                        <Button onClick={() => void copyReport()}>
                            Copy Report
                        </Button>
                        <Button
                            component="a"
                            href="https://github.com/TechShreyash/TGDrive/issues/new"
                            target="_blank"
                            rel="noopener noreferrer"
                            variant="default"
                        >
                            Report Playback Issue
                        </Button>
                    </Group>
                    {copyResult && (
                        <p role="status">
                            {copyResult === "copied"
                                ? "Playback diagnostics copied."
                                : "Clipboard access is unavailable. Select and copy the report above."}
                        </p>
                    )}
                </Modal>
            )}
        </div>
    );
}

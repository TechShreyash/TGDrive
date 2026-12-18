import {
    useEffect,
    useLayoutEffect,
    useMemo,
    useReducer,
    useRef,
    useState,
} from "react";
import { createPortal } from "react-dom";
import { Copy, LoaderCircle, Play, RefreshCw } from "lucide-react";
import { Button, Group, Textarea } from "@mantine/core";
import type { MoviElement } from "movi-player/element/slim";
import { formatBytes } from "../../../shared/types";
import { Modal } from "../../../shared/components";
import {
    MoviPlayerAdapter,
    holdVideoForBuffering as holdViaAdapter,
    unavailableVideoCodec as unavailableViaAdapter,
    videoHasChapters as chaptersViaAdapter,
    videoResumeTime as resumeTimeViaAdapter,
} from "./MoviPlayerAdapter";
import {
    codecError,
    initialVideoLoadState,
    usePlaybackStatus,
    videoIsAdvancing,
    videoLoadTransition,
} from "./videoPlaybackStatus";
import { guardVideoPosterSeek, loadVideoPoster } from "./videoPoster";
import {
    createReaderProgress,
    formatVideoTime,
    savedVideoResumeTime,
    type ReaderProgress,
    type ReaderProgressMode,
} from "../ReaderProgress";
import "./AdvancedVideo.css";

export {
    initialVideoLoadState,
    videoBufferSnapshot,
    videoIsAdvancing,
    videoLoadTransition,
    videoWaitAllowsRetry,
    type VideoLoadState,
} from "./videoPlaybackStatus";

/** Only real container chapters should expose the player's chapter timeline. */
export function videoHasChapters(
    chapters: { start: number }[],
    duration: number,
): boolean {
    return chaptersViaAdapter(chapters, duration);
}
/** Pinned Movi 0.4.1 adapter: a frozen picture must also hold sound and the clock. */
export function holdVideoForBuffering(core: unknown, now: number): void {
    holdViaAdapter(core, now);
}
/** Saved positions can come from a longer rendition; never seek past its end. */
export function videoResumeTime(time: number, duration?: number): number {
    return resumeTimeViaAdapter(time, duration);
}
/** Read-only adapter for pinned Movi 0.4.1, after decoder initialization settles.
 * That version can announce ready even when its software decoder rejected a codec.
 * Missing adapter fields are inconclusive; never guess from a filename or a timer.
 */
export function unavailableVideoCodec(core: unknown): string | null {
    return unavailableViaAdapter(core);
}
export default function AdvancedVideo({
    fileId,
    progressMode,
    src,
    posterUrl,
    size,
    name,
    playback,
    onPlaybackFailure,
    onPlaybackReady,
}: {
    fileId: string;
    progressMode: ReaderProgressMode | null;
    src: string;
    posterUrl: string;
    size: number;
    name: string;
    playback: { current: { time: number; playing: boolean } | null };
    onPlaybackFailure?: (signal: AbortSignal) => Promise<void>;
    onPlaybackReady?: () => void;
}) {
    const host = useRef<HTMLDivElement>(null);
    const activePlayer = useRef<MoviElement | null>(null);
    const activeAdapter = useRef<MoviPlayerAdapter | null>(null);
    const restorePlayerFocus = useRef(false);
    const [attempt, setAttempt] = useState(0);
    const source = useMemo(() => {
        const url = new URL(src, window.location.origin);
        if (url.origin === window.location.origin && url.pathname === "/file")
            url.searchParams.set("request_id", crypto.randomUUID());
        return url.href;
    }, [src, attempt]);
    const [state, dispatch] = useReducer(
        videoLoadTransition,
        initialVideoLoadState,
    );
    const [diagnosticsText, setDiagnosticsText] = useState("");
    const [copyResult, setCopyResult] = useState<
        "copied" | "unavailable" | null
    >(null);
    const [seekAttempt, setSeekAttempt] = useState(0);
    const {
        copy,
        errorMessage,
        playbackError,
        setPlaybackError,
        resetStatus,
        recordOpening,
        recordStartupReconnect,
        recordWaitStart,
        recordProgressSample,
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
    } = usePlaybackStatus(source, state, seekAttempt, activeAdapter);
    const openDiagnostics = () => {
        setCopyResult(null);
        setDiagnosticsText(captureReport());
    };
    const copyReport = async () => {
        try {
            await navigator.clipboard.writeText(diagnosticsText);
            setCopyResult("copied");
        } catch {
            setCopyResult("unavailable");
        }
    };
    const [continueTime, setContinueTime] = useState<number | null>(null);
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
    const resumeAppliedPlayer = useRef<MoviElement | null>(null);
    const seekSavedPosition = useRef<
        ((time: number, play: boolean) => Promise<boolean>) | null
    >(null);
    const flushProgress = useRef<(() => void) | null>(null);
    const cancelSavedSeek = useRef<(() => void) | null>(null);
    const progressGeneration = useRef(0);
    const readerProgress = useRef<ReaderProgress<"video"> | null>(null);
    const progressAccess = useRef(progressMode);
    progressAccess.current = progressMode;
    const progressActive = useRef(false);
    const hasStartedWatching = useRef(false);
    const playbackHasStarted = useRef(false);
    const closingPosition = useRef<
        (() => { time: number; duration: number } | null) | null
    >(null);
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
        if (progressAccess.current !== "server") return;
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
        setProgressNotice("");
        if (progressAccess.current === "server" && playbackHasStarted.current) {
            void readerProgress.current?.start();
        }
        if (
            (progressAccess.current === "share" ||
                progressAccess.current === "demo") &&
            (manual || playbackHasStarted.current)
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
        previousProgressMode.current = progressMode;
        knownPosition.current = null;
        resumeAppliedPlayer.current = null;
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
            previousProgressMode.current = progressMode;
        if (changedScope) manualPosition.current = false;
        scopeNeedsChoice.current ||= changedScope;
        knownPosition.current = null;
        decide("pending");
        resumeAppliedPlayer.current = null;
        setContinueTime(null);
        const progress =
            progressMode && progressMode !== "unavailable"
                ? createReaderProgress({
                      fileId,
                      kind: "video",
                      mode: progressMode,
                      onProblem: setProgressNotice,
                  })
                : null;
        readerProgress.current = progress;
        if (progressMode === "server" && progress) {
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
        } else if (
            (progressMode === "share" || progressMode === "demo") &&
            progress
        ) {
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
            progressGeneration.current++;
            if (readerProgress.current === progress)
                readerProgress.current = null;
            progress?.close(closingSnapshot());
            decision.current = "pending";
        };
    }, [fileId, progressMode, progressAttempt]);
    useEffect(() => {
        const player = activePlayer.current;
        const saved =
            continueTime ??
            (!hasStartedWatching.current ? knownPosition.current : null);
        if (
            saved === null ||
            !state.ready ||
            !player ||
            !(player.duration > 0) ||
            manualPosition.current ||
            resumeAppliedPlayer.current === player
        )
            return;
        const target = savedVideoResumeTime(saved, player.duration);
        if (target === 0) {
            if (scopeNeedsChoice.current) decide("choice");
            else acceptCurrentProgress();
        } else if (hasStartedWatching.current) {
            decide("choice");
        } else {
            resumeAppliedPlayer.current = player;
            const generation = progressGeneration.current;
            void seekSavedPosition.current?.(target, false).then((applied) => {
                if (
                    activePlayer.current !== player ||
                    progressGeneration.current !== generation ||
                    !applied ||
                    manualPosition.current
                )
                    return;
                acceptCurrentProgress();
            });
        }
    }, [continueTime, state.ready, attempt]);
    const waitingForVideo = useRef(true);
    waitingForVideo.current = state.phase !== "ready";
    const [visible, setVisible] = useState(!document.hidden);
    const [statusSurface, setStatusSurface] = useState<ShadowRoot | null>(null);
    useEffect(() => {
        const update = () => setVisible(!document.hidden);
        document.addEventListener("visibilitychange", update);
        return () => document.removeEventListener("visibilitychange", update);
    }, []);
    useEffect(() => {
        const update = () => {
            activePlayer.current?.setHostFullscreen(
                document.fullscreenElement === host.current?.parentElement,
            );
            setStatusSurface(
                document.fullscreenElement === activePlayer.current
                    ? activePlayer.current?.shadowRoot || null
                    : null,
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
        let player: MoviElement | null = null;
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
            if (!player || playerAdapter.disposed) return;
            playerAdapter.syncChapters();
        };
        const updateSubtitleRenderer = () => {
            if (!player || playerAdapter.disposed) return;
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
        dispatch("reset");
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
            if (
                event?.type === "errordisplay" &&
                (event as CustomEvent<{ title?: string }>).detail?.title ===
                    "Reconnecting…"
            ) {
                recordStartupReconnect();
                recover();
                waiting("waiting");
                return;
            }
            if (!playerAdapter.disposed && !failed) {
                failed = true;
                clearWaiting();
                if (player) setTransfer(playerAdapter.bufferSnapshot()!);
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
            if (!resume || !player || resume.positionApplied) return;
            resume.target = videoResumeTime(resume.target, player.duration);
            // Movi emits ready/loadEnd before its initializer performs its startup seek.
            // Updating startat here clamps the owned seek without racing a second seek.
            player.setAttribute("startat", String(resume.target));
        };
        const observeResumePosition = () => {
            if (!usable || !resume || !player || resume.positionApplied) return;
            if (Math.abs(player.currentTime - resume.target) > 0.05) return;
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
            if (!force && now - lastSavedAt < 5000) return;
            const time = finished || player?.ended ? 0 : lastPlayback.time;
            const access = progressAccess.current;
            if (access === "server" || access === "share" || access === "demo")
                void readerProgress.current?.save({
                    position_seconds: time,
                    duration_seconds: lastPlayback.duration,
                });
            lastSavedAt = now;
        };
        const startWatching = (played = false) => {
            if (!progressActive.current) return;
            watchStarted = true;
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
                !player?.seeking
            )
                acceptCurrentProgress(true);
            if (!played) {
                acceptCurrentProgress(true);
            }
            if (
                firstWatch &&
                decision.current === "ready" &&
                progressAccess.current !== null &&
                progressAccess.current !== "unavailable"
            )
                setProgressNotice("");
            if (
                decision.current === "ready" &&
                playbackHasStarted.current &&
                (progressAccess.current === "server" ||
                    progressAccess.current === "share" ||
                    progressAccess.current === "demo")
            )
                void readerProgress.current?.start();
            finished = false;
            if (decision.current === "ready") setContinueTime(null);
        };
        const rememberPlayback = () => {
            if (
                ((representativePoster || playerAdapter.hasPoster) &&
                    !watchStarted) ||
                !usable ||
                !player ||
                !playerAdapter.coreState() ||
                playerAdapter.coreState() === "error" ||
                !Number.isFinite(player.currentTime) ||
                player.currentTime < 0
            )
                return;
            lastPlayback = {
                time: videoResumeTime(player.currentTime, player.duration),
                playing: !player.paused,
                duration: player.duration,
            };
            if (!player.seeking && !player.paused) savePosition();
        };
        const flushPosition = () => {
            rememberPlayback();
            savePosition(true);
        };
        flushProgress.current = flushPosition;
        const seekSaved = async (time: number, play: boolean) => {
            const target = player;
            if (
                !target ||
                !playerAdapter.coreState() ||
                playerAdapter.disposed ||
                playerAdapter.signal.aborted
            )
                return false;
            cancelProgressSeek?.();
            progressSeek = true;
            progressSeekTarget = time;
            if (!watchStarted) target.setAttribute("startat", String(time));
            target.removeAttribute("postertime");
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
                    if (Math.abs(target.currentTime - time) < 0.05)
                        finish(true);
                };
                const failSeek = () => {
                    if (done) return;
                    if (!playerAdapter.disposed) {
                        manualPosition.current = false;
                        resumeAppliedPlayer.current = null;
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
                    .seek(videoResumeTime(time, target.duration))
                    .catch(failSeek);
            });
            if (
                !applied ||
                playerAdapter.disposed ||
                activePlayer.current !== target
            )
                return false;
            if (time === 0) lastSavedAt = performance.now();
            if (play) await target.play().catch(() => {});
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
            if (
                usable &&
                player?.isConnected &&
                playerAdapter.coreState() !== null &&
                playerAdapter.coreState() !== "error" &&
                Number.isFinite(player.currentTime) &&
                Number.isFinite(player.duration) &&
                player.duration > 0
            ) {
                return {
                    time:
                        finished || player.ended
                            ? 0
                            : videoResumeTime(
                                  player.currentTime,
                                  player.duration,
                              ),
                    duration: player.duration,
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
            if (!player || playerAdapter.disposed || failed) return;
            const sample = playerAdapter.bufferSnapshot()!;
            // Source counters include repeat/seek reads. They describe delivery to this
            // player, never whole-file completion or how many pictures can be decoded.
            recordProgressSample(sample, waitingForVideo.current);
            // Pinned Movi 0.4.1 can leave this documented CSS part at zero while
            // paused, even with a ready buffer. Paint its own public TimeRanges,
            // including the seek origin, instead of converting server byte offsets.
            const bar = player.shadowRoot?.querySelector<HTMLElement>(
                '[part~="progress-buffer"]',
            );
            const range = sample.ranges[0]; // This engine exposes one contiguous source window.
            if (
                bar &&
                Number.isFinite(player.duration) &&
                player.duration > 0
            ) {
                bar.title = "Loaded video (approximate)";
                bar.style.left =
                    (range ? (range.start / player.duration) * 100 : 0) + "%";
                bar.style.width =
                    (range
                        ? ((range.end - range.start) / player.duration) * 100
                        : 0) + "%";
            }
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
                    setPlaybackError(codecError);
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
                player &&
                !player.paused &&
                expectsPicture() &&
                !hasPresentedFrame
            ) {
                // Movi reports an internal paused state while refilling before it presents frames.
                waiting("waiting");
                return;
            }
            clearWaiting();
            pendingSeek = false;
            dispatch(event);

            updateStartPosition();
            if (resume && player && !resume.playRequested) {
                resume.playRequested = true;
                // During initialization play() queues intent until Movi's startat seek
                // completes. Fresh previews and previously paused videos stay paused.
                if (resume.source.playing) void player.play().catch(() => {});
            }
            observeResumePosition();
            rememberPlayback();
        };
        const waiting = (kind: "waiting" | "seeking") => {
            if (playerAdapter.disposed || failed) return;
            if (!usable) {
                dispatch("trackschange");
                return;
            }
            if (kind === "waiting" && player) {
                if (player.paused) return;
                recordRenderDeadline(
                    playerAdapter.bufferSnapshot()
                        ?.presentationDeadlineMissedAtMs,
                );
            }
            if (kind === "seeking" && player) {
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
                if (playerAdapter.disposed || failed || !player) return;
                const now = performance.now();
                if (pendingWait === "waiting") {
                    if (
                        player.paused ||
                        (isHiddenWithoutPiP() &&
                            playerAdapter.coreState() === "playing") ||
                        now - latestProgressAt <
                            Math.max(500, expectedFrameMs())
                    )
                        return;
                }
                const sample = playerAdapter.bufferSnapshot()!;
                if (pendingWait === "waiting") {
                    playerAdapter.holdForBuffering(now);
                }
                recordWaitStart(
                    sample,
                    pendingWait === "waiting" ? "buffering" : "seeking",
                );
                hasPresentedFrame = false;
                dispatch(pendingWait);
            }, 700);
        };
        const settle = (event: "pause" | "seeked" | "ended") => {
            if (playerAdapter.disposed || failed) return;
            if (event === "ended") finished = true;
            if (event !== "seeked") markRenderEvidenceBoundary();
            clearWaiting();
            if (event !== "seeked") pendingSeek = false;
            dispatch(event);
            rememberPlayback();
            if (!player?.seeking) savePosition(true);
        };
        void Promise.all([
            import("movi-player/element/slim"),
            playback.current
                ? Promise.resolve(null)
                : loadVideoPoster(posterUrl, playerAdapter.signal),
        ])
            .then(([{ MoviElement }, poster]) => {
                if (playerAdapter.disposed || !host.current) return;
                const saved = playback.current;
                if (saved) {
                    resume = {
                        source: saved,
                        target: videoResumeTime(saved.time),
                        positionApplied: false,
                        playRequested: false,
                    };
                } else if (!poster && size > 0 && size <= 4 * 1024 * 1024) {
                    // A small file fits the opening range. A remote midpoint
                    // outside it can occupy the demuxer while the viewer plays.
                    representativePoster = true;
                }
                player = playerAdapter.mount(MoviElement, host.current, {
                    name,
                    size,
                    startAt: resume?.target,
                    posterBlob: poster,
                    representativePoster,
                    openDiagnostics,
                    deviceMemoryGiB: (
                        navigator as Navigator & { deviceMemory?: number }
                    ).deviceMemory,
                });
                activePlayer.current = player;
                const listen = (type: string, callback: EventListener) => {
                    playerAdapter.listen(player!, type, callback);
                };
                listen("loadstart", () => {
                    codecRejected = false;
                    recover();
                    usable = false;
                    hasPresentedFrame = false;
                    markRenderEvidenceBoundary();
                    clearWaiting();
                    setTransfer(null);
                    dispatch("loadstart");
                });
                listen("trackschange", () => {
                    updateChapters();
                    dispatch("trackschange");
                });
                // TrackManager emits this synchronously before choosing the decoder.
                // Install the public extension in time to receive raw MP4 text packets.
                listen("subtitletrackchange", updateSubtitleRenderer);
                listen("loadedmetadata", () => {
                    if (representativePoster && !posterSeekGuarded) {
                        posterSeekGuarded = true;
                        playerAdapter.onDispose(guardVideoPosterSeek(player!));
                    }
                    ready("loadedmetadata");
                });
                listen("loadeddata", () => ready("loadeddata"));
                listen("canplay", () => ready("canplay"));
                listen("playing", () => ready("playing"));
                listen("play", () => {
                    if (representativePoster)
                        player?.removeAttribute("postertime");
                    startWatching(true);
                    // A playing state is an intent; watch actual presented frames below.
                    latestProgressAt = performance.now();
                    recordPlaybackProgress();
                });
                listen("waiting", () => waiting("waiting"));
                listen("stalled", () => waiting("waiting"));
                listen("seeking", (event) => {
                    const target = (event as CustomEvent<unknown>).detail;
                    const valid =
                        typeof target === "number" && Number.isFinite(target);
                    const owned =
                        valid &&
                        ((progressSeekTarget !== null &&
                            Math.abs(target - progressSeekTarget) < 0.05) ||
                            (resume &&
                                !resume.positionApplied &&
                                Math.abs(target - resume.target) < 0.05) ||
                            (!manualPosition.current &&
                                resumeAppliedPlayer.current === player &&
                                knownPosition.current !== null &&
                                Math.abs(
                                    target -
                                        savedVideoResumeTime(
                                            knownPosition.current,
                                            player!.duration,
                                        ),
                                ) < 0.05));
                    if (valid && (userSeek || !owned)) {
                        if (userSeek && playbackHasStarted.current)
                            observeProgressActivation(true);
                        cancelProgressSeek?.();
                        manualPosition.current = true;
                        knownPosition.current = null;
                        player?.setAttribute("startat", String(target));
                        if (resume && !resume.positionApplied) {
                            resume.positionApplied = true;
                            resume.playRequested = true;
                            if (playback.current === resume.source)
                                playback.current = null;
                        }
                    }
                    setSeekAttempt((value) => value + 1);
                    waiting("seeking");
                });
                listen("seeked", () => {
                    const restoring =
                        progressSeek ||
                        (resume && !resume.positionApplied) ||
                        (!manualPosition.current &&
                            resumeAppliedPlayer.current === player &&
                            knownPosition.current !== null &&
                            Math.abs(
                                player!.currentTime -
                                    savedVideoResumeTime(
                                        knownPosition.current,
                                        player!.duration,
                                    ),
                            ) < 0.05);
                    observeResumePosition();
                    if (
                        !restoring &&
                        usable &&
                        player &&
                        (player.currentTime > 0 || watchStarted || userSeek)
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
                    if (!player || playerAdapter.disposed) return;
                    observeResumePosition();
                    rememberPlayback();
                    updateBuffer();
                    if (usable && !expectsPicture()) {
                        if (
                            videoIsAdvancing(
                                previousTime,
                                player.currentTime,
                                player.paused,
                                player.seeking,
                            )
                        ) {
                            recover();
                            pendingSeek = false;
                            latestProgressAt = performance.now();
                            recordPlaybackProgress();
                            clearWaiting();
                            dispatch("playing");
                        }
                        previousTime = player.currentTime;
                    }
                    if (
                        usable &&
                        expectsPicture() &&
                        !player.paused &&
                        !player.seeking &&
                        player.currentTime < player.duration - 0.1 &&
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
                    if (player?.paused) settle("pause");
                });
                listen("ended", () => settle("ended"));
                listen("statechange", (event) => {
                    const phase = (event as CustomEvent<string>).detail;
                    if (
                        phase === "ready" ||
                        (phase === "paused" && player!.duration > 0)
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
                dispatch("engine-loaded");
                const seekIntent = (event: Event) => {
                    const path = event.composedPath();
                    const timeline = path.some(
                        (node) =>
                            node instanceof Element &&
                            node.matches(
                                ".movi-progress-bar, [part~=progress-bar]",
                            ),
                    );
                    const key =
                        event instanceof KeyboardEvent &&
                        [
                            "ArrowLeft",
                            "ArrowRight",
                            "Home",
                            "End",
                            "j",
                            "l",
                        ].includes(event.key) &&
                        !path.some(
                            (node) =>
                                node instanceof Element &&
                                node.matches(
                                    "input, textarea, select, [contenteditable], [role=menu]",
                                ),
                        );
                    if (!timeline && !key) return;
                    userSeek = true;
                    manualPosition.current = true;
                    cancelProgressSeek?.();
                };
                playerAdapter.listen(player, "pointerdown", seekIntent, true);
                playerAdapter.listen(player, "keydown", seekIntent, true);
                player.setHostFullscreen(
                    document.fullscreenElement === host.current.parentElement,
                );
                if (restorePlayerFocus.current) {
                    restorePlayerFocus.current = false;
                    player.focus({ preventScroll: true });
                }
                recordOpening();
                player.src = source;
                const presentedFrame = (_now: number, metadata: unknown) => {
                    if (!player || playerAdapter.disposed) return;
                    const mediaTime = (
                        metadata as { mediaTime?: number } | null
                    )?.mediaTime;
                    recordFrame(mediaTime);
                    // The first presented frame starts the next deadline, even after a seek.
                    if (
                        !Number.isFinite(previousTime) &&
                        Number.isFinite(mediaTime) &&
                        !player.paused &&
                        !player.seeking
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
                            player.paused,
                            player.seeking,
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
                        dispatch("playing");
                    }
                    previousTime = mediaTime ?? Number.NaN;
                };
                playerAdapter.observeFrames(presentedFrame);
                const progressTimer = window.setInterval(observeProgress, 250);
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
                if (player) {
                    restorePlayerFocus.current ||=
                        document.activeElement === player;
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
                            playing: usable
                                ? !player.paused
                                : resume.source.playing,
                        };
                    else if (usable && Number.isFinite(player.currentTime))
                        playback.current = {
                            time: videoResumeTime(
                                player.currentTime,
                                player.duration,
                            ),
                            playing: !player.paused,
                        };
                    if (activePlayer.current === player)
                        activePlayer.current = null;
                }
            });
            if (activeAdapter.current === playerAdapter)
                activeAdapter.current = null;
        };
    }, [
        fileId,
        source,
        posterUrl,
        size,
        name,
        playback,
        attempt,
        onPlaybackFailure,
        onPlaybackReady,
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
                            <button
                                type="button"
                                onClick={() => setAttempt((value) => value + 1)}
                            >
                                <RefreshCw size={16} aria-hidden="true" /> Try
                                again
                            </button>
                            <button type="button" onClick={openDiagnostics}>
                                <Copy size={16} aria-hidden="true" /> Playback
                                Diagnostics
                            </button>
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
                        activePlayer.current?.duration ?? 0,
                    ) > 0 && (
                        <button
                            type="button"
                            onClick={() => {
                                const player = activePlayer.current;
                                if (!player) return;
                                player.focus({ preventScroll: true });
                                const target = savedVideoResumeTime(
                                    continueTime,
                                    player.duration,
                                );
                                manualPosition.current = true;
                                observeProgressActivation(true);
                                resumeAppliedPlayer.current = player;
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
                                            activePlayer.current === player
                                        )
                                            acceptCurrentProgress(true);
                                    });
                            }}
                        >
                            <Play size={16} aria-hidden="true" /> Continue from{" "}
                            {formatVideoTime(
                                savedVideoResumeTime(
                                    continueTime,
                                    activePlayer.current?.duration ?? 0,
                                ),
                            )}
                        </button>
                    )}
                <button
                    type="button"
                    onClick={() => {
                        observeProgressActivation(true);
                        activePlayer.current?.focus({ preventScroll: true });
                        acceptCurrentProgress(true);
                    }}
                >
                    Keep playing from here
                </button>
            </div>
        ) : null;
    const overlays = (
        <>
            {loadingStatus}
            {continueButton}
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
                                    activePlayer.current?.focus({
                                        preventScroll: true,
                                    });
                                    setProgressAttempt((value) => value + 1);
                                }}
                            >
                                Retry saved position
                            </button>
                        )}
                </p>
            )}
        </>
    );
    return (
        <div className="advanced-video" data-phase={state.phase}>
            <div
                ref={host}
                className="advanced-player-host"
                aria-busy={state.phase !== "ready" && !playbackError}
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

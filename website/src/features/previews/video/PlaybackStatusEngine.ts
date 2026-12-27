import {
    formatPlaybackDiagnosticsReport,
    initialVideoLoadState,
    playbackWaitMessage,
    resolvePlaybackErrorMessage,
    resolvePlaybackStatusView,
    videoIsAdvancing,
    videoLoadTransition,
    videoWaitAllowsRetry,
    type PlaybackDiagnosticsMedia,
    type PlaybackStartup,
    type PlaybackStatusView,
    type PlaybackWait,
    type PlaybackWaitContext,
    type VideoBufferSnapshot,
    type VideoLoadEvent,
    type VideoLoadState,
} from "./playbackStatusReport";

export {
    codecError,
    codecName,
    isCodecError,
    initialVideoLoadState,
    playbackDeliveryStatus,
    playbackFileStatusUrl,
    playbackWaitMessage,
    videoIsAdvancing,
    videoLoadTransition,
    videoWaitAllowsRetry,
    type PlaybackDeliveryStatus,
    type PlaybackDiagnosticsMedia,
    type PlaybackStartup,
    type PlaybackStatusView,
    type PlaybackWait,
    type PlaybackWaitContext,
    type VideoBufferSnapshot,
    type VideoLoadEvent,
    type VideoLoadPhase,
    type VideoLoadState,
} from "./playbackStatusReport";

export type PlaybackStatusEngineOptions = {
    now?: () => number;
    isoTimestamp?: () => string;
    appVersion?: string;
    buildId?: string;
};

export type WaitClockSample = {
    received?: number;
    decodedSeconds?: number;
    currentTime?: number;
};

export type PlaybackEngineSnapshot = {
    state: VideoLoadState;
    seekAttempt: number;
    playbackError: string;
    transfer: VideoBufferSnapshot | null;
    waitSeconds: number;
    slow: boolean;
    resetGeneration: number;
};

const RENDER_EVIDENCE_WINDOW_MS = 1500;

/** Single in-process state machine for playback phase, startup timing, waits, and diagnostics. */
export class PlaybackStatusEngine {
    readonly #now: () => number;
    readonly #isoTimestamp: () => string;
    readonly #appVersion: string | undefined;
    readonly #buildId: string | undefined;
    readonly #listeners = new Set<() => void>();
    #state: VideoLoadState = initialVideoLoadState;
    #seekAttempt = 0;
    #resetGeneration = 0;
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
    #snapshot: PlaybackEngineSnapshot = {
        state: initialVideoLoadState,
        seekAttempt: 0,
        playbackError: "",
        transfer: null,
        waitSeconds: 0,
        slow: false,
        resetGeneration: 0,
    };

    constructor(options: PlaybackStatusEngineOptions = {}) {
        this.#now = options.now ?? (() => performance.now());
        this.#isoTimestamp =
            options.isoTimestamp ?? (() => new Date().toISOString());
        this.#appVersion = options.appVersion;
        this.#buildId = options.buildId;
    }

    subscribe = (listener: () => void): (() => void) => {
        this.#listeners.add(listener);
        return () => {
            this.#listeners.delete(listener);
        };
    };

    getSnapshot = (): PlaybackEngineSnapshot => this.#snapshot;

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
        this.#resetGeneration += 1;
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
        this.#commit();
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
        clockSample?: WaitClockSample,
    ): number {
        this.#renderEvidenceSinceMs = nowMs;
        this.#renderDelayAtWaitStart = false;
        if (!isContinuingSeek) this.#waitReceivedFrom = receivedBytes;
        this.#latestProgressAt = 0;
        this.#seekAttempt += 1;
        this.resetWaitClock(
            {
                received: clockSample?.received ?? receivedBytes,
                decodedSeconds: clockSample?.decodedSeconds,
                currentTime: clockSample?.currentTime,
            },
            nowMs,
        );
        this.#commit();
        return this.#seekAttempt;
    }

    setTransfer(sample: VideoBufferSnapshot | null): void {
        if (sample)
            this.recordRenderDeadline(sample.presentationDeadlineMissedAtMs);
        this.#transfer = sample;
        this.#commit();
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
        this.#transfer = this.#normalizeBuffer(sample);
        if (context) this.#syncWaitAndStartup(context, nowMs);
        this.#commit();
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
        const waitSample = this.#normalizeBuffer(sample);
        this.#lastTransferAt = nowMs;
        this.#transfer = waitSample;
        this.#pendingWaitStartBuffer = waitSample;
        return this.transition(
            kind === "seeking" ? "seeking" : "waiting",
            nowMs,
            context,
            {
                received: sample.received,
                decodedSeconds: sample.decodedSeconds,
                currentTime: context.positionSeconds ?? 0,
            },
        );
    }

    setPlaybackError(
        message: string,
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
    ): void {
        this.#playbackError = message;
        this.#syncWaitAndStartup(context, nowMs);
        this.#commit();
    }

    clearPlaybackError(
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
    ): void {
        if (!this.#playbackError) return;
        this.#playbackError = "";
        this.#syncWaitAndStartup(context, nowMs);
        this.#commit();
    }

    transition(
        event: VideoLoadEvent,
        nowMs = this.#now(),
        context?: PlaybackWaitContext,
        clockSample?: WaitClockSample,
    ): VideoLoadState {
        const previousPhase = this.#state.phase;
        this.#state = videoLoadTransition(this.#state, event);
        if (this.#state.phase !== previousPhase) {
            this.resetWaitClock(clockSample, nowMs);
        }
        this.#syncWaitAndStartup(context, nowMs);
        this.#commit();
        return this.#state;
    }

    syncExternalContext(
        context: PlaybackWaitContext,
        nowMs = this.#now(),
    ): void {
        this.#syncWaitAndStartup(context, nowMs);
    }

    resetWaitClock(initialSample?: WaitClockSample, nowMs = this.#now()): void {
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
            const changed = this.#waitSeconds !== 0 || this.#slow;
            this.#waitSeconds = 0;
            this.#slow = false;
            if (changed) this.#commit();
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
        const nextWaitSeconds = Math.max(
            0,
            Math.floor((nowMs - this.#waitClockBeganMs) / 1000),
        );
        const nextSlow = videoWaitAllowsRetry(
            nowMs - this.#waitClockActivityMs,
            nowMs - this.#waitClockBeganMs,
        );
        const changed =
            nextWaitSeconds !== this.#waitSeconds || nextSlow !== this.#slow;
        this.#waitSeconds = nextWaitSeconds;
        this.#slow = nextSlow;
        if (changed) this.#commit();
        return { waitSeconds: this.#waitSeconds, slow: this.#slow };
    }

    statusView(context: PlaybackWaitContext): PlaybackStatusView {
        return resolvePlaybackStatusView(
            this.#state,
            this.#playbackError,
            this.#resolveWaitMessage(context),
        );
    }

    formatReport(
        media: PlaybackDiagnosticsMedia | null,
        context: PlaybackWaitContext,
        nowMs = this.#now(),
    ): string {
        return formatPlaybackDiagnosticsReport({
            appVersion: this.#appVersion,
            buildId: this.#buildId,
            capturedAtIso: this.#isoTimestamp(),
            view: this.statusView(context),
            waitSeconds: this.#waitSeconds,
            lastProblem:
                this.#lastWait?.problem ??
                this.#previousWait?.problem ??
                this.#lastError,
            startup: this.#startup,
            lastWait: this.#lastWait,
            previousWait: this.#previousWait,
            lastDiagnosticFrame: this.#lastDiagnosticFrame,
            media,
            nowMs,
        });
    }

    #normalizeBuffer(sample: VideoBufferSnapshot): VideoBufferSnapshot {
        return {
            ...sample,
            renderContended: this.#renderDelayAtWaitStart,
            received: Math.max(0, sample.received - this.#waitReceivedFrom),
        };
    }

    #resolveWaitMessage(context: PlaybackWaitContext): string | null {
        return playbackWaitMessage({
            offline: context.offline,
            delivery: context.delivery,
            missing: context.missing,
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
        const errorMessage = resolvePlaybackErrorMessage(
            this.#playbackError,
            waitMessage,
        );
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

    #commit(): void {
        const prev = this.#snapshot;
        if (
            prev.state === this.#state &&
            prev.seekAttempt === this.#seekAttempt &&
            prev.playbackError === this.#playbackError &&
            prev.transfer === this.#transfer &&
            prev.waitSeconds === this.#waitSeconds &&
            prev.slow === this.#slow &&
            prev.resetGeneration === this.#resetGeneration
        ) {
            return;
        }
        this.#snapshot = {
            state: this.#state,
            seekAttempt: this.#seekAttempt,
            playbackError: this.#playbackError,
            transfer: this.#transfer,
            waitSeconds: this.#waitSeconds,
            slow: this.#slow,
            resetGeneration: this.#resetGeneration,
        };
        for (const listener of this.#listeners) listener();
    }
}

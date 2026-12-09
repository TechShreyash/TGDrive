const MAX_ANIMATION_FRAME_GAP_MS = 75;
const MIN_ANIMATION_FRAME_GAP_MS = 50;
const NATIVE_FRAMES_TO_RECOVER = 3;

function isForeground() {
    return (
        typeof document !== "undefined" &&
        document.visibilityState === "visible" &&
        document.hasFocus()
    );
}

/** Use the browser's paint cadence unless its foreground callbacks stall. */
export class PresentationClock {
    #animationFrame: number | null = null;
    #timer: ReturnType<typeof setTimeout> | null = null;
    #present: (() => void) | null = null;
    #usingTimerCadence = false;
    #nativeFrames = 0;
    #lastNativeFrameAtMs = -Infinity;
    #nativeGapMs = MAX_ANIMATION_FRAME_GAP_MS;
    #timerIntervalMs = 28;
    #measuredNativeCallbacks = 0;
    #watchingFocus = false;
    #lastMissedDeadlineAtMs: number | undefined;

    get lastMissedDeadlineAtMs() {
        return this.#lastMissedDeadlineAtMs;
    }

    get pending() {
        return this.#animationFrame !== null;
    }

    schedule(present: () => void, framesPerSecond: number) {
        this.#present = present;
        if (!this.pending)
            this.#animationFrame = requestAnimationFrame(this.#onNativeFrame);
        this.#clearTimer();
        const fps =
            Number.isFinite(framesPerSecond) && framesPerSecond > 0
                ? framesPerSecond
                : 24;
        this.#nativeGapMs = Math.max(
            MIN_ANIMATION_FRAME_GAP_MS,
            Math.min(MAX_ANIMATION_FRAME_GAP_MS, 1500 / fps),
        );
        this.#timerIntervalMs = Math.min(28, 750 / fps);
        this.#armTimer();
    }

    takeNativeCallbacks() {
        const measured = this.#measuredNativeCallbacks;
        this.#measuredNativeCallbacks = 0;
        return measured;
    }

    cancel() {
        if (this.#animationFrame !== null)
            cancelAnimationFrame(this.#animationFrame);
        this.#animationFrame = null;
        this.#clearTimer();
        this.#stopWatchingFocus();
        this.#present = null;
        this.#usingTimerCadence = false;
        this.#nativeFrames = 0;
        this.#lastNativeFrameAtMs = -Infinity;
        this.#measuredNativeCallbacks = 0;
        this.#lastMissedDeadlineAtMs = undefined;
    }

    #onNativeFrame = (now: number) => {
        this.#animationFrame = null;
        this.#measuredNativeCallbacks++;
        if (this.#usingTimerCadence && isForeground()) {
            this.#nativeFrames =
                now - this.#lastNativeFrameAtMs <= this.#nativeGapMs
                    ? this.#nativeFrames + 1
                    : 1;
            this.#lastNativeFrameAtMs = now;
            if (this.#nativeFrames < NATIVE_FRAMES_TO_RECOVER) {
                // Observe native cadence without interrupting the timer's presentation.
                this.#animationFrame = requestAnimationFrame(
                    this.#onNativeFrame,
                );
                return;
            }
        }
        this.#usingTimerCadence = false;
        this.#nativeFrames = 0;
        this.#lastNativeFrameAtMs = -Infinity;
        this.#clearTimer();
        this.#stopWatchingFocus();
        this.#presentFrame();
    };

    #onTimer = () => {
        this.#timer = null;
        if (!isForeground()) {
            this.#watchFocus();
            return;
        }
        if (!this.#usingTimerCadence)
            this.#lastMissedDeadlineAtMs = performance.now();
        this.#usingTimerCadence = true;
        this.#presentFrame();
        if (!this.#present) this.cancel();
    };

    #presentFrame() {
        const present = this.#present;
        this.#present = null;
        present?.();
    }

    #armTimer() {
        if (!isForeground()) {
            this.#watchFocus();
            return;
        }
        this.#stopWatchingFocus();
        const delay = this.#usingTimerCadence
            ? this.#timerIntervalMs
            : this.#nativeGapMs;
        this.#timer = setTimeout(this.#onTimer, delay);
    }

    #onFocusChange = () => {
        if (this.#present && this.#timer === null && isForeground())
            this.#armTimer();
    };

    #watchFocus() {
        if (
            this.#watchingFocus ||
            typeof window === "undefined" ||
            typeof document === "undefined"
        )
            return;
        this.#watchingFocus = true;
        window.addEventListener("focus", this.#onFocusChange);
        document.addEventListener("visibilitychange", this.#onFocusChange);
    }

    #stopWatchingFocus() {
        if (!this.#watchingFocus) return;
        this.#watchingFocus = false;
        window.removeEventListener("focus", this.#onFocusChange);
        document.removeEventListener("visibilitychange", this.#onFocusChange);
    }

    #clearTimer() {
        if (this.#timer !== null) clearTimeout(this.#timer);
        this.#timer = null;
    }
}

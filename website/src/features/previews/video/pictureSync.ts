export type PictureSyncAction = "skip" | "pause" | "stop";

/** Seconds behind the sound, "waiting" during a refill, or null when they cannot be compared. */
export type PictureLag = number | "waiting" | null;

export type PictureSyncSummary = {
    worstSeconds: number;
    skips: number;
    pauses: number;
    stopped: boolean;
};

const LATE_SECONDS = 0.5;
const LATE_FOR_MS = 2000;
const STEADY_FOR_MS = 30000;

/**
 * Decides when a late picture needs help. Each relapse gets a stronger step, and
 * the last one gives up, so a slow device never loops through short pauses.
 */
export class PictureSyncGuard {
    #lateSince: number | null = null;
    #lateSamples = 0;
    #steadySince: number | null = null;
    #steps = 0;
    #summary: PictureSyncSummary = {
        worstSeconds: 0,
        skips: 0,
        pauses: 0,
        stopped: false,
    };

    get summary(): PictureSyncSummary {
        return { ...this.#summary };
    }

    observe(lag: PictureLag, nowMs: number): PictureSyncAction | null {
        if (typeof lag !== "number") {
            // A struggling device plays in short bursts between waits, and its
            // picture stays late throughout. Only a pause or seek starts over.
            if (lag === null) this.#lateSince = null;
            this.#lateSamples = 0;
            this.#steadySince = null;
            return null;
        }
        this.#summary.worstSeconds = Math.max(this.#summary.worstSeconds, lag);
        if (lag < LATE_SECONDS) {
            this.#lateSince = null;
            this.#lateSamples = 0;
            this.#steadySince ??= nowMs;
            if (nowMs - this.#steadySince >= STEADY_FOR_MS) this.#steps = 0;
            return null;
        }
        this.#steadySince = null;
        this.#lateSince ??= nowMs;
        this.#lateSamples += 1;
        if (
            this.#summary.stopped ||
            nowMs - this.#lateSince < LATE_FOR_MS ||
            // The first sample after a wait can still describe the old picture.
            this.#lateSamples < 2
        )
            return null;
        this.#lateSince = null;
        this.#lateSamples = 0;
        this.#steps += 1;
        if (this.#steps === 1) {
            this.#summary.skips += 1;
            return "skip";
        }
        if (this.#steps === 2) {
            this.#summary.pauses += 1;
            return "pause";
        }
        this.#summary.stopped = true;
        return "stop";
    }
}

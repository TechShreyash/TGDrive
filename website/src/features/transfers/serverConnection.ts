import { ApiError } from "../../shared/api";

const PROBE_DELAYS_MS = [2000, 4000, 8000, 15000, 30000];
const PROBE_TIMEOUT_MS = 10000;
const UNREACHABLE_STATUSES = new Set([0, 408, 502, 503, 504]);

/** The request did not reach a working TGDrive, so it says nothing about the file. */
export function isConnectionFailure(error: unknown): error is ApiError {
    if (!(error instanceof ApiError)) return false;
    return (
        UNREACHABLE_STATUSES.has(error.status) ||
        // Cloudflare's own errors while it cannot reach the server.
        (error.status >= 520 && error.status <= 530) ||
        // A proxy without a running container answers 404. TGDrive adds a code.
        (error.status === 404 && !error.code)
    );
}

/** Holds back every upload after a connection failure until TGDrive answers again. */
export class ServerConnection {
    private failures = 0;
    private down = false;
    private reason = "";
    private timer: ReturnType<typeof setTimeout> | undefined;
    private probe: AbortController | undefined;

    constructor(
        private readonly check: (signal: AbortSignal) => Promise<unknown>,
        private readonly onRestored: () => void,
    ) {}

    get isDown() {
        return this.down;
    }

    /** What the user can read while uploads wait. */
    get notice() {
        if (!this.down) return "";
        return (
            (this.reason || "The connection to TGDrive was lost.") +
            " Uploads continue automatically when it is back."
        );
    }

    lost(error: ApiError) {
        // TGDrive's own error names the cause. A proxy or browser error does not.
        this.reason = error.status === 503 && error.code ? error.message : "";
        if (this.down) return;
        this.down = true;
        window.addEventListener("online", this.checkNow);
        this.schedule(error.retryAfter * 1000);
    }

    /** An upload request succeeded, so the next outage starts with a short wait. */
    reached() {
        this.failures = 0;
        if (this.down) this.restore();
    }

    stop() {
        this.failures = 0;
        this.clear();
    }

    private schedule(minimumMs = 0) {
        const delay =
            PROBE_DELAYS_MS[
                Math.min(this.failures++, PROBE_DELAYS_MS.length - 1)
            ] ?? 0;
        clearTimeout(this.timer);
        this.timer = setTimeout(this.checkNow, Math.max(delay, minimumMs));
    }

    private checkNow = () => {
        clearTimeout(this.timer);
        // A request sent on the old network can hang long after the new one works.
        this.probe?.abort();
        const probe = new AbortController();
        this.probe = probe;
        this.check(
            AbortSignal.any([
                probe.signal,
                AbortSignal.timeout(PROBE_TIMEOUT_MS),
            ]),
        ).then(
            () => {
                if (this.probe === probe) this.restore();
            },
            () => {
                if (this.probe !== probe) return;
                this.probe = undefined;
                this.schedule();
            },
        );
    };

    private restore() {
        this.clear();
        this.onRestored();
    }

    private clear() {
        this.down = false;
        this.reason = "";
        clearTimeout(this.timer);
        this.probe?.abort();
        this.probe = undefined;
        window.removeEventListener("online", this.checkNow);
    }
}

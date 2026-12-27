import { api, ApiError, errorMessage } from "../shared/api";
import { backoffDelay } from "../shared/backoff";

/** False when this server refuses the visit; the sign-in form can still help. */
async function startVisit(signal: AbortSignal) {
    try {
        await api.startDemoVisit(signal);
        return true;
    } catch (error) {
        if (error instanceof ApiError && [403, 404].includes(error.status))
            return false;
        throw error;
    }
}

/**
 * Ask whether this browser is signed in. Only the server's own answer counts:
 * an unreachable server is reported and asked again, never read as signed out.
 *
 * With `onVisit`, an open demo starts a visit instead of showing the login form.
 */
export function startSessionCheck(
    receive: (authenticated: boolean) => void,
    unreachable: (message: string) => void,
    onVisit?: () => void,
) {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let failures = 0;
    const check = async () => {
        if (signal.aborted || pending) return;
        clearTimeout(timer);
        pending = true;
        try {
            const session = await api.session(signal);
            if (signal.aborted) return;
            let signedIn = session.authenticated;
            if (!signedIn && session.demo_open && onVisit) {
                signedIn = await startVisit(signal);
                if (signal.aborted) return;
                if (signedIn) onVisit();
            }
            controller.abort();
            receive(signedIn);
        } catch (error) {
            if (signal.aborted) return;
            if (error instanceof ApiError && error.status === 401) {
                controller.abort();
                receive(false);
                return;
            }
            unreachable(errorMessage(error));
            timer = setTimeout(() => void check(), backoffDelay(++failures));
        } finally {
            pending = false;
        }
    };
    window.addEventListener("online", () => void check(), { signal });
    void check();
    return {
        retry: () => void check(),
        stop() {
            controller.abort();
            clearTimeout(timer);
        },
    };
}

const FIRST_RENEWAL_MS = 5 * 60_000;
const SHORTEST_RENEWAL_MS = 60_000;
const LONGEST_RENEWAL_MS = 6 * 3_600_000;

/** Extend a visit before it ends, so uploads and players keep running. */
export function keepDemoVisit() {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const renew = async () => {
        let delay = FIRST_RENEWAL_MS;
        try {
            const visit = await api.startDemoVisit(controller.signal);
            delay = visit.renew_after * 1000;
        } catch {
            // If the visit ends first, the next request starts another one.
        }
        if (controller.signal.aborted) return;
        timer = setTimeout(
            () => void renew(),
            Math.min(LONGEST_RENEWAL_MS, Math.max(SHORTEST_RENEWAL_MS, delay)),
        );
    };
    timer = setTimeout(() => void renew(), FIRST_RENEWAL_MS);
    return () => {
        controller.abort();
        clearTimeout(timer);
    };
}

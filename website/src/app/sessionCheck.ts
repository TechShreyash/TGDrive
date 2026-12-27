import { api, ApiError, errorMessage } from "../shared/api";
import { backoffDelay } from "../shared/backoff";

/**
 * Ask whether this browser is signed in. Only the server's own answer counts:
 * an unreachable server is reported and asked again, never read as signed out.
 */
export function startSessionCheck(
    receive: (authenticated: boolean) => void,
    unreachable: (message: string) => void,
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
            const { authenticated } = await api.session(signal);
            if (signal.aborted) return;
            controller.abort();
            receive(authenticated);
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

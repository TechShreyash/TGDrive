import { api } from "../shared/api";
import { backoffDelay } from "../shared/backoff";
import { subscribeStatus } from "../shared/statusFeed";
import type { ServerStatus } from "../shared/types";
import { transfers } from "../features/transfers/transfers";

/** Failed checks in a row before the page says the connection is lost. */
const LOST_AFTER = 2;

export function startStatusPolling(
    receive: (status: ServerStatus) => void,
    onConnection: (connected: boolean) => void = () => {},
) {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    let pending = false;
    let refreshRequested = false;
    let active = transfers.hasActiveWork();
    let attention = false;
    let lastStarted = -Infinity;
    let failures = 0;
    let lost = false;
    const interval = () => {
        if (failures) return document.hidden ? 60000 : backoffDelay(failures);
        if (active) return 5000;
        if (document.hidden) return 60000;
        return attention ? 5000 : 30000;
    };
    const schedule = (delay = interval()) => {
        clearTimeout(timer);
        if (!signal.aborted && !pending)
            timer = setTimeout(() => void refresh(), delay);
    };
    const refreshSoon = () => {
        if (!pending)
            schedule(Date.now() - lastStarted < 1000 ? interval() : 0);
    };
    const setLost = (next: boolean) => {
        if (lost === next) return;
        lost = next;
        onConnection(!next);
    };
    const accept = (status: ServerStatus) => {
        attention = Boolean(
            status.admission_paused ||
            status.telegram_ready === false ||
            status.telegram_issues?.length,
        );
        failures = 0;
        receive(status);
        setLost(false);
    };
    const refresh = async () => {
        if (signal.aborted || pending) return;
        clearTimeout(timer);
        pending = true;
        lastStarted = Date.now();
        try {
            const status = await api.status(signal);
            if (!signal.aborted) accept(status);
        } catch {
            // Keep the last known admission state until the status service recovers.
            if (!signal.aborted && ++failures >= LOST_AFTER) setLost(true);
        } finally {
            pending = false;
            if (refreshRequested) {
                refreshRequested = false;
                refreshSoon();
            } else schedule();
        }
    };
    const visible = () => {
        if (document.hidden) schedule();
        else refreshSoon();
    };
    const unsubscribe = transfers.subscribe(() => {
        const next = transfers.hasActiveWork();
        if (next === active) return;
        active = next;
        if (active) {
            if (pending) refreshRequested = true;
            else refreshSoon();
        } else schedule();
    });
    // The Backups page reads the same status more often while it is open.
    const unsubscribeFeed = subscribeStatus((status) => {
        lastStarted = Date.now();
        accept(status);
        schedule();
    });
    document.addEventListener("visibilitychange", visible, { signal });
    window.addEventListener("focus", visible, { signal });
    window.addEventListener("offline", () => setLost(true), { signal });
    window.addEventListener("online", () => schedule(0), { signal });
    void refresh();
    return () => {
        controller.abort();
        clearTimeout(timer);
        unsubscribe();
        unsubscribeFeed();
    };
}

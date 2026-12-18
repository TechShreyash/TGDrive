import { useEffect } from "react";

/**
 * A pollable view resource.
 * Returning a number schedules its next sample in ms; returning `null` stops polling.
 */
export type PolledResourceLoader = (
    signal: AbortSignal,
) => Promise<boolean | number | null>;

export function startPolledResource(
    load: PolledResourceLoader,
    intervalMs: number | null,
): () => void {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let done = false;

    const clearTimer = () => {
        if (timer !== undefined) {
            clearTimeout(timer);
            timer = undefined;
        }
    };

    const poll = async () => {
        if (done || document.hidden || pending || controller.signal.aborted) {
            return;
        }
        clearTimer();
        pending = true;
        let result: boolean | number | null;
        try {
            result = await load(controller.signal);
        } catch {
            result = false;
        } finally {
            pending = false;
        }
        if (controller.signal.aborted) return;
        const delay =
            typeof result === "number"
                ? result
                : result === null
                  ? null
                  : result
                    ? intervalMs
                    : intervalMs === null
                      ? null
                      : 5000;
        if (delay === null) {
            done = true;
            return;
        }
        if (!document.hidden) {
            timer = setTimeout(poll, delay);
        }
    };

    const onVisibility = () => {
        if (document.hidden) {
            clearTimer();
        } else if (!done) {
            void poll();
        }
    };

    document.addEventListener("visibilitychange", onVisibility);
    void poll();
    return () => {
        controller.abort();
        clearTimer();
        document.removeEventListener("visibilitychange", onVisibility);
    };
}

export function usePolledResource(
    load: PolledResourceLoader,
    intervalMs: number | null,
    enabled = true,
    restartKey?: unknown,
) {
    useEffect(() => {
        if (!enabled) return;
        return startPolledResource(load, intervalMs);
    }, [enabled, intervalMs, load, restartKey]);
}

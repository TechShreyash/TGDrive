import { useEffect, useRef } from "react";

/**
 * A pollable view resource.
 * Returning a number schedules its next sample in ms; returning `null` stops polling.
 */
export type PolledResourceLoader = (
    signal: AbortSignal,
) => Promise<boolean | number | null>;

export interface PolledResourceOptions {
    backoffMs?: number | null;
}

export interface PolledResourceHandle {
    update: (intervalMs: number | null, backoffMs?: number | null) => void;
    stop: () => void;
}

function resolveNextDelay(
    result: boolean | number | null,
    intervalMs: number | null,
    backoffMs: number | null | undefined,
): number | null {
    if (result === null) return null;
    if (typeof result === "number") return result;
    if (result) return intervalMs;
    if (intervalMs === null) return null;
    return backoffMs !== undefined ? backoffMs : intervalMs;
}

export function createPolledResource(
    load: PolledResourceLoader,
    intervalMs: number | null,
    options: PolledResourceOptions = {},
): PolledResourceHandle {
    const controller = new AbortController();
    let currentIntervalMs = intervalMs;
    let currentBackoffMs = options.backoffMs;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    let done = false;
    let lastOutcome: boolean | number | null = null;
    let lastCompletedAt = 0;

    const clearTimer = () => {
        if (timer !== undefined) {
            clearTimeout(timer);
            timer = undefined;
        }
    };

    const scheduleDelay = (delay: number | null) => {
        clearTimer();
        if (
            delay === null ||
            document.hidden ||
            done ||
            controller.signal.aborted
        ) {
            return;
        }
        timer = setTimeout(poll, delay);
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
        lastOutcome = result;
        lastCompletedAt = Date.now();
        if (result === null) {
            done = true;
            return;
        }
        scheduleDelay(
            resolveNextDelay(result, currentIntervalMs, currentBackoffMs),
        );
    };

    const onVisibility = () => {
        if (document.hidden) {
            clearTimer();
        } else if (
            !done &&
            (currentIntervalMs !== null || lastOutcome === null)
        ) {
            void poll();
        }
    };

    const update = (
        nextIntervalMs: number | null,
        nextBackoffMs?: number | null,
    ) => {
        const changed =
            nextIntervalMs !== currentIntervalMs ||
            nextBackoffMs !== currentBackoffMs;
        currentIntervalMs = nextIntervalMs;
        currentBackoffMs = nextBackoffMs;
        if (
            !changed ||
            done ||
            pending ||
            controller.signal.aborted ||
            lastOutcome === null ||
            typeof lastOutcome === "number"
        ) {
            return;
        }
        const nextDelay = resolveNextDelay(
            lastOutcome,
            currentIntervalMs,
            currentBackoffMs,
        );
        if (nextDelay === null) {
            clearTimer();
            return;
        }
        const elapsed = Date.now() - lastCompletedAt;
        scheduleDelay(Math.max(0, nextDelay - elapsed));
    };

    document.addEventListener("visibilitychange", onVisibility);
    void poll();
    return {
        update,
        stop: () => {
            controller.abort();
            clearTimer();
            document.removeEventListener("visibilitychange", onVisibility);
        },
    };
}

export function startPolledResource(
    load: PolledResourceLoader,
    intervalMs: number | null,
    options: PolledResourceOptions = {},
): () => void {
    return createPolledResource(load, intervalMs, options).stop;
}

export function usePolledResource(
    load: PolledResourceLoader,
    intervalMs: number | null,
    enabled = true,
    restartKey?: unknown,
    options?: PolledResourceOptions,
) {
    const intervalRef = useRef(intervalMs);
    const backoffRef = useRef(options?.backoffMs);
    const resourceRef = useRef<PolledResourceHandle | null>(null);
    intervalRef.current = intervalMs;
    backoffRef.current = options?.backoffMs;

    useEffect(() => {
        if (!enabled) return;
        const handle = createPolledResource(load, intervalRef.current, {
            backoffMs: backoffRef.current,
        });
        resourceRef.current = handle;
        return () => {
            resourceRef.current = null;
            handle.stop();
        };
    }, [enabled, load, restartKey]);

    useEffect(() => {
        resourceRef.current?.update(intervalMs, options?.backoffMs);
    }, [intervalMs, options?.backoffMs]);
}

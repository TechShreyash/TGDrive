import { useEffect, useState } from "react";

export function nextExpiryDeadline(
    deadlines: (number | null)[],
    now: number,
): number | null {
    return deadlines.reduce<number | null>(
        (next, deadline) =>
            deadline !== null &&
            deadline > now &&
            (next === null || deadline < next)
                ? deadline
                : next,
        null,
    );
}

export function isFresh(deadline: number | null, now: number): boolean {
    return deadline !== null && deadline > now;
}

export function startFreshnessClock(
    nextExpiry: number | null,
    onRefresh: () => void,
): () => void {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;

    const clearTimer = () => {
        if (timer !== undefined) {
            clearTimeout(timer);
            timer = undefined;
        }
    };

    const schedule = () => {
        clearTimer();
        if (stopped || nextExpiry === null) return;
        const remaining = nextExpiry - Date.now();
        if (remaining <= 0) {
            onRefresh();
            return;
        }
        timer = setTimeout(() => {
            timer = undefined;
            if (stopped) return;
            if (Date.now() < nextExpiry) {
                schedule();
                return;
            }
            onRefresh();
        }, remaining);
    };

    const onVisibility = () => {
        if (document.hidden) return;
        onRefresh();
        if (nextExpiry !== null && Date.now() < nextExpiry) {
            schedule();
        }
    };

    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
        stopped = true;
        clearTimer();
        document.removeEventListener("visibilitychange", onVisibility);
    };
}

export function useFreshnessClock(deadlines: (number | null)[]): number {
    const [now, setNow] = useState(Date.now);
    const nextExpiry = nextExpiryDeadline(deadlines, now);
    useEffect(
        () => startFreshnessClock(nextExpiry, () => setNow(Date.now())),
        [nextExpiry],
    );
    return now;
}

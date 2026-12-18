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
    const timer =
        nextExpiry === null
            ? undefined
            : setTimeout(onRefresh, Math.max(0, nextExpiry - Date.now()));
    document.addEventListener("visibilitychange", onRefresh);
    return () => {
        if (timer !== undefined) clearTimeout(timer);
        document.removeEventListener("visibilitychange", onRefresh);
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

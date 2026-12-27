import type { PerformanceSnapshot } from "./performanceApi";

/** The server keeps live samples this long, and starts again after a gap. */
const WINDOW_SECONDS = 300;
const MAX_GAP_SECONDS = 30;

interface Sampled {
    history?: { at: number }[];
}

/** The time up to which this page has every live sample. */
export function newestSharedSample(
    snapshot: PerformanceSnapshot | undefined,
): number | undefined {
    const sections: (Sampled | undefined)[] = [
        snapshot?.telegram,
        snapshot?.server,
        snapshot?.traffic,
    ];
    const newest = sections.flatMap((section) => {
        const last = section?.history?.at(-1);
        return last ? [last.at] : [];
    });
    return newest.length ? Math.min(...newest) : undefined;
}

function joined<T extends Sampled | undefined>(earlier: T, next: T): T {
    if (!next?.history) return next;
    const [first] = next.history;
    const before = (earlier?.history ?? []).filter(
        (sample) => !first || sample.at < first.at,
    );
    const last = before.at(-1);
    if (first && last && first.at - last.at > MAX_GAP_SECONDS) return next;
    const samples = [...before, ...next.history];
    const newest = samples.at(-1)?.at ?? 0;
    return {
        ...next,
        history: samples.filter(
            (sample) => sample.at >= newest - WINDOW_SECONDS,
        ),
    };
}

/** Put the samples that this page already has in front of the new ones. */
export function withEarlierSamples(
    earlier: PerformanceSnapshot | undefined,
    next: PerformanceSnapshot,
): PerformanceSnapshot {
    // Counters start again with the server, so older samples do not compare.
    if (!earlier || earlier.traffic?.started_at !== next.traffic?.started_at)
        return next;
    return {
        ...next,
        telegram: joined(earlier.telegram, next.telegram),
        server: joined(earlier.server, next.server),
        ...(next.traffic
            ? { traffic: joined(earlier.traffic, next.traffic) }
            : {}),
    };
}

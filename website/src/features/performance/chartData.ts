/** Turning readings into lines, without inventing any that are missing. */

export function historyDuration(seconds: number): string {
    const rounded = Math.max(0, Math.floor(seconds));
    for (const [unit, suffix, nextUnit, nextSuffix] of [
        [86400, "day", 3600, "hr"],
        [3600, "hr", 60, "min"],
        [60, "min", 1, "sec"],
    ] as const) {
        if (rounded >= unit) {
            const count = Math.floor(rounded / unit),
                rest = Math.floor((rounded % unit) / nextUnit);
            return (
                count +
                " " +
                suffix +
                (suffix === "day" && count !== 1 ? "s" : "") +
                (rest ? " " + rest + " " + nextSuffix : "")
            );
        }
    }
    return rounded + " sec";
}

export function samplesInWindow<T extends { at: number }>(
    samples: T[],
    seconds: number,
): T[] {
    const end = samples.at(-1)?.at;
    if (end === undefined || !Number.isFinite(end)) return [];
    return samples.filter(
        (sample) =>
            Number.isFinite(sample.at) &&
            sample.at >= end - seconds &&
            sample.at <= end,
    );
}

export function nearestSampleAt<T extends { at: number }>(
    samples: T[],
    target: number,
): number | null {
    return samples.reduce<number | null>(
        (nearest, sample) =>
            Number.isFinite(sample.at) &&
            (nearest === null ||
                Math.abs(sample.at - target) < Math.abs(nearest - target))
                ? sample.at
                : nearest,
        null,
    );
}

/** A place in the plot, in percent from the top left. */
export type Point = [x: number, y: number];

/** The lines of one series. A missing reading, a long pause or a change of
 *  source ends a line, so nothing is drawn where nothing was measured. */
export function lineSegments<T extends { at: number }>(
    samples: T[],
    get: (sample: T) => number | null,
    maximum: number,
    source?: (sample: T) => unknown,
    maxGapSeconds = 30,
): Point[][] {
    const first = samples[0]?.at || 0,
        last = samples.at(-1)?.at || first;
    const segments: Point[][] = [];
    let current: Point[] = [],
        previous: T | undefined;
    const flush = () => {
        if (current.length) segments.push(current);
        current = [];
        previous = undefined;
    };
    for (const sample of samples) {
        const value = get(sample);
        if (
            value === null ||
            !Number.isFinite(value) ||
            value < 0 ||
            !Number.isFinite(sample.at)
        ) {
            flush();
            continue;
        }
        if (
            previous &&
            (sample.at <= previous.at ||
                sample.at - previous.at > maxGapSeconds ||
                (source && source(sample) !== source(previous)))
        )
            flush();
        current.push([
            last === first ? 100 : ((sample.at - first) / (last - first)) * 100,
            100 - Math.min(1, value / Math.max(1, maximum)) * 100,
        ]);
        previous = sample;
    }
    flush();
    return segments;
}

const STEPS = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];

/** The next round amount of memory above a reading. */
export function byteCeiling(value: number): number {
    if (!Number.isFinite(value) || value <= 0) return 0;
    const unit =
        1024 ** Math.max(0, Math.floor(Math.log(value) / Math.log(1024)));
    return (
        ([...STEPS, 1024].find((step) => step * unit >= value) || 1024) * unit
    );
}

/** The next round speed in Mbps above a reading, as bytes per second. An idle
 *  server keeps a 1 Mbps chart, so its background noise stays small. */
export function rateCeiling(bytesPerSecond: number): number {
    let megabits = 1;
    const wanted = Number.isFinite(bytesPerSecond)
        ? (bytesPerSecond * 8) / 1e6
        : 0;
    for (let unit = 1; megabits < wanted; unit *= 1000)
        megabits = unit * (STEPS.find((step) => step * unit >= wanted) ?? 1000);
    return (megabits * 1e6) / 8;
}

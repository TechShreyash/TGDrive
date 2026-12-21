import { Paper, UnstyledButton } from "@mantine/core";
import { useState, type ReactNode } from "react";
import SettingHelp from "../../shared/SettingHelp";
import { formatTimestamp } from "../../shared/types";
import type { ResourceSample } from "./performanceApi";

export type MetricKey =
    | "cpu_percent"
    | "memory_bytes"
    | "received_bytes_per_second"
    | "sent_bytes_per_second";

export type MetricSeries = {
    key: MetricKey;
    label: string;
    secondary?: boolean;
};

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

export function metricSegments(
    samples: ResourceSample[],
    key: MetricKey,
    maximum: number,
    scope?: "cpu_scope" | "network_interface",
    maxGapSeconds = 30,
): string[] {
    const first = samples[0]?.at || 0,
        last = samples.at(-1)?.at || first;
    const segments: string[] = [];
    let current: string[] = [],
        previous: ResourceSample | undefined;
    const flush = () => {
        if (current.length) segments.push(current.join(" "));
        current = [];
        previous = undefined;
    };
    for (const sample of samples) {
        const value = sample[key];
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
                (scope && sample[scope] !== previous[scope]))
        )
            flush();
        current.push(
            (last === first ? 1 : (sample.at - first) / (last - first)) * 600 +
                "," +
                (112 - Math.min(1, value / Math.max(1, maximum)) * 100),
        );
        previous = sample;
    }
    flush();
    return segments;
}

export function metricCeiling(value: number): number {
    if (!Number.isFinite(value) || value <= 0) return 0;
    const unit =
        1024 ** Math.max(0, Math.floor(Math.log(value) / Math.log(1024)));
    return (
        ([1, 2, 5, 10, 20, 50, 100, 200, 500, 1024].find(
            (step) => step * unit >= value,
        ) || 1024) * unit
    );
}

function metricTime(at: number) {
    return formatTimestamp(at);
}

export default function MetricChart({
    title,
    samples,
    series,
    maximum,
    format,
    scope,
    current,
    note,
    bucketSeconds = 3,
    historical = false,
    summary,
    headingHelp,
}: {
    title: string;
    samples: ResourceSample[];
    series: MetricSeries[];
    maximum: number;
    format: (value: number) => string;
    scope?: "cpu_scope" | "network_interface";
    current: string;
    note: string;
    bucketSeconds?: number;
    historical?: boolean;
    summary?: ReactNode;
    headingHelp?: ReactNode;
}) {
    const [selectedAt, setSelectedAt] = useState<number | null>(null);
    const [hoverAt, setHoverAt] = useState<number | null>(null);
    const inspectedAt = hoverAt ?? selectedAt;
    const found =
        inspectedAt === null
            ? -1
            : samples.findIndex((sample) => sample.at >= inspectedAt);
    const index = found < 0 ? samples.length - 1 : found;
    const selected = samples[index];
    const available = samples.some((sample) =>
        series.some(({ key }) => typeof sample[key] === "number"),
    );
    const quiet =
        available &&
        samples.every((sample) =>
            series.every(
                ({ key }) => sample[key] === null || sample[key] === 0,
            ),
        );
    const first = samples[0]?.at || 0,
        last = samples.at(-1)?.at || first;
    const x =
        selected && last > first
            ? ((selected.at - first) / (last - first)) * 600
            : 600;
    const sampleTimeAt = (clientX: number, plot: HTMLElement) => {
        const { left, width } = plot.getBoundingClientRect();
        const fraction = Math.max(0, Math.min(1, (clientX - left) / width));
        return nearestSampleAt(samples, first + fraction * (last - first));
    };
    const readingText =
        inspectedAt !== null &&
        selected &&
        series
            .map(
                ({ key, label }) =>
                    label +
                    " " +
                    (selected[key] == null
                        ? "no reading"
                        : format(selected[key])),
            )
            .join(", ");
    return (
        <Paper
            component="section"
            className={
                "performance-metric-chart" +
                (series.length > 1 ? " performance-network-chart" : "")
            }
            aria-label={title}
            data-metric={series[0]?.key}
        >
            <div className="performance-chart-heading">
                <div className="performance-metric-title">
                    <h3>{title}</h3>
                    {headingHelp ?? (
                        <SettingHelp label={title}>
                            <p>{note}</p>
                        </SettingHelp>
                    )}
                </div>
                {!historical && !summary && (
                    <strong title="Current reading">
                        {current}
                        <small className="performance-chart-now">Now</small>
                    </strong>
                )}
            </div>
            {summary}
            {(samples.length >= 2 || (historical && samples.length === 1)) &&
            available ? (
                <>
                    <div
                        className={
                            "performance-chart-plot" + (quiet ? " is-idle" : "")
                        }
                    >
                        <div
                            className="performance-chart-axis"
                            aria-hidden="true"
                        >
                            {maximum > 0 && (
                                <>
                                    <span>{format(maximum)}</span>
                                    <span>{format(maximum / 2)}</span>
                                </>
                            )}
                            <span>{format(0)}</span>
                        </div>
                        <svg
                            viewBox="0 0 600 130"
                            preserveAspectRatio="none"
                            role="img"
                            aria-label={title + " over time"}
                        >
                            <desc>
                                {note +
                                    " Missing readings and interruptions are left as gaps."}
                            </desc>
                            <path
                                d="M0 12H600 M0 62H600 M0 112H600"
                                className="performance-chart-grid"
                            />
                            {series.flatMap(({ key, secondary }) =>
                                metricSegments(
                                    samples,
                                    key,
                                    maximum,
                                    scope,
                                    Math.max(30, bucketSeconds * 1.5),
                                ).map((points, part) => {
                                    if (points.includes(" ")) {
                                        return (
                                            <polyline
                                                key={key + part}
                                                points={points}
                                                className={
                                                    secondary
                                                        ? "performance-plot-queued"
                                                        : "performance-plot-active"
                                                }
                                            />
                                        );
                                    }
                                    // A one-point segment has no visible stroke.
                                    const [cx, cy] = points.split(",");
                                    return (
                                        <circle
                                            key={key + part}
                                            cx={cx}
                                            cy={cy}
                                            r={2}
                                            className={
                                                secondary
                                                    ? "performance-chart-point-secondary"
                                                    : "performance-chart-point"
                                            }
                                        />
                                    );
                                }),
                            )}
                            {selected && inspectedAt !== null && (
                                <path
                                    d={"M" + x + " 8V116"}
                                    className="performance-chart-cursor"
                                />
                            )}
                        </svg>
                        <UnstyledButton
                            type="button"
                            className="performance-chart-inspect"
                            aria-label={"Inspect " + title + " samples"}
                            aria-description="Use Left and Right to move between readings, Home or End to jump, and Escape to clear."
                            onPointerMove={(event) => {
                                if (event.pointerType === "mouse")
                                    setHoverAt(
                                        sampleTimeAt(
                                            event.clientX,
                                            event.currentTarget,
                                        ),
                                    );
                            }}
                            onPointerLeave={() => setHoverAt(null)}
                            onBlur={() => setSelectedAt(null)}
                            onClick={(event) => {
                                event.currentTarget.focus({
                                    preventScroll: true,
                                });
                                const at =
                                    event.detail === 0
                                        ? last
                                        : sampleTimeAt(
                                              event.clientX,
                                              event.currentTarget,
                                          );
                                setSelectedAt(selectedAt === at ? null : at);
                                setHoverAt(null);
                            }}
                            onKeyDown={(event) => {
                                const key = event.key;
                                if (key === "Escape" && inspectedAt !== null) {
                                    event.stopPropagation();
                                    setSelectedAt(null);
                                    setHoverAt(null);
                                    return;
                                }
                                if (
                                    key !== "ArrowLeft" &&
                                    key !== "ArrowRight" &&
                                    key !== "Home" &&
                                    key !== "End"
                                )
                                    return;
                                event.preventDefault();
                                const next =
                                    key === "Home"
                                        ? 0
                                        : key === "End"
                                          ? samples.length - 1
                                          : Math.max(
                                                0,
                                                Math.min(
                                                    samples.length - 1,
                                                    index +
                                                        (key === "ArrowLeft"
                                                            ? -1
                                                            : 1),
                                                ),
                                            );
                                const target = samples[next];
                                if (target) {
                                    setSelectedAt(target.at);
                                    setHoverAt(null);
                                }
                            }}
                        />
                        <span className="sr-only" role="status">
                            {selectedAt !== null && hoverAt === null && selected
                                ? metricTime(selected.at) + ", " + readingText
                                : ""}
                        </span>
                        {selected && inspectedAt !== null && (
                            <div
                                className="performance-chart-tooltip"
                                aria-hidden="true"
                                data-side={x < 300 ? "end" : "start"}
                            >
                                <time>{metricTime(selected.at)}</time>
                                {scope && selected[scope] && (
                                    <span className="performance-chart-tooltip-scope">
                                        {scope === "cpu_scope"
                                            ? selected.cpu_scope === "cgroup"
                                                ? "Container reading"
                                                : "System reading"
                                            : "Interface " +
                                              selected.network_interface}
                                    </span>
                                )}
                                {series.map(({ key, label, secondary }) => (
                                    <div
                                        key={key}
                                        className="performance-chart-tooltip-row"
                                    >
                                        <span
                                            className={
                                                secondary
                                                    ? "chart-series-secondary"
                                                    : "chart-series-primary"
                                            }
                                        >
                                            {label}
                                        </span>
                                        <strong>
                                            {selected[key] == null
                                                ? "No reading"
                                                : format(selected[key])}
                                        </strong>
                                    </div>
                                ))}
                            </div>
                        )}
                    </div>
                    <div className="performance-chart-times">
                        <span>
                            {historical
                                ? metricTime(first)
                                : historyDuration(last - first) + " ago"}
                        </span>
                        <span>
                            {historical ? metricTime(last) : "Latest reading"}
                        </span>
                    </div>
                </>
            ) : (
                <p className="performance-chart-collecting">
                    {historical
                        ? "No recorded readings in this range."
                        : available
                          ? "Collecting the next reading…"
                          : "No history yet. Readings appear as the server samples activity."}
                </p>
            )}
            {quiet && (
                <p className="performance-chart-idle">
                    Idle during this observed window.
                </p>
            )}
        </Paper>
    );
}

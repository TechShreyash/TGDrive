import { UnstyledButton } from "@mantine/core";
import { useState, type CSSProperties } from "react";
import { dateFormat, formatTime } from "../../../shared/types";
import { historyDuration, lineSegments, nearestSampleAt } from "../chartData";
import "./kit.css";

export interface ChartSeries<T> {
    id: string;
    label: string;
    color: string;
    get: (sample: T) => number | null;
}

const path = (points: [number, number][]) =>
    points.map(([x, y]) => x.toFixed(3) + "," + y.toFixed(3)).join(" ");

const colored = (color: string) => ({ "--pf-color": color }) as CSSProperties;

/** Short labels along the time axis; the pointer shows the exact time. */
function axisTimes(first: number, last: number, historical: boolean): string[] {
    if (!historical) return [historyDuration(last - first) + " ago", "Now"];
    const format =
        last - first > 36 * 3600
            ? dateFormat("chart-day", { month: "short", day: "numeric" })
            : dateFormat("chart-time", { hour: "numeric", minute: "2-digit" });
    return [0, 0.25, 0.5, 0.75, 1].map((share) =>
        format.format(new Date((first + share * (last - first)) * 1000)),
    );
}

/** The outline of one reading over time, for a headline number. */
export function Sparkline<T extends { at: number }>({
    samples,
    get,
    maximum,
}: {
    samples: T[];
    get: (sample: T) => number | null;
    maximum: number;
}) {
    return (
        <svg
            className="pf-spark"
            viewBox="0 -4 100 108"
            preserveAspectRatio="none"
            aria-hidden="true"
        >
            {lineSegments(samples, get, maximum)
                .filter((points) => points.length > 1)
                .map((points) => (
                    <g key={points[0]![0]}>
                        <polygon
                            points={`${points[0]![0]},104 ${path(points)} ${points.at(-1)![0]},104`}
                            fill="currentColor"
                            opacity="0.13"
                        />
                        <polyline points={path(points)} />
                    </g>
                ))}
        </svg>
    );
}

/** Readings over time, with the values under the pointer or arrow keys. */
export function TimeChart<T extends { at: number }>({
    label,
    description,
    samples,
    series,
    maximum,
    format,
    source,
    bucketSeconds = 3,
    historical = false,
    empty,
}: {
    label: string;
    description: string;
    samples: T[];
    series: ChartSeries<T>[];
    maximum: number;
    format: (value: number) => string;
    /** Where a reading was taken; a change starts a new line. */
    source?: (sample: T) => unknown;
    bucketSeconds?: number;
    historical?: boolean;
    empty: string;
}) {
    const [selectedAt, setSelectedAt] = useState<number | null>(null);
    const [hoverAt, setHoverAt] = useState<number | null>(null);
    const inspectedAt = hoverAt ?? selectedAt;
    const found =
        inspectedAt === null
            ? -1
            : samples.findIndex((sample) => sample.at >= inspectedAt);
    const index = found < 0 ? samples.length - 1 : found;
    const selected = inspectedAt === null ? undefined : samples[index];
    const first = samples[0]?.at || 0,
        last = samples.at(-1)?.at || first;
    const available = samples.some((sample) =>
        series.some(({ get }) => get(sample) !== null),
    );
    if (!available || samples.length < (historical ? 1 : 2))
        return (
            <div className="pf-chart" role="group" aria-label={label}>
                <p className="pf-chart-empty">{empty}</p>
            </div>
        );
    const x =
        selected && last > first ? (selected.at - first) / (last - first) : 1;
    const timeAt = (clientX: number, plot: HTMLElement) => {
        const { left, width } = plot.getBoundingClientRect();
        const share = Math.max(0, Math.min(1, (clientX - left) / width));
        return nearestSampleAt(samples, first + share * (last - first));
    };
    const reading = (sample: T, get: ChartSeries<T>["get"]) => {
        const value = get(sample);
        return value === null ? "No reading" : format(value);
    };
    const lines = series.map((entry) => ({
        ...entry,
        segments: lineSegments(
            samples,
            entry.get,
            maximum,
            source,
            Math.max(30, bucketSeconds * 1.5),
        ),
    }));
    return (
        <div className="pf-chart" role="group" aria-label={label}>
            <div className="pf-chart-plot">
                {[0, 50, 100].map((share) => (
                    <div
                        key={share}
                        className="pf-chart-grid"
                        style={{ top: share + "%" }}
                        aria-hidden="true"
                    >
                        <span>{format(maximum * (1 - share / 100))}</span>
                    </div>
                ))}
                <svg
                    viewBox="0 0 100 100"
                    preserveAspectRatio="none"
                    role="img"
                    aria-label={label + " over time"}
                >
                    <desc>{description}</desc>
                    {lines.flatMap(({ id, color, segments }, position) =>
                        segments
                            .filter((points) => points.length > 1)
                            .map((points) => (
                                <g
                                    key={id + points[0]![0]}
                                    style={colored(color)}
                                    data-series={id}
                                >
                                    {/* Only the first series is filled, so two
                                        lines differ by more than their colour. */}
                                    {position === 0 && (
                                        <polygon
                                            className="pf-chart-area"
                                            points={`${points[0]![0]},100 ${path(points)} ${points.at(-1)![0]},100`}
                                        />
                                    )}
                                    <polyline
                                        className="pf-chart-line"
                                        points={path(points)}
                                    />
                                </g>
                            )),
                    )}
                </svg>
                {/* A reading alone between two gaps has no line. */}
                {lines.flatMap(({ id, color, segments }) =>
                    segments
                        .filter((points) => points.length === 1)
                        .map(([point]) => (
                            <span
                                key={id + point![0]}
                                className="pf-chart-single"
                                aria-hidden="true"
                                style={{
                                    ...colored(color),
                                    left: point![0] + "%",
                                    top: point![1] + "%",
                                }}
                            />
                        )),
                )}
                {selected && (
                    <>
                        <span
                            className="pf-chart-cursor"
                            style={{ left: x * 100 + "%" }}
                        />
                        {series.map(({ id, color, get }) => {
                            const value = get(selected);
                            return value === null ? null : (
                                <span
                                    key={id}
                                    className="pf-chart-mark"
                                    style={{
                                        ...colored(color),
                                        left: x * 100 + "%",
                                        top:
                                            (1 - Math.min(1, value / maximum)) *
                                                100 +
                                            "%",
                                    }}
                                />
                            );
                        })}
                        <div
                            className="pf-chart-tip"
                            aria-hidden="true"
                            style={
                                x < 0.5
                                    ? { left: `calc(${x * 100}% + 14px)` }
                                    : {
                                          right: `calc(${100 - x * 100}% + 14px)`,
                                      }
                            }
                        >
                            <span>{formatTime(selected.at)}</span>
                            {series.map(({ id, label: name, color, get }) => (
                                <div key={id}>
                                    <span
                                        className="pf-dot"
                                        style={colored(color)}
                                    />
                                    {name}
                                    <strong>{reading(selected, get)}</strong>
                                </div>
                            ))}
                        </div>
                    </>
                )}
                <UnstyledButton
                    type="button"
                    className="pf-chart-inspect"
                    aria-label={"Inspect " + label + " samples"}
                    aria-description="Use Left and Right to move between readings, Home or End to jump, and Escape to clear."
                    onPointerMove={(event) => {
                        if (event.pointerType === "mouse")
                            setHoverAt(
                                timeAt(event.clientX, event.currentTarget),
                            );
                    }}
                    onPointerLeave={() => setHoverAt(null)}
                    onBlur={() => setSelectedAt(null)}
                    onClick={(event) => {
                        event.currentTarget.focus({ preventScroll: true });
                        const at =
                            event.detail === 0
                                ? last
                                : timeAt(event.clientX, event.currentTarget);
                        setSelectedAt(selectedAt === at ? null : at);
                        setHoverAt(null);
                    }}
                    onKeyDown={(event) => {
                        const { key } = event;
                        if (key === "Escape" && inspectedAt !== null) {
                            event.stopPropagation();
                            setSelectedAt(null);
                            setHoverAt(null);
                            return;
                        }
                        const next = {
                            Home: 0,
                            End: samples.length - 1,
                            ArrowLeft: Math.max(0, index - 1),
                            ArrowRight: Math.min(samples.length - 1, index + 1),
                        }[key];
                        if (next === undefined) return;
                        event.preventDefault();
                        setSelectedAt(samples[next]!.at);
                        setHoverAt(null);
                    }}
                />
                <span className="sr-only" role="status">
                    {selectedAt !== null && hoverAt === null && selected
                        ? [
                              formatTime(selected.at),
                              ...series.map(
                                  ({ label: name, get }) =>
                                      name + " " + reading(selected, get),
                              ),
                          ].join(", ")
                        : ""}
                </span>
            </div>
            <div className="pf-chart-times" aria-hidden="true">
                {axisTimes(first, last, historical).map((time, position) => (
                    <span key={position}>{time}</span>
                ))}
            </div>
        </div>
    );
}

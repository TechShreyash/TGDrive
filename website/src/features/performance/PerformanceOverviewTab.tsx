import { TabsPanel } from "@ui-sdk/react/tabs";
import { useCallback, useState } from "react";
import { errorMessage } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import { formatTimestamp, getTimezone } from "../../shared/types";
import { usePolledResource } from "../../shared/usePolledResource";
import MetricChart, {
    historyDuration,
    metricCeiling,
    samplesInWindow,
} from "./MetricChart";
import PerformanceOverview, {
    NetworkMeasurementHelp,
    NetworkReadings,
} from "./PerformanceOverview";
import SpeedCheck from "./SpeedCheck";
import {
    performanceApi,
    resourceBytes as formatBytes,
    type PerformanceHistory,
    type PerformanceSnapshot,
} from "./performanceApi";
import { customHistoryBounds, megabits } from "./performanceReadings";

const HISTORY_WINDOW_KEY = "tgdrive-performance-range";
const HISTORY_POLL_MS = 60000;
type HistoryRange = "live" | "hour" | "day" | "week" | "month" | "custom";
const HISTORY_RANGES = {
    live: 300,
    hour: 3600,
    day: 86400,
    week: 7 * 86400,
    month: 30 * 86400,
    custom: 31 * 86400,
};

function savedHistoryRange(): HistoryRange {
    try {
        const value = window.localStorage.getItem(HISTORY_WINDOW_KEY);
        if (value && ["live", "hour", "day", "week", "month"].includes(value))
            return value as HistoryRange;
    } catch {
        /* Browser storage can be unavailable. */
    }
    return "live";
}

export default function PerformanceOverviewTab({
    snapshot,
    current,
    snapshotCurrent,
    active,
    demoMode,
    resourcesCurrent,
    diagnosisCurrent,
    drive,
    onAccounts,
    onResources,
}: {
    snapshot?: PerformanceSnapshot;
    current: boolean;
    snapshotCurrent: boolean;
    /** Whether this tab is selected. Its charts are not refreshed otherwise. */
    active: boolean;
    /** Visitors of a public demo cannot run the speed check. */
    demoMode: boolean;
    resourcesCurrent: boolean;
    diagnosisCurrent: boolean;
    drive?: PerformanceSnapshot["drive"];
    onAccounts: () => void;
    onResources: () => void;
}) {
    const [range, setRange] = useState<HistoryRange>(savedHistoryRange);
    const [customStart, setCustomStart] = useState(() =>
        new Date(Date.now() - 86400000).toISOString().slice(0, 16),
    );
    const [customEnd, setCustomEnd] = useState(() =>
        new Date().toISOString().slice(0, 16),
    );
    const [customBounds, setCustomBounds] = useState<{
        start: number;
        end: number;
    } | null>(null);
    const [customError, setCustomError] = useState("");
    const [recorded, setRecorded] = useState<PerformanceHistory | null>(null);
    const [historyLoading, setHistoryLoading] = useState(false);
    const [historyError, setHistoryError] = useState("");
    const [loadedRange, setLoadedRange] = useState("");
    const rangeKey = range === "custom" ? JSON.stringify(customBounds) : range;
    const historical = range !== "live";

    const loadHistory = useCallback(
        async (signal: AbortSignal) => {
            const bounds = range === "custom" ? customBounds : null;
            if (range === "custom" && !bounds) return false;
            setHistoryLoading(true);
            const end = bounds ? bounds.end : Math.floor(Date.now() / 1000);
            const start = bounds ? bounds.start : end - HISTORY_RANGES[range];
            try {
                const data = await performanceApi.history(start, end, signal);
                if (signal.aborted) return false;
                setRecorded(data);
                setLoadedRange(rangeKey);
                setHistoryError("");
                return true;
            } catch (cause) {
                if (!signal.aborted) setHistoryError(errorMessage(cause));
                return false;
            } finally {
                if (!signal.aborted) setHistoryLoading(false);
            }
        },
        [range, customBounds, rangeKey],
    );
    usePolledResource(
        loadHistory,
        range === "custom" ? null : HISTORY_POLL_MS,
        active && (range !== "custom" || customBounds !== null),
        undefined,
        { backoffMs: 5000 },
    );

    const memory = resourcesCurrent ? snapshot?.server.memory : undefined;
    const resourceSummary = resourcesCurrent
        ? snapshot?.resource_summary
        : undefined;
    const memoryUsed =
        resourceSummary?.memory.used_bytes ?? memory?.cgroup_current ?? NaN;
    const network = snapshot?.server.network;
    const cpu = snapshot?.server.cpu;
    const resourceHistory = historical
        ? range === "custom" && !customBounds
            ? []
            : recorded?.samples || []
        : samplesInWindow(snapshot?.server.history || [], 300);
    const networkCeiling = metricCeiling(
        Math.max(
            0,
            ...resourceHistory.flatMap((sample) => [
                sample.received_bytes_per_second || 0,
                sample.sent_bytes_per_second || 0,
            ]),
        ),
    );
    const memoryLimit =
        resourceSummary?.memory.scope === "host"
            ? (resourceSummary.memory.environment_total_bytes ??
              memory?.MemTotal ??
              0)
            : resourceSummary?.memory.scope === "cgroup"
              ? (resourceSummary.memory.cgroup_limit_bytes ?? 0)
              : 0;
    const memoryCeiling =
        memoryLimit > 0
            ? Math.max(
                  memoryLimit,
                  ...resourceHistory.map(
                      (sample) => sample.memory_limit_bytes || 0,
                  ),
                  ...resourceHistory.map((sample) => sample.memory_bytes || 0),
              )
            : metricCeiling(
                  Math.max(
                      0,
                      ...resourceHistory.map(
                          (sample) => sample.memory_bytes || 0,
                      ),
                  ),
              );
    const networkRate = (value: number | null | undefined) => megabits(value);

    return (
        <TabsPanel value="server" keepMounted>
            {snapshot && (
                <PerformanceOverview
                    snapshot={snapshot}
                    current={snapshotCurrent}
                    diagnosisCurrent={diagnosisCurrent}
                    onAccounts={onAccounts}
                    onResources={onResources}
                />
            )}
            <section
                className="performance-drive-summary"
                aria-labelledby="drive-library-heading"
            >
                <div className="performance-drive-heading">
                    <h3 id="drive-library-heading">TGDrive library</h3>
                </div>
                {drive &&
                Number.isFinite(drive.files) &&
                Number.isFinite(drive.folders) &&
                Number.isFinite(drive.total_bytes) ? (
                    <dl>
                        <div>
                            <dt>Stored in Telegram</dt>
                            <dd>{formatBytes(drive.total_bytes)}</dd>
                        </div>
                        <div>
                            <dt>Files</dt>
                            <dd>{drive.files.toLocaleString()}</dd>
                        </div>
                        <div>
                            <dt>Folders</dt>
                            <dd>{drive.folders.toLocaleString()}</dd>
                        </div>
                        {typeof drive.trashed_files === "number" &&
                            Number.isFinite(drive.trashed_files) && (
                                <div className="performance-library-trash">
                                    <dt>Files in Trash</dt>
                                    <dd>
                                        {drive.trashed_files
                                            ? drive.trashed_files.toLocaleString()
                                            : "Empty"}
                                    </dd>
                                    {drive.trashed_files > 0 &&
                                        typeof drive.trashed_bytes ===
                                            "number" &&
                                        Number.isFinite(
                                            drive.trashed_bytes,
                                        ) && (
                                            <dd>
                                                {formatBytes(
                                                    drive.trashed_bytes,
                                                )}
                                            </dd>
                                        )}
                                    {drive.trashed_files > 0 && (
                                        <dd>
                                            <a
                                                className="inline-link"
                                                href="/?path=%2Ftrash"
                                            >
                                                Open Trash
                                            </a>
                                        </dd>
                                    )}
                                </div>
                            )}
                    </dl>
                ) : (
                    <p className="settings-help">
                        Library figures unavailable.
                    </p>
                )}
            </section>
            <div className="performance-history-panel">
                <div className="performance-measurements-heading">
                    <div className="performance-history-title">
                        <h3>History</h3>
                        <p
                            className="performance-history-availability"
                            data-complete-live={
                                (!historical && resourceHistory.length > 1) ||
                                undefined
                            }
                        >
                            {historical
                                ? recorded && loadedRange === rangeKey
                                    ? `Recorded averages · ${historyDuration(recorded.bucket_seconds)} per interval. Network rate labels stay live. ${recorded.samples.some((sample) => sample.cpu_percent !== null || sample.memory_bytes !== null || sample.received_bytes_per_second !== null || sample.sent_bytes_per_second !== null) ? `History begins ${formatTimestamp(recorded.earliest_at)}.` : "No readings were recorded for this range."}`
                                    : range === "custom" && !customBounds
                                      ? "Choose dates and apply a range to inspect recorded history."
                                      : "Selected range has not loaded yet."
                                : resourceHistory.length > 1 &&
                                    resourceHistory[0] &&
                                    resourceHistory[resourceHistory.length - 1]
                                  ? `${historyDuration(
                                        (resourceHistory[
                                            resourceHistory.length - 1
                                        ]?.at ?? 0) - resourceHistory[0].at,
                                    )} of live readings`
                                  : "Collecting live history; earlier readings are not available yet."}
                        </p>
                    </div>
                    <div className="performance-history-controls">
                        <label>
                            Time range
                            <select
                                aria-label="Time range"
                                value={range}
                                onChange={(event) => {
                                    const value = event.target
                                        .value as HistoryRange;
                                    setRange(value);
                                    setHistoryError("");
                                    setCustomError("");
                                    try {
                                        if (value !== "custom")
                                            window.localStorage.setItem(
                                                HISTORY_WINDOW_KEY,
                                                value,
                                            );
                                    } catch {
                                        /* Keep working without storage. */
                                    }
                                }}
                            >
                                <option value="live">Live (5 min)</option>
                                <option value="hour">Last hour</option>
                                <option value="day">Last 24 hours</option>
                                <option value="week">Last 7 days</option>
                                <option value="month">
                                    Last month (30 days)
                                </option>
                                <option value="custom">Custom range</option>
                            </select>
                        </label>
                    </div>
                </div>
                {range === "custom" && (
                    <form
                        className="performance-custom-range"
                        onSubmit={(event) => {
                            event.preventDefault();
                            try {
                                setCustomBounds(
                                    customHistoryBounds(customStart, customEnd),
                                );
                                setHistoryError("");
                                setCustomError("");
                            } catch (cause) {
                                setCustomError(errorMessage(cause));
                            }
                        }}
                    >
                        <label>
                            Start (UTC)
                            <input
                                type="datetime-local"
                                required
                                value={customStart}
                                onChange={(event) =>
                                    setCustomStart(event.target.value)
                                }
                            />
                        </label>
                        <label>
                            End (UTC)
                            <input
                                type="datetime-local"
                                required
                                value={customEnd}
                                onChange={(event) =>
                                    setCustomEnd(event.target.value)
                                }
                            />
                        </label>
                        <button className="secondary-button" type="submit">
                            Apply Range
                        </button>
                        <p className="settings-help">
                            Enter UTC times. Chart timestamps use{" "}
                            {getTimezone()}. Up to 31 days; gaps mean no
                            readings were recorded.
                        </p>
                        {customBounds && (
                            <p className="settings-help">
                                Applied: {formatTimestamp(customBounds.start)} –{" "}
                                {formatTimestamp(customBounds.end)} (
                                {getTimezone()})
                            </p>
                        )}
                        <ErrorNotice message={customError} />
                    </form>
                )}
                {historyLoading && historical && loadedRange !== rangeKey && (
                    <p className="performance-history-status" role="status">
                        <Spinner /> Loading selected history…
                        {recorded && loadedRange !== rangeKey
                            ? " Previous range remains visible until it is ready."
                            : ""}
                    </p>
                )}
                {historyError && (
                    <div className="performance-history-error">
                        <ErrorNotice
                            message={
                                (historical && recorded
                                    ? "Showing previously loaded history. "
                                    : "") +
                                historyError +
                                (range === "custom"
                                    ? ""
                                    : " Retrying automatically.")
                            }
                        />
                    </div>
                )}
                <MetricChart
                    key={rangeKey}
                    historical={historical}
                    bucketSeconds={
                        historical ? recorded?.bucket_seconds || 60 : 3
                    }
                    title="Server network"
                    headingHelp={<NetworkMeasurementHelp />}
                    summary={
                        <NetworkReadings
                            snapshot={snapshot}
                            current={current}
                        />
                    }
                    samples={resourceHistory}
                    series={[
                        {
                            key: "sent_bytes_per_second",
                            label: "Upload from server",
                        },
                        {
                            key: "received_bytes_per_second",
                            label: "Download to server",
                            secondary: true,
                        },
                    ]}
                    maximum={networkCeiling}
                    format={networkRate}
                    scope="network_interface"
                    current=""
                    note={
                        "All traffic on the reported network interface; not Telegram alone" +
                        (network?.interface ? " on " + network.interface : "") +
                        "."
                    }
                />
                <div className="performance-resource-charts">
                    <MetricChart
                        key={"cpu-" + rangeKey}
                        historical={historical}
                        bucketSeconds={
                            historical ? recorded?.bucket_seconds || 60 : 3
                        }
                        title={
                            cpu?.scope === "host"
                                ? "System CPU"
                                : cpu?.scope === "cgroup"
                                  ? "Container CPU"
                                  : "CPU"
                        }
                        samples={resourceHistory}
                        series={[{ key: "cpu_percent", label: "Usage" }]}
                        maximum={100}
                        format={(value) => value.toFixed(1) + "%"}
                        scope="cpu_scope"
                        current={
                            !current
                                ? "Unavailable"
                                : typeof cpu?.percent === "number"
                                  ? cpu.percent.toFixed(1) + "%"
                                  : "Measuring…"
                        }
                        note={
                            resourceSummary?.cpu.capacity_cores
                                ? "Assigned CPU capacity (" +
                                  resourceSummary.cpu.scope +
                                  "): " +
                                  resourceSummary.cpu.capacity_cores.toLocaleString() +
                                  " CPU equivalents."
                                : "Measured CPU utilization; missing readings remain gaps."
                        }
                    />
                    <MetricChart
                        key={"ram-" + rangeKey}
                        historical={historical}
                        bucketSeconds={
                            historical ? recorded?.bucket_seconds || 60 : 3
                        }
                        title={
                            resourceSummary?.memory.scope === "host"
                                ? "Visible system RAM"
                                : resourceSummary?.memory.scope === "cgroup" ||
                                    memory?.cgroup_current != null
                                  ? "Container RAM"
                                  : "Server memory"
                        }
                        samples={resourceHistory}
                        series={[
                            {
                                key: "memory_bytes",
                                label: "In use",
                            },
                        ]}
                        maximum={memoryCeiling}
                        format={formatBytes}
                        current={
                            Number.isFinite(memoryUsed)
                                ? formatBytes(memoryUsed) +
                                  (memoryLimit
                                      ? " / " + formatBytes(memoryLimit)
                                      : " in use")
                                : "Unavailable"
                        }
                        note={
                            resourceSummary?.memory.scope === "host"
                                ? "Visible operating system or VM memory total: " +
                                  formatBytes(memoryLimit) +
                                  ". This is not a container hard limit."
                                : memoryLimit
                                  ? "Current container limit: " +
                                    formatBytes(memoryLimit) +
                                    ". Includes all processes in this container."
                                  : "No finite visible container limit established. Available system memory is shown separately; the graph scales to observed usage."
                        }
                    />
                </div>
            </div>
            {recorded && (
                <section
                    className="performance-all-time"
                    aria-labelledby="all-time-heading"
                >
                    <h3 id="all-time-heading">All-time totals</h3>
                    <p className="settings-help">
                        {recorded.tracked_since
                            ? `Since ${formatTimestamp(recorded.tracked_since)}.`
                            : "Tracking has just started."}{" "}
                        Totals survive restart and are independent of the time
                        range.
                    </p>
                    <table className="performance-totals-table">
                        <thead>
                            <tr>
                                <th scope="col">Traffic source</th>
                                <th scope="col">Received by server</th>
                                <th scope="col">Sent by server</th>
                            </tr>
                        </thead>
                        <tbody>
                            {(
                                [
                                    [
                                        "Server network",
                                        recorded.totals.network_received_bytes,
                                        recorded.totals.network_sent_bytes,
                                    ],
                                    [
                                        "TGDrive files",
                                        recorded.totals.http_upload_bytes,
                                        recorded.totals.http_download_bytes,
                                    ],
                                    [
                                        "Telegram",
                                        recorded.totals.telegram_download_bytes,
                                        recorded.totals.telegram_upload_bytes,
                                    ],
                                ] as const
                            ).map(([label, received, sent]) => (
                                <tr key={label}>
                                    <th scope="row">{label}</th>
                                    <td>
                                        {typeof received === "number"
                                            ? formatBytes(received)
                                            : "Not available"}
                                    </td>
                                    <td>
                                        {typeof sent === "number"
                                            ? formatBytes(sent)
                                            : "Not available"}
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                    <p className="settings-help">
                        Network includes Telegram, URL imports and device
                        traffic. The rows overlap; do not add them together.
                        Totals start when tracking begins.
                    </p>
                </section>
            )}
            {!demoMode && <SpeedCheck active={active} />}
        </TabsPanel>
    );
}

import { Button } from "@mantine/core";
import { TabsPanel } from "@ui-sdk/react/tabs";
import {
    ArrowDownToLine,
    ArrowUpFromLine,
    ChartLine,
    Cpu,
    HardDrive,
    MemoryStick,
    Repeat,
    Server,
} from "lucide-react";
import { useCallback, useState, useSyncExternalStore } from "react";
import { errorMessage } from "../../shared/api";
import { ErrorNotice, Spinner } from "../../shared/components";
import SettingHelp from "../../shared/SettingHelp";
import { formatDate, formatTimestamp, getTimezone } from "../../shared/types";
import { usePolledResource } from "../../shared/usePolledResource";
import { isTransferActive, transfers } from "../transfers/transfers";
import { byteCeiling, rateCeiling, samplesInWindow } from "./chartData";
import { diskReading } from "./diskReading";
import {
    Card,
    COLORS,
    Facts,
    Key,
    Meter,
    Pill,
    Segments,
    StatusBanner,
    Tile,
    Value,
} from "./kit/Kit";
import { Sparkline, TimeChart, type ChartSeries } from "./kit/TimeChart";
import { overviewStatus } from "./overviewStatus";
import {
    performanceApi,
    resourceBytes as formatBytes,
    type PerformanceHistory,
    type PerformanceSnapshot,
    type ResourceSample,
} from "./performanceApi";
import {
    customHistoryBounds,
    measuredNumber,
    megabits,
} from "./performanceReadings";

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
const RANGES: { value: HistoryRange; label: string; name: string }[] = [
    { value: "live", label: "Live", name: "Live, 5 minutes" },
    { value: "hour", label: "1h", name: "Last hour" },
    { value: "day", label: "24h", name: "Last 24 hours" },
    { value: "week", label: "7d", name: "Last 7 days" },
    { value: "month", label: "30d", name: "Last 30 days" },
    { value: "custom", label: "Custom", name: "Custom range" },
];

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

type Metric = "network" | "cpu" | "memory";
type Series = ChartSeries<ResourceSample>;
const SENT: Series = {
    id: "sent",
    label: "Sent",
    color: COLORS.sent,
    get: (sample) => sample.sent_bytes_per_second,
};
const RECEIVED: Series = {
    id: "received",
    label: "Received",
    color: COLORS.received,
    get: (sample) => sample.received_bytes_per_second,
};
const CPU: Series = {
    id: "cpu",
    label: "CPU",
    color: COLORS.cpu,
    get: (sample) => sample.cpu_percent,
};
const MEMORY: Series = {
    id: "memory",
    label: "Memory",
    color: COLORS.memory,
    get: (sample) => sample.memory_bytes,
};

const percent = (value: number) =>
    value.toLocaleString(undefined, {
        maximumFractionDigits: value < 10 ? 1 : 0,
    }) + "%";
/** "12.5 Mbps" as the number and its unit. */
const split = (text: string): [string, string] => {
    const at = text.lastIndexOf(" ");
    return [text.slice(0, at), text.slice(at + 1)];
};
const largest = (samples: ResourceSample[], ...series: Series[]) =>
    Math.max(
        0,
        ...samples.flatMap((sample) =>
            series.map(({ get }) => get(sample) ?? 0),
        ),
    );

export default function PerformanceOverviewTab({
    snapshot,
    current,
    snapshotCurrent,
    active,
    resourcesCurrent,
    diagnosisCurrent,
    drive,
    onAccounts,
    onServer,
}: {
    snapshot?: PerformanceSnapshot;
    current: boolean;
    snapshotCurrent: boolean;
    /** Whether this tab is selected. Its charts are not refreshed otherwise. */
    active: boolean;
    resourcesCurrent: boolean;
    diagnosisCurrent: boolean;
    drive?: PerformanceSnapshot["drive"];
    onAccounts: () => void;
    onServer: () => void;
}) {
    const [metric, setMetric] = useState<Metric>("network");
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

    const items = useSyncExternalStore(transfers.subscribe, transfers.snapshot);
    const currentItems = items.filter((item) => !item.historyOnly);
    // An upload also waits after this browser has sent it, for its turn to Telegram.
    const isWaiting = (item: (typeof items)[number]) =>
        item.state === "queued" ||
        (item.state !== "error" && item.serverStatus === "queued");
    const counts = {
        active: currentItems.filter(
            (item) =>
                isTransferActive(item) &&
                !isWaiting(item) &&
                item.state !== "awaiting_file",
        ).length,
        queued: currentItems.filter(isWaiting).length,
        attention: currentItems.filter(
            (item) => item.state === "error" || item.state === "awaiting_file",
        ).length,
    };

    const server = snapshot?.server;
    const summary = resourcesCurrent ? snapshot?.resource_summary : undefined;
    const network =
        current && server?.network?.available ? server.network : null;
    const sent = measuredNumber(network?.sent_bytes_per_second);
    const received = measuredNumber(network?.received_bytes_per_second);
    const cpu = current ? measuredNumber(server?.cpu?.percent) : null;
    const memory = resourcesCurrent
        ? measuredNumber(
              summary?.memory.used_bytes ?? server?.memory.cgroup_current,
          )
        : null;
    const memoryLimit =
        measuredNumber(
            summary?.memory.scope === "cgroup"
                ? summary.memory.cgroup_limit_bytes
                : summary?.memory.scope === "host"
                  ? (summary.memory.environment_total_bytes ??
                    server?.memory.MemTotal)
                  : null,
        ) ?? 0;
    const cores = summary?.cpu.capacity_cores;

    const live = samplesInWindow(server?.history || [], HISTORY_RANGES.live);
    const samples = historical
        ? range === "custom" && !customBounds
            ? []
            : recorded?.samples || []
        : live;
    const memoryCeiling = (from: ResourceSample[]) =>
        memoryLimit
            ? Math.max(memoryLimit, largest(from, MEMORY))
            : byteCeiling(largest(from, MEMORY));
    const choose = (value: Metric) => ({
        selected: metric === value,
        onSelect: () => setMetric(value),
    });
    const spark = (series: Series, maximum: number) => (
        <Sparkline samples={live} get={series.get} maximum={maximum} />
    );
    const rate = (value: number | null) =>
        value === null ? [null, ""] : split(megabits(value));

    const chart = {
        network: {
            title: "Network",
            series: [SENT, RECEIVED],
            maximum: rateCeiling(largest(samples, SENT, RECEIVED)),
            format: (value: number) => megabits(value),
            source: (sample: ResourceSample) => sample.network_interface,
            help: "All traffic of this server, with Telegram, your devices and imports together. Mbps means millions of bits per second.",
        },
        cpu: {
            title: "CPU",
            series: [CPU],
            maximum: 100,
            format: percent,
            source: (sample: ResourceSample) => sample.cpu_scope,
            help:
                server?.cpu?.scope === "host"
                    ? "How busy the processors of the whole system are."
                    : "How much of the processor time TGDrive's container may use it is using.",
        },
        memory: {
            title: "Memory",
            series: [MEMORY],
            maximum: memoryCeiling(samples) || 1,
            format: formatBytes,
            source: undefined,
            help: !memoryLimit
                ? "Memory in use. This server names no limit, so the chart follows the readings."
                : summary?.memory.scope === "host"
                  ? "Memory in use on the whole system. TGDrive's container has no limit of its own."
                  : "Memory in use by TGDrive's container, up to its limit.",
        },
    }[metric];

    const disk = diskReading(snapshot, resourcesCurrent);
    const cacheBytes =
        snapshotCurrent && snapshot?.cache.disk.available
            ? snapshot.cache.disk.bytes
            : 0;
    const inventory =
        drive &&
        Number.isFinite(drive.files) &&
        Number.isFinite(drive.folders) &&
        Number.isFinite(drive.total_bytes)
            ? drive
            : null;
    const [sentValue, sentUnit] = rate(sent);
    const [receivedValue, receivedUnit] = rate(received);

    return (
        <TabsPanel value="overview" keepMounted>
            {snapshot && (
                <div className="pf-stack">
                    <StatusBanner
                        label="What is going on"
                        items={overviewStatus({
                            snapshot,
                            transfers: counts,
                            current,
                            resourcesCurrent,
                            diagnosisCurrent,
                            onAccounts,
                            onServer,
                        })}
                    />
                    <div
                        className="pf-tiles"
                        role="group"
                        aria-label="Readings, choose one for the chart"
                    >
                        <Tile
                            label="Sent by server"
                            icon={ArrowUpFromLine}
                            color={COLORS.sent}
                            value={sentValue ?? null}
                            unit={sentUnit ?? ""}
                            {...choose("network")}
                        >
                            {spark(SENT, rateCeiling(largest(live, SENT)))}
                        </Tile>
                        <Tile
                            label="Received by server"
                            icon={ArrowDownToLine}
                            color={COLORS.received}
                            value={receivedValue ?? null}
                            unit={receivedUnit ?? ""}
                            {...choose("network")}
                        >
                            {spark(
                                RECEIVED,
                                rateCeiling(largest(live, RECEIVED)),
                            )}
                        </Tile>
                        <Tile
                            label="CPU"
                            icon={Cpu}
                            color={COLORS.cpu}
                            value={cpu === null ? null : percent(cpu)}
                            unit={
                                cores
                                    ? "of " +
                                      cores.toLocaleString() +
                                      (cores === 1 ? " core" : " cores")
                                    : undefined
                            }
                            {...choose("cpu")}
                        >
                            {spark(CPU, 100)}
                        </Tile>
                        <Tile
                            label="Memory"
                            icon={MemoryStick}
                            color={COLORS.memory}
                            value={memory === null ? null : formatBytes(memory)}
                            unit={
                                memoryLimit
                                    ? "of " + formatBytes(memoryLimit)
                                    : undefined
                            }
                            {...choose("memory")}
                        >
                            {spark(MEMORY, memoryCeiling(live) || 1)}
                        </Tile>
                    </div>
                </div>
            )}
            {/* History has its own request, so it stays when live readings fail. */}
            <div className="pf-stack">
                <Card
                    title={chart.title}
                    icon={ChartLine}
                    className="pf-history"
                    aside={
                        <>
                            <SettingHelp label={chart.title}>
                                <p>{chart.help}</p>
                                <p>
                                    A gap means that nothing was measured at
                                    that time.
                                </p>
                            </SettingHelp>
                            <Segments
                                label="Time range"
                                value={range}
                                options={RANGES}
                                onChange={(value) => {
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
                            />
                        </>
                    }
                >
                    {range === "custom" && (
                        <form
                            className="pf-range"
                            onSubmit={(event) => {
                                event.preventDefault();
                                try {
                                    setCustomBounds(
                                        customHistoryBounds(
                                            customStart,
                                            customEnd,
                                        ),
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
                            <Button type="submit" variant="default">
                                Show Range
                            </Button>
                            <p className="pf-note">
                                {customBounds
                                    ? `Showing ${formatTimestamp(customBounds.start)} to ${formatTimestamp(customBounds.end)}.`
                                    : `Up to 31 days. The chart uses ${getTimezone()} time.`}
                            </p>
                            <ErrorNotice message={customError} />
                        </form>
                    )}
                    {chart.series.length > 1 && (
                        <Key
                            items={chart.series.map(({ label, color }) => ({
                                label,
                                color,
                            }))}
                        />
                    )}
                    <TimeChart
                        key={rangeKey + metric}
                        label={chart.title}
                        description={
                            chart.help + " Missing readings are left as gaps."
                        }
                        samples={samples}
                        series={chart.series}
                        maximum={chart.maximum}
                        format={chart.format}
                        source={chart.source}
                        historical={historical}
                        bucketSeconds={
                            historical ? recorded?.bucket_seconds || 60 : 3
                        }
                        empty={
                            !historical
                                ? "The first readings appear in a few seconds."
                                : range === "custom" && !customBounds
                                  ? "Choose a start and an end, then show the range."
                                  : loadedRange === rangeKey
                                    ? "Nothing was recorded at this time."
                                    : "Loading…"
                        }
                    />
                    {historical &&
                        historyLoading &&
                        loadedRange !== rangeKey && (
                            <p className="pf-note" role="status">
                                <Spinner /> Loading this range…
                            </p>
                        )}
                    {historyError && (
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
                    )}
                </Card>
                <div className="pf-grid">
                    {snapshot && (
                        <Card title="Your drive" icon={HardDrive} span={4}>
                            {inventory ? (
                                <>
                                    <Value
                                        value={
                                            split(
                                                formatBytes(
                                                    inventory.total_bytes,
                                                ),
                                            )[0]
                                        }
                                        unit={
                                            split(
                                                formatBytes(
                                                    inventory.total_bytes,
                                                ),
                                            )[1] + " in Telegram"
                                        }
                                    />
                                    <Facts
                                        facts={[
                                            {
                                                label: "Files",
                                                value: inventory.files.toLocaleString(),
                                            },
                                            {
                                                label: "Folders",
                                                value: inventory.folders.toLocaleString(),
                                            },
                                            ...(inventory.trashed_files
                                                ? [
                                                      {
                                                          label: "In Trash",
                                                          value: inventory.trashed_files.toLocaleString(),
                                                          detail:
                                                              typeof inventory.trashed_bytes ===
                                                              "number"
                                                                  ? formatBytes(
                                                                        inventory.trashed_bytes,
                                                                    )
                                                                  : null,
                                                      },
                                                  ]
                                                : []),
                                        ]}
                                    />
                                    {!!inventory.trashed_files && (
                                        <a
                                            className="pf-link"
                                            href="/?path=%2Ftrash"
                                        >
                                            Open Trash
                                        </a>
                                    )}
                                </>
                            ) : (
                                <p className="pf-note">
                                    Counting your files. This appears by itself.
                                </p>
                            )}
                        </Card>
                    )}
                    {snapshot && (
                        <Card title="Server disk" icon={Server} span={3}>
                            {disk.free === null ? (
                                <p className="pf-note">
                                    {disk.checkFailed
                                        ? "The disk check gave no answer. TGDrive keeps trying."
                                        : "Waiting for a disk reading."}
                                </p>
                            ) : (
                                <>
                                    <Value
                                        value={split(formatBytes(disk.free))[0]}
                                        unit={
                                            split(formatBytes(disk.free))[1] +
                                            " free"
                                        }
                                    />
                                    {disk.total !== null && (
                                        <>
                                            <Meter
                                                label="Used disk space"
                                                total={disk.total}
                                                parts={[
                                                    {
                                                        label: "TGDrive cache",
                                                        value: cacheBytes,
                                                        color: COLORS.sent,
                                                    },
                                                    {
                                                        label: "Other files",
                                                        value: Math.max(
                                                            0,
                                                            disk.total -
                                                                disk.free -
                                                                cacheBytes,
                                                        ),
                                                        color: "var(--icon)",
                                                    },
                                                ]}
                                            />
                                            <Key
                                                items={[
                                                    {
                                                        label: "TGDrive cache",
                                                        value: formatBytes(
                                                            cacheBytes,
                                                        ),
                                                        color: COLORS.sent,
                                                    },
                                                    {
                                                        label: "Other files",
                                                        value: formatBytes(
                                                            Math.max(
                                                                0,
                                                                disk.total -
                                                                    disk.free -
                                                                    cacheBytes,
                                                            ),
                                                        ),
                                                        color: "var(--icon)",
                                                    },
                                                ]}
                                            />
                                        </>
                                    )}
                                </>
                            )}
                        </Card>
                    )}
                    {recorded && <TrafficTotals recorded={recorded} />}
                </div>
            </div>
        </TabsPanel>
    );
}

/** Everything moved since the first start, as bars on one scale. */
function TrafficTotals({ recorded }: { recorded: PerformanceHistory }) {
    const { totals } = recorded;
    const rows = [
        {
            label: "Telegram",
            sent: totals.telegram_upload_bytes,
            received: totals.telegram_download_bytes,
        },
        {
            label: "Your devices",
            sent: totals.http_download_bytes,
            received: totals.http_upload_bytes,
        },
        {
            label: "Whole server",
            sent: totals.network_sent_bytes,
            received: totals.network_received_bytes,
        },
    ];
    const most = Math.max(
        1,
        ...rows.flatMap((row) => [row.sent ?? 0, row.received ?? 0]),
    );
    const bar = (label: string, value: number, color: string) => (
        <Meter label={label} total={most} parts={[{ label, value, color }]} />
    );
    return (
        <Card
            title="Total traffic"
            icon={Repeat}
            span={5}
            wide
            aside={
                <>
                    {recorded.tracked_since && (
                        <Pill tone="quiet">
                            {"Since " + formatDate(recorded.tracked_since)}
                        </Pill>
                    )}
                    <SettingHelp label="Total traffic">
                        <p>
                            The whole server includes Telegram, your devices and
                            imports, so do not add the rows together. A restart
                            does not reset these numbers.
                        </p>
                    </SettingHelp>
                </>
            }
        >
            <div className="pf-totals">
                {rows.map(({ label, sent, received }) => (
                    <div key={label} role="group" aria-label={label}>
                        <strong>{label}</strong>
                        <div>
                            {(
                                [
                                    ["Sent", sent, COLORS.sent],
                                    ["Received", received, COLORS.received],
                                ] as const
                            ).map(([name, value, color]) => (
                                <div key={name} className="pf-total">
                                    {bar(
                                        label + ", " + name,
                                        value ?? 0,
                                        color,
                                    )}
                                    <span>
                                        {typeof value === "number"
                                            ? formatBytes(value)
                                            : "Not counted yet"}
                                    </span>
                                </div>
                            ))}
                        </div>
                    </div>
                ))}
            </div>
            <Key
                items={[
                    { label: "Sent by server", color: COLORS.sent },
                    { label: "Received by server", color: COLORS.received },
                ]}
            />
        </Card>
    );
}

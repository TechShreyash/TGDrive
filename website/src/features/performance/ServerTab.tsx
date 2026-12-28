import { TabsPanel } from "@ui-sdk/react/tabs";
import {
    Cpu,
    Database,
    HardDrive,
    HardDriveDownload,
    MemoryStick,
    SlidersHorizontal,
    Upload,
    Zap,
    type LucideIcon,
} from "lucide-react";
import type { ReactNode } from "react";
import { formatTime } from "../../shared/types";
import { samplesInWindow } from "./chartData";
import { diskReading } from "./diskReading";
import {
    Card,
    COLORS,
    Facts,
    Key,
    Meter,
    More,
    Pill,
    Value,
    type Fact,
    type MeterPart,
    type Tone,
} from "./kit/Kit";
import {
    resourceBytes as formatBytes,
    type HelperMemory,
    type PerformanceSnapshot,
} from "./performanceApi";
import { measuredNumber } from "./performanceReadings";
import "./ServerTab.css";

type Tuning = NonNullable<PerformanceSnapshot["tuning"]>;

const OTHER = "var(--icon)";
const CACHE_SETTINGS = "/?view=settings&section=cache";
const TRANSFER_SETTINGS = "/?view=settings&section=transfers";
const WAITING = "Waiting for a new reading";

const count = (value: number, one: string, many = one + "s") =>
    value.toLocaleString() + " " + (value === 1 ? one : many);
const percent = (value: number) =>
    value.toLocaleString(undefined, {
        maximumFractionDigits: value < 10 ? 1 : 0,
    }) + "%";
const bytes = (value: unknown) => {
    const measured = measuredNumber(value);
    return measured === null ? null : formatBytes(measured);
};

/* What the readings say */

/** The processor load now. A sampler that stopped is not a load of zero. */
export function cpuPercent(
    server: PerformanceSnapshot["server"] | undefined,
    current: boolean,
): number | null {
    if (!server || !current || server.sampled_at == null) return null;
    const age = server.at - server.sampled_at;
    return age <= (server.stale_after_seconds ?? 15)
        ? measuredNumber(server.cpu?.percent)
        : null;
}

export interface MemoryReading {
    used: number | null;
    /** Null when this server names no limit. */
    limit: number | null;
    /** What uses it. Empty until TGDrive's own share is measured. */
    parts: { process: number; cache: number; other: number } | null;
}

export function memoryReading(
    snapshot: PerformanceSnapshot | undefined,
    resourcesCurrent: boolean,
    snapshotCurrent: boolean,
): MemoryReading {
    if (!snapshot || !resourcesCurrent)
        return { used: null, limit: null, parts: null };
    const { server, cache, resource_summary: summary } = snapshot;
    const memory = summary?.memory;
    const used = measuredNumber(
        memory?.used_bytes ?? server.memory.cgroup_current,
    );
    const limit = measuredNumber(
        memory?.scope === "cgroup"
            ? memory.cgroup_limit_bytes
            : memory?.scope === "host"
              ? (memory.environment_total_bytes ?? server.memory.MemTotal)
              : null,
    );
    const resident = measuredNumber(server.process_rss_bytes);
    if (used === null || resident === null || !snapshotCurrent)
        return { used, limit, parts: null };
    // The cache lives inside the process, so it is taken out of its share.
    const own = Math.min(resident, used);
    const cached = Math.min(measuredNumber(cache.memory.bytes) ?? 0, own);
    return {
        used,
        limit,
        parts: { process: own - cached, cache: cached, other: used - own },
    };
}

export interface SpaceReading {
    used: number | null;
    total: number | null;
    /** Said in place of the number. */
    empty?: string;
    note?: string;
    warn?: boolean;
}

export function cacheReading(
    cache: PerformanceSnapshot["cache"] | undefined,
    kind: "memory" | "disk",
    current: boolean,
): SpaceReading {
    const none = { used: null, total: null };
    if (!cache || !current) return { ...none, empty: WAITING };
    const reading = cache[kind];
    if (reading.max_bytes === 0)
        return {
            ...none,
            empty: "Off",
            note:
                kind === "memory"
                    ? "Files are read again each time."
                    : "Nothing is kept on this server.",
        };
    const used = measuredNumber(reading.bytes);
    // The cache starts with the first file that somebody opens.
    if (!cache.scratch && !reading.bytes)
        return {
            used,
            total: reading.max_bytes,
            note: "Fills when files are opened.",
        };
    if (kind === "memory") {
        const total = measuredNumber(cache.memory.effective_max_bytes);
        return total === 0
            ? {
                  ...none,
                  empty: "Paused",
                  note: "Other work needs this memory now.",
              }
            : { used, total, note: "Recently read parts of files." };
    }
    if (!cache.disk.available)
        return {
            ...none,
            empty: "Not working",
            note: "TGDrive cannot use the cache disk. Files still open from Telegram.",
            warn: true,
        };
    const files = cache.file_counts;
    return {
        used,
        total: reading.max_bytes,
        note: files
            ? count(files.ready, "file") +
              " ready" +
              (files.partial
                  ? ", " + files.partial.toLocaleString() + " in part"
                  : "")
            : undefined,
    };
}

/** Space promised to files on their way to Telegram. */
export function uploadReading({
    snapshot,
    snapshotCurrent,
    reservationsCurrent,
    resourcesCurrent,
    stagingDiskCurrent,
    maxFileSize,
}: {
    snapshot?: PerformanceSnapshot;
    snapshotCurrent: boolean;
    reservationsCurrent: boolean;
    resourcesCurrent: boolean;
    stagingDiskCurrent: boolean;
    maxFileSize?: number;
}): SpaceReading {
    const stats = snapshot?.management_stats;
    if (snapshot && snapshotCurrent && stats?.staging_reserved_bytes == null)
        return {
            used: null,
            total: null,
            empty: "Not measured",
            note: "The last check of the upload space failed.",
            warn: true,
        };
    if (!stats || !reservationsCurrent)
        return { used: null, total: null, empty: WAITING };
    const reading = {
        used: measuredNumber(stats.staging_reserved_bytes),
        total: measuredNumber(stats.staging_budget_bytes),
    };
    const disk = uploadDisk(snapshot, resourcesCurrent, stagingDiskCurrent);
    if (disk?.backing.configured && !hasAnswer(disk))
        return {
            ...reading,
            note: "The upload disk check gave no answer. New uploads wait.",
            warn: true,
        };
    if (disk?.effective.headroom_bytes === 0)
        return {
            ...reading,
            note: "The upload disk is full. New uploads wait.",
            warn: true,
        };
    return {
        ...reading,
        note:
            maxFileSize === undefined
                ? "For files on their way to Telegram."
                : "Accepts files up to " + formatBytes(maxFileSize) + ".",
    };
}

const uploadDisk = (
    snapshot: PerformanceSnapshot | undefined,
    resourcesCurrent: boolean,
    stagingDiskCurrent: boolean,
) =>
    (stagingDiskCurrent
        ? snapshot?.management_stats?.disk_capacity
        : undefined) ??
    (resourcesCurrent ? snapshot?.resource_summary?.storage.cache : undefined);

const hasAnswer = (
    disk: NonNullable<
        PerformanceSnapshot["resource_summary"]
    >["storage"]["cache"],
) => disk.backing.available && disk.effective.available;

export function databaseReading(
    database: PerformanceSnapshot["database"],
    current: boolean,
): SpaceReading {
    if (!current || !database) return { used: null, total: null };
    const used = measuredNumber(database.used_bytes);
    return {
        used,
        total: measuredNumber(database.volume_total_bytes) || null,
        note:
            used === null || !database.index_bytes
                ? "Names and folders of your files."
                : formatBytes(database.index_bytes) + " of it is indexes.",
    };
}

/* What TGDrive chose */

const LIMITS: Record<string, string> = {
    cpu: "CPU",
    memory: "free memory",
    helpers: "memory for previews",
    stream_memory: "memory for streams",
    telegram: "Telegram",
    transfers: "the number of transfers",
    speed_limit: "your speed limit",
};

export function currentLimit(codes: string[]): string {
    return codes.length
        ? "Held back by " + codes.map((code) => LIMITS[code] ?? code).join(", ")
        : "Nothing is held back";
}

export function helperStatus(helper: HelperMemory): string {
    const running = helper.running + " running";
    if (!helper.waiting) return running;
    return (
        running +
        ", " +
        helper.waiting +
        (helper.waiting_for === "memory"
            ? " waiting for free memory"
            : " waiting for their turn")
    );
}

const REASONS: Record<string, string | null> = {
    "startup ceiling": null,
    "automatic ceiling": "The most for this server",
    "owner ceiling": "Your limit",
    "owner free-space reserve": "Your setting",
    "25% of available memory": "A quarter of the free memory",
    "50% of free media-cache disk after reserve": "Half of the free space",
    "free disk after reserve plus allocated staging": "All space it may use",
    "fits in the staging budget": "Must fit in the upload space",
    "fits in capped staging budget": "Must fit in the upload space",
    "given to a waiting helper program": "Given to a waiting preview",
    "larger of 1 GiB and 5% of the filesystem": "5% of the disk, or 1 GiB",
    "capped at 4 per CPU": "4 for each core",
};

/** Why the server chose a value, without the value that it repeats. */
export function limitReason(reason: string | undefined): string | null {
    if (!reason) return null;
    const words = reason.replace(/ \(\d+(?:\.\d+)?(?: GiB)?\)$/, "");
    return words in REASONS ? (REASONS[words] ?? null) : words;
}

/** Said when the values are not the ones this server uses now. */
export function tuningNotice(
    tuning: Tuning,
    current: boolean,
): { tone: Tone; label: string } | null {
    if (!current) return { tone: "warn", label: "Last known values" };
    if (tuning.example) return { tone: "quiet", label: "Example values" };
    return tuning.running ? null : { tone: "warn", label: "Paused" };
}

interface Limit {
    label: string;
    value: string;
    why?: string | null;
}

export function limitGroups(
    tuning: Tuning,
): { title: string; limits: Limit[] }[] {
    const { server, sizes, helpers, torrents, values, reasons } = tuning;
    const chosen = (key: string, label: string): Limit[] => {
        const value = measuredNumber(values[key]);
        return value === null
            ? []
            : [
                  {
                      label,
                      value:
                          key.endsWith("_bytes") || key === "max_file_size"
                              ? formatBytes(value)
                              : value.toLocaleString(),
                      why: limitReason(reasons[key]),
                  },
              ];
    };
    const helper = (label: string, memory?: HelperMemory): Limit[] =>
        memory
            ? [
                  {
                      label,
                      value: formatBytes(memory.budget_bytes),
                      why: helperStatus(memory),
                  },
              ]
            : [];
    return [
        {
            title: "This server",
            limits: [
                ...(server?.cores
                    ? [
                          {
                              label: "CPU",
                              value: count(server.cores, "core"),
                          },
                      ]
                    : []),
                ...(server?.memory_bytes
                    ? [
                          {
                              label: "Memory",
                              value: formatBytes(server.memory_bytes),
                              why: server.memory_shared
                                  ? "Shared with other programs"
                                  : "Only for TGDrive",
                          },
                      ]
                    : []),
                ...helper("For previews and archives", helpers),
                ...helper("For torrents", torrents),
            ],
        },
        {
            title: "Cache",
            limits: [
                ...chosen("cache_memory_bytes", "Memory cache"),
                ...chosen("cache_disk_bytes", "Disk cache"),
                ...chosen("cache_min_free_bytes", "Kept free on the disk"),
            ],
        },
        {
            title: "Uploads",
            limits: [
                ...chosen("staging_budget_bytes", "Upload space"),
                ...chosen("max_file_size", "Largest file"),
                ...chosen("min_free_bytes", "Kept free on the disk"),
            ],
        },
        {
            title: "Work at the same time",
            limits: [
                ...(sizes
                    ? [
                          {
                              label: "Transfers",
                              value: sizes.transfers.toLocaleString(),
                          },
                          {
                              label: "Previews",
                              value: sizes.previews.toLocaleString(),
                          },
                          {
                              label: "Archives",
                              value: sizes.archive_jobs.toLocaleString(),
                          },
                      ]
                    : []),
                ...chosen("preload_max_jobs", "Preloads"),
                ...chosen("telegram_uploads_per_bot", "Uploads for each bot"),
                ...chosen(
                    "telegram_media_per_bot",
                    "Operations for each account",
                ),
                ...chosen(
                    "telegram_request_limit",
                    "Requests for each account",
                ),
            ],
        },
    ].filter(({ limits }) => limits.length > 0);
}

/* Details an owner rarely needs. A reading that is missing is left out. */

const CPU_SCOPES: Record<string, string> = {
    cgroup: "The share of TGDrive's container",
    affinity: "Processors this program may use",
    host: "All processors of this system",
};

export function hostDiskCheck(
    snapshot: PerformanceSnapshot,
    resourcesCurrent: boolean,
): string | null {
    if (!resourcesCurrent) return null;
    if (diskReading(snapshot, true).checkFailed) return "No answer";
    const disk =
        snapshot.resource_summary?.storage.data ??
        snapshot.server.disk.capacity;
    return disk?.backing.configured ? "Working" : "Not set up (optional)";
}

export function technicalDetails({
    snapshot,
    snapshotCurrent,
    resourcesCurrent,
    stagingDiskCurrent,
}: {
    snapshot: PerformanceSnapshot;
    snapshotCurrent: boolean;
    resourcesCurrent: boolean;
    stagingDiskCurrent: boolean;
}): { title: string; facts: Fact[] }[] {
    const { server, cache, tuning } = snapshot;
    const summary = resourcesCurrent ? snapshot.resource_summary : undefined;
    const memory = resourcesCurrent ? server.memory : undefined;
    const scratch = snapshotCurrent ? cache.scratch : undefined;
    const data = resourcesCurrent
        ? (summary?.storage.data ?? server.disk.capacity)
        : undefined;
    const disk =
        resourcesCurrent && server.disk.available !== false
            ? server.disk
            : undefined;
    const upload = uploadDisk(snapshot, resourcesCurrent, stagingDiskCurrent);
    const peak = bytes(server.process_peak_rss_bytes);
    const total = bytes(memory?.MemTotal);
    const facts = (
        ...rows: [
            label: string,
            value: string | null | undefined,
            detail?: string | null,
        ][]
    ): Fact[] =>
        rows.flatMap(([label, value, detail]) =>
            value == null ? [] : [{ label, value, detail }],
        );
    return [
        {
            title: "Memory",
            facts: facts(
                [
                    "TGDrive process",
                    resourcesCurrent ? bytes(server.process_rss_bytes) : null,
                    peak && "Highest so far: " + peak,
                ],
                [
                    "Stream buffers",
                    scratch &&
                        formatBytes(scratch.bytes) +
                            " of " +
                            formatBytes(scratch.max_bytes),
                    scratch &&
                        count(scratch.active_streams, "stream") +
                            ", " +
                            scratch.waiting_heads +
                            " waiting for memory",
                ],
                [
                    "Free for TGDrive",
                    bytes(summary?.memory.available_bytes),
                    summary?.memory.scope === "cgroup"
                        ? "In its container"
                        : "On this system",
                ],
                [
                    "Free on the system",
                    bytes(memory?.MemAvailable),
                    total && "Of " + total,
                ],
                [
                    "Base for the limits",
                    bytes(summary?.memory.limit_bytes),
                    summary?.memory.limit_source === "proc_meminfo"
                        ? "The memory of this system"
                        : summary?.memory.limit_source?.startsWith("cgroup")
                          ? "The limit of its container"
                          : null,
                ],
                [
                    "Memory cache lookups",
                    snapshotCurrent
                        ? cache.memory.hits.toLocaleString() + " found"
                        : null,
                    cache.memory.misses.toLocaleString() + " not found",
                ],
            ),
        },
        {
            title: "Disk",
            facts: facts(
                ["Total", bytes(disk?.total_bytes)],
                ["Used", bytes(disk?.used_bytes)],
                ["Free", bytes(disk?.free_bytes)],
                [
                    "Room for new files",
                    bytes(data?.effective.headroom_bytes),
                    "After the space that is kept free",
                ],
                [
                    "Free on the upload disk",
                    bytes(
                        upload
                            ? upload.filesystem.free_bytes
                            : stagingDiskCurrent
                              ? snapshot.management_stats?.free_disk_bytes
                              : null,
                    ),
                ],
                [
                    "Room for uploads",
                    bytes(upload?.effective.headroom_bytes),
                    "After the space that is kept free",
                ],
                ["Host disk check", hostDiskCheck(snapshot, resourcesCurrent)],
                [
                    "Free on the host disk",
                    data?.backing.configured && data.backing.available
                        ? bytes(data.backing.free_bytes)
                        : null,
                ],
            ),
        },
        {
            title: "Processor and Telegram",
            facts: facts(
                [
                    "Processor",
                    summary?.cpu.capacity_cores
                        ? count(summary.cpu.capacity_cores, "core")
                        : null,
                    summary && CPU_SCOPES[summary.cpu.scope],
                ],
                ["Worker threads", tuning?.sizes?.io_threads.toLocaleString()],
                [
                    "Upload parts at once",
                    measuredNumber(
                        tuning?.values.telegram_upload_pipeline,
                    )?.toLocaleString(),
                    "For each file",
                ],
            ),
        },
    ].filter((group) => group.facts.length > 0);
}

/* The page */

/** A meter, or its place while there is nothing to measure. */
function Bar({
    label,
    parts,
    total,
}: {
    label: string;
    parts: MeterPart[] | null;
    total: number | null;
}) {
    return parts && total ? (
        <Meter label={label} parts={parts} total={total} />
    ) : (
        <div className="pf-server-no-meter" />
    );
}

function Space({
    title,
    icon,
    reading: { used, total, empty, note, warn },
    link,
    children,
}: {
    title: string;
    icon: LucideIcon;
    reading: SpaceReading;
    link?: { label: string; name: string; href: string };
    children?: ReactNode;
}) {
    return (
        <Card
            title={title}
            icon={icon}
            aside={
                link && (
                    <a
                        className="pf-link"
                        href={link.href}
                        aria-label={link.name}
                    >
                        {link.label}
                    </a>
                )
            }
        >
            <Value
                value={used === null ? null : formatBytes(used)}
                unit={total === null ? undefined : "of " + formatBytes(total)}
                empty={empty}
            />
            <Bar
                label={title + " in use"}
                total={total}
                parts={used === null ? null : [{ label: title, value: used }]}
            />
            <div className="pf-server-notes">
                <p className="pf-note" data-tone={warn ? "warn" : undefined}>
                    {note || "\u00a0"}
                </p>
                {children}
            </div>
        </Card>
    );
}

export default function ServerTab({
    snapshot,
    snapshotCurrent,
    resourcesCurrent,
    reservationsCurrent,
    stagingDiskCurrent,
    lastReservationSampledAt,
    tuningCurrent,
    maxFileSize,
}: {
    snapshot?: PerformanceSnapshot;
    snapshotCurrent: boolean;
    resourcesCurrent: boolean;
    reservationsCurrent: boolean;
    stagingDiskCurrent: boolean;
    lastReservationSampledAt: number | null;
    tuningCurrent: boolean;
    maxFileSize?: number;
}) {
    if (!snapshot) return <TabsPanel value="server" keepMounted />;
    const { server, cache, tuning } = snapshot;

    const cpu = cpuPercent(server, resourcesCurrent);
    const cores = resourcesCurrent
        ? snapshot.resource_summary?.cpu.capacity_cores
        : null;
    const busiest = samplesInWindow(server.history ?? [], 300).reduce<
        number | null
    >((most, { cpu_percent: value }) => {
        const measured = measuredNumber(value);
        return measured === null ? most : Math.max(most ?? 0, measured);
    }, null);

    const memory = memoryReading(snapshot, resourcesCurrent, snapshotCurrent);
    const memoryParts = [
        {
            label: "TGDrive",
            value: memory.parts?.process,
            color: COLORS.memory,
        },
        {
            label: "Memory cache",
            value: memory.parts?.cache,
            color: "color-mix(in srgb, var(--pf-memory) 50%, var(--pf-card))",
        },
        { label: "Other", value: memory.parts?.other, color: OTHER },
    ];

    const disk = diskReading(snapshot, resourcesCurrent);
    const diskUsed =
        disk.free === null || disk.total === null
            ? null
            : Math.max(0, disk.total - disk.free);
    const cached =
        diskUsed === null || !snapshotCurrent || !cache.disk.available
            ? 0
            : Math.min(cache.disk.bytes, diskUsed);
    const diskParts = [
        {
            label: "TGDrive cache",
            value: diskUsed === null ? undefined : cached,
            color: "var(--action)",
        },
        {
            label: "Other files",
            value: diskUsed === null ? undefined : diskUsed - cached,
            color: OTHER,
        },
    ];
    const kept = tuningCurrent
        ? measuredNumber(tuning?.values.cache_min_free_bytes)
        : null;

    const uploads = uploadReading({
        snapshot,
        snapshotCurrent,
        reservationsCurrent,
        resourcesCurrent,
        stagingDiskCurrent,
        maxFileSize,
    });
    // A database that did not report its size leaves no gap on the page.
    const showDatabase = Boolean(snapshot.database);

    const groups = tuning ? limitGroups(tuning) : [];
    const notice = tuning && tuningNotice(tuning, tuningCurrent);
    const heldBack =
        tuning?.running && tuningCurrent ? tuning.limited_by : undefined;
    const details = technicalDetails({
        snapshot,
        snapshotCurrent,
        resourcesCurrent,
        stagingDiskCurrent,
    });

    return (
        <TabsPanel value="server" keepMounted>
            <div className="pf-stack pf-server">
                <div className="pf-server-row">
                    <Card title="CPU" icon={Cpu}>
                        <Value
                            value={cpu === null ? null : percent(cpu)}
                            unit={
                                cores ? "of " + count(cores, "core") : undefined
                            }
                        />
                        <Bar
                            label="CPU in use"
                            total={100}
                            parts={
                                cpu === null
                                    ? null
                                    : [
                                          {
                                              label: "CPU",
                                              value: cpu,
                                              color: COLORS.cpu,
                                          },
                                      ]
                            }
                        />
                        <p className="pf-note">
                            {cpu === null || busiest === null
                                ? "\u00a0"
                                : "Highest in the last 5 minutes: " +
                                  percent(busiest)}
                        </p>
                    </Card>
                    <Card title="Memory" icon={MemoryStick}>
                        <Value
                            value={bytes(memory.used)}
                            unit={
                                memory.limit
                                    ? "of " + formatBytes(memory.limit)
                                    : undefined
                            }
                        />
                        <Bar
                            label="Memory in use"
                            total={memory.limit}
                            parts={
                                memory.used === null
                                    ? null
                                    : memory.parts
                                      ? memoryParts.map((part) => ({
                                            ...part,
                                            value: part.value ?? 0,
                                        }))
                                      : [
                                            {
                                                label: "In use",
                                                value: memory.used,
                                                color: COLORS.memory,
                                            },
                                        ]
                            }
                        />
                        <Key
                            items={memoryParts.map(
                                ({ label, value, color }) => ({
                                    label,
                                    color,
                                    value:
                                        value === undefined
                                            ? undefined
                                            : formatBytes(value),
                                }),
                            )}
                        />
                    </Card>
                    <Card title="Disk" icon={HardDrive}>
                        <Value
                            value={bytes(disk.free)}
                            unit={
                                disk.total === null
                                    ? "free"
                                    : "free of " + formatBytes(disk.total)
                            }
                            empty={
                                disk.checkFailed
                                    ? "The disk check gave no answer"
                                    : undefined
                            }
                        />
                        <Bar
                            label="Disk in use"
                            total={disk.total}
                            parts={
                                diskUsed === null
                                    ? null
                                    : diskParts.map((part) => ({
                                          ...part,
                                          value: part.value ?? 0,
                                      }))
                            }
                        />
                        <Key
                            items={diskParts.map(({ label, value, color }) => ({
                                label,
                                color,
                                value:
                                    value === undefined
                                        ? undefined
                                        : formatBytes(value),
                            }))}
                        />
                        {disk.checkFailed || disk.headroom === 0 ? (
                            <p className="pf-note" data-tone="warn">
                                {disk.checkFailed
                                    ? "New uploads wait until free space can be measured."
                                    : "The disk is full. The rest is kept free for the server."}
                            </p>
                        ) : (
                            kept !== null && (
                                <p className="pf-note">
                                    {kept
                                        ? formatBytes(kept) +
                                          " is always kept free."
                                        : "Nothing is kept free, as you set it."}
                                </p>
                            )
                        )}
                    </Card>
                </div>

                <h2 className="pf-server-heading">Space TGDrive uses</h2>
                <div
                    className="pf-server-row"
                    data-count={showDatabase ? 4 : 3}
                >
                    <Space
                        title="Memory cache"
                        icon={Zap}
                        reading={cacheReading(cache, "memory", snapshotCurrent)}
                        link={{
                            label: "Settings",
                            name: "Memory cache settings",
                            href: CACHE_SETTINGS,
                        }}
                    />
                    <Space
                        title="Disk cache"
                        icon={HardDriveDownload}
                        reading={cacheReading(cache, "disk", snapshotCurrent)}
                        link={{
                            label: "View files",
                            name: "View files in the disk cache",
                            href: "/?view=preloads",
                        }}
                    />
                    <Space
                        title="Upload space"
                        icon={Upload}
                        reading={uploads}
                        link={{
                            label: "Settings",
                            name: "Upload space settings",
                            href: TRANSFER_SETTINGS,
                        }}
                    >
                        {uploads.used === null &&
                            lastReservationSampledAt !== null && (
                                <p className="pf-note">
                                    {"Last checked " +
                                        formatTime(lastReservationSampledAt)}
                                </p>
                            )}
                    </Space>
                    {showDatabase && (
                        <Space
                            title="Catalog database"
                            icon={Database}
                            reading={databaseReading(
                                snapshot.database,
                                snapshotCurrent,
                            )}
                        />
                    )}
                </div>

                <Card
                    title="Limits TGDrive chose"
                    icon={SlidersHorizontal}
                    className="pf-limits"
                    aside={
                        (notice || heldBack) && (
                            <>
                                {notice && (
                                    <Pill tone={notice.tone}>
                                        {notice.label}
                                    </Pill>
                                )}
                                {heldBack && (
                                    <Pill
                                        tone={heldBack.length ? "busy" : "ok"}
                                    >
                                        {currentLimit(heldBack)}
                                    </Pill>
                                )}
                            </>
                        )
                    }
                >
                    {groups.length ? (
                        <div
                            className="pf-limits-groups"
                            data-count={groups.length}
                        >
                            {groups.map(({ title, limits }) => (
                                <div key={title}>
                                    <h4>{title}</h4>
                                    <dl>
                                        {limits.map(({ label, value, why }) => (
                                            <div key={label}>
                                                <dt>{label}</dt>
                                                <dd>{value}</dd>
                                                {why && (
                                                    <dd className="pf-limits-why">
                                                        {why}
                                                    </dd>
                                                )}
                                            </div>
                                        ))}
                                    </dl>
                                </div>
                            ))}
                        </div>
                    ) : (
                        <p className="pf-note">
                            TGDrive is measuring this server. The limits appear
                            here in a few seconds.
                        </p>
                    )}
                </Card>

                <More title="Technical details">
                    {details.length ? (
                        details.map(({ title, facts }) => (
                            <div key={title}>
                                <h4>{title}</h4>
                                <Facts facts={facts} />
                            </div>
                        ))
                    ) : (
                        <p className="pf-note">{WAITING}</p>
                    )}
                </More>
            </div>
        </TabsPanel>
    );
}

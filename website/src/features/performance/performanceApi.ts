import { request } from "../../shared/api";
import {
    formatBytes,
    type StagingDiskStats,
    type StorageCapacity,
} from "../../shared/types";

export const MIB = 1024 ** 2;
export const GIB = 1024 ** 3;
/** Resource counters use binary units, including rates derived from byte counters. */
export function resourceBytes(bytes: number) {
    return formatBytes(bytes).replace(/\b([KMGT])B\b/g, "$1iB");
}
/** Saved owner ceilings; the governor may choose smaller effective budgets. */
export interface PerformancePolicy {
    timezone: string;
    auto_preload: boolean;
    /** Empty follows the size of the server. */
    max_concurrent_transfers: number | null;
    upload_split_mib: number;
    cache_ttl_seconds?: number;
    stream_memory_limit_bytes?: number | null;
    upload_limit_bytes_per_second: number | null;
    download_limit_bytes_per_second: number | null;
    cache_disk_limit_bytes: number | null;
    cache_memory_limit_bytes: number | null;
    staging_limit_bytes: number | null;
    protected_free_bytes: number | null;
}
export interface PerformancePreferences extends PerformancePolicy {
    revision: string;
    documentation_url?: string;
    defaults?: PerformancePolicy;
    auto_resource_limits?: {
        cache_disk_limit_bytes: number;
        cache_memory_limit_bytes: number;
        staging_limit_bytes: number;
        stream_memory_limit_bytes?: number;
        max_concurrent_transfers?: number;
    };
    auto_free_space_reserve?: { minimum_bytes: number; fraction: number };
}
export type NumericPreference = Exclude<
    keyof PerformancePolicy,
    "timezone" | "auto_preload" | ResourceLimitKey | SpeedLimitKey
>;
export const numericPreferences: {
    key: NumericPreference;
    label: string;
    unit: number;
    min: number;
    max?: number;
    appDefault: number;
    unitLabel?: string;
    help: string;
    advanced?: boolean;
}[] = [
    {
        key: "cache_ttl_seconds",
        label: "Disk cache retention",
        unit: 3600,
        min: 1 / 60,
        max: Number.MAX_SAFE_INTEGER / 3600,
        appDefault: 24,
        unitLabel: "hours",
        help: "Expires after inactivity. Default: 24 hours (1 day). Reusing a chunk refreshes expiry; space pressure may evict it sooner.",
    },
    {
        key: "upload_split_mib",
        label: "File split size (MiB)",
        unit: 1,
        min: 0,
        max: 2000,
        appDefault: 2000,
        unitLabel: "MiB",
        help: "Default and maximum: 2000 MiB per Telegram document for every account. At the default, TGDrive divides files from 256 MiB between up to four bots, which is faster. A smaller size is used exactly as entered. Existing transfers keep their plan.",
    },
];
export type ResourceLimitKey =
    | "max_concurrent_transfers"
    | "cache_disk_limit_bytes"
    | "cache_memory_limit_bytes"
    | "stream_memory_limit_bytes"
    | "staging_limit_bytes"
    | "protected_free_bytes";
export interface ResourceLimitDraft {
    mode: "automatic" | "custom" | "disabled" | "none";
    value: string;
}
export const resourceLimits: {
    key: ResourceLimitKey;
    label: string;
    unit: number;
    unitLabel: string;
    category: "cache" | "transfers";
    zeroMode?: "disabled" | "none";
    min?: number;
    max?: number;
    advanced?: boolean;
}[] = [
    {
        key: "max_concurrent_transfers",
        label: "Concurrent transfers",
        unit: 1,
        unitLabel: "transfers",
        min: 1,
        max: 64,
        category: "transfers",
    },
    {
        key: "cache_disk_limit_bytes",
        label: "Media disk cache",
        unit: GIB,
        unitLabel: "GiB",
        category: "cache",
        zeroMode: "disabled",
    },
    {
        key: "cache_memory_limit_bytes",
        label: "Media memory cache",
        unit: MIB,
        unitLabel: "MiB",
        category: "cache",
        zeroMode: "disabled",
    },
    {
        key: "stream_memory_limit_bytes",
        label: "Stream working memory",
        unit: MIB,
        unitLabel: "MiB",
        min: 2,
        category: "cache",
    },
    {
        key: "staging_limit_bytes",
        label: "Temporary upload storage",
        unit: GIB,
        unitLabel: "GiB",
        category: "transfers",
    },
    {
        key: "protected_free_bytes",
        label: "Keep disk space free",
        unit: GIB,
        unitLabel: "GiB",
        category: "cache",
        zeroMode: "none",
        advanced: true,
    },
];
export type SpeedLimitKey =
    "upload_limit_bytes_per_second" | "download_limit_bytes_per_second";
export const speedLimits: { key: SpeedLimitKey; label: string }[] = [
    { key: "upload_limit_bytes_per_second", label: "Upload from server" },
    { key: "download_limit_bytes_per_second", label: "Download to server" },
];
export interface SpeedLimitDraft {
    mode: "unlimited" | "custom";
    value: string;
}
export type PerformanceDraft = Record<NumericPreference, string> &
    Record<ResourceLimitKey, ResourceLimitDraft> &
    Record<SpeedLimitKey, SpeedLimitDraft> & {
        timezone: string;
        auto_preload: boolean;
    };
export type PerformanceCategory =
    "cache" | "transfers" | "bot-imports" | "webdav" | "regional";
export function performanceCategoryKeys(
    category: PerformanceCategory,
): (keyof PerformanceDraft)[] {
    if (category === "regional") return ["timezone"];
    // These settings save on their own, outside this form.
    if (category === "bot-imports" || category === "webdav") return [];
    return [
        ...(category === "cache"
            ? ["auto_preload" as const, "cache_ttl_seconds" as const]
            : [
                  "upload_split_mib" as const,
                  ...speedLimits.map((item) => item.key),
              ]),
        ...resourceLimits
            .filter((item) => item.category === category)
            .map((item) => item.key),
    ];
}
export function performanceCategoryDraft(
    draft: PerformanceDraft,
    saved: PerformancePreferences,
    category: PerformanceCategory,
): PerformanceDraft {
    const result = performanceDraft(saved);
    for (const key of performanceCategoryKeys(category))
        Object.assign(result, { [key]: draft[key] });
    return result;
}
export function performanceDraft(saved: PerformancePolicy): PerformanceDraft {
    return Object.fromEntries([
        ...numericPreferences.map(({ key, unit, appDefault }) => [
            key,
            String(
                (saved[key] ??
                    (key === "cache_ttl_seconds" ? appDefault * unit : 0)) /
                    unit,
            ),
        ]),
        ...resourceLimits.map(({ key, unit, zeroMode }) => [
            key,
            {
                mode:
                    saved[key] == null
                        ? "automatic"
                        : saved[key] === 0
                          ? zeroMode
                          : "custom",
                value:
                    saved[key] != null && saved[key]! > 0
                        ? String(saved[key]! / unit)
                        : "",
            },
        ]),
        ...speedLimits.map(({ key }) => [
            key,
            {
                mode: saved[key] == null ? "unlimited" : "custom",
                value:
                    saved[key] == null
                        ? ""
                        : String((saved[key]! * 8) / 1_000_000),
            },
        ]),
        ["timezone", saved.timezone],
        ["auto_preload", saved.auto_preload],
    ]) as PerformanceDraft;
}
export function performanceChanges(
    draft: PerformanceDraft,
    saved: PerformancePreferences,
): Partial<PerformancePreferences> {
    const changes: Partial<PerformancePreferences> = {};
    const baseline = performanceDraft(saved);
    for (const { key, label, unit, min, max } of numericPreferences) {
        // Unrelated saves retain exact stored seconds without a decimal round trip.
        if (key === "cache_ttl_seconds" && draft[key] === baseline[key])
            continue;
        const value = Number(draft[key]);
        if (
            !draft[key].trim() ||
            !Number.isFinite(value) ||
            value < min ||
            (max !== undefined && value > max) ||
            (unit === 1 && !Number.isInteger(value))
        )
            throw new Error(
                key === "cache_ttl_seconds"
                    ? "Disk cache retention must be at least 1 minute and within the supported range."
                    : label +
                          " must be " +
                          (unit === 1 ? "a whole number " : "a number ") +
                          (max === undefined
                              ? "of at least " + min
                              : "between " + min + " and " + max) +
                          ".",
            );
        const converted = Math.round(value * unit);
        if (!Number.isSafeInteger(converted))
            throw new Error(label + " is too large.");
        if (
            converted !==
            (key === "cache_ttl_seconds"
                ? (saved.cache_ttl_seconds ?? 86400)
                : Math.round(Number(baseline[key]) * unit))
        )
            changes[key] = converted;
    }
    for (const {
        key,
        label,
        unit,
        unitLabel,
        zeroMode,
        min = 0,
        max = Infinity,
    } of resourceLimits) {
        const { mode, value } = draft[key];
        let converted: number | null;
        if (mode === "automatic") converted = null;
        else if (zeroMode && mode === zeroMode) converted = 0;
        else if (mode === "custom") {
            const amount = Number(value);
            converted = Math.round(amount * unit);
            if (
                !value.trim() ||
                !Number.isFinite(amount) ||
                amount <= 0 ||
                amount < min ||
                amount > max ||
                (unit === 1 && !Number.isInteger(amount)) ||
                !Number.isSafeInteger(converted) ||
                converted <= 0
            )
                throw new Error(
                    unit === 1
                        ? label +
                              " must be a whole number between " +
                              min +
                              " and " +
                              max +
                              "."
                        : min > 0
                          ? label +
                            " must be at least " +
                            min +
                            " " +
                            unitLabel +
                            "."
                          : label +
                            " must be a positive limit in " +
                            unitLabel +
                            ".",
                );
        } else throw new Error("Choose a valid mode for " + label + ".");
        if (converted !== (saved[key] ?? null)) changes[key] = converted;
    }
    for (const { key, label } of speedLimits) {
        const { mode, value } = draft[key];
        // Preserve the stored byte limit on unrelated saves, without a decimal round trip.
        if (mode === baseline[key].mode && value === baseline[key].value)
            continue;
        let converted: number | null = null;
        if (mode === "custom") {
            const amount = Number(value);
            converted = Math.round(Math.round(amount * 1_000_000) / 8);
            if (
                !value.trim() ||
                !Number.isFinite(amount) ||
                amount < 0.008192 ||
                !Number.isSafeInteger(converted) ||
                converted < 1024
            )
                throw new Error(
                    label +
                        " must be at least 0.008192 Mbps and within the supported range.",
                );
        } else if (mode !== "unlimited")
            throw new Error("Choose a valid speed limit mode.");
        if (converted !== (saved[key] ?? null)) changes[key] = converted;
    }
    const timezone = draft.timezone.trim();
    try {
        new Intl.DateTimeFormat("en", { timeZone: timezone }).format();
    } catch {
        throw new InvalidTimezoneError(
            "Use a valid timezone, such as Asia/Kolkata.",
        );
    }
    if (timezone !== saved.timezone) changes.timezone = timezone;
    if (draft.auto_preload !== saved.auto_preload)
        changes.auto_preload = draft.auto_preload;
    return changes;
}
export class InvalidTimezoneError extends Error {}
export interface CachedFile {
    id: string;
    last_download?: number;
    name: string;
    purpose?: "original" | "poster" | "unknown";
    message_id?: number;
    size: number;
    ready_bytes: number;
    complete: boolean;
    ready_ranges: [number, number][];
    memory_ranges?: [number, number][];
    disk_ranges?: [number, number][];
}
export interface ScratchSnapshot {
    bytes: number;
    max_bytes: number;
    configured_max_bytes: number;
    peak_bytes: number;
    waiting_heads: number;
    active_streams: number;
}
export interface CacheSnapshot {
    scratch?: ScratchSnapshot;
    memory: {
        bytes: number;
        max_bytes: number;
        effective_max_bytes: number;
        hits: number;
        misses: number;
        entries?: number;
    };
    disk: {
        available: boolean;
        bytes: number;
        max_bytes: number;
        free_bytes?: number | null;
        min_free_bytes?: number;
        hits?: number;
        misses?: number;
        evictions?: number;
        write_failures?: number;
        entries?: number;
    };
    files: CachedFile[];
    file_counts?: { ready: number; partial: number };
    pending_writes: number;
}
export interface PreloadJob {
    id: string;
    file_id: string;
    name: string;
    state: string;
    mode: string;
    bytes_done: number;
    target_bytes: number;
    size: number;
    start: number;
    end: number;
    ready_bytes?: number;
    complete?: boolean;
    error?: string | null;
}
export interface PreloadSnapshot {
    jobs: PreloadJob[];
    active_jobs: number;
    max_background_jobs: number;
    cache: CacheSnapshot;
}
export interface LoadSample {
    at: number;
    active: number;
    queued: number;
}
export interface QueueEntry {
    position: number;
    priority: string;
    operation: string;
    waiting_seconds: number;
    estimated_wait_seconds: number | null;
    request_id?: string;
    client_name?: string | null;
}
export interface AccountPerformance {
    name: string;
    kind: string;
    uploads: number;
    downloads: number;
    combined_limit: number;
    /** False while the server has no working connection to this account. */
    connected?: boolean;
    cooldown_seconds: number;
    requests?: {
        active: number;
        queued: number;
        configured_limit: number;
        effective_limit: number;
        configured_parts_per_second: number;
        effective_parts_per_second: number;
        floods: number;
        failed: number;
        completed: number;
        bytes: number;
        cooldown_seconds?: number;
        upload_bytes?: number;
        download_bytes?: number;
    } | null;
}
/** Programs outside the server process, such as FFmpeg, and their memory. */
export interface HelperMemory {
    running: number;
    waiting: number;
    waiting_for: "line" | "helpers" | "memory" | null;
    reserved_bytes: number;
    budget_bytes: number;
}
export interface PerformanceSnapshot {
    reported_at?: number;
    management_stats?: StagingDiskStats;
    drive_sampled_at?: number;
    bandwidth?: {
        upload: {
            configured_bytes_per_second: number | null;
            effective_bytes_per_second: number | null;
            waiting: number;
            admitted_bytes: number;
            wait_seconds: number;
        };
        download: {
            configured_bytes_per_second: number | null;
            effective_bytes_per_second: number | null;
            waiting: number;
            admitted_bytes: number;
            wait_seconds: number;
        };
        native_engines: number;
        scope: string;
    };
    diagnosis?: PerformanceDiagnosis | null;
    tuning?: {
        example?: boolean;
        running: boolean;
        interval_seconds?: number;
        measurements?: { sampled_at?: number };
        values: Record<string, number>;
        reasons: Record<string, string>;
        background?: { active: number; limit: number; waiting: number };
        server?: {
            cores: number | null;
            memory_bytes: number | null;
            memory_shared: boolean;
        };
        sizes?: {
            io_threads: number;
            transfers: number;
            previews: number;
            archive_jobs: number;
        };
        helpers?: HelperMemory;
        torrents?: HelperMemory;
        limited_by?: string[];
    } | null;
    traffic?: TrafficSample & {
        started_at: number;
        history: TrafficSample[];
        download_bytes_per_second?: number | null;
        upload_bytes_per_second?: number | null;
    };
    telegram: {
        active: number;
        queued: number;
        max_queue: number;
        estimates: boolean;
        mean_activity_seconds: number | null;
        queue: QueueEntry[];
        accounts: AccountPerformance[];
        history: LoadSample[];
        active_requests?: {
            request_id: string;
            client_name: string;
            priority: string;
            operation: string;
            elapsed_seconds: number;
        }[];
    };
    cache: Omit<CacheSnapshot, "files">;
    resource_summary?: {
        sampled_at: number;
        memory: {
            scope: "cgroup" | "host" | "unavailable";
            source: "cgroup_v2" | "cgroup_v1" | "proc_meminfo" | "unavailable";
            limit_bytes: number | null;
            cgroup_limit_bytes?: number | null;
            environment_total_bytes?: number | null;
            limit_source?:
                "cgroup_v2" | "cgroup_v1" | "proc_meminfo" | "unavailable";
            used_bytes: number | null;
            available_bytes: number | null;
        };
        cpu: {
            scope: "cgroup" | "affinity" | "host" | "unavailable";
            source:
                | "cgroup_v2"
                | "cgroup_v1"
                | "affinity"
                | "os_cpu_count"
                | "unavailable";
            capacity_cores: number | null;
        };
        storage: { data: StorageCapacity; cache: StorageCapacity };
    };
    server: {
        sampled_at?: number | null;
        stale_after_seconds?: number;
        history?: ResourceSample[];
        at: number;
        memory: Record<string, number | null>;
        process_peak_rss_bytes: number;
        process_rss_bytes?: number | null;
        cpu_count?: number;
        cpu?: {
            percent: number | null;
            scope: "cgroup" | "host" | null;
            capacity_cores?: number;
        };
        network?: {
            available: boolean;
            interface: string | null;
            started_at: number;
            received_bytes: number;
            sent_bytes: number;
            received_bytes_per_second: number | null;
            sent_bytes_per_second: number | null;
            scope: string;
        };
        load_average: number[];
        disk: {
            total_bytes: number;
            free_bytes: number;
            used_bytes: number;
            available?: boolean;
            capacity?: StorageCapacity;
        };
        staging_budget_bytes: number;
    };
    drive: {
        files: number;
        folders: number;
        total_bytes: number;
        trashed_files?: number;
        trashed_bytes?: number;
    };
    database?: {
        used_bytes: number;
        index_bytes: number;
        objects: number;
        volume_total_bytes: number;
    } | null;
    history_scope?: string;
}
export interface PerformanceDiagnosis {
    sampled_at: number | null;
    window_seconds: number;
    observed_seconds: number;
    stale_after_seconds: number;
    state: "idle" | "observing" | "active" | "unavailable";
    workload: {
        playback_requests: number;
        download_requests: number;
        unknown_file_requests: number;
        upload_requests: number;
    };
    telegram_inbound_bytes_per_second: number | null;
    http_delivered_bytes_per_second: number | null;
    cache_hits: number | null;
    cache_misses: number | null;
    constraints: {
        code: string;
        certainty: string;
        evidence: { name: string; value: number | null; unit: string }[];
    }[];
}
export interface ResourceSample {
    at: number;
    end_at?: number;
    cpu_percent: number | null;
    cpu_scope: "cgroup" | "host" | null;
    memory_bytes: number | null;
    memory_limit_bytes: number | null;
    received_bytes_per_second: number | null;
    sent_bytes_per_second: number | null;
    network_interface: string | null;
    coverage_seconds?: Record<string, number>;
}
export interface PerformanceHistory {
    start: number;
    end: number;
    bucket_seconds: number;
    samples: ResourceSample[];
    retention_seconds: number;
    earliest_at: number | null;
    tracked_since: number | null;
    last_updated?: number | null;
    available: boolean;
    totals: {
        network_received_bytes: number | null;
        network_sent_bytes: number | null;
        http_upload_bytes: number | null;
        http_download_bytes: number | null;
        http_requests: number | null;
        http_errors: number | null;
        telegram_upload_bytes?: number | null;
        telegram_download_bytes?: number | null;
    };
}
export interface TrafficSample {
    at: number;
    requests: number;
    active: number;
    download_bytes: number;
    upload_bytes: number;
    errors: number;
}
/** Everything this page shows. Lists of cached files and timings stay out. */
const LIVE_SECTIONS = [
    "bandwidth",
    "cache_usage",
    "database",
    "diagnosis",
    "drive",
    "management_stats",
    "server",
    "telegram",
    "traffic",
    "tuning",
].join();
export const performanceApi = {
    history: (start: number, end: number, signal?: AbortSignal) =>
        request<PerformanceHistory>(
            "/api/v1/performance/history?" +
                new URLSearchParams({ start: String(start), end: String(end) }),
            undefined,
            {
                signal,
                timeoutMs: 15000,
            },
        ),
    settings: (signal?: AbortSignal) =>
        request<PerformancePreferences>(
            "/api/v1/settings/performance",
            undefined,
            {
                signal,
            },
        ),
    save: (changes: Partial<PerformancePreferences>, revision: string) =>
        request<PerformancePreferences>(
            "/api/v1/settings/performance",
            changes,
            {
                method: "PATCH",
                headers: { "If-Match": revision },
            },
        ),
    preloads: (signal?: AbortSignal) =>
        request<PreloadSnapshot>("/api/v1/preloads", undefined, { signal }),
    prepare: (path: string) =>
        request<PreloadJob>("/api/v1/preloads", { path }),
    clear: (fileId?: string) =>
        request<{ status: string }>(
            "/api/v1/preloads/clear",
            fileId ? { file_id: fileId } : {},
        ),
    cancel: (id: string) =>
        request<{ status: string }>(
            "/api/v1/preloads/" + encodeURIComponent(id) + "/cancel",
            {},
        ),
    /** Pass the time of the newest known live sample to get only later ones. */
    snapshot: (signal?: AbortSignal, historySince?: number) =>
        request<PerformanceSnapshot>(
            "/api/v1/performance?" +
                new URLSearchParams({
                    include: LIVE_SECTIONS,
                    ...(historySince === undefined
                        ? {}
                        : { history_since: String(historySince) }),
                }),
            undefined,
            { signal },
        ),
};

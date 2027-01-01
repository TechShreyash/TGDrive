export interface DriveItem {
    id: string;
    name: string;
    path: string;
    type: "file" | "folder";
    size?: number;
    upload_date?: string;
    /** The file's own date, if the program that uploaded it sent one, UTC. */
    modified_at?: string;
    parent_names?: string[];
    starred?: boolean;
    /** Recent only: the latest open or upload, UTC. */
    active_at?: string;
    read_only?: boolean;
    demo_files?: boolean;
    /** Changes with the stored thumbnail; absent when there is none. */
    thumbnail_version?: string;
    /** Owner only: an active link covers this item, itself or a folder above. */
    shared?: { by: "link" | "folder"; expires_at: string | null };
}
export interface Breadcrumb {
    id: string;
    name: string;
    path: string;
}
export interface Directory {
    name?: string;
    read_only?: boolean;
    breadcrumbs?: Breadcrumb[];
    share_home?: string;
    contents: Record<string, DriveItem>;
}
export type NodeType = "folder" | "media" | "docs" | "audio" | "other";
export interface NodeQuery {
    parent_id: string;
    limit: number;
    sort?: "name" | "size" | "type" | "date";
    order?: "asc" | "desc";
    type?: NodeType;
    cursor?: string;
    offset?: number;
    around?: string;
}
/** One page of `GET /api/v1/nodes` or `/api/v1/shared/nodes`. */
export interface NodePage {
    items: DriveItem[];
    total: number;
    offset: number;
    next_cursor: string | null;
    folder?: DriveItem & { breadcrumbs: Breadcrumb[] };
    index?: number;
    share_home?: string;
}
/** A page opened with a link's credential: a shared folder or a search of it. */
export function isSharedPage(path: string, auth: string): boolean {
    return (
        path.startsWith("/share_") || (path.startsWith("/search_") && !!auth)
    );
}
/** Short link to an item: its own ID, independent of folder depth. */
export function itemLink(path: string): string {
    if (path === "/") return "/";
    if (path.startsWith("/share_")) {
        const parts = path.slice(7).split("/").filter(Boolean);
        return parts.length ? "/share_" + parts.at(-1) : path;
    }
    return "/" + path.split("/").filter(Boolean).at(-1);
}
export interface TransferLocation {
    available: boolean;
    folder_path?: string;
    folder_label?: string;
    item_id?: string | null;
    item_name?: string | null;
    display_path?: string;
    reason?: string;
}
export interface FolderUploadMetadata {
    id: string;
    name: string;
    root_path: string;
    created_at: number;
}
export type PdfPasswordOperation = "add" | "change" | "remove";

export type StageKind =
    "upload" | "workspace" | "url_import" | "bot_intake" | "delete" | "copy";

export type StageState =
    | "queued"
    | "waiting"
    | "active"
    | "finalizing"
    | "cleanup_pending"
    | "completed"
    | "failed"
    | "interrupted"
    | "cancelled";

export type WaitReason =
    | "telegram_reconnect"
    | "staging_space"
    | "server_memory"
    | "source_queue"
    | "retry_backoff"
    | "file_selection"
    | "backup_check"
    | "active_uploads"
    | "password_required"
    | "intake_review"
    | "intake_cleanup";

export type WorkspaceKind = "archive" | "extract" | "pdf_password" | "torrent";

export interface Job {
    history_cleared?: boolean;
    retained?: boolean;
    bot_intake_cleanup_pending?: boolean;
    bot_intake_review_required?: boolean;
    interrupted_upload_recovery?:
        | "staged"
        | "finish_saving"
        | "original_required"
        | "restore_staging"
        | "start_again";
    /** The upload that sent this interrupted file again. */
    replaced_by?: string;
    archive_password_required?: boolean;
    pdf_password_operation?: PdfPasswordOperation;
    folder_upload?: FolderUploadMetadata;
    queue?: { position: number; estimated_wait_seconds: number | null } | null;
    telegram_parts?: { total: number; stored: number };
    torrent_files?: { total: number; completed: number };
    /** Files of an extraction: planned, saved so far, and left out by reason. */
    archive_files?: {
        total: number;
        saved: number;
        skipped?: Record<string, number>;
    };
    /** Offered while a multi-file torrent waits for the owner to choose files. */
    torrent_choice?: { path: string; size: number }[];
    location?: TransferLocation;
    webdav?: { password_name?: string | null };
    id: string;
    status: string;
    phase: string;
    stage_kind?: StageKind;
    stage_state?: StageState;
    stage_phase?: string;
    wait_reason?: WaitReason | null;
    workspace_kind?: WorkspaceKind | null;
    is_waiting?: boolean;
    is_byte_transfer?: boolean;
    is_terminal?: boolean;
    is_retryable?: boolean;
    retry_help?: string;
    current: number;
    total: number;
    percentage?: number;
    error?: string | null;
    name?: string;
    destination?: string;
    kind?: string;
    retry_at?: number | null;
    source_attempt?: number;
    source_max_attempts?: number;
    source_stalled?: boolean;
    created_at?: number;
    started_at?: number | null;
    updated_at?: number;
    finished_at?: number | null;
    elapsed_seconds?: number;
    speed_bytes_per_second?: number | null;
    eta_seconds?: number | null;
    progress_updated_at?: number | null;
    download_mode?: "full" | "warm" | "queued" | "waiting_storage";
}
/** The job list, or only what changed since an earlier `revision` of it. */
export interface JobChanges {
    jobs: Job[];
    revision?: string;
    removed?: string[];
    complete?: boolean;
}
/** One item of a group cancellation. Refused items carry an error. */
export interface CancelledTransfer {
    id: string;
    status: number;
    job?: Job | null;
    error?: string;
    code?: string;
}
/** One link of a group import. Refused links carry an error. */
export interface LinkImportResult {
    client_request_id: string;
    status: number;
    id?: string;
    data?: Job;
    error?: string;
    code?: string;
}
export interface TransferTaskHistoryPage {
    jobs: Job[];
    page: number;
    page_size: number;
    total_tasks: number;
    total_pages: number;
    has_more: boolean;
}
export interface UploadSnapshot {
    state?: string;
    folder_upload?: FolderUploadMetadata;
    parent_id?: string;
    id: string;
    offset: number;
    total_size: number;
    chunk_size: number;
    expires_at?: string;
    checksums?: { offset: number; size: number; sha256: string }[];
}
export interface Share {
    kind?: "share" | "download";
    label?: string;
    id?: string;
    node_id?: string;
    path: string;
    name?: string;
    created_at: string;
    expires_at: string | number | null;
    type?: "file" | "folder";
    size?: number;
    folder_path?: string;
    folder_label?: string;
    copyable?: boolean;
    password_required?: boolean;
    open_count?: number;
    opens_since?: string | null;
}
export interface PublicConfig {
    demo_data?: boolean;
    demo_mode?: boolean;
    demo_read_only?: boolean;
    demo_admin?: boolean;
    demo_open?: boolean;
    max_file_size: number;
    timezone?: string;
}
/** A pinned backup that this installation did not make. */
export interface PinConflict {
    channel: "main" | "backup";
    message_id: number;
    created_at: string | null;
    files: number | null;
    readable: boolean;
    same_drive: boolean;
}
export interface DriveProtection {
    pin_conflicts?: PinConflict[];
    standalone_backup?: {
        last_trigger: "manual" | "scheduled" | null;
        next_eligible_at: number | null;
        retry_pending: boolean;
        retry_after: number | null;
    };
    independent_backup?: {
        enabled: boolean;
        phase: string | null;
        protected_revision: number | null;
        last_success_at: string | null;
        error: {
            code?: string;
            detail?: string;
            retry_at?: number | null;
        } | null;
    };
    summary?: {
        restore_point_at: string | null;
        restore_point_revision: number;
        unprotected_changes: number;
    };
    backend?: "mongodb";
    backup_error?: string | null;
    recovery_required?: boolean;
    code?: string;
    state: "protected" | "pending" | "error";
    metadata_revision: number;
    protected_revision: number;
    checkpoint_message_id?: number | null;
    last_success_at?: string | null;
    error?: string | null;
}
export interface ServerStatus {
    recovery?: DriveProtection | null;
    telegram_ready?: boolean;
    telegram_issues?: { code: string; detail: string }[];
    admission_paused?: boolean;
    backup?: { status: string }[];
    [key: string]: unknown;
}
export type View =
    | "recent"
    | "starred"
    | "files"
    | "trash"
    | "shares"
    | "activity"
    | "logs"
    | "connections"
    | "storage"
    | "settings"
    | "preloads"
    | "performance";
export function itemPath(item: DriveItem): string {
    const parent = item.path.endsWith("/") ? item.path.slice(0, -1) : item.path;
    return parent + "/" + item.id;
}
const byteNumberFormat = new Intl.NumberFormat(undefined, {
    maximumFractionDigits: 2,
});
export function formatBytes(value: number | undefined): string {
    if (value === undefined || !Number.isFinite(value) || value < 0) return "—";
    if (value < 1024) return byteNumberFormat.format(value) + " B";
    const exponent = Math.min(Math.floor(Math.log(value) / Math.log(1024)), 4);
    return (
        byteNumberFormat.format(value / 1024 ** exponent) +
        " " +
        ["B", "KB", "MB", "GB", "TB"][exponent]
    );
}
/** The browser's own timezone, used until the server names the drive's. */
function browserTimezone(): string {
    try {
        return new Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    } catch {
        return "UTC";
    }
}
let instanceTimezone = browserTimezone();
let timezoneConfirmed = false;
const timezoneListeners = new Set<() => void>();
// Building an Intl formatter costs far more than using one, and every file row
// formats a date. The cache lasts until the drive's timezone changes.
const dateFormats = new Map<string, Intl.DateTimeFormat>();
/** A shared formatter in the drive's timezone. `key` must name the options. */
export function dateFormat(
    key: string,
    options: Intl.DateTimeFormatOptions,
    locale?: string,
): Intl.DateTimeFormat {
    let format = dateFormats.get(key);
    if (!format) {
        format = new Intl.DateTimeFormat(locale, {
            ...options,
            timeZone: instanceTimezone,
        });
        dateFormats.set(key, format);
    }
    return format;
}
export function getTimezone(): string {
    return instanceTimezone;
}
/** Whether the server has named the timezone that dates are entered in. */
export function timezoneReady(): boolean {
    return timezoneConfirmed;
}
export function subscribeTimezone(listener: () => void): () => void {
    timezoneListeners.add(listener);
    return () => timezoneListeners.delete(listener);
}
export function setTimezone(value: string) {
    let next = browserTimezone();
    let confirmed = false;
    try {
        new Intl.DateTimeFormat(undefined, { timeZone: value });
        if (value) {
            next = value;
            confirmed = true;
        }
    } catch {
        // The browser does not know this zone; keep showing local dates.
    }
    if (next === instanceTimezone && confirmed === timezoneConfirmed) return;
    instanceTimezone = next;
    timezoneConfirmed = confirmed;
    dateFormats.clear();
    for (const listener of timezoneListeners) listener();
}
function instanceDateTimeText(date: Date): string {
    const parts = Object.fromEntries(
        dateFormat(
            "input",
            {
                calendar: "iso8601",
                numberingSystem: "latn",
                year: "numeric",
                month: "2-digit",
                day: "2-digit",
                hour: "2-digit",
                minute: "2-digit",
                second: "2-digit",
                hourCycle: "h23",
            },
            "en",
        )
            .formatToParts(date)
            .map(({ type, value }) => [type, value]),
    );
    return `${(parts.year ?? "").padStart(4, "0")}-${parts.month ?? ""}-${parts.day ?? ""}T${parts.hour ?? ""}:${parts.minute ?? ""}:${parts.second ?? ""}`;
}
export function formatDateTimeInput(
    value: string | number | null | undefined,
): string {
    if (value == null || value === "") return "";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    return Number.isNaN(date.getTime())
        ? ""
        : instanceDateTimeText(date).slice(0, 16);
}
export function dateTimeInputToISO(text: string): string {
    const wallMilliseconds = Date.parse(text + "Z");
    if (
        !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(text) ||
        text.startsWith("0000-") ||
        !Number.isFinite(wallMilliseconds) ||
        new Date(wallMilliseconds).toISOString().slice(0, 16) !== text
    )
        throw new Error(
            `Choose a valid expiry date and time in ${instanceTimezone}.`,
        );
    const matches = new Set<number>();
    // Test offsets on both sides of a clock change; never guess through a gap/fold.
    for (const days of [-2, 0, 2]) {
        const sampleMilliseconds = wallMilliseconds + days * 86400000;
        const offsetMilliseconds =
            Date.parse(
                instanceDateTimeText(new Date(sampleMilliseconds)) + "Z",
            ) - sampleMilliseconds;
        if (!Number.isFinite(offsetMilliseconds)) continue;
        const candidate = wallMilliseconds - offsetMilliseconds;
        if (instanceDateTimeText(new Date(candidate)) === text + ":00")
            matches.add(candidate);
    }
    const [match] = matches;
    if (matches.size !== 1 || match === undefined)
        throw new Error(
            `That time ${matches.size ? "occurs twice" : "does not exist"} in ${instanceTimezone} because the clocks change. Choose another expiry time.`,
        );
    return new Date(match).toISOString();
}
export function formatTimestamp(
    value: string | number | null | undefined,
): string {
    if (!value) return "—";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    if (Number.isNaN(date.getTime())) return "—";
    const offset = dateFormat("offset", { timeZoneName: "longOffset" }, "en")
        .formatToParts(date)
        .find((part) => part.type === "timeZoneName")!
        .value.replace(/^GMT/, "UTC");
    return dateFormat("timestamp", { dateStyle: "medium", timeStyle: "long" })
        .formatToParts(date)
        .map((part) => (part.type === "timeZoneName" ? offset : part.value))
        .join("");
}
export function formatDate(value: string | number | null | undefined): string {
    if (!value) return "—";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    return Number.isNaN(date.getTime())
        ? "—"
        : dateFormat("date", { dateStyle: "medium" }).format(date);
}
/** The time of day, with the date unless it is today. */
export function formatTime(seconds: number, now = Date.now()): string {
    const date = new Date(seconds * 1000);
    const time = dateFormat("time", { timeStyle: "short" }).format(date);
    const day = formatDate(seconds);
    return day === formatDate(now / 1000) ? time : `${day}, ${time}`;
}
export function formatShortDate(
    value: string | number | null | undefined,
): string {
    if (!value) return "";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    if (Number.isNaN(date.getTime())) return "";
    const year = dateFormat("year", { year: "numeric" }, "en");
    return (
        year.format(date) === year.format(new Date())
            ? dateFormat("day", { month: "short", day: "numeric" })
            : dateFormat("day-year", {
                  month: "short",
                  day: "numeric",
                  year: "numeric",
              })
    ).format(date);
}
const mediaRequests = new Map<string, string>();
export function mediaRequestId(path: string, auth = ""): string {
    const key = path + "\0" + auth;
    let id = mediaRequests.get(key);
    if (!id) {
        id = crypto.randomUUID().replaceAll("-", "_");
        mediaRequests.set(key, id);
        if (mediaRequests.size > 256)
            mediaRequests.delete(mediaRequests.keys().next().value!);
    }
    return id;
}
export function fileUrl(path: string, auth = "", download = false): string {
    const search = new URLSearchParams({ path });
    search.set("request_id", mediaRequestId(path, auth));
    if (auth) search.set("auth", auth);
    if (download) search.set("download", "1");
    return "/file?" + search.toString();
}

export interface PreviewDescriptor {
    kind: "text" | "pdf" | "video" | "archive" | "unsupported";
    size: number;
    text?: string;
    language?: string;
    truncated?: boolean;
    reason?: string;
    url?: string;
}

export interface FolderTreeRequest {
    destination: string;
    root_name: string;
    folders: string[][];
    client_request_id: string;
}
export interface FolderTreeResponse {
    root: DriveItem;
    folders: Record<string, string>;
}

export interface ManagedClient {
    id: string;
    label: string;
    display_name?: string | null;
    username?: string | null;
    connection_check?: "queued" | "checking" | "waiting" | "passed" | "failed";
    connection_check_error?: string | null;
    connection_checked_at?: number | null;
    connection_retry_at?: number | null;
    identity_refreshing?: boolean;
    identity_retry_at?: number | null;
    kind: "bot" | "user";
    enabled: boolean;
    configured: boolean;
    connected: boolean | null;
    healthy: boolean;
    premium: boolean | null;
    active_leases: number;
    error: string | null;
    error_code?: string | null;
}
export interface StorageCapacity {
    filesystem: {
        available: boolean;
        total_bytes: number | null;
        used_bytes: number | null;
        free_bytes: number | null;
    };
    backing: {
        configured: boolean;
        available: boolean;
        total_bytes: number | null;
        used_bytes: number | null;
        free_bytes: number | null;
    };
    effective: {
        total_bytes?: number | null;
        available: boolean;
        free_bytes: number | null;
        headroom_bytes: number | null;
    };
    scope: string;
}
export interface ManagementStats {
    files: number;
    folders: number;
    total_bytes: number;
    trashed_files: number;
    trashed_bytes: number;
    active_jobs: number;
    queued_jobs: number;
    failed_jobs: number;
}
export interface StagingDiskStats {
    staging_budget_bytes: number;
    staging_reserved_bytes: number | null;
    staging_sampled_at?: number;
    disk_sampled_at?: number;
    reported_at?: number;
    free_disk_bytes: number | null;
    disk_capacity?: StorageCapacity;
}
export type MainBotState =
    | "connected"
    | "reconnecting"
    | "credentials_revoked"
    | "missing_permissions"
    | "unavailable"
    | "off"
    | "not_configured";
export interface MainBotStatus {
    state: MainBotState;
    error: string | null;
    display_name: string | null;
    username: string | null;
}
export interface ManagedMainBot extends MainBotStatus {
    /** False while MAIN_BOT_TOKEN still applies. */
    saved: boolean;
    /** The Storage Bot row which is the same Telegram bot. */
    storage_client_id: string | null;
    checking: boolean;
    /** Turning the bot off or switching to another one cancels these. */
    pending_imports: number;
}
export interface MainBotUpdate {
    credential?: string;
    enabled?: boolean;
    /** How many pending imports the owner agreed to cancel. */
    cancel_imports?: number;
}
export interface ManagementSettings {
    revision: number;
    applied_revision: number;
    api_id: number;
    api_hash_configured: boolean;
    storage_channel: number;
    storage_channel_error?: string | null;
    clients: ManagedClient[];
    active_clients: Omit<ManagedClient, "enabled" | "configured">[];
    main_bot: ManagedMainBot;
    stats: ManagementStats;
    recovery?: DriveProtection | null;
}
export interface ManagedClientUpdate {
    id?: string;
    label: string;
    kind: "bot" | "user";
    enabled: boolean;
    credential?: string;
}
export interface ManagementUpdate {
    expected_revision: number;
    api_id?: number;
    api_hash?: string;
    clients?: ManagedClientUpdate[];
    main_bot?: MainBotUpdate;
}

export interface PremiumChallenge {
    challenge_id: string;
    stage: "code" | "password";
    expires_in_seconds: number;
}
export type PremiumVerification =
    | PremiumChallenge
    | {
          stage: "complete";
          settings: ManagementSettings;
      };

export interface SearchResults {
    items: DriveItem[];
    query: string;
    has_more: boolean;
    next_offset: number | null;
    /** Matches found, at most 1,000. */
    total?: number;
    /** More than 1,000 names matched; only the first 1,000 are ranked. */
    capped?: boolean;
    /** The shared folder that a visitor's search covered. */
    share_home?: string;
}

/** A shared unit keeps precise progress counters compact in narrow columns. */
export function formatByteProgress(current: number, total: number): string {
    const sent = formatBytes(current);
    if (!Number.isFinite(total) || total <= 0) return sent;
    const full = formatBytes(total);
    const unit = sent.slice(sent.lastIndexOf(" ") + 1);
    return full.endsWith(" " + unit)
        ? sent.slice(0, sent.lastIndexOf(" ")) + " / " + full
        : sent + " / " + full;
}
export function remainingBytesHint(current: number, total: number): string {
    return Number.isFinite(current) &&
        Number.isFinite(total) &&
        total > 0 &&
        current >= total * 0.95 &&
        current < total
        ? formatBytes(total - current) + " remaining"
        : "";
}

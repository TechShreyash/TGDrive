import { request } from "../../shared/api";

export type ReaderKind = "video" | "pdf";
export type ReaderProgressMode = "server" | "share" | "demo" | "unavailable";
export type LocalProgressScope = "share" | "demo";

export interface VideoPosition {
    position_seconds: number;
    duration_seconds: number;
    updated_at: number;
}

export interface PdfPosition {
    page_number: number;
    page_count: number;
    updated_at: number;
}

export type ReaderPosition<K extends ReaderKind = ReaderKind> =
    K extends "video" ? VideoPosition : PdfPosition;

export type ReaderSnapshot<K extends ReaderKind = ReaderKind> =
    K extends "video"
        ? { position_seconds: number; duration_seconds: number }
        : { page_number: number; page_count: number };

export interface ProgressSessionResponse {
    session_id: string;
    generation: string;
    progress: unknown;
    save_interval_seconds: number;
}

export interface ProgressTransport {
    read(
        fileId: string,
        kind: ReaderKind,
        signal: AbortSignal,
    ): Promise<{ progress: unknown }>;
    readGeneration(
        fileId: string,
        kind: ReaderKind,
        signal: AbortSignal,
    ): Promise<{ generation: string | null }>;
    beginSession(
        fileId: string,
        kind: ReaderKind,
        expectedGeneration: string | null,
    ): Promise<ProgressSessionResponse>;
    save(
        fileId: string,
        kind: ReaderKind,
        body: Record<string, unknown>,
        final: boolean,
    ): Promise<{ progress: unknown }>;
    summaries(
        kind: ReaderKind,
        fileIds: string[],
        signal: AbortSignal,
    ): Promise<{ progress: unknown }>;
}

export type OwnershipRecords = [fileId: string, writerId: string][];

export interface BrowserStoragePort {
    getItem(key: string): string | null;
    setItem(key: string, value: string): void;
    removeItem(key: string): void;
    claimOwnership(
        scopeKey: string,
        update: (owners: OwnershipRecords) => OwnershipRecords,
    ): Promise<void>;
    dispatchEvent(event: Event): void;
    nowSeconds(): number;
    monotonicNowMs(): number;
    randomId(): string;
    onForeground(callback: () => void): () => void;
}

export interface ReaderProgressOptions<K extends ReaderKind> {
    fileId: string;
    kind: K;
    /** What messages call the file. Audio positions are stored like video. */
    media?: "video" | "audio";
    mode: ReaderProgressMode | null;
    onProblem: (message: string) => void;
    observedGeneration?: string | null;
    transport?: ProgressTransport;
    storage?: BrowserStoragePort;
}

export interface ProgressStrategy<K extends ReaderKind> {
    readonly closed: boolean;
    readonly generation: string | null | undefined;
    load(signal: AbortSignal): Promise<ReaderPosition<K> | null>;
    observeActivation(explicit?: boolean): void;
    start(): Promise<void>;
    save(snapshot: ReaderSnapshot<K>): Promise<void>;
    pagehide(persisted: boolean, snapshot?: ReaderSnapshot<K>): void;
    close(snapshot?: ReaderSnapshot<K>): void;
}

export interface ReaderProgress<
    K extends ReaderKind,
> extends ProgressStrategy<K> {
    readonly kind: K;
}

export const VIDEO_POSITION_CHANGED = "tgdrive:video-position-changed";
export const LEGACY_VIDEO_PREFIX = "tgdrive.video.position.v1:";
export const LOCAL_LIMIT = 200;
export const MAX_LOCAL_JSON_BYTES = 128 * 1024;
export const MAX_PDF_PAGES = 10_000;
export const MAX_SUMMARY_FILES = 128;

export function progressUrl(fileId: string, kind: ReaderKind): string {
    return (
        "/api/v1/files/" +
        encodeURIComponent(fileId) +
        "/progress?kind=" +
        encodeURIComponent(kind)
    );
}

export function sessionUrl(fileId: string, kind: ReaderKind): string {
    return (
        "/api/v1/files/" +
        encodeURIComponent(fileId) +
        "/progress/session?kind=" +
        encodeURIComponent(kind)
    );
}

export function videoLocalKey(
    fileId: string,
    scope: LocalProgressScope,
): string {
    return "tgdrive.video.position.v2:" + scope + ":" + fileId;
}

export function videoSummariesKey(scope: LocalProgressScope): string {
    return "tgdrive.video.summaries.v1:" + scope;
}

export function pdfPositionsKey(scope: LocalProgressScope): string {
    return "tgdrive.pdf.positions.v1:" + scope;
}

export function ownerKey(
    kind: ReaderKind,
    scope: LocalProgressScope,
    fileId: string,
): string {
    return "tgdrive.reader-owner:" + kind + ":" + scope + ":" + fileId;
}

export function finalSlotKey(key: string, writerId: string): string {
    return key + ":" + writerId;
}

export function validGeneration(value: unknown): value is string {
    return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

export function validSessionId(value: unknown): value is string {
    return typeof value === "string" && /^[A-Za-z0-9_-]{32}$/.test(value);
}

export function validFileId(value: unknown): value is string {
    return typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value);
}

function validateVideoSnapshot(
    value: unknown,
): { position_seconds: number; duration_seconds: number } | null {
    if (!value || typeof value !== "object") return null;
    const row = value as Partial<VideoPosition>;
    if (
        typeof row.position_seconds !== "number" ||
        !Number.isFinite(row.position_seconds) ||
        row.position_seconds < 0 ||
        typeof row.duration_seconds !== "number" ||
        !Number.isFinite(row.duration_seconds) ||
        row.duration_seconds <= 0 ||
        row.position_seconds > row.duration_seconds
    )
        return null;
    return {
        position_seconds: row.position_seconds,
        duration_seconds: row.duration_seconds,
    };
}

function validatePdfSnapshot(
    value: unknown,
): { page_number: number; page_count: number } | null {
    if (!value || typeof value !== "object") return null;
    const row = value as Partial<PdfPosition>;
    if (
        typeof row.page_number !== "number" ||
        typeof row.page_count !== "number" ||
        !Number.isInteger(row.page_number) ||
        !Number.isInteger(row.page_count) ||
        row.page_number < 1 ||
        row.page_count < row.page_number ||
        row.page_count > MAX_PDF_PAGES
    )
        return null;
    return { page_number: row.page_number, page_count: row.page_count };
}

export function validateSnapshot<K extends ReaderKind>(
    kind: K,
    snapshot: ReaderSnapshot<K> | undefined,
): ReaderSnapshot<K> | null {
    return (
        kind === "video"
            ? validateVideoSnapshot(snapshot)
            : validatePdfSnapshot(snapshot)
    ) as ReaderSnapshot<K> | null;
}

function parseUpdatedAt(value: unknown): number | null {
    if (!value || typeof value !== "object") return null;
    const updated = (value as { updated_at?: unknown }).updated_at;
    return typeof updated === "number" &&
        Number.isFinite(updated) &&
        updated >= 0
        ? updated
        : null;
}

export function parseVideoPosition(value: unknown): VideoPosition | null {
    if (value === null) return null;
    const snapshot = validateVideoSnapshot(value);
    const updated_at = parseUpdatedAt(value);
    if (!snapshot || updated_at === null)
        throw new Error("The saved video position could not be verified.");
    return { ...snapshot, updated_at };
}

export function parsePdfPosition(value: unknown): PdfPosition | null {
    if (value === null) return null;
    const snapshot = validatePdfSnapshot(value);
    const updated_at = parseUpdatedAt(value);
    if (!snapshot || updated_at === null)
        throw new Error("The saved PDF page could not be verified.");
    return { ...snapshot, updated_at };
}

export function parsePosition<K extends ReaderKind>(
    kind: K,
    value: unknown,
): ReaderPosition<K> | null {
    return (
        kind === "video" ? parseVideoPosition(value) : parsePdfPosition(value)
    ) as ReaderPosition<K> | null;
}

export function parseJsonMap<T extends { updated_at: number }>(
    raw: string | null,
    validate: (value: unknown) => T | null,
): Record<string, T> {
    if (!raw || raw.length > MAX_LOCAL_JSON_BYTES) return {};
    try {
        const parsed: unknown = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
            return {};
        const rows: [string, T][] = [];
        for (const [id, value] of Object.entries(parsed)) {
            if (!validFileId(id)) continue;
            try {
                const validated = validate(value);
                if (validated !== null) rows.push([id, validated]);
            } catch {
                /* Drop invalid entries while keeping valid history intact. */
            }
        }
        rows.sort(([, a], [, b]) => a.updated_at - b.updated_at);
        return Object.fromEntries(rows.slice(-LOCAL_LIMIT));
    } catch {
        return {};
    }
}

export function dispatchVideoPosition(
    dispatchEvent: (event: Event) => void,
    fileId: string,
    mode: "server" | LocalProgressScope,
    value: unknown,
): void {
    try {
        const saved = parseVideoPosition(value);
        if (saved)
            dispatchEvent(
                new CustomEvent(VIDEO_POSITION_CHANGED, {
                    detail: { fileId, mode, position: saved },
                }),
            );
    } catch {
        /* Invalid position announcements are dropped silently. */
    }
}

export const defaultProgressTransport: ProgressTransport = {
    read: (fileId, kind, signal) =>
        request<{ progress: unknown }>(progressUrl(fileId, kind), undefined, {
            signal,
            cache: "no-store",
            notifySessionExpiry: false,
        }),
    readGeneration: (fileId, kind, signal) =>
        request<{ generation: string | null }>(
            sessionUrl(fileId, kind),
            undefined,
            {
                cache: "no-store",
                signal,
                notifySessionExpiry: false,
            },
        ),
    beginSession: (fileId, kind, expectedGeneration) =>
        request<ProgressSessionResponse>(
            sessionUrl(fileId, kind),
            { expected_generation: expectedGeneration },
            { method: "POST", keepalive: true, notifySessionExpiry: false },
        ),
    save: (fileId, kind, body, final) =>
        request<{ progress: unknown }>(progressUrl(fileId, kind), body, {
            method: "PUT",
            keepalive: final,
            notifySessionExpiry: false,
        }),
    summaries: (kind, fileIds, signal) =>
        request<{ progress: unknown }>(
            "/api/v1/progress/summaries",
            { kind, file_ids: fileIds },
            { signal, cache: "no-store", notifySessionExpiry: false },
        ),
};

let ownershipDbPromise: Promise<IDBDatabase> | undefined;

function openOwnershipDatabase(): Promise<IDBDatabase> {
    ownershipDbPromise ??= new Promise<IDBDatabase>((resolve, reject) => {
        const open = indexedDB.open("tgdrive.reader-ownership", 1);
        open.onupgradeneeded = () => open.result.createObjectStore("owners");
        open.onsuccess = () => resolve(open.result);
        open.onerror = () => reject(open.error);
    }).catch((error) => {
        ownershipDbPromise = undefined;
        throw error;
    });
    return ownershipDbPromise;
}

export function defaultBrowserStoragePort(): BrowserStoragePort {
    return {
        getItem: (key) => localStorage.getItem(key),
        setItem: (key, value) => localStorage.setItem(key, value),
        removeItem: (key) => localStorage.removeItem(key),
        claimOwnership: async (scopeKey, update) => {
            const db = await openOwnershipDatabase();
            await new Promise<void>((resolve, reject) => {
                const transaction = db.transaction("owners", "readwrite");
                const store = transaction.objectStore("owners");
                const read = store.get(scopeKey);
                read.onsuccess = () => {
                    try {
                        const updated = update(
                            Array.isArray(read.result)
                                ? (read.result as OwnershipRecords)
                                : [],
                        );
                        store.put(updated, scopeKey);
                    } catch (error) {
                        transaction.abort();
                        reject(error);
                    }
                };
                transaction.oncomplete = () => resolve();
                transaction.onabort = () => reject(transaction.error);
            });
        },
        dispatchEvent: (event) => {
            if (typeof window !== "undefined") window.dispatchEvent(event);
        },
        nowSeconds: () => Date.now() / 1000,
        monotonicNowMs: () => performance.now(),
        randomId: () =>
            Array.from(crypto.getRandomValues(new Uint32Array(4))).join("-"),
        onForeground: (callback) => {
            const onVisibility = () => {
                if (!document.hidden) callback();
            };
            if (typeof window !== "undefined")
                window.addEventListener("focus", callback);
            if (typeof document !== "undefined")
                document.addEventListener("visibilitychange", onVisibility);
            return () => {
                if (typeof window !== "undefined")
                    window.removeEventListener("focus", callback);
                if (typeof document !== "undefined")
                    document.removeEventListener(
                        "visibilitychange",
                        onVisibility,
                    );
            };
        },
    };
}

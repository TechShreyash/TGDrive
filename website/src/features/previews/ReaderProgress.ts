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

export interface VideoPositionChange {
    fileId: string;
    mode: "server" | LocalProgressScope;
    position: VideoPosition;
}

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
    mode: ReaderProgressMode | null;
    onProblem: (message: string) => void;
    observedGeneration?: string | null;
    transport?: ProgressTransport;
    storage?: BrowserStoragePort;
}

export interface ReaderProgress<K extends ReaderKind> {
    readonly kind: K;
    readonly closed: boolean;
    readonly generation: string | null | undefined;
    load(signal: AbortSignal): Promise<ReaderPosition<K> | null>;
    observeActivation(explicit?: boolean): void;
    start(): Promise<void>;
    save(snapshot: ReaderSnapshot<K>): Promise<void>;
    pagehide(persisted: boolean, snapshot?: ReaderSnapshot<K>): void;
    close(snapshot?: ReaderSnapshot<K>): void;
}

export const VIDEO_POSITION_CHANGED = "tgdrive:video-position-changed";

const LEGACY_VIDEO_PREFIX = "tgdrive.video.position.v1:";
const LOCAL_LIMIT = 200;
const MAX_LOCAL_JSON_BYTES = 128 * 1024;
const MAX_PDF_PAGES = 10_000;
const MAX_SUMMARY_FILES = 128;

const closingSaves = new Map<string, Promise<void>>();
let ownershipDbPromise: Promise<IDBDatabase> | undefined;

function progressUrl(fileId: string, kind: ReaderKind): string {
    return (
        "/api/v1/files/" +
        encodeURIComponent(fileId) +
        "/progress?kind=" +
        encodeURIComponent(kind)
    );
}

function sessionUrl(fileId: string, kind: ReaderKind): string {
    return (
        "/api/v1/files/" +
        encodeURIComponent(fileId) +
        "/progress/session?kind=" +
        encodeURIComponent(kind)
    );
}

function closingSaveKey(fileId: string, kind: ReaderKind): string {
    return kind + ":" + fileId;
}

function videoLocalKey(fileId: string, scope: LocalProgressScope): string {
    return "tgdrive.video.position.v2:" + scope + ":" + fileId;
}

function videoSummariesKey(scope: LocalProgressScope): string {
    return "tgdrive.video.summaries.v1:" + scope;
}

function pdfPositionsKey(scope: LocalProgressScope): string {
    return "tgdrive.pdf.positions.v1:" + scope;
}

function ownerKey(
    kind: ReaderKind,
    scope: LocalProgressScope,
    fileId: string,
): string {
    return "tgdrive.reader-owner:" + kind + ":" + scope + ":" + fileId;
}

function finalSlotKey(key: string, writerId: string): string {
    return key + ":" + writerId;
}

function validGeneration(value: unknown): value is string {
    return typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
}

function validSessionId(value: unknown): value is string {
    return typeof value === "string" && /^[A-Za-z0-9_-]{32}$/.test(value);
}

function validFileId(value: unknown): value is string {
    return typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value);
}

export function formatVideoTime(seconds: number): string {
    const whole = Math.floor(Math.max(0, seconds));
    const hours = Math.floor(whole / 3600);
    const minutes = Math.floor((whole % 3600) / 60);
    const remaining = String(whole % 60).padStart(2, "0");
    return hours > 0
        ? `${hours}:${String(minutes).padStart(2, "0")}:${remaining}`
        : `${minutes}:${remaining}`;
}

export function savedVideoResumeTime(time: number, duration: number): number {
    return Number.isFinite(time) &&
        Number.isFinite(duration) &&
        duration > 0 &&
        time > 2 &&
        duration - time > 2
        ? time
        : 0;
}

export function pdfResumePage(
    saved: PdfPosition | null,
    pageCount: number,
): number | null {
    return saved && saved.page_count === pageCount ? saved.page_number : null;
}

function parseVideoPosition(value: unknown): VideoPosition | null {
    if (value === null) return null;
    const row = value as Partial<VideoPosition> | undefined;
    if (
        !row ||
        typeof row !== "object" ||
        typeof row.position_seconds !== "number" ||
        !Number.isFinite(row.position_seconds) ||
        row.position_seconds < 0 ||
        typeof row.duration_seconds !== "number" ||
        !Number.isFinite(row.duration_seconds) ||
        row.duration_seconds <= 0 ||
        row.position_seconds > row.duration_seconds ||
        typeof row.updated_at !== "number" ||
        !Number.isFinite(row.updated_at) ||
        row.updated_at < 0
    )
        throw new Error("The saved video position could not be verified.");
    return {
        position_seconds: row.position_seconds,
        duration_seconds: row.duration_seconds,
        updated_at: row.updated_at,
    };
}

function parsePdfPosition(value: unknown): PdfPosition | null {
    if (value === null) return null;
    const row = value as Partial<PdfPosition> | undefined;
    if (
        !row ||
        typeof row !== "object" ||
        !Number.isInteger(row.page_number) ||
        !Number.isInteger(row.page_count) ||
        row.page_number! < 1 ||
        row.page_count! < row.page_number! ||
        row.page_count! > MAX_PDF_PAGES ||
        typeof row.updated_at !== "number" ||
        !Number.isFinite(row.updated_at) ||
        row.updated_at < 0
    )
        throw new Error("The saved PDF page could not be verified.");
    return {
        page_number: row.page_number!,
        page_count: row.page_count!,
        updated_at: row.updated_at,
    };
}

function parsePosition<K extends ReaderKind>(
    kind: K,
    value: unknown,
): ReaderPosition<K> | null {
    return (
        kind === "video" ? parseVideoPosition(value) : parsePdfPosition(value)
    ) as ReaderPosition<K> | null;
}

function validateSnapshot<K extends ReaderKind>(
    kind: K,
    snapshot: ReaderSnapshot<K> | undefined,
): ReaderSnapshot<K> | null {
    if (!snapshot || typeof snapshot !== "object") return null;
    if (kind === "video") {
        const video = snapshot as {
            position_seconds: number;
            duration_seconds: number;
        };
        if (
            !Number.isFinite(video.position_seconds) ||
            video.position_seconds < 0 ||
            !Number.isFinite(video.duration_seconds) ||
            video.duration_seconds <= 0 ||
            video.position_seconds > video.duration_seconds
        )
            return null;
        return {
            position_seconds: video.position_seconds,
            duration_seconds: video.duration_seconds,
        } as ReaderSnapshot<K>;
    }
    const pdf = snapshot as { page_number: number; page_count: number };
    if (
        !Number.isInteger(pdf.page_number) ||
        !Number.isInteger(pdf.page_count) ||
        pdf.page_number < 1 ||
        pdf.page_count < pdf.page_number ||
        pdf.page_count > MAX_PDF_PAGES
    )
        return null;
    return {
        page_number: pdf.page_number,
        page_count: pdf.page_count,
    } as ReaderSnapshot<K>;
}

export function videoPositionChange(event: Event): VideoPositionChange | null {
    try {
        if (!(event instanceof CustomEvent)) return null;
        const value = event.detail;
        if (
            !value ||
            typeof value !== "object" ||
            Array.isArray(value) ||
            !validFileId(value.fileId) ||
            !["server", "share", "demo"].includes(value.mode)
        )
            return null;
        const saved = parseVideoPosition(value.position);
        return saved
            ? { fileId: value.fileId, mode: value.mode, position: saved }
            : null;
    } catch {
        return null;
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

class SafeStorageAdapter {
    private failed = false;

    constructor(
        private readonly port: BrowserStoragePort,
        private readonly onUnavailable?: () => void,
    ) {}

    get isUnavailable(): boolean {
        return this.failed;
    }

    private markUnavailable(): void {
        if (this.failed) return;
        this.failed = true;
        this.onUnavailable?.();
    }

    getItem(key: string): { ok: boolean; value: string | null } {
        try {
            return { ok: true, value: this.port.getItem(key) };
        } catch {
            this.markUnavailable();
            return { ok: false, value: null };
        }
    }

    setItem(key: string, value: string): boolean {
        try {
            this.port.setItem(key, value);
            return true;
        } catch {
            this.markUnavailable();
            return false;
        }
    }

    removeItem(key: string): boolean {
        try {
            this.port.removeItem(key);
            return true;
        } catch {
            this.markUnavailable();
            return false;
        }
    }

    async claimOwnership(
        scopeKey: string,
        update: (owners: OwnershipRecords) => OwnershipRecords,
    ): Promise<boolean> {
        try {
            await this.port.claimOwnership(scopeKey, update);
            return true;
        } catch {
            this.markUnavailable();
            return false;
        }
    }

    dispatchVideoPosition(
        fileId: string,
        mode: "server" | LocalProgressScope,
        value: unknown,
    ): void {
        try {
            const saved = parseVideoPosition(value);
            if (saved)
                this.port.dispatchEvent(
                    new CustomEvent(VIDEO_POSITION_CHANGED, {
                        detail: { fileId, mode, position: saved },
                    }),
                );
        } catch {
            /* Invalid position announcements are dropped silently. */
        }
    }

    nowSeconds(): number {
        return this.port.nowSeconds();
    }

    monotonicNowMs(): number {
        return this.port.monotonicNowMs();
    }

    randomId(): string {
        return this.port.randomId();
    }

    onForeground(callback: () => void): () => void {
        return this.port.onForeground(callback);
    }
}

function parseJsonMap<T>(
    raw: string | null,
    validate: (value: unknown) => T | null,
): Record<string, T> {
    if (!raw || raw.length > MAX_LOCAL_JSON_BYTES) return {};
    try {
        const parsed: unknown = JSON.parse(raw);
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed))
            return {};
        const rows = Object.entries(parsed)
            .filter(([id, value]) => {
                if (!validFileId(id)) return false;
                try {
                    return validate(value) !== null;
                } catch {
                    return false;
                }
            })
            .map(([id, value]) => [id, validate(value)!] as [string, T])
            .sort(
                ([, a], [, b]) =>
                    (a as { updated_at: number }).updated_at -
                    (b as { updated_at: number }).updated_at,
            )
            .slice(-LOCAL_LIMIT);
        return Object.fromEntries(rows);
    } catch {
        return {};
    }
}

function readJsonMap<T>(
    storage: SafeStorageAdapter,
    key: string,
    validate: (value: unknown) => T | null,
): Record<string, T> {
    const read = storage.getItem(key);
    return read.ok ? parseJsonMap(read.value, validate) : {};
}

function readLocalFinalSlot<K extends ReaderKind>(
    storage: SafeStorageAdapter,
    kind: K,
    scope: LocalProgressScope,
    fileId: string,
): ReaderPosition<K> | null {
    const key = ownerKey(kind, scope, fileId);
    const writer = storage.getItem(key);
    if (!writer.ok || !writer.value) return null;
    const raw = storage.getItem(finalSlotKey(key, writer.value));
    if (!raw.ok || !raw.value) return null;
    try {
        return parsePosition(kind, JSON.parse(raw.value));
    } catch {
        return null;
    }
}

function readLocalVideoTime(
    storage: SafeStorageAdapter,
    fileId: string,
    scope: LocalProgressScope,
): number | null {
    const final = readLocalFinalSlot(storage, "video", scope, fileId);
    if (final)
        return final.position_seconds > 0 ? final.position_seconds : null;
    const v2 = storage.getItem(videoLocalKey(fileId, scope));
    if (v2.ok && v2.value !== null) {
        const time = v2.value === "" ? Number.NaN : Number(v2.value);
        return Number.isFinite(time) && time > 0 ? time : null;
    }
    const v1 = storage.getItem(LEGACY_VIDEO_PREFIX + fileId);
    if (v1.ok && v1.value !== null) {
        const time = v1.value === "" ? Number.NaN : Number(v1.value);
        return Number.isFinite(time) && time > 0 ? time : null;
    }
    return null;
}

function persistLocalVideo(
    storage: SafeStorageAdapter,
    fileId: string,
    scope: LocalProgressScope,
    snapshot: { position_seconds: number; duration_seconds: number },
): void {
    if (
        !Number.isFinite(snapshot.position_seconds) ||
        snapshot.position_seconds < 0
    )
        return;
    // Zero also masks an older legacy v1 position instead of resurrecting it.
    if (
        !storage.setItem(
            videoLocalKey(fileId, scope),
            String(snapshot.position_seconds),
        )
    )
        return;
    if (
        Number.isFinite(snapshot.duration_seconds) &&
        snapshot.duration_seconds > 0 &&
        snapshot.position_seconds <= snapshot.duration_seconds
    ) {
        const rows = readJsonMap(
            storage,
            videoSummariesKey(scope),
            parseVideoPosition,
        );
        delete rows[fileId];
        const saved: VideoPosition = {
            position_seconds: snapshot.position_seconds,
            duration_seconds: snapshot.duration_seconds,
            updated_at: storage.nowSeconds(),
        };
        const written = storage.setItem(
            videoSummariesKey(scope),
            JSON.stringify({
                ...Object.fromEntries(
                    Object.entries(rows).slice(-(LOCAL_LIMIT - 1)),
                ),
                [fileId]: saved,
            }),
        );
        if (written) storage.dispatchVideoPosition(fileId, scope, saved);
    }
}

function persistLocalPdf(
    storage: SafeStorageAdapter,
    fileId: string,
    scope: LocalProgressScope,
    snapshot: { page_number: number; page_count: number },
): void {
    const valid = validateSnapshot("pdf", snapshot);
    if (!valid) return;
    const rows = readJsonMap(storage, pdfPositionsKey(scope), parsePdfPosition);
    delete rows[fileId];
    const saved: PdfPosition = {
        page_number: valid.page_number,
        page_count: valid.page_count,
        updated_at: storage.nowSeconds(),
    };
    storage.setItem(
        pdfPositionsKey(scope),
        JSON.stringify({
            ...Object.fromEntries(
                Object.entries(rows).slice(-(LOCAL_LIMIT - 1)),
            ),
            [fileId]: saved,
        }),
    );
}

export function readLocalVideoPositions(
    fileIds: string[],
    scope: LocalProgressScope,
    storagePort: BrowserStoragePort = defaultBrowserStoragePort(),
): Record<string, VideoPosition> {
    const storage = new SafeStorageAdapter(storagePort);
    const summaries = readJsonMap(
        storage,
        videoSummariesKey(scope),
        parseVideoPosition,
    );
    return Object.fromEntries(
        fileIds.flatMap((id) => {
            const row =
                readLocalFinalSlot(storage, "video", scope, id) ??
                (Object.hasOwn(summaries, id) ? summaries[id] : null);
            return row &&
                row.position_seconds === readLocalVideoTime(storage, id, scope)
                ? [[id, row]]
                : [];
        }),
    );
}

export async function loadServerVideoPositions(
    fileIds: string[],
    signal: AbortSignal,
    transport: ProgressTransport = defaultProgressTransport,
): Promise<Record<string, VideoPosition>> {
    const ids = new Set(fileIds);
    if (ids.size > MAX_SUMMARY_FILES)
        throw new Error("Video progress summaries are limited to 128 files.");
    const result = await transport.summaries("video", [...ids], signal);
    if (
        !result.progress ||
        typeof result.progress !== "object" ||
        Array.isArray(result.progress)
    )
        throw new Error("Saved video positions could not be verified.");
    return Object.fromEntries(
        Object.entries(result.progress).map(([id, value]) => {
            const row = parseVideoPosition(value);
            if (!ids.has(id) || !row)
                throw new Error("Saved video positions could not be verified.");
            return [id, row];
        }),
    );
}

export async function waitForProgressSave(
    fileId: string,
    kind: ReaderKind,
    signal: AbortSignal,
): Promise<void> {
    await closingSaves.get(closingSaveKey(fileId, kind));
    signal.throwIfAborted();
}

function isApiErrorLike(
    cause: unknown,
): cause is { status: number; code: string; retryAfter: number } {
    return (
        Boolean(cause) &&
        typeof cause === "object" &&
        typeof (cause as { status?: unknown }).status === "number" &&
        typeof (cause as { code?: unknown }).code === "string"
    );
}

export function createReaderProgress<K extends ReaderKind>(
    options: ReaderProgressOptions<K>,
): ReaderProgress<K> {
    const {
        fileId,
        kind,
        mode,
        onProblem,
        observedGeneration,
        transport = defaultProgressTransport,
        storage: storagePort = defaultBrowserStoragePort(),
    } = options;

    const subject = kind === "video" ? "video" : "PDF";
    const sessionName = kind === "video" ? "playback" : "reading";
    const activity = kind === "video" ? "Playback" : "Reading";
    const prefix = kind.toUpperCase() + "_PROGRESS_";
    const storageNotice =
        kind === "pdf"
            ? "Browser storage is unavailable. Your PDF page cannot be saved on this device."
            : "Browser storage is unavailable. Your video position cannot be saved on this device.";

    const storage = new SafeStorageAdapter(storagePort, () => {
        if (!disposed) onProblem(storageNotice);
    });

    let disposed = false;

    // ------------------------------------------------------------------ local
    interface LocalWriterState {
        writerId: string;
        pending: Promise<void>;
        claim: Promise<void> | undefined;
        closed: boolean;
        sequence: number;
        checkpointSequence: number;
    }

    let localState: LocalWriterState | null = null;

    const ensureLocalState = (): LocalWriterState => {
        localState ??= {
            writerId: storage.randomId(),
            pending: Promise.resolve(),
            claim: undefined,
            closed: false,
            sequence: 0,
            checkpointSequence: 0,
        };
        return localState;
    };

    const persistLocalSnapshot = (
        id: string,
        scope: LocalProgressScope,
        value: ReaderPosition<K>,
    ) => {
        if (kind === "video") {
            persistLocalVideo(storage, id, scope, value as VideoPosition);
        } else {
            persistLocalPdf(storage, id, scope, value as PdfPosition);
        }
    };

    const queueLocal = (
        state: LocalWriterState,
        scope: LocalProgressScope,
        update: (owners: OwnershipRecords) => OwnershipRecords,
        after?: Promise<void>,
    ): Promise<void> => {
        const key = kind + ":" + scope;
        const next = state.pending.then(async () => {
            await after;
            await storage.claimOwnership(key, update);
        });
        state.pending = next.catch(() => {});
        return next;
    };

    const checkpointLocal = (
        state: LocalWriterState,
        scope: LocalProgressScope,
        snapshot?: ReaderSnapshot<K>,
    ) => {
        if (storage.isUnavailable) return;
        const valid = validateSnapshot(kind, snapshot);
        if (!valid) return;
        const key = ownerKey(kind, scope, fileId);
        const currentOwner = storage.getItem(key);
        if (!currentOwner.ok || currentOwner.value !== state.writerId) return;
        state.checkpointSequence = ++state.sequence;
        const slot = finalSlotKey(key, state.writerId);
        const value = {
            ...valid,
            updated_at: storage.nowSeconds(),
        } as ReaderPosition<K>;
        storage.setItem(slot, JSON.stringify(value));
        const verifyOwner = storage.getItem(key);
        if (!verifyOwner.ok || verifyOwner.value !== state.writerId)
            storage.removeItem(slot);
    };

    const startLocal = async (scope: LocalProgressScope): Promise<void> => {
        if (disposed) return;
        const state = ensureLocalState();
        const key = ownerKey(kind, scope, fileId);
        state.claim ??= queueLocal(state, scope, (owners) => {
            if (disposed || state.closed) return owners;
            const previous = storage.getItem(key);
            const pendingFinal = readLocalFinalSlot(
                storage,
                kind,
                scope,
                fileId,
            );
            if (pendingFinal) persistLocalSnapshot(fileId, scope, pendingFinal);
            storage.setItem(key, state.writerId);
            if (previous.ok && previous.value)
                storage.removeItem(finalSlotKey(key, previous.value));

            const recent = owners.filter(([file]) => file !== fileId);
            for (const [evictedId, evictedOwner] of recent.slice(
                0,
                Math.max(0, recent.length - (LOCAL_LIMIT - 1)),
            )) {
                const evictedKey = ownerKey(kind, scope, evictedId);
                const saved = readLocalFinalSlot(
                    storage,
                    kind,
                    scope,
                    evictedId,
                );
                if (saved) persistLocalSnapshot(evictedId, scope, saved);
                storage.removeItem(evictedKey);
                storage.removeItem(finalSlotKey(evictedKey, evictedOwner));
            }
            return [
                ...recent.slice(-(LOCAL_LIMIT - 1)),
                [fileId, state.writerId],
            ];
        });
        await state.claim;
    };

    const saveLocal = async (
        scope: LocalProgressScope,
        snapshot: ReaderSnapshot<K>,
    ): Promise<void> => {
        const valid = validateSnapshot(kind, snapshot);
        if (disposed || !valid || !localState || localState.closed) return;
        const state = localState;
        if (!state.claim) return;
        const order = ++state.sequence;
        const key = ownerKey(kind, scope, fileId);
        const value = {
            ...valid,
            updated_at: storage.nowSeconds(),
        } as ReaderPosition<K>;
        await queueLocal(
            state,
            scope,
            (owners) => {
                if (
                    !disposed &&
                    !state.closed &&
                    order > state.checkpointSequence
                ) {
                    const currentOwner = storage.getItem(key);
                    if (
                        currentOwner.ok &&
                        currentOwner.value === state.writerId
                    ) {
                        persistLocalSnapshot(fileId, scope, value);
                        storage.removeItem(finalSlotKey(key, state.writerId));
                    }
                }
                return owners;
            },
            state.claim,
        );
    };

    // ----------------------------------------------------------------- server
    interface ServerWriterState {
        session: { session_id: string; save_interval_seconds: number } | null;
        activation: { generation: string | null | undefined } | null;
        attempted: boolean;
        beginning: Promise<void> | null;
        writing: Promise<void> | null;
        latest: ReaderSnapshot<K> | null;
        latestKey: string | null;
        sequence: number;
        nextSaveAt: number;
        closed: boolean;
        dirty: boolean;
        timer: ReturnType<typeof setTimeout> | undefined;
    }

    let generation = observedGeneration;
    let generationProblem: unknown;
    let generationRead: AbortController | undefined;
    let stopped = false;
    let activeWriter: ServerWriterState | null = null;
    let detachForeground: (() => void) | undefined;

    const createWriterState = (): ServerWriterState => ({
        session: null,
        activation: null,
        attempted: false,
        beginning: null,
        writing: null,
        latest: null,
        latestKey: null,
        sequence: 0,
        nextSaveAt: 0,
        closed: false,
        dirty: false,
        timer: undefined,
    });

    const ensureServerWriter = (): ServerWriterState => {
        activeWriter ??= createWriterState();
        return activeWriter;
    };

    const reportServerProblem = (cause: unknown, suppressIfClosed: boolean) => {
        const conflict =
            isApiErrorLike(cause) &&
            [prefix + "SESSION_CHANGED", prefix + "SEQUENCE_STALE"].includes(
                cause.code,
            );
        if (
            isApiErrorLike(cause) &&
            [401, 403, 404, 409, 410].includes(cause.status)
        )
            stopped = true;
        if (isApiErrorLike(cause) && cause.status === 429)
            if (activeWriter)
                activeWriter.nextSaveAt = Math.max(
                    activeWriter.nextSaveAt,
                    storage.monotonicNowMs() +
                        Math.max(1, cause.retryAfter) * 1000,
                );
        if (!suppressIfClosed && !disposed)
            onProblem(
                conflict
                    ? isApiErrorLike(cause) &&
                      cause.code === prefix + "SEQUENCE_STALE"
                        ? `A newer ${subject} position is already saved. Reopen this ${subject} to save from here.`
                        : `Another ${sessionName} session has newer ${subject} progress. Reopen this ${subject} to save from here.`
                    : `${subject === "video" ? "Video" : "PDF"} progress could not be saved to the server. ${activity} still works; reopen this ${subject} to reload saved progress.`,
            );
    };

    const putServer = async (writer: ServerWriterState, final: boolean) => {
        if (!writer.session || !writer.latest || stopped) return;
        const result = await transport.save(
            fileId,
            kind,
            {
                session_id: writer.session.session_id,
                sequence: ++writer.sequence,
                ...writer.latest,
                final,
            },
            final,
        );
        const saved = parsePosition(kind, result.progress);
        if (kind === "video" && saved)
            storage.dispatchVideoPosition(fileId, "server", saved);
        if (!writer.closed && !disposed) onProblem("");
    };

    const scheduleServer = (writer: ServerWriterState) => {
        if (
            disposed ||
            writer.closed ||
            stopped ||
            !writer.session ||
            !writer.latest ||
            writer.writing ||
            writer.timer ||
            !writer.dirty
        )
            return;
        const remaining = writer.nextSaveAt - storage.monotonicNowMs();
        if (remaining > 0) {
            writer.timer = setTimeout(() => {
                writer.timer = undefined;
                scheduleServer(writer);
            }, remaining);
            return;
        }
        writer.dirty = false;
        writer.writing = putServer(writer, false)
            .catch((cause) => reportServerProblem(cause, writer.closed))
            .finally(() => {
                writer.writing = null;
                if (writer.session)
                    writer.nextSaveAt = Math.max(
                        writer.nextSaveAt,
                        storage.monotonicNowMs() +
                            writer.session.save_interval_seconds * 1000,
                    );
                scheduleServer(writer);
            });
    };

    const refreshGeneration = () => {
        if (
            mode !== "server" ||
            disposed ||
            stopped ||
            activeWriter?.beginning ||
            activeWriter?.session
        )
            return;
        generationRead?.abort();
        const controller = new AbortController();
        generationRead = controller;
        void transport
            .readGeneration(fileId, kind, controller.signal)
            .then((result) => {
                if (disposed || stopped || controller.signal.aborted) return;
                if (
                    result.generation !== null &&
                    !validGeneration(result.generation)
                )
                    throw new Error(
                        "The progress generation could not be verified.",
                    );
                generation = result.generation;
                generationProblem = undefined;
            })
            .catch((cause) => {
                if (!controller.signal.aborted) generationProblem = cause;
            });
    };

    if (mode === "server") {
        detachForeground = storage.onForeground(refreshGeneration);
        if (generation === undefined) refreshGeneration();
    }

    const beginServer = (writer: ServerWriterState) => {
        if (!writer.activation || writer.beginning || writer.closed || stopped)
            return;
        const expected = writer.activation.generation;
        writer.activation = null;
        writer.attempted = true;
        if (expected === undefined) {
            reportServerProblem(generationProblem, writer.closed);
            return;
        }
        generationRead?.abort();
        writer.beginning = transport
            .beginSession(fileId, kind, expected)
            .then((result) => {
                if (
                    !validGeneration(result.generation) ||
                    !validSessionId(result.session_id) ||
                    !Number.isFinite(result.save_interval_seconds) ||
                    result.save_interval_seconds <= 0
                )
                    throw new Error(
                        `The ${subject} progress session could not be verified.`,
                    );
                parsePosition(kind, result.progress);
                writer.session = result;
                generation = result.generation;
                scheduleServer(writer);
            })
            .catch((cause) => reportServerProblem(cause, writer.closed));
    };

    const finishServerWriter = (snapshot?: ReaderSnapshot<K>) => {
        const writer = activeWriter;
        if (!writer) return;
        activeWriter = null;
        const valid = validateSnapshot(kind, snapshot);
        if (valid) {
            writer.latest = valid;
            writer.latestKey = JSON.stringify(valid);
        }
        clearTimeout(writer.timer);
        writer.timer = undefined;
        writer.closed = true;
        if (stopped || !writer.latest || !writer.beginning) return;
        const key = closingSaveKey(fileId, kind);
        const finish = (async () => {
            await writer.beginning;
            await writer.writing;
            await putServer(writer, true);
        })()
            .catch((cause) => reportServerProblem(cause, true))
            .finally(() => {
                if (closingSaves.get(key) === finish) closingSaves.delete(key);
            });
        closingSaves.set(key, finish);
    };

    return {
        kind,
        get closed() {
            return disposed;
        },
        get generation() {
            return generation;
        },
        async load(signal: AbortSignal): Promise<ReaderPosition<K> | null> {
            if (mode === "server") {
                await waitForProgressSave(fileId, kind, signal);
                const result = await transport.read(fileId, kind, signal);
                return parsePosition(kind, result.progress);
            }
            if (mode === "share" || mode === "demo") {
                if (kind === "video") {
                    const final = readLocalFinalSlot(
                        storage,
                        "video",
                        mode,
                        fileId,
                    );
                    if (final)
                        return (
                            final.position_seconds > 0 ? final : null
                        ) as ReaderPosition<K> | null;
                    const summaries = readJsonMap(
                        storage,
                        videoSummariesKey(mode),
                        parseVideoPosition,
                    );
                    const time = readLocalVideoTime(storage, fileId, mode);
                    if (time === null) return null;
                    const summary = Object.hasOwn(summaries, fileId)
                        ? summaries[fileId]
                        : undefined;
                    const duration =
                        summary && summary.position_seconds === time
                            ? summary.duration_seconds
                            : 0;
                    const updatedAt =
                        summary && summary.position_seconds === time
                            ? summary.updated_at
                            : 0;
                    return {
                        position_seconds: time,
                        duration_seconds: duration,
                        updated_at: updatedAt,
                    } as ReaderPosition<K>;
                }
                const read = storage.getItem(pdfPositionsKey(mode));
                if (!read.ok) return null;
                const rows = parseJsonMap(read.value, parsePdfPosition);
                return (readLocalFinalSlot(storage, "pdf", mode, fileId) ??
                    (Object.hasOwn(rows, fileId)
                        ? rows[fileId]
                        : null)) as ReaderPosition<K> | null;
            }
            return null;
        },
        observeActivation(explicit = false) {
            if (disposed || stopped || mode !== "server") return;
            const writer = ensureServerWriter();
            if (writer.beginning || writer.session) return;
            if (explicit || (!writer.activation && !writer.attempted))
                writer.activation = { generation };
        },
        async start() {
            if (disposed) return;
            if (mode === "server") {
                if (!stopped) beginServer(ensureServerWriter());
                return;
            }
            if (mode === "share" || mode === "demo") {
                await startLocal(mode);
            }
        },
        async save(snapshot: ReaderSnapshot<K>) {
            if (disposed) return;
            if (mode === "server") {
                const valid = validateSnapshot(kind, snapshot);
                if (!valid || stopped) return;
                const writer = ensureServerWriter();
                const key = JSON.stringify(valid);
                if (key === writer.latestKey) return;
                writer.latest = valid;
                writer.latestKey = key;
                writer.dirty = true;
                scheduleServer(writer);
                return;
            }
            if (mode === "share" || mode === "demo") {
                await saveLocal(mode, snapshot);
            }
        },
        pagehide(persisted: boolean, snapshot?: ReaderSnapshot<K>) {
            if (disposed) return;
            if (mode === "server") {
                finishServerWriter(snapshot);
                return;
            }
            if ((mode === "share" || mode === "demo") && localState) {
                checkpointLocal(localState, mode, snapshot);
                if (!persisted) {
                    localState.closed = true;
                    localState = null;
                }
            }
        },
        close(snapshot?: ReaderSnapshot<K>) {
            if (disposed) return;
            disposed = true;
            generationRead?.abort();
            detachForeground?.();
            detachForeground = undefined;
            if (mode === "server") {
                finishServerWriter(snapshot);
                return;
            }
            if ((mode === "share" || mode === "demo") && localState) {
                if (!localState.closed) {
                    checkpointLocal(localState, mode, snapshot);
                    localState.closed = true;
                }
                localState = null;
            }
        },
    };
}

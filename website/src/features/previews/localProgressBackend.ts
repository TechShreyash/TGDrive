import {
    LEGACY_VIDEO_PREFIX,
    LOCAL_LIMIT,
    defaultBrowserStoragePort,
    dispatchVideoPosition,
    finalSlotKey,
    ownerKey,
    parseJsonMap,
    parsePdfPosition,
    parsePosition,
    parseVideoPosition,
    pdfPositionsKey,
    validateSnapshot,
    videoLocalKey,
    videoSummariesKey,
    type BrowserStoragePort,
    type LocalProgressScope,
    type OwnershipRecords,
    type PdfPosition,
    type ProgressStrategy,
    type ReaderKind,
    type ReaderPosition,
    type ReaderSnapshot,
    type VideoPosition,
} from "./progressSchema";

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
        if (this.failed) return { ok: false, value: null };
        try {
            return { ok: true, value: this.port.getItem(key) };
        } catch {
            this.markUnavailable();
            return { ok: false, value: null };
        }
    }

    setItem(key: string, value: string): boolean {
        if (this.failed) return false;
        try {
            this.port.setItem(key, value);
            return true;
        } catch {
            this.markUnavailable();
            return false;
        }
    }

    removeItem(key: string): boolean {
        if (this.failed) return false;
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
        if (this.failed) return false;
        try {
            await this.port.claimOwnership(scopeKey, update);
            return true;
        } catch {
            this.markUnavailable();
            return false;
        }
    }
}

function upsertBoundedJsonMap<T extends { updated_at: number }>(
    storage: SafeStorageAdapter,
    key: string,
    fileId: string,
    entry: T,
    validate: (value: unknown) => T | null,
): boolean {
    const read = storage.getItem(key);
    if (!read.ok) return false;
    const rows = parseJsonMap(read.value, validate);
    delete rows[fileId];
    return storage.setItem(
        key,
        JSON.stringify({
            ...Object.fromEntries(
                Object.entries(rows).slice(-(LOCAL_LIMIT - 1)),
            ),
            [fileId]: entry,
        }),
    );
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

function parsePositiveNumber(raw: string | null): number | null {
    if (raw === null || raw === "") return null;
    const time = Number(raw);
    return Number.isFinite(time) && time > 0 ? time : null;
}

function readStoredVideoTime(
    storage: SafeStorageAdapter,
    fileId: string,
    scope: LocalProgressScope,
): number | null {
    const v2 = storage.getItem(videoLocalKey(fileId, scope));
    if (storage.isUnavailable) return null;
    if (v2.ok && v2.value !== null) return parsePositiveNumber(v2.value);
    const v1 = storage.getItem(LEGACY_VIDEO_PREFIX + fileId);
    if (storage.isUnavailable) return null;
    return v1.ok ? parsePositiveNumber(v1.value) : null;
}

function persistLocalVideo(
    storage: SafeStorageAdapter,
    port: BrowserStoragePort,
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
        const saved: VideoPosition = {
            position_seconds: snapshot.position_seconds,
            duration_seconds: snapshot.duration_seconds,
            updated_at: port.nowSeconds(),
        };
        if (
            upsertBoundedJsonMap(
                storage,
                videoSummariesKey(scope),
                fileId,
                saved,
                parseVideoPosition,
            )
        )
            dispatchVideoPosition(port.dispatchEvent, fileId, scope, saved);
    }
}

function persistLocalPdf(
    storage: SafeStorageAdapter,
    port: BrowserStoragePort,
    fileId: string,
    scope: LocalProgressScope,
    snapshot: { page_number: number; page_count: number },
): void {
    const valid = validateSnapshot("pdf", snapshot);
    if (!valid) return;
    const saved: PdfPosition = {
        page_number: valid.page_number,
        page_count: valid.page_count,
        updated_at: port.nowSeconds(),
    };
    upsertBoundedJsonMap(
        storage,
        pdfPositionsKey(scope),
        fileId,
        saved,
        parsePdfPosition,
    );
}

export function readLocalVideoPositions(
    fileIds: string[],
    scope: LocalProgressScope,
    storagePort: BrowserStoragePort = defaultBrowserStoragePort(),
): Record<string, VideoPosition> {
    const storage = new SafeStorageAdapter(storagePort);
    const read = storage.getItem(videoSummariesKey(scope));
    if (!read.ok) return {};
    const summaries = parseJsonMap(read.value, parseVideoPosition);
    return Object.fromEntries(
        fileIds.flatMap((id) => {
            const final = readLocalFinalSlot(storage, "video", scope, id);
            const row =
                final ?? (Object.hasOwn(summaries, id) ? summaries[id] : null);
            const time = final
                ? final.position_seconds > 0
                    ? final.position_seconds
                    : null
                : readStoredVideoTime(storage, id, scope);
            return row && time !== null && row.position_seconds === time
                ? [[id, row]]
                : [];
        }),
    );
}

interface LocalWriterState {
    writerId: string;
    pending: Promise<void>;
    claim: Promise<void> | undefined;
    /** This viewer's claim was written, so a later viewer may replace it. */
    claimed: boolean;
    closed: boolean;
    sequence: number;
    checkpointSequence: number;
}

export function createLocalProgressBackend<K extends ReaderKind>(options: {
    fileId: string;
    kind: K;
    media?: "video" | "audio";
    scope: LocalProgressScope;
    onProblem: (message: string) => void;
    storagePort: BrowserStoragePort;
}): ProgressStrategy<K> {
    const {
        fileId,
        kind,
        media = "video",
        scope,
        onProblem,
        storagePort,
    } = options;
    const storageNotice =
        kind === "pdf"
            ? "Browser storage is unavailable. Your PDF page cannot be saved on this device."
            : `Browser storage is unavailable. Your ${media} position cannot be saved on this device.`;

    let disposed = false;
    const storage = new SafeStorageAdapter(storagePort, () => {
        if (!disposed) onProblem(storageNotice);
    });
    let state: LocalWriterState | null = null;

    const ensureState = (): LocalWriterState => {
        state ??= {
            writerId: storagePort.randomId(),
            pending: Promise.resolve(),
            claim: undefined,
            claimed: false,
            closed: false,
            sequence: 0,
            checkpointSequence: 0,
        };
        return state;
    };

    const persistSnapshot = (id: string, value: ReaderPosition<K>) => {
        if (kind === "video") {
            persistLocalVideo(
                storage,
                storagePort,
                id,
                scope,
                value as VideoPosition,
            );
        } else {
            persistLocalPdf(
                storage,
                storagePort,
                id,
                scope,
                value as PdfPosition,
            );
        }
    };

    const queue = (
        active: LocalWriterState,
        update: (owners: OwnershipRecords) => OwnershipRecords,
        after?: Promise<void>,
    ): Promise<void> => {
        const scopeKey = kind + ":" + scope;
        const next = active.pending.then(async () => {
            await after;
            await storage.claimOwnership(scopeKey, update);
        });
        active.pending = next.catch(() => {});
        return next;
    };

    /** Take the file over from an earlier viewer, whose last position is kept. */
    const takeOver = (active: LocalWriterState) => {
        if (active.claimed) return;
        active.claimed = true;
        const key = ownerKey(kind, scope, fileId);
        const previous = storage.getItem(key);
        const pendingFinal = readLocalFinalSlot(storage, kind, scope, fileId);
        if (pendingFinal) persistSnapshot(fileId, pendingFinal);
        storage.setItem(key, active.writerId);
        if (previous.ok && previous.value)
            storage.removeItem(finalSlotKey(key, previous.value));
    };

    const checkpoint = (
        active: LocalWriterState,
        snapshot?: ReaderSnapshot<K>,
    ) => {
        if (storage.isUnavailable) return;
        const valid = validateSnapshot(kind, snapshot);
        if (!valid) return;
        // The viewer closed before its turn came. Its position must not get lost.
        if (active.claim) takeOver(active);
        const key = ownerKey(kind, scope, fileId);
        const currentOwner = storage.getItem(key);
        if (!currentOwner.ok || currentOwner.value !== active.writerId) return;
        active.checkpointSequence = ++active.sequence;
        const slot = finalSlotKey(key, active.writerId);
        const value = {
            ...valid,
            updated_at: storagePort.nowSeconds(),
        } as ReaderPosition<K>;
        storage.setItem(slot, JSON.stringify(value));
        const verifyOwner = storage.getItem(key);
        if (!verifyOwner.ok || verifyOwner.value !== active.writerId)
            storage.removeItem(slot);
    };

    return {
        get closed() {
            return disposed;
        },
        get generation() {
            return undefined;
        },
        async load(): Promise<ReaderPosition<K> | null> {
            if (kind === "video") {
                const final = readLocalFinalSlot(
                    storage,
                    "video",
                    scope,
                    fileId,
                );
                if (storage.isUnavailable) return null;
                if (final)
                    return (
                        final.position_seconds > 0 ? final : null
                    ) as ReaderPosition<K> | null;
                const time = readStoredVideoTime(storage, fileId, scope);
                if (time === null || storage.isUnavailable) return null;
                const summaryRead = storage.getItem(videoSummariesKey(scope));
                const summaries = summaryRead.ok
                    ? parseJsonMap(summaryRead.value, parseVideoPosition)
                    : {};
                const summary = Object.hasOwn(summaries, fileId)
                    ? summaries[fileId]
                    : undefined;
                const matchingSummary =
                    summary && summary.position_seconds === time
                        ? summary
                        : undefined;
                return {
                    position_seconds: time,
                    duration_seconds: matchingSummary?.duration_seconds ?? 0,
                    updated_at: matchingSummary?.updated_at ?? 0,
                } as ReaderPosition<K>;
            }
            const read = storage.getItem(pdfPositionsKey(scope));
            if (!read.ok || storage.isUnavailable) return null;
            const rows = parseJsonMap(read.value, parsePdfPosition);
            const final = readLocalFinalSlot(storage, "pdf", scope, fileId);
            if (storage.isUnavailable) return null;
            return (final ??
                (Object.hasOwn(rows, fileId)
                    ? rows[fileId]
                    : null)) as ReaderPosition<K> | null;
        },
        observeActivation() {},
        async start() {
            if (disposed || storage.isUnavailable) return;
            const active = ensureState();
            active.claim ??= queue(active, (owners) => {
                if ((disposed || active.closed) && !active.claimed)
                    return owners;
                takeOver(active);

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
                    if (saved) persistSnapshot(evictedId, saved);
                    storage.removeItem(evictedKey);
                    storage.removeItem(finalSlotKey(evictedKey, evictedOwner));
                }
                return [
                    ...recent.slice(-(LOCAL_LIMIT - 1)),
                    [fileId, active.writerId],
                ];
            });
            await active.claim;
        },
        async save(snapshot: ReaderSnapshot<K>) {
            const valid = validateSnapshot(kind, snapshot);
            if (disposed || !valid || !state || state.closed) return;
            const active = state;
            if (!active.claim) return;
            const order = ++active.sequence;
            const key = ownerKey(kind, scope, fileId);
            const value = {
                ...valid,
                updated_at: storagePort.nowSeconds(),
            } as ReaderPosition<K>;
            await queue(
                active,
                (owners) => {
                    if (
                        !disposed &&
                        !active.closed &&
                        order > active.checkpointSequence
                    ) {
                        const currentOwner = storage.getItem(key);
                        if (
                            currentOwner.ok &&
                            currentOwner.value === active.writerId
                        ) {
                            persistSnapshot(fileId, value);
                            storage.removeItem(
                                finalSlotKey(key, active.writerId),
                            );
                        }
                    }
                    return owners;
                },
                active.claim,
            );
        },
        pagehide(persisted: boolean, snapshot?: ReaderSnapshot<K>) {
            if (disposed || !state) return;
            checkpoint(state, snapshot);
            if (!persisted) {
                state.closed = true;
                state = null;
            }
        },
        close(snapshot?: ReaderSnapshot<K>) {
            if (disposed) return;
            disposed = true;
            if (state && !state.closed) {
                checkpoint(state, snapshot);
                state.closed = true;
            }
            state = null;
        },
    };
}

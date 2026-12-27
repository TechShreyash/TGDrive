import { RECOVERY_PREFIX, type RecoveryStoragePort } from "./transferPorts";
import {
    botCleanupPending,
    isServerImport,
    transferRecordId,
    transferTaskId,
    uploadRestartFailed,
} from "./transferTasks";
import type { Transfer, TransferState } from "./transfers";

const STORAGE_KEY = "tgdrive.uploads.v2";
const STORAGE_PREFIX = RECOVERY_PREFIX;
const DISMISSED_KEY = "tgdrive.dismissed-jobs.v1";
const DISMISSED_PREFIX = DISMISSED_KEY + ":";
const MAX_HISTORY_BATCHES = 30;
const MAX_HISTORY_ROWS = 2000;
const TERMINAL_STATES = new Set<TransferState>([
    "completed",
    "cancelled",
    "error",
]);

export function isRecoveryRecord(
    value: unknown,
    key: string,
): value is Transfer {
    if (!value || typeof value !== "object") return false;
    const row = value as Transfer;
    return (
        row.key === key &&
        typeof row.name === "string" &&
        typeof row.destination === "string" &&
        Number.isFinite(row.size)
    );
}

const WAITS_FOR_FILE = "Choose the original file to resume";

/** A saved row as a page shows it after opening, when no tab has the file. */
function restoredTransfer(item: Transfer): Transfer {
    return {
        ...(safeTransferMetadata([item])[0] ?? item),
        initiatedHere: true,
        batchId: transferTaskId(item),
        batchName: item.folderUpload?.name || item.batchName || item.name,
        batchCreatedAt:
            (item.folderUpload ? item.folderUpload.created_at * 1000 : 0) ||
            item.batchCreatedAt ||
            item.createdAt ||
            Date.now(),
        state:
            item.jobId || (isServerImport(item) && item.remoteRequestId)
                ? item.state
                : TERMINAL_STATES.has(item.state)
                  ? item.state
                  : isServerImport(item)
                    ? "error"
                    : "awaiting_file",
        phase:
            isServerImport(item) &&
            item.remoteRequestId &&
            !item.jobId &&
            !TERMINAL_STATES.has(item.state)
                ? "Checking import status…"
                : item.jobId
                  ? item.phase
                  : TERMINAL_STATES.has(item.state)
                    ? item.phase
                    : isServerImport(item)
                      ? "Import is missing its server job. Start a new import."
                      : WAITS_FOR_FILE,
    };
}

/** An unfinished device upload whose bytes are not on the server. */
export function lacksFile(item: Transfer): boolean {
    return (
        !item.file &&
        !item.jobId &&
        !isServerImport(item) &&
        item.initiatedHere === true &&
        !["completed", "cancelled", "cancelling"].includes(item.state)
    );
}

/** How a tab without the file shows an upload that another open tab sends. */
function viewOfOtherTab(saved: Transfer): Partial<Transfer> {
    if (
        saved.jobId ||
        ["completed", "cancelled", "cancelling"].includes(saved.state)
    )
        return { sentElsewhere: false };
    if (saved.state === "error")
        return { sentElsewhere: true, phase: "Paused in another tab" };
    return ["receiving", "verifying"].includes(saved.state)
        ? {
              sentElsewhere: true,
              state: "receiving",
              phase: "Uploading in another tab",
          }
        : {
              sentElsewhere: true,
              state: "queued",
              phase: "Waiting to upload in another tab",
          };
}

/** Undefined: not this browser's upload. Null: removed on purpose. */
function savedTransfer(
    key: string,
    value: unknown,
): Transfer | null | undefined | "invalid" {
    if (value === null || value === undefined) return value;
    if (typeof value !== "object") return "invalid";
    const row = value as Transfer;
    if (row.kind === "delete" || row.initiatedHere !== true) return undefined;
    return isRecoveryRecord(value, key) ? value : "invalid";
}

export function safeTransferMetadata(transfers: Transfer[]) {
    return transfers.map(
        ({
            key,
            name,
            size,
            lastModified,
            destination,
            relativePath,
            folderUpload,
            batchId,
            scheduleGroupId,
            batchName,
            batchCreatedAt,
            state,
            phase,
            current,
            total,
            uploadId,
            replacesUploadId,
            jobId,
            tab,
            historyOnly,
            interruptedUploadRecovery,
            remoteRequestId,
            kind,
            initiatedHere,
            createdAt,
            startedAt,
            finishedAt,
        }) => ({
            key,
            name,
            size,
            lastModified,
            destination,
            relativePath,
            folderUpload,
            batchId,
            scheduleGroupId,
            batchName,
            batchCreatedAt,
            state,
            phase,
            current,
            total,
            uploadId,
            ...(replacesUploadId ? { replacesUploadId } : {}),
            jobId,
            ...(tab && !jobId ? { tab } : {}),
            ...(historyOnly ? { historyOnly } : {}),
            ...(interruptedUploadRecovery === "start_again"
                ? { interruptedUploadRecovery }
                : {}),
            remoteRequestId,
            kind,
            initiatedHere,
            createdAt,
            startedAt,
            finishedAt,
        }),
    );
}

export function retainTransferBatches(items: Transfer[]): Transfer[] {
    const groups = new Map<string, Transfer[]>();
    for (const item of items) {
        const id = transferTaskId(item);
        const batch = groups.get(id) || [];
        batch.push(item);
        groups.set(id, batch);
    }
    const keep = new Set<string>();
    const finished: { id: string; rows: Transfer[]; time: number }[] = [];
    for (const [id, rows] of groups) {
        if (
            rows.some(
                (item) =>
                    botCleanupPending(item) ||
                    !["completed", "cancelled"].includes(item.state),
            )
        )
            keep.add(id);
        else
            finished.push({
                id,
                rows,
                time: Math.max(
                    ...rows.map(
                        (item) =>
                            item.finishedAt ||
                            item.batchCreatedAt ||
                            item.createdAt ||
                            0,
                    ),
                ),
            });
    }
    finished.sort((a, b) => b.time - a.time);
    let historyRows = 0;
    for (const batch of finished.slice(0, MAX_HISTORY_BATCHES)) {
        if (historyRows + batch.rows.length > MAX_HISTORY_ROWS) continue;
        keep.add(batch.id);
        historyRows += batch.rows.length;
    }
    return items.filter((item) => keep.has(transferTaskId(item)));
}

export interface RecoverySnapshot {
    rows: Transfer[];
    seed: Transfer[];
    invalid: boolean;
}

export class TransferRecoveryStore {
    warning = "";
    historyStorageDirty = false;
    private readonly storage: RecoveryStoragePort;
    private dismissed = new Set<string>();
    private persistedDismissed = new Set<string>();
    private persisted = new Map<string, string>();
    private restoredRecovery = new Map<string, string>();
    private recoverySeedKeys = new Set<string>();
    private recoveryInvalid = false;

    constructor(storage: RecoveryStoragePort) {
        this.storage = storage;
    }

    /** The current v2 array is a read-only seed until its rows are updated or cleared. */
    private readSeed(): { seed: Transfer[]; invalid: boolean } {
        try {
            const value: unknown = JSON.parse(
                this.storage.getItem(STORAGE_KEY) || "[]",
            );
            if (!Array.isArray(value))
                throw new Error("Invalid recovery array");
            const seed = value.filter(
                (row) => row && typeof row.key === "string",
            );
            return { seed, invalid: seed.length !== value.length };
        } catch {
            return { seed: [], invalid: true };
        }
    }

    readRecords(): RecoverySnapshot {
        const saved = this.readSeed();
        const rows = new Map<string, Transfer>();
        const add = (key: string, value: unknown) => {
            const record = savedTransfer(key, value);
            if (record === "invalid") saved.invalid = true;
            else if (record) rows.set(key, record);
            else if (record === null) rows.delete(key);
        };
        for (const row of saved.seed) add(row.key, row);
        for (let index = 0; index < this.storage.length; index++) {
            const key = this.storage.key(index);
            if (!key?.startsWith(STORAGE_PREFIX)) continue;
            try {
                add(
                    key.slice(STORAGE_PREFIX.length),
                    JSON.parse(this.storage.getItem(key)!),
                );
            } catch {
                saved.invalid = true;
            }
        }
        return { rows: [...rows.values()], ...saved };
    }

    /** Same answer as `readRecords` for one row, without reading the others. */
    private readRecord(key: string): { row?: Transfer; invalid: boolean } {
        const own = this.storage.getItem(STORAGE_PREFIX + key);
        let invalid = false;
        if (own !== null) {
            try {
                const record = savedTransfer(key, JSON.parse(own));
                if (record === null) return { invalid: false };
                if (record && record !== "invalid")
                    return { row: record, invalid: false };
                invalid = record === "invalid";
            } catch {
                invalid = true;
            }
        }
        const saved = this.readSeed();
        const record = savedTransfer(
            key,
            saved.seed.findLast((row) => row.key === key),
        );
        return {
            ...(record && record !== "invalid" ? { row: record } : {}),
            invalid: invalid || saved.invalid || record === "invalid",
        };
    }

    restore(): Transfer[] {
        let items: Transfer[] = [];
        try {
            const saved = this.readRecords();
            this.recoverySeedKeys = new Set(saved.seed.map((row) => row.key));
            this.recoveryInvalid = saved.invalid;
            this.restoredRecovery = new Map(
                saved.rows.map((row) => [row.key, JSON.stringify(row)]),
            );
            if (saved.invalid)
                this.warning =
                    "Some transfer recovery information could not be loaded. Valid saved transfers are still available.";
            items = saved.rows.map(restoredTransfer);
        } catch {
            this.warning =
                "Your browser could not load transfer recovery information. Keep this tab open until device transfers finish.";
        }
        items = this.mergeDismissed(items);
        this.persistedDismissed = new Set(this.dismissed);
        this.persisted = new Map(
            safeTransferMetadata(items).map((row) => [
                row.key,
                JSON.stringify(row),
            ]),
        );
        return items;
    }

    /** Adds saved rows that `restore` could not read yet. */
    restoreMore(items: Transfer[]): Transfer[] {
        const known = new Set(items.map((item) => item.key));
        let saved: Transfer[];
        try {
            saved = this.readRecords().rows.filter(
                (row) => !known.has(row.key) && !this.persisted.has(row.key),
            );
        } catch {
            return items; // `restore` has reported this already.
        }
        const added = this.mergeDismissed(saved.map(restoredTransfer));
        if (!added.length) return items;
        for (const row of saved)
            this.restoredRecovery.set(row.key, JSON.stringify(row));
        for (const row of safeTransferMetadata(added))
            this.persisted.set(row.key, JSON.stringify(row));
        // The job list can be faster and show the same transfer already.
        const jobs = new Set(added.map(transferRecordId));
        return [
            ...items.filter(
                (item) =>
                    item.initiatedHere || !jobs.has(transferRecordId(item)),
            ),
            ...added,
        ];
    }

    dismiss(jobId: string) {
        this.dismissed.add(jobId);
    }

    isDismissed(jobId: string): boolean {
        return this.dismissed.has(jobId);
    }

    reconcileDeviceTransfer(
        item: Transfer,
        records?: Map<string, Transfer>,
        invalidRecords = false,
    ): { alive: boolean; removed: boolean } {
        if (isServerImport(item)) return { alive: true, removed: false };
        let saved: Transfer | undefined;
        let unreadable = false;
        try {
            if (records) saved = records.get(item.key);
            else {
                const recovery = this.readRecord(item.key);
                saved = recovery.row;
                invalidRecords = recovery.invalid;
            }
            unreadable =
                !saved &&
                invalidRecords &&
                this.storage.getItem(STORAGE_PREFIX + item.key) !== "null";
        } catch {
            this.warning =
                "Your browser could not read transfer recovery information. Keep this tab open until device transfers finish.";
            if (!this.persisted.has(item.key))
                return { alive: true, removed: false };
            throw new Error(
                "Your browser could not read this transfer's recovery information. Restore browser storage access before resuming or cancelling it.",
            );
        }
        if (!saved) {
            if (!this.persisted.has(item.key))
                return { alive: true, removed: false };
            if (unreadable) {
                this.warning =
                    "Some transfer recovery information could not be loaded. Valid saved transfers are still available.";
                throw new Error(
                    "This transfer's saved recovery information is unreadable. Keep this tab open and restore browser storage before resuming or cancelling it.",
                );
            }
            item.controller?.abort();
            return { alive: false, removed: true };
        }
        const serialized = JSON.stringify(saved);
        if (item.file && !item.jobId && uploadRestartFailed(saved)) {
            // A tab without the file saw the interrupted job first. This tab
            // can still send the file again, so its own state stays.
            this.persisted.set(item.key, serialized);
            return { alive: true, removed: false };
        }
        // Restoring a row changes its UI state, not the stored version seen by this tab.
        if (
            serialized !== this.persisted.get(item.key) &&
            serialized !== this.restoredRecovery.get(item.key)
        ) {
            const uploadId = item.uploadId || saved.uploadId;
            const jobId = item.jobId || saved.jobId;
            Object.assign(item, safeTransferMetadata([saved])[0], {
                uploadId,
                jobId,
            });
            if (item.state !== "error") item.error = undefined;
            if (item.jobId || ["completed", "cancelled"].includes(item.state))
                item.file = undefined;
            this.persisted.set(item.key, serialized);
        }
        if (serialized !== this.restoredRecovery.get(item.key))
            this.restoredRecovery.delete(item.key);
        return { alive: true, removed: false };
    }

    /** The tab that has the file, by the newest saved state of this upload. */
    savedTab(item: Transfer): string | undefined {
        try {
            return this.readRecord(item.key).row?.tab;
        } catch {
            return item.tab;
        }
    }

    /**
     * Shows the newest saved state of an upload that another open tab sends, or
     * asks for the file again once that tab is closed. Nothing is saved: the
     * other tab owns the saved row.
     */
    followOtherTab(item: Transfer, open: boolean) {
        let saved: Transfer | undefined;
        try {
            saved = this.readRecord(item.key).row;
        } catch {
            /* Keep the state that is shown now. */
        }
        if (saved)
            Object.assign(
                item,
                safeTransferMetadata([saved])[0],
                open ? viewOfOtherTab(saved) : { sentElsewhere: false },
            );
        if (!open && lacksFile(item))
            Object.assign(item, {
                sentElsewhere: false,
                ...(item.state === "error"
                    ? {}
                    : { state: "awaiting_file", phase: WAITS_FOR_FILE }),
            });
        const [shown] = safeTransferMetadata([item]);
        this.persisted.set(item.key, JSON.stringify(shown));
        if (saved) this.restoredRecovery.set(item.key, JSON.stringify(saved));
    }

    handleStorageEvent(
        event: Pick<StorageEvent, "key" | "newValue">,
        items: Transfer[],
    ): { changed: boolean; items: Transfer[] } {
        if (
            event.key === null ||
            event.key === STORAGE_KEY ||
            event.key === DISMISSED_KEY ||
            event.key?.startsWith(DISMISSED_PREFIX)
        )
            this.historyStorageDirty = true;
        if (!event.key?.startsWith(STORAGE_PREFIX))
            return { changed: false, items };
        let state: TransferState | undefined;
        try {
            const saved = JSON.parse(event.newValue || "null");
            if (
                saved !== null &&
                !isRecoveryRecord(saved, event.key.slice(STORAGE_PREFIX.length))
            ) {
                this.historyStorageDirty = true;
                return { changed: false, items };
            }
            if (
                !saved ||
                TERMINAL_STATES.has(saved.state) ||
                saved.state === "cancelling"
            )
                this.historyStorageDirty = true;
            if (saved && !["cancelling", "cancelled"].includes(saved.state))
                return { changed: false, items };
            state = saved?.state;
        } catch {
            this.historyStorageDirty = true;
            return { changed: false, items };
        }
        const item = items.find(
            (row) => row.key === event.key!.slice(STORAGE_PREFIX.length),
        );
        if (!item || isServerImport(item)) return { changed: false, items };
        // Cancellation is a signal; another tab's older snapshot cannot replace this owner's IDs or offsets.
        item.state = state || "cancelling";
        item.phase = "Cancelling and cleaning up";
        item.controller?.abort();
        if (state === "cancelled") item.file = undefined;
        const nextItems = !state ? items.filter((row) => row !== item) : items;
        return { changed: true, items: nextItems };
    }

    mergeDismissed(items: Transfer[], readStorage = true): Transfer[] {
        if (readStorage) {
            try {
                let saved: unknown;
                try {
                    saved = JSON.parse(
                        this.storage.getItem(DISMISSED_KEY) || "[]",
                    );
                } catch {
                    /* Independent dismissal records remain readable. */
                }
                if (Array.isArray(saved))
                    for (const id of saved)
                        if (typeof id === "string") this.dismissed.add(id);
                const records: [string, number][] = [];
                for (let index = 0; index < this.storage.length; index++) {
                    const key = this.storage.key(index);
                    if (key?.startsWith(DISMISSED_PREFIX))
                        records.push([
                            key,
                            Number(this.storage.getItem(key)) || 0,
                        ]);
                }
                records.sort((a, b) => a[1] - b[1] || a[0].localeCompare(b[0]));
                for (const [key] of records)
                    this.dismissed.add(key.slice(DISMISSED_PREFIX.length));
                this.dismissed = new Set([...this.dismissed].slice(-1000));
            } catch {
                /* Keep in-memory dismissals when browser storage is unavailable. */
            }
        }
        const unfinished = new Set(
            items
                .filter(
                    (item) => !["completed", "cancelled"].includes(item.state),
                )
                .map(transferTaskId),
        );
        return items.filter(
            (item) =>
                !item.jobId ||
                !this.dismissed.has(item.jobId) ||
                botCleanupPending(item) ||
                !["completed", "cancelled"].includes(item.state) ||
                unfinished.has(transferTaskId(item)),
        );
    }

    persist(items: Transfer[], changed?: Transfer[]): Transfer[] {
        // Another tab may have cleared finished rows since the previous poll.
        const previousSize = items.length;
        const full = !changed || this.historyStorageDirty;
        let next = this.mergeDismissed(items, full);
        const retained = retainTransferBatches(next);
        const retainedKeys = new Set(retained.map((item) => item.key));
        for (const item of next)
            if (item.jobId && !retainedKeys.has(item.key))
                this.dismissed.add(item.jobId);
        next = [...retained];
        try {
            if (full || next.length !== previousSize) {
                next = this.persistRecovery(next);
                this.persistDismissed();
                this.historyStorageDirty = false;
            } else next = this.persistRecovery(next, changed!);
            this.warning = this.recoveryInvalid
                ? "Some transfer recovery information could not be loaded. Valid saved transfers are still available."
                : "";
        } catch {
            this.warning =
                "Your browser could not save transfer recovery information. Keep this tab open until device transfers finish.";
        }
        return next;
    }

    private persistRecovery(
        items: Transfer[],
        changed?: Transfer[],
    ): Transfer[] {
        let seed: Transfer[] = [];
        if (!changed) {
            const saved = this.readRecords();
            seed = saved.seed;
            this.recoverySeedKeys = new Set(seed.map((row) => row.key));
            this.recoveryInvalid = saved.invalid;
        }
        const seedKeys = this.recoverySeedKeys;
        const remove = (key: string) => {
            // A seed tombstone prevents a still-open tab restoring a cleared row.
            if (seedKeys.has(key))
                this.storage.setItem(STORAGE_PREFIX + key, "null");
            else this.storage.removeItem(STORAGE_PREFIX + key);
        };
        for (const row of seed)
            if (!row.initiatedHere || row.kind === "delete") remove(row.key);
        const current = changed ? this.persisted : new Map<string, string>();
        const removed = new Set<string>();
        for (const row of safeTransferMetadata(changed || items)) {
            if (!row.initiatedHere || row.kind === "delete") continue;
            const stored = this.storage.getItem(STORAGE_PREFIX + row.key);
            if (
                stored === "null" ||
                (this.persisted.has(row.key) &&
                    stored === null &&
                    !seedKeys.has(row.key))
            ) {
                removed.add(row.key);
                current.delete(row.key);
                continue;
            }
            if (changed && stored !== null) {
                try {
                    if (!isRecoveryRecord(JSON.parse(stored), row.key))
                        this.recoveryInvalid = true;
                } catch {
                    this.recoveryInvalid = true;
                }
            }
            const serialized = JSON.stringify(row);
            if (serialized !== this.persisted.get(row.key))
                this.storage.setItem(STORAGE_PREFIX + row.key, serialized);
            current.set(row.key, serialized);
        }
        if (!changed)
            for (const key of this.persisted.keys())
                if (!current.has(key) && !removed.has(key)) remove(key);
        const filtered = items.filter((row) => !removed.has(row.key));
        this.persisted = current;
        if (changed) return filtered;
        const saved = this.readRecords().rows;
        const retained = new Set(
            retainTransferBatches(saved).map((row) => row.key),
        );
        for (const row of saved) if (!retained.has(row.key)) remove(row.key);
        if (
            seed.length &&
            seed.every(
                (row) =>
                    this.storage.getItem(STORAGE_PREFIX + row.key) !== null,
            )
        ) {
            this.storage.removeItem(STORAGE_KEY);
            for (const row of seed)
                if (this.storage.getItem(STORAGE_PREFIX + row.key) === "null")
                    this.storage.removeItem(STORAGE_PREFIX + row.key);
            this.recoverySeedKeys.clear();
        }
        return filtered;
    }

    private persistDismissed() {
        for (const id of this.dismissed)
            if (
                !this.persistedDismissed.has(id) &&
                this.storage.getItem(DISMISSED_PREFIX + id) === null
            )
                this.storage.setItem(DISMISSED_PREFIX + id, String(Date.now()));
        const records: [string, number][] = [];
        for (let index = 0; index < this.storage.length; index++) {
            const key = this.storage.key(index);
            if (key?.startsWith(DISMISSED_PREFIX))
                records.push([key, Number(this.storage.getItem(key)) || 0]);
        }
        records.sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
        for (const [key] of records.slice(1000)) this.storage.removeItem(key);
        if (records.length >= 1000) this.storage.removeItem(DISMISSED_KEY);
        this.persistedDismissed = new Set(this.dismissed);
    }
}

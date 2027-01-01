import { ApiError, errorMessage } from "../../shared/api";
import type {
    Job,
    StageKind,
    StageState,
    WaitReason,
    WorkspaceKind,
    TransferLocation,
    FolderUploadMetadata,
} from "../../shared/types";
import {
    defaultDeviceLockPort,
    browserRecoveryStorage,
    RECOVERY_PREFIX,
    defaultTransferApiPort,
    type DeviceLockPort,
    type RecoveryStoragePort,
    type TransferApiPort,
} from "./transferPorts";
import {
    botCleanupPending,
    botIntakeBlocksCancel,
    canChooseOriginal,
    canRetryTransfer,
    isServerImport,
    transferTaskId,
    olderJobState,
    transferRecordId,
    settlesRestart,
    uploadRestartFailed,
} from "./transferTasks";
import {
    CANCELLATION_GROUP_SIZE,
    CancellationGroup,
} from "./cancellationGroup";
import { sampleProgress, type ProgressSample } from "./progress";
import { BatchProgressTracker } from "./batchProgress";
import { summarizeRunning } from "./transferBatches";
import { sendUploadChunk, type UploadChunkTransport } from "./uploadTransport";
import {
    INITIAL_DEVICE_UPLOAD_CONCURRENCY,
    MAX_DEVICE_UPLOAD_CONCURRENCY,
} from "./deviceUploadConcurrency";
import {
    DeletionJobTracker,
    type DeletionProgress,
} from "./deletionJobTracker";
import {
    DeviceReceiptRunner,
    verifyReceivedChunks,
} from "./deviceReceiptRunner";
import {
    importLinkName,
    importLinkProblem,
    type ImportKind,
    type ImportLink,
    type RefusedLink,
} from "./importLinks";
import { JobList } from "./jobList";
import {
    fromJob,
    jobNeedsBotIntakeCleanup,
    jobState,
} from "./TransferProjection";
import {
    lacksFile,
    retainTransferBatches,
    safeTransferMetadata,
    TransferRecoveryStore,
    type RecoverySnapshot,
} from "./transferRecoveryStore";
export {
    fromJob,
    retainTransferBatches,
    safeTransferMetadata,
    verifyReceivedChunks,
    type DeletionProgress,
};
export type TransferState =
    | "queued"
    | "verifying"
    | "receiving"
    | "awaiting_file"
    | "uploading"
    | "cancelling"
    | "completed"
    | "error"
    | "cancelled";
export interface Transfer {
    key: string;
    name: string;
    size: number;
    lastModified: number;
    destination: string;
    relativePath?: string;
    folderUpload?: FolderUploadMetadata;
    batchId?: string;
    scheduleGroupId?: string;
    batchName?: string;
    batchCreatedAt?: number;
    state: TransferState;
    phase: string;
    current: number;
    /** Transient browser-observed bytes; current remains the confirmed resume offset. */
    sentCurrent?: number;
    reportedPercentage?: number;
    total: number;
    uploadId?: string;
    /** The receipt of this file that a server restart ended. */
    replacesUploadId?: string;
    jobId?: string;
    /** The browser tab that has the file. */
    tab?: string;
    /** Another open tab has the file, so this one only shows the upload. */
    sentElsewhere?: boolean;
    remoteRequestId?: string;
    kind?: string;
    webdav?: { passwordName: string | null };
    error?: string;
    file?: File;
    controller?: AbortController;
    createdAt?: number;
    startedAt?: number;
    finishedAt?: number;
    meter?: ProgressSample;
    stage?: string;
    stageKind?: StageKind;
    stageState?: StageState;
    stagePhase?: string;
    waitReason?: WaitReason | null;
    workspaceKind?: WorkspaceKind | null;
    isWaiting?: boolean;
    isByteTransfer?: boolean;
    isTerminal?: boolean;
    isRetryable?: boolean;
    /** Why the server will not retry this job, when its error does not say. */
    retryHelp?: string;
    serverStatus?: string;
    jobUpdatedAt?: number;
    speedBytesPerSecond?: number | null;
    etaSeconds?: number | null;
    retryAt?: number | null;
    progressUpdatedAt?: number | null;
    serverObservedAt?: number;
    historyOnly?: boolean;
    botIntakeCleanupPending?: boolean;
    botIntakeReviewRequired?: boolean;
    interruptedUploadRecovery?: Job["interrupted_upload_recovery"];
    archivePasswordRequired?: boolean;
    pdfPasswordOperation?: Job["pdf_password_operation"];
    /** Browser-only receipt: server-discovered jobs never open this device's popup. */
    initiatedHere?: boolean;
    location?: TransferLocation;
    torrentChoice?: { path: string; size: number }[];
    archiveFiles?: Job["archive_files"];
}
// Device receipts have their own slots; Telegram work never holds one.
export const BROWSER_RECEIVE_CONCURRENCY = MAX_DEVICE_UPLOAD_CONCURRENCY;
export const BROWSER_RECEIVE_INITIAL_CONCURRENCY =
    INITIAL_DEVICE_UPLOAD_CONCURRENCY;
const PROGRESS_UPDATE_MS = 250;
/** Thousands of rows are counted with every update, so show them less often. */
const ROWS_PER_UPDATE_MS = 10;
const JOB_POLL_INTERVAL_MS = 1500;
const HIDDEN_JOB_POLL_INTERVAL_MS = 5000;
/** One dropped request is routine. Three in a row are worth a notice. */
const POLL_FAILURES_BEFORE_NOTICE = 3;
const RETRY_CONCURRENCY = 4;
export interface UploadEntry {
    file: File;
    destination: string;
    relativePath?: string;
}
const terminal = new Set<TransferState>(["completed", "cancelled", "error"]);
export function uploadBackupState(
    items: Transfer[],
): "pending" | "attention" | null {
    const unfinished = items.filter(
        (item) =>
            item.kind !== "delete" &&
            !["completed", "cancelled"].includes(item.state),
    );
    if (
        unfinished.some((item) =>
            ["error", "awaiting_file"].includes(item.state),
        )
    )
        return "attention";
    return unfinished.length ? "pending" : null;
}
export function canCancelTransfer(item: Transfer): boolean {
    return (
        !item.historyOnly &&
        item.kind !== "delete" &&
        item.stage !== "backup_pending" &&
        !uploadRestartFailed(item) &&
        !botIntakeBlocksCancel(item) &&
        !["completed", "cancelled"].includes(item.state)
    );
}
function pageIsHidden(): boolean {
    return (
        typeof document !== "undefined" && document.visibilityState === "hidden"
    );
}
function jobPollInterval(): number {
    return pageIsHidden() ? HIDDEN_JOB_POLL_INTERVAL_MS : JOB_POLL_INTERVAL_MS;
}
function restartsHere(item: Transfer, job: Job): boolean {
    return (
        job.interrupted_upload_recovery === "start_again" &&
        settlesRestart(item)
    );
}
function transferFileIsVisible(item: Transfer): boolean {
    return item.state === "completed" || item.stage === "backup_pending";
}

/** Rows that are saved in the background are complete whenever a lock changes hands. */
function withSavedRows(
    locks: DeviceLockPort,
    storage: RecoveryStoragePort,
): DeviceLockPort {
    if (!storage.refresh) return locks;
    return {
        available: () => locks.available(),
        holdTab: (id) => locks.holdTab?.(id),
        watchTab: async (id) => locks.watchTab?.(id),
        run: (key, work, signal) =>
            locks.run(
                key,
                async () => {
                    await storage.refresh?.(RECOVERY_PREFIX + key);
                    try {
                        return await work();
                    } finally {
                        await storage.saved?.();
                    }
                },
                signal,
            ),
    };
}

export interface TransferManagerDeps {
    sendChunk?: UploadChunkTransport;
    api?: TransferApiPort;
    locks?: DeviceLockPort;
    storage?: RecoveryStoragePort;
}

export type TransferAction =
    "retry" | "cancel" | "retryBatch" | "cancelBatch" | "cancelAll";

/** Milliseconds that keep files and links of one selection in their order. */
const SELECTION_STEP = 0.001;

/** The row of an import before the server reports its job. */
function newImport(
    key: string,
    name: string,
    destination: string,
    kind: ImportKind,
    requestId: string,
    position = 0,
): Transfer {
    const torrent = kind === "torrent";
    const now = Date.now();
    return {
        key,
        name,
        destination,
        batchId: key,
        batchName: name,
        batchCreatedAt: now + position * SELECTION_STEP,
        createdAt: now,
        initiatedHere: true,
        size: 0,
        lastModified: 0,
        current: 0,
        total: 0,
        kind,
        remoteRequestId: requestId,
        state: "uploading",
        stage: torrent ? "torrent_metadata" : "checking_source",
        phase: torrent ? "Starting torrent import…" : "Starting URL import…",
    };
}

export class TransferManager {
    private readonly api: TransferApiPort;
    private readonly locks: DeviceLockPort;
    private readonly storage: RecoveryStoragePort;
    private readonly recovery: TransferRecoveryStore;
    private readonly deletions: DeletionJobTracker;
    private readonly receipts: DeviceReceiptRunner;
    private readonly cancellations: CancellationGroup;
    private items: Transfer[] = [];
    private readonly tab = crypto.randomUUID().slice(0, 8);
    /** Other tabs that were looked for once, and those that are open. */
    private seenTabs = new Set([this.tab]);
    private openTabs = new Set<string>();
    private heldTab = false;
    private listeners = new Set<() => void>();
    private batchProgress = new BatchProgressTracker();
    private enabled = false;
    private admissionPaused = false;
    private timer: ReturnType<typeof setTimeout> | undefined;
    private progressTimer: ReturnType<typeof setTimeout> | undefined;
    /** Rows that changed together are shown and saved once. */
    private changedTogether: Transfer[] = [];
    private polling = false;
    private pollGeneration = 0;
    private pollController: AbortController | undefined;
    private lastPollAt = 0;
    private pollFailures = 0;
    private readonly jobList = new JobList();
    /** Cancellation is on its way, so an older server state must not replace it. */
    private cancelRequests = new Set<string>();
    /** Actions that the server has not answered yet. A repeated click joins them. */
    private readonly actions = new Map<string, Promise<void>>();
    private shownActions = "";
    private actionTimer: ReturnType<typeof setTimeout> | undefined;
    private refreshRequested = false;
    private historyRevision = 0;
    private remoteStarts = new Map<
        string,
        {
            url: string;
            destination: string;
            singleThreaded: boolean;
            requestId: string;
            kind: ImportKind;
            filename?: string;
        }
    >();
    private remoteSubmitting = new Set<string>();
    constructor(deps: TransferManagerDeps = {}) {
        const sendChunk = deps.sendChunk ?? sendUploadChunk;
        this.api = deps.api ?? defaultTransferApiPort;
        this.storage = deps.storage ?? browserRecoveryStorage();
        this.locks = withSavedRows(
            deps.locks ?? defaultDeviceLockPort,
            this.storage,
        );
        this.recovery = new TransferRecoveryStore(this.storage);
        this.cancellations = new CancellationGroup(this.api);
        this.deletions = new DeletionJobTracker({
            api: this.api,
            onChange: () => this.publish(false),
            onRefresh: () => this.refreshJobs(),
        });
        this.receipts = new DeviceReceiptRunner({
            api: this.api,
            locks: this.locks,
            sendChunk,
            isEnabled: () => this.enabled,
            isAdmissionPaused: () => this.admissionPaused,
            getItems: () => this.items,
            update: (key, values) => this.update(key, values),
            publish: (persist, changed) => this.publish(persist, changed),
            reconcileDeviceTransfer: (item) =>
                this.reconcileDeviceTransfer(item),
            supersedeReceipt: (id) => {
                this.recovery.dismiss(id);
                // Save the dismissal together with the next row update.
                this.recovery.historyStorageDirty = true;
            },
            refreshJobs: () => this.refreshJobs(),
            scheduleJobsRefresh: () => this.scheduleJobsRefresh(),
            hasActiveWork: () => this.hasActiveWork(),
        });
        this.items = this.recovery.restore();
    }
    get recoveryWarning() {
        return this.recovery.warning;
    }
    set recoveryWarning(value: string) {
        this.recovery.warning = value;
    }
    /** Panel-wide connection state. A failed check is not an error of each file. */
    get connectionNotice(): string {
        return (
            this.receipts.connectionNotice ||
            (this.pollFailures >= POLL_FAILURES_BEFORE_NOTICE
                ? "TGDrive is not answering. Progress updates when the connection is back."
                : "")
        );
    }
    subscribe = (listener: () => void) => {
        this.listeners.add(listener);
        return () => {
            this.listeners.delete(listener);
        };
    };
    snapshot = () => this.items;
    private reconcileDeviceTransfer(
        item: Transfer,
        records?: Map<string, Transfer>,
        invalidRecords = false,
    ): boolean {
        const result = this.recovery.reconcileDeviceTransfer(
            item,
            records,
            invalidRecords,
        );
        if (result.removed) {
            this.items = this.items.filter((row) => row !== item);
            this.publish(false);
        }
        return result.alive;
    }
    private deviceLock<T>(
        key: string,
        work: () => Promise<T>,
        signal?: AbortSignal,
    ): Promise<T> {
        return this.locks.run(key, work, signal);
    }
    private deviceStorageChanged = (
        event: Pick<StorageEvent, "key" | "newValue">,
    ) => {
        const result = this.recovery.handleStorageEvent(event, this.items);
        if (!result.changed) {
            const key = event.key?.split(":")[1];
            const item = this.items.find((row) => row.key === key);
            if (item) this.followOtherTabs([item], true);
            return;
        }
        this.items = result.items;
        this.publish(false);
    };
    private async loadMoreRows() {
        await this.storage.load?.((changes) => {
            if (!this.enabled) return;
            // Another tab can save thousands of rows that this tab does not show.
            const shown =
                changes.length > 20 &&
                new Set(this.items.map((item) => RECOVERY_PREFIX + item.key));
            for (const [key, newValue] of changes)
                if (!shown || shown.has(key))
                    this.deviceStorageChanged({ key, newValue });
        });
        const items = this.recovery.restoreMore(this.items);
        if (items === this.items) return;
        this.items = items;
        this.publish(false);
        this.followOtherTabs();
    }
    /** Shows uploads that another open tab sends, instead of asking for a file. */
    private followOtherTabs(items = this.items, saved = false) {
        let changed = false;
        for (const item of items) {
            if (!lacksFile(item)) continue;
            const tab = saved ? this.recovery.savedTab(item) : item.tab;
            if (tab && !this.seenTabs.has(tab)) {
                this.seenTabs.add(tab);
                void this.watchTab(tab);
                continue;
            }
            const open = Boolean(tab && this.openTabs.has(tab));
            if (!open && !item.sentElsewhere) continue;
            this.recovery.followOtherTab(item, open);
            changed = true;
        }
        if (!changed) return;
        this.progressTimer ??= setTimeout(
            () => this.publish(false),
            PROGRESS_UPDATE_MS,
        );
        if (this.hasActiveWork()) this.scheduleJobsRefresh();
    }
    private async watchTab(tab: string) {
        const other = await this.locks.watchTab?.(tab).catch(() => undefined);
        if (!other) return;
        this.openTabs.add(tab);
        this.followOtherTabs(this.items, true);
        await other.closed.catch(() => {});
        this.openTabs.delete(tab);
        this.followOtherTabs(this.items, true);
    }
    /** Other tabs see that this one has the file, as long as it is open. */
    private ownsFile(): Pick<Transfer, "tab"> {
        if (!this.heldTab) this.locks.holdTab?.(this.tab);
        this.heldTab = true;
        return { tab: this.tab };
    }
    batchProgressSnapshot = () => this.batchProgress.snapshot();
    deletionSnapshot = () => this.deletions.snapshot();
    trackDeletions(jobs: Pick<Job, "id" | "name">[]) {
        this.deletions.track(jobs);
    }
    dismissDeletionResult = () => {
        this.deletions.dismiss();
    };
    refreshJobs = () => {
        if (this.polling) this.refreshRequested = true;
        else void this.poll();
    };
    hasActiveWork = () =>
        this.receipts.hasProcessing() ||
        this.remoteSubmitting.size > 0 ||
        this.items.some(
            (item) =>
                !terminal.has(item.state) &&
                (item.jobId ||
                    (item.state !== "awaiting_file" &&
                        (item.file || item.uploadId || item.remoteRequestId))),
        ) ||
        this.deletions.hasActive();
    private scheduleNextPoll() {
        clearTimeout(this.timer);
        if (!this.enabled) return;
        this.timer = setTimeout(
            () => void this.poll(),
            this.hasActiveWork()
                ? jobPollInterval()
                : pageIsHidden()
                  ? 60000
                  : 30000,
        );
    }
    private pollVisibilityChanged = (event: Event) => {
        if (!this.enabled || this.polling) return;
        if (pageIsHidden()) {
            if (event.type === "visibilitychange" && !this.hasActiveWork())
                this.scheduleNextPoll();
            return;
        }
        if (Date.now() - this.lastPollAt < JOB_POLL_INTERVAL_MS) {
            if (!this.hasActiveWork()) this.scheduleNextPoll();
        } else void this.poll();
    };
    private scheduleJobsRefresh() {
        if (!this.enabled || this.polling) return;
        clearTimeout(this.timer);
        this.timer = setTimeout(
            () => void this.poll(),
            Math.max(0, this.lastPollAt + jobPollInterval() - Date.now()),
        );
    }
    async retryDeletion(id: string) {
        await this.deletions.retry(id);
    }
    private publish(persist = true, changed?: Transfer[]) {
        clearTimeout(this.progressTimer);
        this.progressTimer = undefined;
        const now = Date.now();
        if (this.enabled && !this.admissionPaused)
            this.batchProgress.observe(summarizeRunning(this.items, now), now);
        else this.batchProgress.clear();
        if (!persist) {
            this.items = [...this.items];
            for (const listener of this.listeners) listener();
            return;
        }
        this.items = this.recovery.persist(this.items, changed);
        for (const listener of this.listeners) listener();
    }
    private publishTogether(item: Transfer) {
        this.changedTogether.push(item);
        if (this.changedTogether.length === 1)
            setTimeout(() =>
                this.publish(true, this.changedTogether.splice(0)),
            );
    }
    private update(key: string, values: Partial<Transfer>, together = false) {
        const item = this.items.find((item) => item.key === key);
        if (item) {
            Object.assign(item, values);
            if (values.file)
                Object.assign(item, this.ownsFile(), { sentElsewhere: false });
            else if ("file" in values) item.tab = undefined;
            if (item.state !== "receiving") item.sentCurrent = undefined;
            if (["receiving", "verifying"].includes(item.state))
                item.startedAt ??= Date.now();
            if (values.state && !terminal.has(values.state))
                item.finishedAt = undefined;
            if (terminal.has(item.state)) item.finishedAt ??= Date.now();
            if (item.state === "receiving")
                item.meter = sampleProgress(
                    item.meter,
                    item.state,
                    item.sentCurrent ?? item.current,
                    Date.now(),
                );
            else item.meter = undefined;
            const progressOnly = Object.keys(values).every(
                (key) => key === "sentCurrent",
            );
            if (progressOnly && (item.sentCurrent ?? 0) < item.total)
                this.progressTimer ??= setTimeout(
                    () => this.publish(false),
                    Math.max(
                        PROGRESS_UPDATE_MS,
                        this.items.length / ROWS_PER_UPDATE_MS,
                    ),
                );
            else if (together) this.publishTogether(item);
            else this.publish(!progressOnly, [item]);
        }
    }
    setEnabled(enabled: boolean) {
        if (this.enabled === enabled) return;
        this.pollGeneration++;
        this.enabled = enabled;
        if (!enabled) {
            this.pollController?.abort();
            this.pollController = undefined;
            this.polling = false;
            this.refreshRequested = false;
            this.jobList.clear();
            window.removeEventListener("storage", this.deviceStorageChanged);
            window.removeEventListener("focus", this.pollVisibilityChanged);
            if (typeof document !== "undefined")
                document.removeEventListener(
                    "visibilitychange",
                    this.pollVisibilityChanged,
                );
            this.batchProgress.clear();
            clearTimeout(this.timer);
            clearTimeout(this.progressTimer);
            this.progressTimer = undefined;
            this.receipts.pause();
            for (const item of this.items) item.controller?.abort();
            return;
        }
        window.addEventListener("storage", this.deviceStorageChanged);
        window.addEventListener("focus", this.pollVisibilityChanged);
        if (typeof document !== "undefined")
            document.addEventListener(
                "visibilitychange",
                this.pollVisibilityChanged,
            );
        this.recovery.historyStorageDirty = true;
        this.followOtherTabs();
        if (this.storage.load) void this.loadMoreRows();
        void this.poll();
        void this.receipts.startNext();
    }
    setAdmissionPaused(paused: boolean) {
        if (this.admissionPaused === paused) return;
        this.admissionPaused = paused;
        if (paused) this.batchProgress.clear();
        this.receipts.admissionChanged(paused);
    }
    canQueue(count: number): boolean {
        const unfinished = new Set(
            this.items
                .filter(
                    (item) => !["completed", "cancelled"].includes(item.state),
                )
                .map(transferTaskId),
        );
        const retainedRows = this.items.filter((item) =>
            unfinished.has(transferTaskId(item)),
        ).length;
        return (
            Number.isSafeInteger(count) &&
            count >= 0 &&
            Number.isSafeInteger(retainedRows + count)
        );
    }
    add(files: File[], destination: string, maxSize: number): string[] {
        return this.addEntries(
            files.map((file) => ({ file, destination })),
            maxSize,
        );
    }
    addEntries(
        entries: UploadEntry[],
        maxSize: number,
        requireAll = false,
        batch?: {
            name: string;
            folderUpload: FolderUploadMetadata;
        },
    ): string[] {
        const rejected: string[] = [];
        const accepted = entries.filter(({ file }) => {
            if (
                !Number.isSafeInteger(file.size) ||
                !file.size ||
                file.size > maxSize
            ) {
                rejected.push(
                    file.name +
                        (file.size
                            ? ": exceeds the upload limit"
                            : ": empty files are not supported"),
                );
                return false;
            }
            return true;
        });
        if (requireAll && rejected.length) return rejected;
        if (!this.canQueue(accepted.length))
            return [
                "This selection is too large to track. Choose fewer files.",
            ];
        if (!accepted.length) return rejected;
        const folder = batch?.folderUpload;
        const createdAt = folder ? folder.created_at * 1000 : Date.now();
        const scheduleGroupId = folder?.id || crypto.randomUUID();
        accepted.forEach(({ file, destination, relativePath }, index) => {
            const key = crypto.randomUUID();
            this.items.push({
                key,
                initiatedHere: true,
                createdAt: Date.now(),
                batchId: folder?.id || key,
                scheduleGroupId,
                batchName: folder?.name || file.name,
                batchCreatedAt: folder
                    ? createdAt
                    : createdAt + index * SELECTION_STEP,
                relativePath,
                ...(folder ? { folderUpload: folder } : {}),
                name: file.name,
                size: file.size,
                lastModified: file.lastModified,
                destination,
                state: "queued",
                phase: "Waiting to send from this device",
                current: 0,
                total: file.size,
                file,
                ...this.ownsFile(),
            });
        });
        this.publish();
        void this.receipts.startNext();
        return rejected;
    }
    addJob(jobId: string, name: string, destination: string, kind = "upload") {
        if (kind === "delete") {
            this.refreshJobs();
            return;
        }
        this.items.push({
            key: crypto.randomUUID(),
            initiatedHere: true,
            createdAt: Date.now(),
            name,
            batchId: crypto.randomUUID(),
            batchName: name,
            batchCreatedAt: Date.now(),
            size: 0,
            lastModified: 0,
            destination,
            jobId,
            kind,
            state: "uploading",
            phase: "Queued on server",
            current: 0,
            total: 0,
        });
        this.publish();
        void this.poll();
    }
    startRemote(
        url: string,
        destination: string,
        singleThreaded: boolean,
        requestId: string,
        kind: ImportKind = "remote",
        filename?: string,
    ): string {
        url = url.trim();
        const problem = importLinkProblem(url, kind);
        if (problem) throw new Error(problem);
        this.requireRoom(1);
        const key = crypto.randomUUID();
        this.items.push(
            newImport(
                key,
                filename || importLinkName(url, kind),
                destination,
                kind,
                requestId,
            ),
        );
        this.remoteStarts.set(key, {
            url,
            destination,
            singleThreaded,
            requestId,
            kind,
            filename,
        });
        this.publish();
        void this.submitRemote(key);
        return key;
    }
    startTorrent(url: string, destination: string, requestId: string): string {
        return this.startRemote(url, destination, false, requestId, "torrent");
    }
    /**
     * Starts several imports with one request and reports the refused links.
     * After a lost answer, the same request IDs never import a link twice.
     */
    async startLinks(
        kind: ImportKind,
        links: ImportLink[],
        destination: string,
        singleThreaded: boolean,
    ): Promise<RefusedLink[]> {
        this.requireRoom(links.length);
        const { results } = await this.api.importLinks(
            kind === "torrent" ? "torrent" : "url",
            links,
            destination,
            singleThreaded,
        );
        const byRequest = new Map(
            results.map((result) => [result.client_request_id, result]),
        );
        const known = new Map(this.items.map((item) => [item.jobId, item]));
        const refused: RefusedLink[] = [];
        links.forEach(({ url, client_request_id }, index) => {
            const result = byRequest.get(client_request_id);
            if (!result?.id) {
                refused.push({
                    url,
                    reason:
                        result?.error ||
                        "The server did not accept this link. Try again.",
                });
                return;
            }
            // Polling may have found this job before the answer arrived.
            const found = known.get(result.id);
            if (found) {
                found.initiatedHere = true;
                return;
            }
            const item = newImport(
                crypto.randomUUID(),
                importLinkName(url, kind),
                destination,
                kind,
                client_request_id,
                index,
            );
            this.items.push(
                Object.assign(
                    item,
                    result.data ? fromJob(result.data, kind) : {},
                    { jobId: result.id },
                ),
            );
        });
        this.publish();
        void this.poll();
        return refused;
    }
    private requireRoom(count: number) {
        if (!this.canQueue(count))
            throw new Error(
                "Finish or cancel an existing transfer before adding more.",
            );
    }
    async chooseTorrentFiles(key: string, files: number[]) {
        const item = this.items.find((row) => row.key === key);
        if (!item?.jobId) return;
        const job = await this.api.chooseTorrentFiles(item.jobId, files);
        this.update(key, {
            ...fromJob(job, item.kind),
            torrentChoice: undefined,
        });
    }
    private acceptRemote(key: string, result: { id: string; data?: Job }) {
        const item = this.items.find((row) => row.key === key);
        if (!item) return;
        if (result.id) {
            item.jobId = result.id;
            // Polling may discover this server job before its start response arrives.
            this.items = this.items.filter(
                (row) => row.key === key || row.jobId !== result.id,
            );
            this.remoteStarts.delete(key);
        }
        if (result.data && item.state !== "cancelled")
            Object.assign(item, fromJob(result.data, item.kind));
        else if (!["cancelled", "cancelling"].includes(item.state)) {
            item.state = "uploading";
            item.phase =
                item.kind === "torrent"
                    ? "Reading torrent metadata…"
                    : "Checking source…";
            item.stage =
                item.kind === "torrent"
                    ? "torrent_metadata"
                    : "checking_source";
            item.stageKind =
                item.kind === "torrent" ? "workspace" : "url_import";
            item.stageState = "active";
            item.stagePhase = item.stage;
            item.waitReason = null;
            item.workspaceKind = item.kind === "torrent" ? "torrent" : null;
            item.isWaiting = false;
            item.isByteTransfer = false;
            item.isTerminal = false;
            item.isRetryable = undefined;
            item.retryHelp = undefined;
            item.error = undefined;
        }
        this.publish();
    }
    private async recoverRemote(key: string, originalError?: unknown) {
        const item = this.items.find((row) => row.key === key);
        if (!item?.remoteRequestId) return;
        const generation = this.pollGeneration;
        try {
            const result = await this.api.remoteRequest(item.remoteRequestId);
            if (generation !== this.pollGeneration) return;
            if (!result.id && result.data.status === "queued")
                throw new Error(
                    "The server is still accepting this import. Retry to check it.",
                );
            this.acceptRemote(key, result);
        } catch (error) {
            if (generation !== this.pollGeneration) return;
            if (["cancelled", "cancelling"].includes(item.state)) return;
            this.update(key, {
                state: "error",
                stage:
                    item.kind === "torrent"
                        ? "torrent_metadata"
                        : "checking_source",
                phase: "Import needs attention",
                error: errorMessage(originalError || error),
            });
        }
    }
    private async submitRemote(key: string) {
        const pending = this.remoteStarts.get(key);
        if (!pending || this.remoteSubmitting.has(key)) return;
        this.remoteSubmitting.add(key);
        try {
            this.acceptRemote(
                key,
                pending.kind === "torrent"
                    ? await this.api.torrent(
                          pending.url,
                          pending.destination,
                          pending.requestId,
                      )
                    : await this.api.remote(
                          pending.url,
                          pending.destination,
                          pending.singleThreaded,
                          pending.requestId,
                          pending.filename,
                      ),
            );
        } catch (error) {
            // A lost response must not silently create a second import on retry.
            await this.recoverRemote(key, error);
        } finally {
            this.remoteSubmitting.delete(key);
            void this.poll();
        }
    }
    async resume(key: string, file: File) {
        const item = this.items.find((item) => item.key === key);
        if (!item) return;
        if (isServerImport(item))
            throw new Error(
                "Imports resume on the server. Retry the transfer instead.",
            );
        if (
            !this.reconcileDeviceTransfer(item) ||
            item.jobId ||
            uploadRestartFailed(item) ||
            ["completed", "cancelled", "cancelling"].includes(item.state)
        ) {
            this.publish(false);
            return;
        }
        if (
            file.name.normalize("NFC") !== item.name.normalize("NFC") ||
            file.size !== item.size
        )
            throw new Error(
                "Choose the same file name and size as the original upload.",
            );
        this.receipts.retryNow(key);
        this.update(key, {
            file,
            state: "queued",
            error: undefined,
            phase: "Waiting to check the original file",
        });
        void this.receipts.startNext();
    }
    async resumeBatchFiles(batchId: string, files: File[]) {
        let recovery: RecoverySnapshot;
        try {
            recovery = this.recovery.readRecords();
        } catch {
            throw new Error(
                "Your browser could not read transfer recovery information. Restore browser storage access before resuming this folder.",
            );
        }
        const saved = new Map(recovery.rows.map((row) => [row.key, row]));
        const batch = this.items
            .filter((item) => transferTaskId(item) === batchId)
            .filter((item) =>
                this.reconcileDeviceTransfer(item, saved, recovery.invalid),
            );
        const pending = batch.filter(canChooseOriginal);
        const folderBatch = batch.some((item) => Boolean(item.folderUpload));
        const fileKey = (file: File) =>
            folderBatch
                ? "path:" + (file.webkitRelativePath || "").normalize("NFC")
                : JSON.stringify([
                      file.name.normalize("NFC"),
                      file.size,
                      file.lastModified,
                  ]);
        const itemKey = (item: Transfer) =>
            folderBatch
                ? "path:" + (item.relativePath || "").normalize("NFC")
                : JSON.stringify([
                      item.name.normalize("NFC"),
                      item.size,
                      item.lastModified,
                  ]);
        const selected = new Map<string, File[]>();
        for (const file of files) {
            const key = fileKey(file);
            selected.set(key, [...(selected.get(key) || []), file]);
        }
        const expected = new Map<string, number>();
        for (const item of pending) {
            const key = itemKey(item);
            expected.set(key, (expected.get(key) || 0) + 1);
        }
        let matched = 0;
        const errors: string[] = [];
        for (const item of pending) {
            const key = itemKey(item);
            const candidates = selected.get(key);
            if (!candidates?.length) continue;
            if (candidates.length !== 1 || expected.get(key) !== 1) {
                errors.push(
                    "More than one file matches " +
                        (item.relativePath || item.name) +
                        ". Choose that file individually.",
                );
                continue;
            }
            const file = candidates[0];
            if (!file) continue;
            if (
                file.name.normalize("NFC") !== item.name.normalize("NFC") ||
                file.size !== item.size
            ) {
                errors.push(
                    (item.relativePath || item.name) +
                        ": the name or size differs from the original upload.",
                );
                continue;
            }
            Object.assign(item, {
                file,
                ...this.ownsFile(),
                state: "queued",
                error: undefined,
                finishedAt: undefined,
                phase: "Waiting to check the original file",
            });
            this.receipts.retryNow(item.key);
            matched += 1;
            selected.delete(key);
        }
        let skipped = 0;
        for (const item of batch) {
            if (pending.includes(item)) continue;
            const key = itemKey(item);
            const candidates = selected.get(key);
            if (!candidates?.length) continue;
            const remaining = candidates.filter(
                (file) =>
                    file.name.normalize("NFC") !== item.name.normalize("NFC") ||
                    file.size !== item.size,
            );
            skipped += candidates.length - remaining.length;
            selected.set(key, remaining);
        }
        if (matched) {
            this.publish();
            void this.receipts.startNext();
        }
        return {
            matched,
            skipped,
            remaining: pending.length - matched,
            unmatched: files.length - matched - skipped,
            errors,
        };
    }
    /** This browser already sent the file again with another receipt. */
    isSuperseded(job: Job): boolean {
        return (
            (job.interrupted_upload_recovery === "start_again" ||
                Boolean(job.replaced_by)) &&
            this.recovery.isDismissed(job.id)
        );
    }

    /** A finished history page can see a new outcome before the jobs poll. */
    observeHistoryJobs(jobs: Job[]) {
        const records = new Map(jobs.map((job) => [job.id, job]));
        const changed: Transfer[] = [];
        let filesChanged = false;
        for (const item of this.items) {
            const job = records.get(transferRecordId(item));
            if (!job || restartsHere(item, job)) continue;
            const newer = olderJobState(item.jobUpdatedAt, job.updated_at);
            const archived =
                job.retained === false &&
                !item.historyOnly &&
                !olderJobState(job.updated_at, item.jobUpdatedAt);
            if (!newer && !archived) continue;
            const wasVisible = transferFileIsVisible(item);
            Object.assign(item, fromJob(job, item.kind), {
                jobId: job.id,
                file: undefined,
                meter: undefined,
                sentCurrent: undefined,
            });
            changed.push(item);
            if (!wasVisible && transferFileIsVisible(item)) filesChanged = true;
        }
        if (changed.length) this.publish(true, changed);
        if (filesChanged)
            window.dispatchEvent(
                new CustomEvent("tgdrive:files-changed", {
                    detail: { deletion: false },
                }),
            );
    }

    async reviewBotIntake(jobId: string) {
        await this.api.reviewBotIntake(jobId);
        this.refreshJobs();
    }

    /** Whether this action still waits for the server, so its button is busy. */
    isPending(action: TransferAction, target = ""): boolean {
        return (
            this.actions.has(action + ":" + target) ||
            (action === "cancel" && this.cancelRequests.has(target))
        );
    }
    private once(
        action: TransferAction,
        target: string,
        work: () => Promise<void>,
    ): Promise<void> {
        const id = action + ":" + target;
        const pending = this.actions.get(id);
        if (pending) return pending;
        const started = work().finally(() => {
            this.actions.delete(id);
            this.notifySoon();
        });
        this.actions.set(id, started);
        this.notifySoon();
        return started;
    }
    /** Many files change their buttons together, and an instant action never. */
    private notifySoon() {
        if (this.actionTimer) return;
        this.actionTimer = setTimeout(() => {
            this.actionTimer = undefined;
            const pending = [...this.actions.keys()].join("\n");
            if (pending === this.shownActions) return;
            this.shownActions = pending;
            this.items = [...this.items];
            for (const listener of this.listeners) listener();
        });
    }

    retry(key: string, password?: string, newPassword?: string) {
        return this.once("retry", key, () =>
            this.sendRetry(key, password, newPassword),
        );
    }
    private async sendRetry(
        key: string,
        password?: string,
        newPassword?: string,
    ) {
        const item = this.items.find((item) => item.key === key);
        if (!item || !canRetryTransfer(item)) return;
        if (item.jobId) {
            const job = await this.api.retryJob(
                item.jobId,
                password,
                newPassword,
            );
            if (!olderJobState(job.updated_at, item.jobUpdatedAt))
                this.update(key, { ...fromJob(job, item.kind), jobId: job.id });
            void this.poll();
        } else if (item.file) {
            this.receipts.retryNow(key);
            this.update(key, {
                state: "queued",
                error: undefined,
                phase: "Waiting to resume",
            });
            void this.receipts.startNext();
        } else if (isServerImport(item)) {
            this.update(key, {
                state: "uploading",
                error: undefined,
                phase: "Checking import status…",
            });
            if (this.remoteStarts.has(key)) await this.submitRemote(key);
            else if (item.remoteRequestId) await this.recoverRemote(key);
            else
                throw new Error(
                    "This import has no server job. Start a new import.",
                );
        }
    }
    cancel(key: string) {
        // A group that is being cancelled already covers this file.
        if (this.cancelRequests.has(key)) return Promise.resolve();
        return this.once("cancel", key, () => this.sendCancellation(key));
    }
    private async sendCancellation(key: string) {
        const item = this.items.find((item) => item.key === key);
        if (
            !item ||
            !this.reconcileDeviceTransfer(item) ||
            !canCancelTransfer(item)
        )
            return;
        this.update(key, {
            state: "cancelling",
            phase: "Cancelling and cleaning up",
            error: undefined,
        });
        item.controller?.abort();
        await this.confirmCancellation(item);
    }
    private async confirmCancellation(item: Transfer, together = false) {
        this.cancelRequests.add(item.key);
        try {
            await this.requestCancellation(item, together);
        } finally {
            this.cancelRequests.delete(item.key);
        }
    }
    /** Ends an item already shown as cancelling, on the server and in every tab. */
    private async requestCancellation(item: Transfer, together: boolean) {
        const key = item.key;
        const update = (values: Partial<Transfer>) =>
            this.update(key, values, together);
        this.receipts.clearRetryState(key);
        const cancel = async () => {
            if (
                !this.reconcileDeviceTransfer(item) ||
                !canCancelTransfer(item)
            ) {
                void this.receipts.startNext();
                return;
            }
            const dispatchedJobId = item.jobId;
            const dispatchedJobUpdatedAt = item.jobUpdatedAt;
            try {
                if (dispatchedJobId) {
                    const job = together
                        ? await this.cancellations.cancel(dispatchedJobId)
                        : (await this.api.cancelJob(dispatchedJobId)).data;
                    if (
                        job &&
                        !olderJobState(job.updated_at, item.jobUpdatedAt)
                    )
                        update(fromJob(job, item.kind));
                } else if (isServerImport(item) && item.remoteRequestId) {
                    this.acceptRemote(
                        key,
                        await this.api.cancelRemoteRequest(
                            item.remoteRequestId,
                        ),
                    );
                    this.remoteStarts.delete(key);
                } else {
                    let job: Job | undefined;
                    if (item.uploadId && together)
                        job = await this.cancellations.cancel(item.uploadId);
                    else if (item.uploadId)
                        await this.api.cancelUpload(item.uploadId);
                    // The server can have accepted the upload just before.
                    if (job && job.status !== "error")
                        update({ ...fromJob(job, item.kind), jobId: job.id });
                    else update({ state: "cancelled", phase: "Cancelled" });
                    item.file = undefined;
                }
            } catch (error) {
                if (
                    item.jobId !== dispatchedJobId ||
                    !canCancelTransfer(item) ||
                    olderJobState(dispatchedJobUpdatedAt, item.jobUpdatedAt)
                )
                    return;
                if (
                    error instanceof ApiError &&
                    error.code === "BACKUP_PENDING"
                ) {
                    update({
                        state: "uploading",
                        stage: "backup_pending",
                        error: undefined,
                        phase: "Securing your drive backup in Telegram",
                    });
                    void this.poll();
                    return;
                }
                // The server has no such transfer (e.g. a record left in this
                // browser from an earlier installation), so nothing is running.
                // A proxy's 404 has no TGDrive error code and proves nothing.
                if (
                    error instanceof ApiError &&
                    error.status === 404 &&
                    error.code
                ) {
                    update({
                        state: "cancelled",
                        phase: "Cancelled",
                        error: undefined,
                        file: undefined,
                    });
                    return;
                }
                update({
                    state: "cancelling",
                    error: errorMessage(error),
                    phase: "Cancellation not yet confirmed. Try Again.",
                });
                throw error;
            } finally {
                void this.receipts.startNext();
            }
        };
        if (isServerImport(item) || !this.locks.available()) await cancel();
        else await this.deviceLock(item.key, cancel);
    }
    clearFinished() {
        for (const item of this.items)
            if (
                item.jobId &&
                !botCleanupPending(item) &&
                ["completed", "cancelled"].includes(item.state)
            )
                this.recovery.dismiss(item.jobId);
        const unfinished = new Set(
            this.items
                .filter(
                    (item) =>
                        botCleanupPending(item) ||
                        !["completed", "cancelled"].includes(item.state),
                )
                .map(transferTaskId),
        );
        this.items = this.items.filter((item) =>
            unfinished.has(transferTaskId(item)),
        );
        this.publish();
    }
    async clearHistory() {
        const unfinished = new Set(
            this.items
                .filter(
                    (item) =>
                        (!item.jobId &&
                            !isServerImport(item) &&
                            item.state === "error") ||
                        botCleanupPending(item) ||
                        !["completed", "cancelled", "error"].includes(
                            item.state,
                        ),
                )
                .map(transferTaskId),
        );
        const removed = this.items.filter(
            (item) =>
                item.kind !== "delete" && !unfinished.has(transferTaskId(item)),
        );
        const keys = new Set(removed.map((item) => item.key));
        const excludeFolders = [
            ...new Set(
                this.items
                    .filter((item) => unfinished.has(transferTaskId(item)))
                    .flatMap((item) =>
                        item.folderUpload ? [item.folderUpload.id] : [],
                    ),
            ),
        ];
        await this.api.clearTransferHistory(excludeFolders);
        this.historyRevision++;
        this.items = this.items.filter((item) => !keys.has(item.key));
        this.publish();
    }
    private async cancelItems(items: Transfer[]) {
        let saved: RecoverySnapshot | undefined;
        try {
            saved = this.recovery.readRecords();
        } catch {
            /* Without readable records every file takes the confirmed path below. */
        }
        const records = new Map(saved?.rows.map((row) => [row.key, row]));
        const remaining: Transfer[] = [];
        for (const item of items) {
            const record = records.get(item.key);
            item.error = undefined;
            // Nothing was sent and no other tab took the file over.
            if (
                this.receipts.isUntouched(item) &&
                record &&
                !record.uploadId &&
                !record.jobId
            ) {
                this.receipts.clearRetryState(item.key);
                Object.assign(item, {
                    state: "cancelled",
                    phase: "Cancelled",
                    file: undefined,
                    finishedAt: Date.now(),
                });
                continue;
            }
            item.state = "cancelling";
            item.phase = "Cancelling and cleaning up";
            item.controller?.abort();
            this.cancelRequests.add(item.key);
            remaining.push(item);
        }
        this.publish(true, items);
        const failed = await this.settleEach(
            remaining,
            (item) => this.confirmCancellation(item, true),
            CANCELLATION_GROUP_SIZE,
        );
        if (failed)
            throw new Error(
                "Some cancellations are not confirmed. Check the affected files and try again.",
            );
    }
    /** One refused file must not leave the rest untouched. Returns the failures. */
    private async settleEach(
        items: Transfer[],
        work: (item: Transfer) => Promise<void>,
        concurrency: number,
    ): Promise<number> {
        const queue = items.values();
        let failed = 0;
        await Promise.all(
            Array.from({ length: concurrency }, async () => {
                for (const item of queue)
                    try {
                        await work(item);
                    } catch {
                        failed++;
                    }
            }),
        );
        return failed;
    }
    cancelBatch(batchId: string) {
        return this.once("cancelBatch", batchId, () =>
            this.cancelItems(
                this.items.filter(
                    (item) =>
                        transferTaskId(item) === batchId &&
                        this.canStartCancelling(item),
                ),
            ),
        );
    }
    private canStartCancelling(item: Transfer): boolean {
        return canCancelTransfer(item) && !this.cancelRequests.has(item.key);
    }
    retryBatch(batchId: string) {
        return this.once("retryBatch", batchId, () =>
            this.sendBatchRetry(batchId),
        );
    }
    private async sendBatchRetry(batchId: string) {
        const items = this.items.filter(
            (item) =>
                transferTaskId(item) === batchId && canRetryTransfer(item),
        );
        const failed = await this.settleEach(
            items,
            (item) => this.retry(item.key),
            RETRY_CONCURRENCY,
        );
        if (failed)
            throw new Error(
                failed +
                    " of " +
                    items.length +
                    (items.length === 1 ? " file" : " files") +
                    " could not be retried. Check the affected files and try again.",
            );
    }
    async cancelAll(keys?: string[]) {
        const selected = keys ? new Set(keys) : null;
        const pending = this.actions.get("cancelAll:");
        const work = () => {
            const items = this.items.filter(
                (item) =>
                    this.canStartCancelling(item) &&
                    (!selected || selected.has(item.key)),
            );
            return items.length ? this.cancelItems(items) : Promise.resolve();
        };
        // A second selection can name other files. Only those are sent.
        await (pending
            ? Promise.all([pending, work()])
            : this.once("cancelAll", "", work));
    }
    private async poll() {
        if (!this.enabled || this.polling) return;
        clearTimeout(this.timer);
        this.polling = true;
        const generation = this.pollGeneration;
        const controller = new AbortController();
        this.pollController = controller;
        this.lastPollAt = Date.now();
        for (const item of this.items
            .filter(
                (row) =>
                    isServerImport(row) &&
                    row.remoteRequestId &&
                    !row.jobId &&
                    !terminal.has(row.state) &&
                    !this.remoteSubmitting.has(row.key),
            )
            .slice(0, 8)) {
            this.remoteSubmitting.add(item.key);
            void this.recoverRemote(item.key).finally(() =>
                this.remoteSubmitting.delete(item.key),
            );
        }
        const deletionVersion = this.deletions.captureVersion();
        const historyRevision = this.historyRevision;
        try {
            const changes = await this.api.jobs(
                controller.signal,
                this.jobList.since,
            );
            if (generation !== this.pollGeneration) return;
            const { jobs, sent } = this.jobList.merge(changes);
            this.pollFailures = 0;
            let filesChanged = false;
            const deletionChanged = this.deletions.reconcilePolledJobs(
                jobs,
                deletionVersion,
            );
            this.items = this.recovery.mergeDismissed(
                this.items,
                this.recovery.historyStorageDirty,
            );
            const changed: Transfer[] = [];
            const clearedKeys = new Set<string>();
            const rows = new Map<string, Transfer>();
            for (const item of this.items)
                for (const id of [item.uploadId, item.jobId])
                    if (id && !rows.has(id)) rows.set(id, item);
            for (const job of jobs) {
                // Deletions are a single file-operation notice, never upload transfers.
                const cleanupPending = jobNeedsBotIntakeCleanup(job);
                if (
                    job.kind === "delete" ||
                    (this.recovery.isDismissed(job.id) && !cleanupPending)
                )
                    continue;
                if (
                    historyRevision !== this.historyRevision &&
                    !cleanupPending &&
                    ["completed", "cancelled", "error"].includes(job.status)
                )
                    continue;
                let item = rows.get(job.id);
                // This result was applied before and did not change.
                if (
                    !sent.has(job.id) &&
                    !job.history_cleared &&
                    item?.jobId === job.id &&
                    item.jobUpdatedAt === job.updated_at &&
                    item.serverStatus === job.status &&
                    item.state === jobState(job)
                )
                    continue;
                if (job.history_cleared && !item && !cleanupPending) continue;
                if (item && restartsHere(item, job)) continue;
                // This status was read before the cancellation reached the server.
                if (
                    item &&
                    this.cancelRequests.has(item.key) &&
                    !["completed", "cancelled", "cancelling"].includes(
                        fromJob(job).state ?? "",
                    )
                )
                    continue;
                if (
                    olderJobState(job.updated_at, item?.jobUpdatedAt) ||
                    (item?.historyOnly &&
                        !olderJobState(item.jobUpdatedAt, job.updated_at))
                )
                    continue;
                if (!item) {
                    item = {
                        key: crypto.randomUUID(),
                        name: job.name || "Server transfer",
                        batchId: "server:" + job.id,
                        batchName: job.name || "Server transfer",
                        batchCreatedAt: job.created_at
                            ? job.created_at * 1000
                            : Date.now(),
                        size: job.total || 0,
                        lastModified: 0,
                        destination: job.destination || "/",
                        jobId: job.id,
                        state: "uploading",
                        phase: "Queued",
                        current: 0,
                        total: job.total,
                    };
                    this.items.push(item);
                }
                if (!item.jobId) {
                    item.jobId = job.id;
                    item.file = undefined;
                    item.sentElsewhere = undefined;
                }
                this.receipts.clearRetryState(item.key);
                const wasVisible = transferFileIsVisible(item);
                const createdAt = item.createdAt;
                const startedAt = item.startedAt;
                Object.assign(item, fromJob(job, item.kind));
                if (job.history_cleared && !cleanupPending)
                    clearedKeys.add(item.key);
                if (startedAt)
                    item.startedAt = Math.min(
                        startedAt,
                        item.startedAt || startedAt,
                    );
                if (createdAt)
                    item.createdAt = Math.min(
                        createdAt,
                        item.createdAt || createdAt,
                    );
                if (terminal.has(item.state)) item.finishedAt ??= Date.now();
                else item.finishedAt = undefined;
                item.meter = undefined;
                changed.push(item);
                if (!wasVisible && transferFileIsVisible(item))
                    filesChanged = true;
            }
            const unfinished = new Set(
                this.items
                    .filter((item) => !terminal.has(item.state))
                    .map(transferTaskId),
            );
            const previousSize = this.items.length;
            this.items = this.items.filter(
                (item) =>
                    !clearedKeys.has(item.key) ||
                    unfinished.has(transferTaskId(item)),
            );
            this.publish(
                true,
                this.items.length === previousSize ? changed : undefined,
            );
            if (filesChanged || deletionChanged)
                window.dispatchEvent(
                    new CustomEvent("tgdrive:files-changed", {
                        detail: { deletion: deletionChanged },
                    }),
                );
        } catch {
            if (generation !== this.pollGeneration) return;
            this.pollFailures++;
            this.deletions.recordPollError();
            this.publish(false);
        } finally {
            if (generation === this.pollGeneration) {
                this.polling = false;
                this.pollController = undefined;
                if (this.refreshRequested && this.enabled) {
                    this.refreshRequested = false;
                    void this.poll();
                } else {
                    this.refreshRequested = false;
                    if (this.enabled) void this.receipts.startNext();
                    this.scheduleNextPoll();
                }
            }
        }
    }
}
export const transfers = new TransferManager();
export function isTransferActive(item: Transfer) {
    return !terminal.has(item.state);
}

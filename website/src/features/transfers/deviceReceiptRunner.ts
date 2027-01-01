import {
    ApiError,
    errorMessage,
    notifyDemoFilesReadOnly,
    sessionExpiryHandler,
} from "../../shared/api";
import type { Job, UploadSnapshot } from "../../shared/types";
import {
    DeviceUploadConcurrency,
    SMALL_FILE_BYTES,
} from "./deviceUploadConcurrency";
import { isConnectionFailure, ServerConnection } from "./serverConnection";
import type { DeviceLockPort, TransferApiPort } from "./transferPorts";
import { fromJob } from "./TransferProjection";
import { folderUploadFields, transferTaskId } from "./transferTasks";
import type { Transfer, TransferState } from "./transfers";
import type { UploadChunkTransport } from "./uploadTransport";
import { UploadWakeLock } from "./uploadWakeLock";

// Receipt verification/handoff is control work, independent of payload slots.
const RECEIPT_COMPLETION_CONCURRENCY = 2;
/** Four minutes in total for one file while the server itself is answering. */
const DEVICE_RETRY_DELAYS_MS = [
    2000, 4000, 8000, 16000, 30000, 60000, 60000, 60000,
];
/** Keeps a server that stops again and again from receiving a file forever. */
const MAX_SERVER_RESTARTS = 3;
const SENDING_AGAIN = "Server restarted. Sending again…";
const TERMINAL_STATES = new Set<TransferState>([
    "completed",
    "cancelled",
    "error",
]);
const scheduleGroup = (item: Transfer) =>
    item.folderUpload?.id || item.scheduleGroupId || transferTaskId(item);
/** The file's own date. The upload goes on without one that makes no sense. */
function fileDate(file: File): string | undefined {
    const date = new Date(file.lastModified);
    return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}
const isSmallFile = (item: Transfer) => item.size < SMALL_FILE_BYTES;

interface ChunkRequest {
    end: number;
    /** Resolves once the server has saved the chunk. */
    confirmed: Promise<void>;
    /** Resolves once the bytes have left this browser, or the request ended. */
    sent: Promise<void>;
    settled: boolean;
    abort(): void;
}

export async function verifyReceivedChunks(
    file: File,
    chunks: NonNullable<UploadSnapshot["checksums"]>,
    offset: number,
    progress: (bytes: number) => void = () => {},
    signal?: AbortSignal,
): Promise<void> {
    let checked = 0;
    for (const chunk of [...chunks].sort((a, b) => a.offset - b.offset)) {
        if (signal?.aborted)
            throw new DOMException("Upload paused", "AbortError");
        if (chunk.offset >= offset) break;
        if (
            chunk.offset !== checked ||
            chunk.size <= 0 ||
            chunk.offset + chunk.size > offset
        )
            throw new Error(
                "The server has incomplete resume information. Start a new upload.",
            );
        const digest = await crypto.subtle.digest(
            "SHA-256",
            await file
                .slice(chunk.offset, chunk.offset + chunk.size)
                .arrayBuffer(),
        );
        const hash = [...new Uint8Array(digest)]
            .map((byte) => byte.toString(16).padStart(2, "0"))
            .join("");
        if (hash !== chunk.sha256)
            throw new Error(
                "This file differs from the original upload. Choose the original file or cancel and start again.",
            );
        if (signal?.aborted)
            throw new DOMException("Upload paused", "AbortError");
        checked += chunk.size;
        progress(checked);
    }
    if (checked !== offset)
        throw new Error(
            "The server has incomplete resume information. Start a new upload.",
        );
}

export interface DeviceReceiptHost {
    api: Pick<
        TransferApiPort,
        | "createUpload"
        | "uploadHead"
        | "upload"
        | "cancelUpload"
        | "completeUpload"
        | "live"
        | "job"
    >;
    locks: DeviceLockPort;
    sendChunk: UploadChunkTransport;
    isEnabled(): boolean;
    isAdmissionPaused(): boolean;
    getItems(): Transfer[];
    update(key: string, values: Partial<Transfer>): void;
    publish(persist: boolean, changed?: Transfer[]): void;
    reconcileDeviceTransfer(item: Transfer): boolean;
    /** A new receipt replaces this one, so its failed job needs no row. */
    supersedeReceipt(id: string): void;
    refreshJobs(): void;
    scheduleJobsRefresh(): void;
    hasActiveWork(): boolean;
}

export class DeviceReceiptRunner {
    private readonly host: DeviceReceiptHost;
    private receiving = new Map<string, Transfer>();
    private processing = new Set<string>();
    private completing = 0;
    private completionQueue: (() => void)[] = [];
    private deviceConcurrency = new DeviceUploadConcurrency();
    private concurrencyTimer: ReturnType<typeof setInterval> | undefined;
    private stagingTimer: ReturnType<typeof setTimeout> | undefined;
    private stagingRetries = new Map<string, number>();
    private deviceRetryAttempts = new Map<string, number>();
    private serverRestarts = new Map<string, number>();
    /** Differs from the row key once a new receipt replaced an ended one. */
    private creationIds = new Map<string, string>();
    private admissionRetryAt = 0;
    private chunkSequence = 0;
    private readonly connection: ServerConnection;
    private readonly wakeLock = new UploadWakeLock();

    constructor(host: DeviceReceiptHost) {
        this.host = host;
        this.connection = new ServerConnection(
            (signal) => host.api.live(signal),
            () => {
                host.publish(false);
                this.startNext();
            },
        );
    }

    get connectionNotice(): string {
        return this.connection.notice;
    }

    hasProcessing(): boolean {
        return this.processing.size > 0;
    }

    clearRetryState(key: string) {
        this.deviceRetryAttempts.delete(key);
        this.stagingRetries.delete(key);
        this.serverRestarts.delete(key);
    }

    /** A person asked again, so do not wait for the next automatic check. */
    retryNow(key: string) {
        this.clearRetryState(key);
        this.connection.stop();
    }

    /** True until this tab has sent something the server may still hold. */
    isUntouched(item: Transfer): boolean {
        return Boolean(
            item.file &&
            !item.uploadId &&
            !item.jobId &&
            !this.processing.has(item.key),
        );
    }

    pause() {
        clearTimeout(this.stagingTimer);
        clearInterval(this.concurrencyTimer);
        this.concurrencyTimer = undefined;
        this.deviceConcurrency.pauseMeasurements(Date.now());
        this.connection.stop();
        this.wakeLock.set(false);
    }

    admissionChanged(paused: boolean) {
        this.deviceConcurrency.pauseMeasurements(Date.now());
        this.updateConcurrencyTimer();
        if (!paused) this.startNext();
    }

    private eligible(items: Transfer[], now: number) {
        return items.filter(
            (item) =>
                item.state === "queued" &&
                item.file &&
                !this.processing.has(item.key) &&
                now >= (this.stagingRetries.get(item.key) || 0),
        );
    }

    private activeGroupId(items: Transfer[]) {
        const active = items.find((item) => this.receiving.has(item.key));
        return active ? scheduleGroup(active) : undefined;
    }

    private focusedGroupId(items: Transfer[], ready: Transfer[]) {
        const active = this.activeGroupId(items);
        if (active) {
            // Keep receiving slots inside the active scheduling group.
            return ready.some(
                (candidate) => scheduleGroup(candidate) === active,
            )
                ? active
                : undefined;
        }
        const next = [...ready].sort(
            (a, b) =>
                (a.batchCreatedAt || a.createdAt || 0) -
                    (b.batchCreatedAt || b.createdAt || 0) ||
                scheduleGroup(a).localeCompare(scheduleGroup(b)),
        )[0];
        return next ? scheduleGroup(next) : undefined;
    }

    startNext() {
        try {
            if (!this.host.isEnabled() || this.host.isAdmissionPaused()) return;
            clearTimeout(this.stagingTimer);
            if (Date.now() < this.admissionRetryAt) {
                this.stagingTimer = setTimeout(
                    () => this.startNext(),
                    this.admissionRetryAt - Date.now(),
                );
                return;
            }
            if (this.connection.isDown) return;
            this.startCompletions();
            const items = this.host.getItems();
            const eligible = this.eligible(items, Date.now());
            const focusedGroup = this.focusedGroupId(items, eligible);
            for (const item of eligible) {
                if (scheduleGroup(item) !== focusedGroup) continue;
                const limit = this.deviceConcurrency.limitFor(
                    isSmallFile(item) && this.receivesOnlySmallFiles(),
                    Date.now(),
                );
                if (this.receiving.size >= limit) break;
                this.stagingRetries.delete(item.key);
                this.receiving.set(item.key, item);
                this.processing.add(item.key);
                void this.receiveNext(item);
            }
            const retryTimes = items
                .filter((item) => item.state === "queued" && item.file)
                .map((item) => this.stagingRetries.get(item.key) || 0)
                .filter((at) => at > Date.now());
            if (retryTimes.length)
                this.stagingTimer = setTimeout(
                    () => this.startNext(),
                    Math.max(0, Math.min(...retryTimes) - Date.now()),
                );
        } finally {
            this.updateConcurrencyTimer();
            if (this.host.hasActiveWork()) this.host.scheduleJobsRefresh();
        }
    }

    private receivesOnlySmallFiles() {
        return [...this.receiving.values()].every(isSmallFile);
    }

    private canMeasureDeviceUpload() {
        return (
            this.host.isEnabled() &&
            !this.host.isAdmissionPaused() &&
            (typeof document === "undefined" ||
                document.visibilityState !== "hidden")
        );
    }

    private sampleDeviceConcurrency() {
        const now = Date.now();
        if (!this.canMeasureDeviceUpload()) {
            this.deviceConcurrency.pauseMeasurements(now);
            return;
        }
        const previous = this.deviceConcurrency.limit;
        const items = this.host.getItems();
        const hasBacklog =
            now >= this.admissionRetryAt &&
            !this.connection.isDown &&
            // Their rate follows file size, not bandwidth, so it proves nothing.
            !this.receivesOnlySmallFiles() &&
            Boolean(this.focusedGroupId(items, this.eligible(items, now)));
        this.deviceConcurrency.sample(now, hasBacklog);
        if (previous !== this.deviceConcurrency.limit) this.startNext();
    }

    private updateConcurrencyTimer() {
        this.wakeLock.set(this.host.isEnabled() && this.receiving.size > 0);
        if (
            this.host.isEnabled() &&
            !this.host.isAdmissionPaused() &&
            this.receiving.size
        ) {
            this.concurrencyTimer ??= setInterval(
                () => this.sampleDeviceConcurrency(),
                1000,
            );
            return;
        }
        clearInterval(this.concurrencyTimer);
        this.concurrencyTimer = undefined;
        this.deviceConcurrency.pauseMeasurements(Date.now());
        if (
            !this.receiving.size &&
            !this.host
                .getItems()
                .some(
                    (item) =>
                        !item.jobId &&
                        item.file &&
                        !["completed", "cancelled"].includes(item.state),
                )
        )
            this.deviceConcurrency.reset(Date.now());
    }

    private async sendDeviceChunk(
        chunkId: string,
        expectedOffset: number,
        url: string,
        options: Parameters<UploadChunkTransport>[1],
        progress: Parameters<UploadChunkTransport>[2],
    ) {
        if (!this.canMeasureDeviceUpload())
            this.deviceConcurrency.pauseMeasurements(Date.now());
        this.deviceConcurrency.chunkStarted(
            chunkId,
            Date.now(),
            options.body.size,
        );
        let confirmedBytes: number | undefined;
        try {
            const response = await this.host.sendChunk(url, options, (sent) => {
                if (options.signal.aborted) return;
                if (!this.canMeasureDeviceUpload())
                    this.deviceConcurrency.pauseMeasurements(Date.now());
                this.deviceConcurrency.chunkProgress(chunkId, sent, Date.now());
                progress(sent);
            });
            if (
                response.ok &&
                Number(response.headers.get("Upload-Offset")) === expectedOffset
            )
                confirmedBytes = options.body.size;
            return response;
        } catch (error) {
            if (error instanceof DOMException && error.name === "TimeoutError")
                throw new ApiError(
                    "TGDrive stopped confirming this upload. Try Again.",
                    408,
                    "REQUEST_TIMEOUT",
                );
            if (error instanceof TypeError)
                throw new ApiError(errorMessage(error));
            throw error;
        } finally {
            this.deviceConcurrency.chunkFinished(
                chunkId,
                Date.now(),
                confirmedBytes,
            );
            this.sampleDeviceConcurrency();
        }
    }

    private async receiveNext(item: Transfer) {
        const controller = new AbortController();
        item.controller = controller;
        try {
            await this.host.locks.run(
                item.key,
                async () => {
                    if (!this.host.reconcileDeviceTransfer(item)) return;
                    if (
                        item.jobId ||
                        ["completed", "cancelled", "cancelling"].includes(
                            item.state,
                        )
                    ) {
                        this.host.publish(false);
                        return;
                    }
                    if (!this.host.isEnabled() || controller.signal.aborted)
                        throw new DOMException("Upload paused", "AbortError");
                    await this.receive(item, controller).catch((error) =>
                        this.continueAfterRestart(
                            item,
                            error,
                            controller.signal,
                        ),
                    );
                },
                controller.signal,
            );
        } catch (error) {
            const unreadable = await this.isUnreadable(item.file, error);
            try {
                this.host.reconcileDeviceTransfer(item);
            } catch (recoveryError) {
                this.host.update(item.key, {
                    state: "error",
                    error: errorMessage(recoveryError),
                });
                return;
            }
            if (item.jobId) {
                // The server can accept a receipt before its HTTP response is lost.
                // Its polled job remains authoritative over late device-request errors.
                this.host.refreshJobs();
            } else if (["cancelling", "cancelled"].includes(item.state)) {
                // The cancelling owner reports the outcome.
            } else if (unreadable) this.reportUnreadable(item);
            else this.handleFailure(item, error, controller.signal.aborted);
        } finally {
            item.controller = undefined;
            this.receiving.delete(item.key);
            this.processing.delete(item.key);
            this.startNext();
        }
    }

    /** The browser reports a file that changed on disk as a lost connection. */
    private async isUnreadable(file: File | undefined, error: unknown) {
        if (
            !file ||
            !(
                (error instanceof ApiError && error.status === 0) ||
                (error instanceof DOMException &&
                    ["NotReadableError", "NotFoundError"].includes(error.name))
            )
        )
            return false;
        return !(await this.canRead(file));
    }

    private async canRead(file: File) {
        try {
            await file.slice(0, 1).arrayBuffer();
            return true;
        } catch {
            return false;
        }
    }

    private reportUnreadable(item: Transfer) {
        this.host.update(item.key, {
            state: "error",
            phase: "Upload paused",
            error: "This file changed or can no longer be read on this device. Choose it again, or cancel and upload it as a new file.",
            file: undefined,
        });
    }

    /**
     * A server restart ends a receipt only if its received bytes are gone. The
     * receipt's job says whether the file was saved before that. If not, this tab
     * still has the file and sends it again with a new receipt.
     */
    private async continueAfterRestart(
        item: Transfer,
        error: unknown,
        signal: AbortSignal,
    ) {
        const { file, uploadId } = item;
        if (
            !file ||
            !uploadId ||
            !(error instanceof ApiError) ||
            error.code !== "UPLOAD_INTERRUPTED"
        )
            throw error;
        const readable = await this.canRead(file);
        const job = await this.endedReceiptJob(uploadId, signal);
        if (signal.aborted)
            throw new DOMException("Upload paused", "AbortError");
        // The job list can report the saved file during these requests.
        if (item.jobId) return;
        if (job && job.interrupted_upload_recovery !== "start_again") {
            this.acceptJob(item, job.id, job);
            return;
        }
        const restarts = (this.serverRestarts.get(item.key) ?? 0) + 1;
        this.clearRetryState(item.key);
        this.serverRestarts.set(item.key, restarts);
        this.creationIds.set(item.key, crypto.randomUUID());
        this.host.supersedeReceipt(uploadId);
        this.host.update(item.key, {
            uploadId: undefined,
            replacesUploadId: uploadId,
            current: 0,
            ...(restarts > MAX_SERVER_RESTARTS
                ? {
                      state: "error",
                      stage: "interrupted",
                      phase: "Failed · interrupted by restart",
                      error: "TGDrive restarted several times during this upload. Retry to send the file again.",
                  }
                : {
                      state: "queued",
                      stage: undefined,
                      phase: SENDING_AGAIN,
                      error: undefined,
                  }),
        });
        if (!readable) this.reportUnreadable(item);
    }

    private async endedReceiptJob(id: string, signal: AbortSignal) {
        try {
            return await this.host.api.job(id, signal);
        } catch (error) {
            // TGDrive's own 404: the receipt never became a job.
            if (error instanceof ApiError && error.status === 404 && error.code)
                return undefined;
            throw error;
        }
    }

    private handleFailure(item: Transfer, error: unknown, aborted: boolean) {
        const active = this.host.isEnabled() && !aborted;
        const failure = error instanceof ApiError ? error : undefined;
        const status = failure?.status;
        const unreachable = isConnectionFailure(error);
        if (
            active &&
            !this.host.isAdmissionPaused() &&
            (unreachable || status === 429 || status === 500)
        )
            this.deviceConcurrency.reportPressure(Date.now());
        if (item.file && !active) {
            // Signing out stops the request. This tab still has the file, so the
            // upload continues from its confirmed position after signing in again.
            this.host.update(item.key, {
                state: "queued",
                stage: undefined,
                phase: "Waiting to continue this upload",
                error: undefined,
            });
            return;
        }
        // A creation whose reply was lost may have succeeded. It is repeated only
        // after the server answers again, with the same request id.
        const transient =
            unreachable ||
            status === 401 ||
            (item.uploadId &&
                (status === 500 ||
                    (status === 409 &&
                        failure?.code === "UPLOAD_OFFSET_CHANGED")));
        const attempt = this.deviceRetryAttempts.get(item.key) || 0;
        const delay = DEVICE_RETRY_DELAYS_MS[attempt];
        if (failure && transient && item.file && delay !== undefined) {
            if (unreachable) this.connection.lost(failure);
            this.deviceRetryAttempts.set(item.key, attempt + 1);
            this.stagingRetries.set(
                item.key,
                Date.now() + Math.max(delay, failure.retryAfter * 1000),
            );
            this.host.update(item.key, {
                state: "queued",
                stage: "retry_wait",
                phase: "Connection interrupted. Retrying automatically…",
                error: undefined,
            });
        } else if (failure && (status === 429 || status === 507)) {
            const retryAt =
                Date.now() + Math.max(5000, failure.retryAfter * 1000);
            if (status === 429)
                this.admissionRetryAt = Math.max(
                    this.admissionRetryAt,
                    retryAt,
                );
            else this.stagingRetries.set(item.key, retryAt);
            this.host.update(item.key, {
                state: "queued",
                phase: "Waiting for server space",
                stage: "retry_wait",
                error: undefined,
                ...(item.uploadId ? {} : { startedAt: undefined }),
            });
        } else
            this.host.update(item.key, {
                state: item.file ? "error" : "awaiting_file",
                phase: "Upload paused",
                error: errorMessage(error),
            });
    }

    private async receive(item: Transfer, controller: AbortController) {
        const file = item.file!;
        const previouslyAcknowledged = item.current;
        const again = this.serverRestarts.has(item.key);
        this.host.update(item.key, {
            state: "receiving",
            stage: "preparing",
            phase: again ? SENDING_AGAIN : "Preparing device upload",
            sentCurrent: undefined,
        });
        let snapshot: UploadSnapshot | undefined;
        if (!item.uploadId) {
            snapshot = await this.host.api.createUpload(
                item.name,
                item.destination,
                item.size,
                item.folderUpload,
                this.creationIds.get(item.key) ?? item.key,
                item.replacesUploadId,
                fileDate(file),
            );
            this.connection.reached();
            // Cancellation can remove the row before creation returns. Retain the id
            // on this operation as well so its late receipt can still be cleaned up.
            item.uploadId = snapshot.id;
            this.host.update(item.key, { uploadId: snapshot.id });
        }
        if (["cancelling", "cancelled"].includes(item.state)) {
            // The cancelling tab owns cleanup after this operation releases its lock.
            if (
                item.uploadId &&
                (item.state === "cancelled" ||
                    !this.host.getItems().includes(item))
            )
                await this.host.api.cancelUpload(item.uploadId);
            return;
        }
        if (controller.signal.aborted)
            throw new DOMException("Upload paused", "AbortError");
        const id = item.uploadId!;
        // Creation already returns the authoritative, empty receipt. Rechecking it
        // with HEAD and GET adds two round trips to every small file unnecessarily.
        let offset = snapshot ? snapshot.offset : 0;
        let length = snapshot ? snapshot.total_size : 0;
        if (!snapshot) {
            try {
                const head = await this.host.api.uploadHead(
                    id,
                    controller.signal,
                );
                offset = head.offset;
                length = head.length;
            } catch (error) {
                if (!(error instanceof ApiError) || error.status !== 404)
                    throw error;
                // A 404 without a body can come from a proxy. Ask for the receipt,
                // whose JSON error proves that TGDrive no longer has it.
                snapshot = await this.host.api.upload(id);
                offset = snapshot.offset;
                length = snapshot.total_size;
            }
        }
        if (
            !Number.isSafeInteger(offset) ||
            offset < 0 ||
            offset > file.size ||
            !Number.isSafeInteger(length) ||
            length !== file.size
        )
            throw new Error("The server returned an invalid upload position.");
        snapshot ??= await this.host.api.upload(id);
        if (item.jobId) return;
        // A prior PATCH can commit between HEAD and this inspection. Its newer
        // offset and checksum journal belong to one snapshot; never replay the old
        // offset or combine it with a newer journal. A receipt cannot move backward.
        if (
            !Number.isSafeInteger(snapshot.offset) ||
            snapshot.offset < offset ||
            snapshot.offset > file.size ||
            snapshot.total_size !== file.size
        )
            throw new Error("The server returned an invalid upload position.");
        offset = snapshot.offset;
        if (controller.signal.aborted)
            throw new DOMException("Upload paused", "AbortError");
        if (snapshot.folder_upload)
            this.host.update(item.key, {
                ...folderUploadFields(snapshot.folder_upload),
                ...(snapshot.parent_id
                    ? { destination: snapshot.parent_id }
                    : {}),
            });
        if (snapshot.state === "queued" || snapshot.state === "finished") {
            // TGDrive accepted the whole file, but its answer was lost. Its saved
            // position can be behind after a restart. Asking again returns the job.
            await this.completeReceipt(item, controller);
            return;
        }
        if (snapshot.state === "cancelled" || snapshot.state === "cancelling") {
            this.markCancelled(item);
            return;
        }
        if (offset) {
            this.host.update(item.key, {
                state: "verifying",
                phase: "Checking the original file before resuming",
                current: offset,
                total: file.size,
            });
            await verifyReceivedChunks(
                file,
                snapshot.checksums || [],
                offset,
                undefined, // Hashing must not replace acknowledged upload progress.
                controller.signal,
            );
        }
        if (offset > previouslyAcknowledged)
            this.deviceRetryAttempts.delete(item.key);
        const chunkSize = snapshot.chunk_size;
        if (
            !Number.isSafeInteger(chunkSize) ||
            chunkSize <= 0 ||
            chunkSize > 32 * 1024 * 1024
        )
            throw new Error("The server returned an invalid chunk size.");
        this.host.update(item.key, {
            state: "receiving",
            phase: again ? SENDING_AGAIN : "Uploading from device",
            stage: "sending",
            current: offset,
            sentCurrent: offset,
            total: file.size,
            error: undefined,
        });
        try {
            await this.sendFile(
                item,
                file,
                offset,
                chunkSize,
                controller.signal,
            );
        } catch (error) {
            if (
                error instanceof ApiError &&
                error.status === 409 &&
                error.code === "UPLOAD_CLOSED"
            ) {
                const latest = await this.host.api.upload(id);
                if (latest.state === "queued" || latest.state === "finished") {
                    await this.completeReceipt(item, controller);
                    return;
                }
                if (
                    latest.state === "cancelled" ||
                    latest.state === "cancelling"
                ) {
                    this.markCancelled(item);
                    return;
                }
            }
            throw error;
        }
        if (controller.signal.aborted)
            throw new DOMException("Upload paused", "AbortError");
        this.host.update(item.key, {
            phase: "Receipt complete. Preparing Telegram upload",
            stage: "confirming",
        });
        // All payload bytes are acknowledged. Let another file send while receipt
        // verification and durable Telegram admission finish in their bounded lane.
        this.receiving.delete(item.key);
        this.startNext();
        await this.completeReceipt(item, controller);
    }

    /**
     * Sends the next chunk while the server saves the previous one. The server
     * applies one receipt's chunks in order and refuses any other offset, so an
     * early chunk can only be saved in its place or sent again.
     */
    private async sendFile(
        item: Transfer,
        file: File,
        start: number,
        chunkSize: number,
        signal: AbortSignal,
    ) {
        const begin = (from: number) =>
            this.startChunk(
                item,
                file,
                from,
                Math.min(from + chunkSize, file.size),
                signal,
            );
        let offset = start;
        let early: ChunkRequest | undefined;
        let overlap = true;
        try {
            while (offset < file.size) {
                if (signal.aborted)
                    throw new DOMException("Upload paused", "AbortError");
                const wasEarly = early !== undefined;
                const chunk: ChunkRequest = early ?? begin(offset);
                early = undefined;
                if (overlap && chunk.end < file.size) {
                    await chunk.sent;
                    if (!chunk.settled) early = begin(chunk.end);
                }
                try {
                    await chunk.confirmed;
                } catch (error) {
                    if (
                        !wasEarly ||
                        !(error instanceof ApiError) ||
                        error.code !== "UPLOAD_OFFSET_CHANGED"
                    )
                        throw error;
                    // It overtook the previous chunk on the way to the server.
                    overlap = false;
                    early?.abort();
                    early = undefined;
                    continue;
                }
                offset = chunk.end;
                this.connection.reached();
                this.deviceRetryAttempts.delete(item.key);
                this.host.update(item.key, {
                    current: offset,
                    sentCurrent: Math.max(item.sentCurrent ?? 0, offset),
                });
            }
        } finally {
            early?.abort();
        }
    }

    private startChunk(
        item: Transfer,
        file: File,
        offset: number,
        end: number,
        signal: AbortSignal,
    ): ChunkRequest {
        const own = new AbortController();
        let finishSending!: () => void;
        const sent = new Promise<void>((resolve) => {
            finishSending = resolve;
        });
        const chunk: ChunkRequest = {
            end,
            sent,
            confirmed: this.sendChunk(
                item,
                file,
                offset,
                end,
                AbortSignal.any([signal, own.signal]),
                finishSending,
            ),
            settled: false,
            abort: () => own.abort(),
        };
        const settle = () => {
            chunk.settled = true;
            finishSending();
        };
        chunk.confirmed.then(settle, settle);
        return chunk;
    }

    private async sendChunk(
        item: Transfer,
        file: File,
        offset: number,
        end: number,
        signal: AbortSignal,
        onSent: () => void,
    ) {
        const expireSession = sessionExpiryHandler();
        const response = await this.sendDeviceChunk(
            item.key + ":" + ++this.chunkSequence,
            end,
            "/api/v1/uploads/" + encodeURIComponent(item.uploadId!),
            {
                method: "PATCH",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/octet-stream",
                    "Upload-Offset": String(offset),
                },
                body: file.slice(offset, end),
                signal,
            },
            (sent) => {
                if (signal.aborted || item.state !== "receiving") return;
                this.host.update(item.key, {
                    sentCurrent: Math.max(
                        item.sentCurrent ?? offset,
                        offset + sent,
                    ),
                    ...(offset + sent >= file.size
                        ? {
                              stage: "confirming",
                              phase: "Sent from device. Waiting for server confirmation",
                          }
                        : {}),
                });
                if (offset + sent >= end) onSent();
            },
        );
        if (!response.ok) {
            expireSession(response.status);
            let detail = "";
            let code = "";
            try {
                const failure = await response.json();
                if (typeof failure.detail === "string")
                    detail = failure.detail.slice(0, 500);
                code = typeof failure.code === "string" ? failure.code : detail;
            } catch {
                /* A proxy may return a non-JSON error page. */
            }
            notifyDemoFilesReadOnly(code);
            throw new ApiError(
                detail ||
                    (response.status === 409
                        ? "The upload position changed. Retry to safely resume."
                        : response.status === 507
                          ? "Temporary Storage is full. Free space or cancel a transfer, then retry."
                          : "Sending this file was interrupted. Retry to resume."),
                response.status,
                code,
                Math.max(0, Number(response.headers.get("Retry-After")) || 0),
            );
        }
        if (Number(response.headers.get("Upload-Offset")) !== end)
            throw new Error(
                "The server did not confirm this file chunk. Retry to check the upload position.",
            );
    }

    private startCompletions() {
        if (Date.now() < this.admissionRetryAt || this.connection.isDown)
            return;
        while (
            this.completing < RECEIPT_COMPLETION_CONCURRENCY &&
            this.completionQueue.length
        )
            this.completionQueue.shift()!();
    }

    private completeReceipt(item: Transfer, controller: AbortController) {
        return new Promise<void>((resolve, reject) => {
            let waiting = true;
            const abort = () => {
                if (!waiting) return;
                waiting = false;
                this.completionQueue = this.completionQueue.filter(
                    (entry) => entry !== start,
                );
                reject(new DOMException("Upload paused", "AbortError"));
            };
            const start = () => {
                if (!waiting) return;
                waiting = false;
                controller.signal.removeEventListener("abort", abort);
                this.completing += 1;
                // Do not abandon an admitted completion request on browser cancellation:
                // the server may already own the job, so reconcile its response instead.
                void this.finishReceipt(item)
                    .then(resolve, reject)
                    .finally(() => {
                        this.completing -= 1;
                        this.startCompletions();
                    });
            };
            if (controller.signal.aborted) {
                abort();
                return;
            }
            controller.signal.addEventListener("abort", abort, { once: true });
            this.completionQueue.push(start);
            this.startCompletions();
        });
    }

    private async finishReceipt(item: Transfer) {
        const result = await this.host.api
            .completeUpload(item.uploadId!)
            .catch((error) => {
                // Publish pressure before the completion lane can admit its next request.
                if (error instanceof ApiError && error.status === 429)
                    this.admissionRetryAt = Math.max(
                        this.admissionRetryAt,
                        Date.now() + Math.max(5000, error.retryAfter * 1000),
                    );
                else if (isConnectionFailure(error))
                    this.connection.lost(error);
                throw error;
            });
        this.connection.reached();
        this.acceptJob(item, result.id, result.job);
    }

    private markCancelled(item: Transfer) {
        this.clearRetryState(item.key);
        this.creationIds.delete(item.key);
        this.host.update(item.key, {
            state: "cancelled",
            phase: "Cancelled",
            error: undefined,
            file: undefined,
        });
    }

    /** The server owns this file now. */
    private acceptJob(item: Transfer, id: string, job?: Job) {
        this.clearRetryState(item.key);
        this.creationIds.delete(item.key);
        // Polling or cancellation can finish while the receipt response is in flight.
        // Attach ownership without replacing that newer server/cancellation state.
        if (
            item.jobId ||
            ["cancelling", "cancelled", "completed"].includes(item.state)
        ) {
            this.host.update(item.key, {
                jobId: id,
                file: undefined,
                replacesUploadId: undefined,
            });
        } else {
            const accepted = job ? fromJob(job, item.kind) : {};
            if (accepted.state && TERMINAL_STATES.has(accepted.state))
                accepted.finishedAt ??= Date.now();
            this.host.update(item.key, {
                jobId: id,
                state: "uploading",
                phase: "Queued for Telegram",
                current: 0,
                total: item.size,
                file: undefined,
                replacesUploadId: undefined,
                ...accepted,
            });
            if (
                accepted.state === "completed" ||
                accepted.stage === "backup_pending"
            )
                window.dispatchEvent(
                    new CustomEvent("tgdrive:files-changed", {
                        detail: { deletion: false },
                    }),
                );
        }
        this.host.scheduleJobsRefresh();
    }
}

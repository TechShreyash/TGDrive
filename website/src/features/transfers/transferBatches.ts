import type { Transfer } from "./transfers";
import { currentRate, transferDetails, transferProgress } from "./progress";
import {
    deviceUploadProgress,
    handedOffFiles,
    needsDeviceUpload,
} from "./deviceUploadStatus";
import type { BatchProgressMeters } from "./batchProgress";
import {
    botCleanupPending,
    isFolderTransfer,
    isServerImport,
    transferTaskId,
    transferStatus,
} from "./transferTasks";

export interface TransferBatch extends StateCounts {
    id: string;
    name: string;
    folder: boolean;
    items: Transfer[];
    pending: boolean;
    unfinished: number;
    device: ReturnType<typeof deviceUploadProgress>;
    displayBytes: number;
    displayRate?: number;
    displayEta?: number;
    totalBytes?: number;
    completedBytes: number;
    uploadedBytes: number;
    progress?: number;
    elapsed?: number;
    deviceRate?: number;
    telegramRate?: number;
    eta?: number;
}

function positive(value: number | undefined | null): value is number {
    return typeof value === "number" && Number.isFinite(value) && value > 0;
}
function bounded(value: number, maximum: number): number {
    return Number.isFinite(value) ? Math.max(0, Math.min(value, maximum)) : 0;
}
function finished(item: Transfer): boolean {
    return item.state === "completed" || item.state === "cancelled";
}
function sizeOf(item: Transfer): number | undefined {
    if (item.kind === "delete") return;
    if (positive(item.size)) return item.size;
    if ((item.jobId || isServerImport(item)) && positive(item.total))
        return item.total;
}
function priority(item: Transfer): number {
    if (botCleanupPending(item)) return 0;
    if (item.state === "error") return 0;
    if (item.state === "awaiting_file") return 1;
    if (!finished(item)) return transferStatus(item) === "queued" ? 3 : 2;
    return item.state === "completed" ? 4 : 5;
}
function elapsed(items: Transfer[], now: number): number | undefined {
    const starts = items.map((item) => item.startedAt).filter(positive);
    if (!starts.length) return;
    let end = now;
    if (items.every(finished)) {
        const ends = items.map((item) => item.finishedAt).filter(positive);
        if (ends.length !== items.length) return;
        end = Math.max(...ends);
    }
    return Math.max(0, (end - Math.min(...starts)) / 1000);
}
/** Received device bytes are not Telegram upload bytes. */
function telegramBytes(item: Transfer, size: number): number {
    if (item.state === "completed") return size;
    if (
        !item.jobId ||
        transferStatus(item) === "queued" ||
        ["cancelled", "error", "awaiting_file"].includes(item.state) ||
        ["saving", "verifying", "downloading"].includes(item.stage || "")
    )
        return 0;
    return bounded(item.current, size);
}
function progress(
    items: Transfer[],
    total: number | undefined,
    uploadedBytes: number,
): number | undefined {
    if (items.length === 1 && items[0])
        return transferProgress(items[0]).fraction;
    if (items.every((item) => item.state === "completed")) return 1;
    if (
        !positive(total) ||
        items.some((item) => isServerImport(item) || item.kind === "delete")
    )
        return;
    return Math.min(0.99, uploadedBytes / total);
}
interface StateCounts {
    count: number;
    completed: number;
    cancelled: number;
    failed: number;
    awaiting: number;
    cleanup: number;
    active: number;
    queued: number;
}
function countStates(items: Transfer[]): StateCounts {
    const counts = {
        count: items.length,
        completed: 0,
        cancelled: 0,
        failed: 0,
        awaiting: 0,
        cleanup: 0,
        active: 0,
        queued: 0,
    };
    for (const item of items) {
        if (item.state === "completed") counts.completed++;
        else if (item.state === "cancelled") counts.cancelled++;
        else if (item.state === "error") counts.failed++;
        else if (item.state === "awaiting_file") counts.awaiting++;
        else if (transferStatus(item) === "queued") counts.queued++;
        else counts.active++;
        if (finished(item) && botCleanupPending(item)) counts.cleanup++;
    }
    return counts;
}
function summarize(
    id: string,
    source: Transfer[],
    now: number,
    meters?: BatchProgressMeters,
): TransferBatch {
    const items = [...source].sort((a, b) => priority(a) - priority(b));
    const sizes = items.map(sizeOf);
    const allSizes = sizes.every(positive);
    const sum = sizes.reduce<number>((total, size) => total + (size ?? 0), 0);
    const totalBytes = allSizes && positive(sum) ? sum : undefined;
    let completedBytes = 0;
    let uploadedBytes = 0;
    let deviceRate = 0;
    let telegramRate = 0;
    for (let index = 0; index < items.length; index++) {
        const item = items[index];
        if (!item) continue;
        if (item.state === "completed") completedBytes += sizes[index] ?? 0;
        const size = sizes[index];
        if (positive(size)) uploadedBytes += telegramBytes(item, size);
        const rate = transferDetails(item, now).rate;
        if (!positive(rate) || item.error || transferStatus(item) === "queued")
            continue;
        if (item.state === "receiving" || item.state === "verifying")
            deviceRate += rate;
        else if (
            item.state === "uploading" &&
            ["uploading", "torrent_uploading"].includes(item.stage || "") &&
            item.kind !== "delete"
        )
            telegramRate += rate;
    }
    const counts = countStates(items);
    const remaining = items.filter((item) => !finished(item));
    const device = deviceUploadProgress(items);
    const deviceRemaining =
        device.total !== undefined
            ? Math.max(0, device.total - device.current)
            : 0;
    const deviceUnblocked = items
        .filter(needsDeviceUpload)
        .every(
            (item) =>
                !item.error &&
                !["error", "awaiting_file", "cancelling"].includes(
                    item.state,
                ) &&
                !["retry_wait", "waiting_for_telegram"].includes(
                    item.stage || "",
                ),
        );
    const pendingTelegramBytes = remaining.some(
        (item) =>
            item.jobId &&
            item.state === "uploading" &&
            !item.error &&
            ["uploading", "queued"].includes(item.stage || "") &&
            positive(sizeOf(item)) &&
            (transferStatus(item) === "queued" || item.current < sizeOf(item)!),
    );
    const meter = meters?.get(id);
    const observedRate = currentRate(meter, now);
    if (
        device.pending &&
        deviceUnblocked &&
        positive(deviceRemaining) &&
        meter?.stage === "device" &&
        !positive(deviceRate)
    )
        deviceRate = observedRate ?? 0;
    else if (
        !device.pending &&
        pendingTelegramBytes &&
        meter?.stage === "telegram" &&
        !positive(telegramRate)
    )
        telegramRate = observedRate ?? 0;
    let eta: number | undefined;
    if (
        remaining.every((item) => positive(sizeOf(item))) &&
        positive(telegramRate) &&
        remaining.length &&
        remaining.every(
            (item) =>
                item.jobId &&
                item.state === "uploading" &&
                !item.error &&
                !isServerImport(item) &&
                item.kind !== "delete" &&
                (["uploading", "queued"].includes(item.stage || "") ||
                    (["finalizing", "backup_pending"].includes(
                        item.stage || "",
                    ) &&
                        bounded(item.current, sizeOf(item)!) >= sizeOf(item)!)),
        )
    ) {
        const bytes = remaining.reduce((sum, item) => {
            const size = sizeOf(item)!;
            return (
                sum +
                size -
                (transferStatus(item) === "queued"
                    ? 0
                    : bounded(item.current, size))
            );
        }, 0);
        const estimate = bytes / telegramRate;
        if (positive(estimate)) eta = estimate;
    }
    const deviceEstimate =
        positive(deviceRate) && positive(deviceRemaining) && deviceUnblocked
            ? deviceRemaining / deviceRate
            : undefined;
    const deviceEta = positive(deviceEstimate) ? deviceEstimate : undefined;
    return {
        id,
        name:
            source.find((item) => item.folderUpload)?.folderUpload?.name ||
            source[0]?.name ||
            "Transfer",
        folder: source.some(isFolderTransfer),
        items,
        ...counts,
        pending: items.some(
            (item) => botCleanupPending(item) || !finished(item),
        ),
        unfinished: items.filter(
            (item) => !finished(item) && item.state !== "error",
        ).length,
        device,
        displayBytes: device.pending ? device.current : uploadedBytes,
        displayRate: device.pending
            ? positive(deviceRate)
                ? deviceRate
                : undefined
            : positive(telegramRate)
              ? telegramRate
              : undefined,
        displayEta: device.pending ? deviceEta : eta,
        totalBytes,
        completedBytes,
        uploadedBytes,
        progress: device.pending
            ? device.fraction
            : progress(items, totalBytes, uploadedBytes),
        elapsed: elapsed(items, now),
        deviceRate: positive(deviceRate) ? deviceRate : undefined,
        telegramRate: positive(telegramRate) ? telegramRate : undefined,
        eta,
    };
}

/** The time of the selection. A job's own time comes from the server's clock,
 * so it counts only for rows without one and never moves a known row. */
function batchCreatedAt(batch: TransferBatch): number {
    let first = 0;
    for (const item of batch.items) {
        const time = item.batchCreatedAt || item.createdAt;
        if (positive(time) && (!first || time < first)) first = time;
    }
    return first;
}

/** Active batches come first, oldest first. Finished ones follow, newest first. */
export function sortBatches(batches: TransferBatch[]): TransferBatch[] {
    // Read each key once: a large selection has one batch for every file.
    return batches
        .map((batch) => ({
            batch,
            active: ["running", "queued"].includes(batchCategory(batch)),
            createdAt: batchCreatedAt(batch),
        }))
        .sort((a, b) => {
            if (a.active !== b.active) return a.active ? -1 : 1;
            if (a.createdAt !== b.createdAt) {
                if (!a.createdAt || !b.createdAt) return a.createdAt ? -1 : 1;
                return a.active
                    ? a.createdAt - b.createdAt
                    : b.createdAt - a.createdAt;
            }
            return a.batch.id < b.batch.id
                ? -1
                : Number(a.batch.id > b.batch.id);
        })
        .map(({ batch }) => batch);
}

function groupByTask(items: Transfer[]): Map<string, Transfer[]> {
    const groups = new Map<string, Transfer[]>();
    for (const item of items) {
        const id = transferTaskId(item);
        const group = groups.get(id);
        if (group) group.push(item);
        else groups.set(id, [item]);
    }
    return groups;
}

/** Pure aggregation: no browser storage, timers, mutations, or provider requests. */
export function summarizeBatches(
    items: Transfer[],
    now: number,
    meters?: BatchProgressMeters,
): TransferBatch[] {
    return sortBatches(
        [...groupByTask(items)].map(([id, group]) =>
            summarize(id, group, now, meters),
        ),
    );
}

/** The transfers whose speed can be measured, without a summary of the rest. */
export function summarizeRunning(
    items: Transfer[],
    now: number,
): TransferBatch[] {
    return [...groupByTask(items)]
        .filter(([, group]) => taskCategory(group) === "running")
        .map(([id, group]) => summarize(id, group, now));
}

/**
 * Keeps the files of the transfers that match. This runs with every progress
 * update over the whole list, so it counts states and builds no summaries.
 */
export function filterByTask(
    items: Transfer[],
    matches: (category: BatchCategory, items: Transfer[]) => boolean,
): Transfer[] {
    const groups = groupByTask(items);
    for (const [id, group] of groups)
        if (!matches(taskCategory(group), group)) groups.delete(id);
    return items.filter((item) => groups.has(transferTaskId(item)));
}

export type BatchCategory =
    "running" | "queued" | "error" | "completed" | "cancelled";

function taskCategory(items: Transfer[]): BatchCategory {
    const counts = countStates(items);
    return categoryOf(counts, () => handedOffFiles(items) > 0);
}

/** A batch belongs to one category; child file states never split its identity. */
export function batchCategory(batch: TransferBatch): BatchCategory {
    return categoryOf(batch, () => batch.device.handedOff > 0);
}
function categoryOf(
    task: StateCounts,
    receivedFiles: () => boolean,
): BatchCategory {
    if (task.active > 0) return "running";
    if (task.queued > 0)
        return task.completed > 0 || receivedFiles() ? "running" : "queued";
    if (task.failed + task.awaiting > 0) return "error";
    return task.completed === task.count ? "completed" : "cancelled";
}

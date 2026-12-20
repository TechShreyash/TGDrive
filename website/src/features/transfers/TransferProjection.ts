import type {
    StageKind,
    StageState,
    WaitReason,
    WorkspaceKind,
} from "../../shared/types";
import { remainingBytesHint } from "../../shared/types";
import { needsDeviceUpload } from "./deviceUploadStatus";
import {
    formatProgressPercent,
    transferDetails,
    transferStageProgress,
} from "./progress";
import { batchCategory, type TransferBatch } from "./transferBatches";
import {
    botCleanupPending,
    canChooseOriginal,
    canRetryTransfer,
    folderUploadLocationLabel,
    isArchiveTransfer,
    isServerImport,
    transferInterruptionHelp,
    transferStatus,
    uploadRestartFailed,
} from "./transferTasks";
import {
    canCancelTransfer,
    isTransferActive,
    type Transfer,
} from "./transfers";

const folderPickerSupport = new WeakMap<object, boolean>();

/** Detect webkitdirectory once per document instead of creating inputs per render. */
export function isFolderPickerSupported(): boolean {
    if (typeof document === "undefined") return false;
    const cached = folderPickerSupport.get(document);
    if (cached !== undefined) return cached;
    const supported = "webkitdirectory" in document.createElement("input");
    folderPickerSupport.set(document, supported);
    return supported;
}

export function stagePhaseOf(item: Transfer): string {
    return item.stagePhase ?? item.stage ?? "";
}

export function workspaceKindOf(item: Transfer): WorkspaceKind | null {
    if (item.workspaceKind !== undefined) return item.workspaceKind;
    switch (item.kind) {
        case "archive":
        case "extract":
        case "pdf_password":
        case "torrent":
            return item.kind;
        default:
            return null;
    }
}

export function stageKindOf(item: Transfer): StageKind {
    if (item.stageKind) return item.stageKind;
    if (item.kind === "delete") return "delete";
    if (item.kind === "telegram") return "bot_intake";
    if (item.kind === "remote") return "url_import";
    if (workspaceKindOf(item) !== null) return "workspace";
    return "upload";
}

export function waitReasonOf(item: Transfer): WaitReason | null {
    if (item.waitReason !== undefined) return item.waitReason;
    if (item.botIntakeReviewRequired) return "intake_review";
    if (item.botIntakeCleanupPending || item.stage === "bot_intake_cleanup")
        return "intake_cleanup";
    switch (item.stage) {
        case "waiting_for_telegram":
            return "telegram_reconnect";
        case "waiting_for_staging":
            return "staging_space";
        case "retry_wait":
        case "source_retry_wait":
        case "backup_pending":
        case "deletion_retry_pending":
            return "retry_backoff";
        case "torrent_select":
            return "file_selection";
        case "checking_backup":
            return "backup_check";
        case "waiting_for_uploads":
            return "active_uploads";
        default:
            return item.archivePasswordRequired &&
                item.stage !== "archiving" &&
                item.state !== "completed" &&
                item.state !== "cancelled"
                ? "password_required"
                : null;
    }
}

export function stageStateOf(item: Transfer): StageState {
    if (item.stageState) return item.stageState;
    if (
        botCleanupPending(item) ||
        item.stage === "cleanup_pending" ||
        item.state === "cancelling"
    )
        return "cleanup_pending";
    if (item.state === "completed") return "completed";
    if (item.state === "cancelled") return "cancelled";
    if (item.state === "error")
        return item.stage === "interrupted" ? "interrupted" : "failed";
    if (item.stage === "finalizing") return "finalizing";
    if (item.state === "queued" || item.serverStatus === "queued")
        return "queued";
    const reason = waitReasonOf(item);
    if (reason !== null && reason !== "password_required") return "waiting";
    return "active";
}

export function isNonUpload(item: Transfer): boolean {
    const kind = stageKindOf(item);
    return kind !== "upload" && kind !== "bot_intake";
}

export function isActiveTransferStage(item: Transfer): boolean {
    return (
        transferStatus(item) === "running" &&
        item.state !== "cancelling" &&
        !item.error
    );
}

/** Structural waiting state; never inspects English status prose. */
export function isWaitingStage(item: Transfer): boolean {
    if (item.isWaiting !== undefined) return item.isWaiting;
    const state = stageStateOf(item);
    return (
        state === "queued" || state === "waiting" || state === "cleanup_pending"
    );
}

export function isPrecheckingSource(item: Transfer): boolean {
    const kind = stageKindOf(item);
    const workspace = workspaceKindOf(item);
    const phase = item.stagePhase ?? item.stage ?? "";
    return (
        (kind === "url_import" || workspace === "torrent") &&
        ["checking_source", "source_retry_wait", "torrent_metadata"].includes(
            phase,
        ) &&
        item.state === "uploading"
    );
}

export function isSourceWaiting(item: Transfer, now: number): boolean {
    return (
        isPrecheckingSource(item) &&
        !isWaitingStage(item) &&
        transferStatus(item) !== "queued" &&
        now - (item.startedAt || item.createdAt || now) >= 5000
    );
}

function structuralStageLabel(item: Transfer): string {
    const kind = stageKindOf(item);
    const workspace = workspaceKindOf(item);
    const phase = item.stagePhase ?? item.stage ?? "";
    if (item.state === "receiving") {
        if (phase === "preparing") return "Preparing device upload";
        if (phase === "confirming")
            return "Sent from device. Waiting for server confirmation";
        return "Uploading from your device";
    }
    if (item.state === "verifying") return "Checking original file";
    if (kind === "delete") return "Deleting from Telegram";
    if (phase === "backup_pending")
        return "Securing your drive backup in Telegram";
    if (phase === "finalizing") return "Publishing to the channel";
    if (phase === "checking_source") return "Checking source…";
    if (phase === "torrent_metadata") return "Reading torrent metadata…";
    if (phase === "torrent_select") return "Choose files to import";
    if (phase === "torrent_uploading") return "Importing files to Telegram";
    if (phase === "downloading") {
        if (kind === "bot_intake") return "Receiving from Telegram bot";
        if (workspace === "torrent") return "Downloading from torrent peers";
        if (workspace === "pdf_password") return "Reading PDF from your drive";
        if (workspace === "archive" || workspace === "extract")
            return "Reading archive from your drive";
        return "Downloading from URL";
    }
    if (phase === "rewriting_pdf") return "Saving PDF password changes";
    if (phase === "archiving") return "Creating ZIP on the server";
    if (phase === "extracting") return "Extracting files on the server";
    if (phase === "verifying") return "Checking archive before saving";
    if (phase === "uploading") {
        return workspace === "extract"
            ? "Saving extracted files to Telegram"
            : "Uploading to Telegram";
    }
    return item.phase;
}

export function stageGroupDescriptor(item: Transfer) {
    const waiting = isWaitingStage(item);
    const kind = stageKindOf(item);
    const state = stageStateOf(item);
    const phase = item.stagePhase ?? item.stage ?? "";
    const reason = waitReasonOf(item);
    const workspace = workspaceKindOf(item);
    const meter = transferStageProgress(item);
    // Only counters with comparable units and denominators can share a percentage.
    const unit = waiting
        ? "waiting"
        : meter.bytes?.total
          ? "known"
          : meter.fraction !== undefined
            ? item.key
            : meter.bytes
              ? "unknown"
              : "unmeasured";
    const key = JSON.stringify([
        item.state,
        kind,
        workspace,
        state,
        phase,
        reason,
        unit,
    ]);
    return {
        key,
        label: waiting ? item.phase : structuralStageLabel(item),
        waiting,
        device: item.state === "receiving",
    };
}

function stageBytes(items: Transfer[], folder?: TransferBatch) {
    if (folder) {
        const current = folder.displayBytes;
        const total =
            (folder.device.pending ? folder.device.total : folder.totalBytes) ??
            0;
        return {
            current,
            total,
            fraction: total ? Math.min(1, current / total) : undefined,
        };
    }
    let current = 0;
    let total = 0;
    for (const item of items) {
        const bytes = transferStageProgress(item).bytes;
        if (!bytes) return;
        current += bytes.current;
        total += bytes.total;
    }
    return { current, total, fraction: total ? current / total : undefined };
}

export interface ProgressStageRow {
    key: string;
    first: Transfer;
    waiting: boolean;
    device: boolean;
    folder?: TransferBatch;
    phase: string;
    label: string;
    title: string;
    fileCount: string;
    bytes?: { current: number; total: number; fraction?: number };
    fraction?: number;
    percent?: string;
    eta?: number;
    singleStage: boolean;
}

export function projectProgressStages(batches: TransferBatch[], now: number) {
    const stages = new Map<
        string,
        {
            items: Transfer[];
            batches: Set<TransferBatch>;
            waiting: boolean;
            label: string;
        }
    >();
    for (const batch of batches) {
        for (const item of batch.items) {
            if (!isActiveTransferStage(item)) continue;
            const descriptor = stageGroupDescriptor(item);
            const stage = stages.get(descriptor.key) ?? {
                items: [],
                batches: new Set<TransferBatch>(),
                waiting: descriptor.waiting,
                label: descriptor.label,
            };
            stage.items.push(item);
            stage.batches.add(batch);
            stages.set(descriptor.key, stage);
        }
    }
    const blocked = batches.find(
        (batch) => batch.failed || batch.awaiting || batch.cleanup,
    );
    const ordered = [...stages].sort(
        ([, a], [, b]) =>
            Number(a.waiting) - Number(b.waiting) ||
            Number(b.items[0].state === "receiving") -
                Number(a.items[0].state === "receiving"),
    );
    const rows: ProgressStageRow[] = ordered.map(
        ([
            key,
            { items, batches: stageBatches, waiting, label: groupLabel },
        ]) => {
            const first = items[0];
            const phase =
                items.length === 1 || waiting ? first.phase : groupLabel;
            const singleBatch =
                stageBatches.size === 1 ? [...stageBatches][0] : undefined;
            const folder = singleBatch?.folder ? singleBatch : undefined;
            const firstMeter = transferStageProgress(first);
            const device = first.state === "receiving";
            const advancesWholeFolder =
                folder &&
                firstMeter.bytes?.total &&
                (device ||
                    (!folder.device.pending &&
                        (first.stagePhase ?? first.stage) === "uploading" &&
                        folder.active === items.length &&
                        !folder.failed &&
                        !folder.awaiting &&
                        !folder.cancelled));
            const bytes = !waiting
                ? stageBytes(items, advancesWholeFolder ? folder : undefined)
                : undefined;
            const fraction = waiting
                ? undefined
                : (bytes?.fraction ??
                  (items.length === 1 ? firstMeter.fraction : undefined));
            const eta =
                fraction === 1 || waiting
                    ? undefined
                    : advancesWholeFolder
                      ? folder.displayEta
                      : items.length === 1
                        ? transferDetails(first, now).eta
                        : undefined;
            const names = [...stageBatches].map((batch) => batch.name);
            return {
                key,
                first,
                waiting,
                device,
                folder,
                phase,
                label: singleBatch ? phase + " · " + singleBatch.name : phase,
                title:
                    names.length === 1
                        ? names[0]
                        : names[0] + " and " + (names.length - 1) + " more",
                fileCount: folder
                    ? device
                        ? folder.device.received +
                          "/" +
                          folder.device.count +
                          " received"
                        : folder.completed + "/" + folder.count + " ready"
                    : items.length > 1
                      ? items.length +
                        (items.some(isNonUpload) ? " tasks" : " files")
                      : "",
                bytes,
                fraction,
                percent:
                    fraction === undefined
                        ? undefined
                        : formatProgressPercent(fraction),
                eta,
                singleStage: stages.size === 1,
            };
        },
    );
    return {
        rows,
        blocked,
        pending: blocked ?? batches.find((batch) => batch.unfinished),
    };
}

export function projectCollapsedSummary(
    batches: TransferBatch[],
    deviceMessage: string | null,
) {
    const hasServerOperations = batches.some((batch) =>
        batch.items.some(
            (item) =>
                isNonUpload(item) ||
                (item.stagePhase ?? item.stage) === "downloading",
        ),
    );
    const activeStages = batches.map((batch) =>
        batch.items.filter(isActiveTransferStage),
    );
    const uploading = activeStages.filter((items) =>
        items.some((item) => !isWaitingStage(item)),
    ).length;
    const waiting = activeStages.filter(
        (items) => items.length > 0 && items.every(isWaitingStage),
    ).length;
    const queued = batches.filter(
        (batch) => !batch.active && batch.queued > 0,
    ).length;
    const attention = batches.filter(
        (batch) => batch.failed || batch.awaiting || batch.cleanup,
    ).length;
    const cancelling = batches.filter((batch) =>
        batch.items.some((item) => item.state === "cancelling"),
    ).length;
    const complete =
        batches.length > 0 &&
        batches.every((batch) => batch.completed === batch.count);
    const cancelled =
        batches.length > 0 &&
        batches.every((batch) => batch.cancelled === batch.count);
    const pending = [
        uploading
            ? uploading + (hasServerOperations ? " running" : " uploading")
            : "",
        waiting ? waiting + " waiting" : "",
        queued ? queued + " queued" : "",
        cancelling ? cancelling + " cancelling" : "",
        attention
            ? attention +
              (attention === 1 ? " needs attention" : " need attention")
            : "",
    ]
        .filter(Boolean)
        .join(" · ");
    const summary =
        pending ||
        (complete
            ? hasServerOperations
                ? "Transfers complete"
                : "Uploads complete"
            : cancelled
              ? hasServerOperations
                  ? "Transfers cancelled"
                  : "Uploads cancelled"
              : batches.length
                ? hasServerOperations
                    ? "Transfers finished"
                    : "Uploads finished"
                : "Transfers");
    const guidance =
        attention && !uploading && !waiting && !queued && !cancelling
            ? "Open details to continue"
            : deviceMessage;
    return {
        hasServerOperations,
        uploading,
        waiting,
        queued,
        cancelling,
        attention,
        complete,
        cancelled,
        summary,
        guidance,
    };
}

export function projectTransferMetrics(item: Transfer, now: number) {
    const details = transferDetails(item, now);
    const waiting = isWaitingStage(item);
    const retryIn =
        waitReasonOf(item) === "retry_backoff" &&
        item.retryAt != null &&
        Number.isFinite(item.retryAt)
            ? Math.ceil(item.retryAt - now / 1000)
            : 0;
    const bytes = transferStageProgress(item).bytes;
    const remaining =
        bytes && !waiting ? remainingBytesHint(bytes.current, bytes.total) : "";
    return {
        details,
        waiting,
        retryIn,
        remaining,
        isArchive: isArchiveTransfer(item),
    };
}

export function projectTransferRow(
    item: Transfer,
    now: number,
    options: {
        deviceStage: boolean;
        groupLocation?: string;
        hasOnLocate: boolean;
    },
) {
    const canRetry = canRetryTransfer(item);
    const canPromptForRetryPassword = Boolean(
        canRetry && item.archivePasswordRequired,
    );
    const fullLocation = item.location?.available
        ? item.location.folder_label || ""
        : item.location?.reason || "";
    const displayLocation =
        options.groupLocation && fullLocation === options.groupLocation
            ? ""
            : options.groupLocation &&
                fullLocation.startsWith(options.groupLocation + " / ")
              ? fullLocation.slice(options.groupLocation.length + 3)
              : fullLocation;
    const relativeDirectory = item.relativePath
        ?.split("/")
        .slice(1, -1)
        .join(" / ");
    const meter = transferStageProgress(item);
    const waiting = isWaitingStage(item);
    const status = transferStatus(item);
    const finished = status === "completed" || status === "cancelled";
    const received =
        options.deviceStage &&
        !needsDeviceUpload(item) &&
        item.state !== "cancelled" &&
        !uploadRestartFailed(item);
    const checkingSource = isPrecheckingSource(item);
    const sourceWaiting = isSourceWaiting(item, now);
    const liveMetrics =
        !received &&
        !finished &&
        status !== "queued" &&
        !["error", "awaiting_file"].includes(item.state);
    const showPercent =
        !received &&
        !finished &&
        status !== "queued" &&
        stageStateOf(item) !== "interrupted" &&
        !waiting &&
        meter.fraction !== undefined;
    const recordedAt = item.finishedAt || item.createdAt;
    const validRecordedAt =
        typeof recordedAt === "number" &&
        Number.isFinite(recordedAt) &&
        recordedAt > 0 &&
        recordedAt <= 8.64e15;
    return {
        canRetry,
        canCancel:
            canCancelTransfer(item) &&
            (isTransferActive(item) || item.state === "error"),
        canLocate:
            options.hasOnLocate &&
            item.state === "completed" &&
            item.location?.available !== false,
        canPromptForRetryPassword,
        needsOriginal: canChooseOriginal(item),
        reviewJobId: item.botIntakeReviewRequired ? item.jobId : undefined,
        interruptionHelp: transferInterruptionHelp(item),
        displayLocation,
        relativeDirectory,
        meter,
        waiting,
        status,
        finished,
        received,
        checkingSource,
        sourceWaiting,
        liveMetrics,
        showPercent,
        recordedAt,
        validRecordedAt,
    };
}

export function projectBatchStatus(batch: TransferBatch, deviceStage: boolean) {
    if (batch.items.every(uploadRestartFailed)) return batch.failed + " failed";
    const counts = [
        deviceStage
            ? batch.device.pending
                ? "Uploading from device"
                : "Received"
            : "Uploading to Telegram",
    ];
    if (batch.count > 1 && (!deviceStage || batch.device.pending))
        counts.push(
            deviceStage
                ? batch.device.received +
                      " of " +
                      batch.device.count +
                      " received"
                : batch.completed + " of " + batch.count + " uploaded",
        );
    const attention = batch.device.pending
        ? batch.items.filter(needsDeviceUpload)
        : batch.items;
    const failed = attention.filter((item) => item.state === "error").length;
    const awaiting = attention.filter(
        (item) => item.state === "awaiting_file",
    ).length;
    if (failed) counts.push(failed + " failed");
    if (awaiting) counts.push(awaiting + " need originals");
    if (batch.cancelled) counts.push(batch.cancelled + " cancelled");
    return counts.join(" · ");
}

export function projectBatch(
    batch: TransferBatch,
    deviceUploadsPending: boolean,
    filter: string,
    hasOnLocate: boolean,
) {
    const hasFolder = batch.folder;
    const deviceStage =
        batch.device.pending ||
        (deviceUploadsPending &&
            batch.pending &&
            batch.items.some(
                (item) =>
                    !item.historyOnly &&
                    !uploadRestartFailed(item) &&
                    !isServerImport(item) &&
                    item.kind !== "delete" &&
                    !isArchiveTransfer(item),
            ));
    const receiptComplete = deviceStage && !batch.device.pending;
    const folderItem = batch.items.find((item) => item.state === "completed");
    const canShowFolder =
        hasFolder &&
        hasOnLocate &&
        !!folderItem &&
        batch.items.every((item) => item.state === "completed");
    const finishedTimes = batch.items
        .map((item) => item.finishedAt)
        .filter(
            (value): value is number =>
                typeof value === "number" &&
                Number.isFinite(value) &&
                value > 0 &&
                value <= 8.64e15,
        );
    const finishedAt =
        !batch.pending && finishedTimes.length === batch.count
            ? Math.max(...finishedTimes)
            : undefined;
    const locations = [
        ...new Set(
            batch.items
                .map((item) =>
                    item.location?.available
                        ? item.location.folder_label
                        : undefined,
                )
                .filter((label): label is string => !!label),
        ),
    ];
    let locationLabel =
        locations.length === 1
            ? locations[0]
            : locations.length > 1
              ? locations.length + " folders"
              : batch.items.every((item) => item.destination === "/")
                ? "My Files"
                : "";
    if (hasFolder) {
        const source = batch.items.find(
            (item) => item.location?.available && item.location.folder_label,
        );
        if (source)
            locationLabel = folderUploadLocationLabel(source) ?? locationLabel;
    }
    if (batch.cancelled === batch.count) locationLabel = "";
    const received = (item: Transfer) =>
        !needsDeviceUpload(item) &&
        item.state !== "cancelled" &&
        !uploadRestartFailed(item);
    const activeFile = (item: Transfer) =>
        isTransferActive(item) &&
        item.state !== "awaiting_file" &&
        (!deviceStage || needsDeviceUpload(item));
    const activeCount = batch.items.filter(activeFile).length;
    const receivedCount = batch.items.filter(received).length;
    const mixedStatuses =
        [
            activeCount,
            batch.failed + batch.awaiting + batch.cleanup,
            deviceStage ? receivedCount : batch.completed,
            batch.cancelled,
        ].filter((count) => count > 0).length > 1;
    const filtered = batch.items.filter(
        (item) =>
            !mixedStatuses ||
            filter === "all" ||
            (filter === "active" && activeFile(item)) ||
            (filter === "attention" &&
                (botCleanupPending(item) ||
                    item.state === "error" ||
                    item.state === "awaiting_file")) ||
            (filter === "completed" &&
                (deviceStage ? received(item) : item.state === "completed")) ||
            (filter === "cancelled" && item.state === "cancelled"),
    );
    const filters = [
        { key: "all", label: "All", count: batch.count },
        { key: "active", label: "Active", count: activeCount },
        {
            key: "attention",
            label: "Needs Attention",
            count: batch.failed + batch.awaiting + batch.cleanup,
        },
        {
            key: "completed",
            label: deviceStage ? "Received" : "Done",
            count: deviceStage ? receivedCount : batch.completed,
        },
        { key: "cancelled", label: "Cancelled", count: batch.cancelled },
    ].filter(
        (entry) =>
            entry.key === "all" || entry.count > 0 || entry.key === filter,
    );
    return {
        hasFolder,
        deviceStage,
        receiptComplete,
        folderItem,
        canShowFolder,
        finishedAt,
        locationLabel,
        showProgress:
            batch.pending &&
            batch.active + batch.queued > 0 &&
            !receiptComplete,
        displayTotal:
            deviceStage && batch.device.count > 0
                ? batch.device.total
                : batch.totalBytes,
        displayRate: receiptComplete ? undefined : batch.displayRate,
        displayEta: receiptComplete ? undefined : batch.displayEta,
        mixedStatuses,
        canCancel: batch.items.some(
            (item) =>
                canCancelTransfer(item) &&
                (isTransferActive(item) || item.state === "error"),
        ),
        needsFiles: batch.items.some(canChooseOriginal),
        canRetryFailed: batch.items.some(canRetryTransfer),
        filtered,
        filters,
        statusText: projectBatchStatus(batch, deviceStage),
        dataStatus: !batch.pending
            ? "finished"
            : batch.failed || batch.awaiting || batch.cleanup
              ? "attention"
              : "active",
    };
}

export function projectPanelGroups(
    batches: TransferBatch[],
    expandedPage: boolean,
    hasFinishedControls: boolean,
) {
    const categories = expandedPage
        ? [
              { key: "running", label: "Running" },
              { key: "queued", label: "Queued" },
              { key: "finished", label: "Finished" },
          ]
        : [
              { key: "running", label: "Running" },
              { key: "queued", label: "Queued" },
              { key: "error", label: "Needs Attention" },
              { key: "completed", label: "Completed" },
              { key: "cancelled", label: "Cancelled" },
          ];
    return categories
        .map((category) => {
            const groupedBatches = batches.filter((batch) =>
                category.key === "finished"
                    ? !["running", "queued"].includes(batchCategory(batch))
                    : batchCategory(batch) === category.key,
            );
            if (category.key === "finished") {
                const created = (batch: TransferBatch) =>
                    Math.min(
                        ...batch.items.map(
                            (item) =>
                                item.batchCreatedAt || item.createdAt || 0,
                        ),
                    );
                groupedBatches.sort(
                    (a, b) =>
                        created(b) - created(a) || a.id.localeCompare(b.id),
                );
            }
            return {
                ...category,
                batches: groupedBatches,
                count: groupedBatches.length,
            };
        })
        .filter(
            (group) =>
                group.count > 0 ||
                (group.key === "finished" && hasFinishedControls),
        );
}

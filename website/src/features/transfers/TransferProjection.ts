import type {
    Job,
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
import {
    batchCategory,
    sortBatches,
    type TransferBatch,
} from "./transferBatches";
import {
    botCleanupPending,
    canChooseOriginal,
    canRetryTransfer,
    folderUploadFields,
    folderUploadLocationLabel,
    isArchiveTransfer,
    isServerImport,
    keepsSomeFiles,
    transferInterruptionHelp,
    transferStatus,
    uploadRestartFailed,
} from "./transferTasks";
import {
    canCancelTransfer,
    isTransferActive,
    type Transfer,
    type TransferState,
} from "./transfers";

const MAX_DATE_MS = 8.64e15;

export interface NormalizedStage {
    kind: StageKind;
    state: StageState;
    phase: string;
    waitReason: WaitReason | null;
    workspaceKind: WorkspaceKind | null;
    waiting: boolean;
}

const WAIT_REASON_BY_PHASE: Record<string, WaitReason> = {
    waiting_for_telegram: "telegram_reconnect",
    waiting_for_staging: "staging_space",
    waiting_for_memory: "server_memory",
    retry_wait: "retry_backoff",
    source_retry_wait: "retry_backoff",
    backup_pending: "retry_backoff",
    deletion_retry_pending: "retry_backoff",
    torrent_select: "file_selection",
    checking_backup: "backup_check",
    waiting_for_uploads: "active_uploads",
};

const PHASE_LABELS: Record<string, string> = {
    backup_pending: "Securing your drive backup in Telegram",
    finalizing: "Publishing to the channel",
    checking_source: "Checking source…",
    waiting_for_memory: "Waiting for free server memory",
    torrent_metadata: "Reading torrent metadata…",
    torrent_select: "Choose files to import",
    torrent_uploading: "Importing files to Telegram",
    rewriting_pdf: "Saving PDF password changes",
    archiving: "Creating ZIP on the server",
    extracting: "Extracting files on the server",
    verifying: "Checking archive before saving",
};

const PRECHECK_PHASES = new Set([
    "checking_source",
    "source_retry_wait",
    "torrent_metadata",
]);

function isValidTimestampMs(value: number | undefined): value is number {
    return (
        typeof value === "number" &&
        Number.isFinite(value) &&
        value > 0 &&
        value <= MAX_DATE_MS
    );
}

function isReceivedInDeviceStage(
    item: Transfer,
    deviceStage: boolean,
): boolean {
    return (
        deviceStage &&
        !needsDeviceUpload(item) &&
        item.state !== "error" &&
        item.state !== "cancelled" &&
        !uploadRestartFailed(item)
    );
}

function canCancelRow(item: Transfer): boolean {
    return (
        canCancelTransfer(item) &&
        (isTransferActive(item) || item.state === "error")
    );
}

function deriveWorkspaceKind(item: Transfer): WorkspaceKind | null {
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

/** Single-point structural normalization: prefers server stage fields, falls back to machine enums only. */
export function normalizeStage(item: Transfer): NormalizedStage {
    const phase = item.stagePhase ?? item.stage ?? "";
    const workspaceKind =
        item.workspaceKind !== undefined
            ? item.workspaceKind
            : deriveWorkspaceKind(item);
    const kind: StageKind =
        item.stageKind ??
        (item.kind === "delete" || item.kind === "copy"
            ? item.kind
            : item.kind === "telegram"
              ? "bot_intake"
              : item.kind === "remote"
                ? "url_import"
                : workspaceKind !== null
                  ? "workspace"
                  : "upload");
    const waitReason: WaitReason | null =
        item.waitReason !== undefined
            ? item.waitReason
            : item.botIntakeReviewRequired
              ? "intake_review"
              : item.botIntakeCleanupPending || phase === "bot_intake_cleanup"
                ? "intake_cleanup"
                : (WAIT_REASON_BY_PHASE[phase] ??
                  (item.archivePasswordRequired &&
                  phase !== "archiving" &&
                  item.state !== "completed" &&
                  item.state !== "cancelled"
                      ? "password_required"
                      : null));
    const state: StageState =
        item.stageState ??
        (botCleanupPending(item) ||
        phase === "cleanup_pending" ||
        item.state === "cancelling"
            ? "cleanup_pending"
            : item.state === "completed"
              ? "completed"
              : item.state === "cancelled"
                ? "cancelled"
                : item.state === "error"
                  ? phase === "interrupted"
                      ? "interrupted"
                      : "failed"
                  : phase === "finalizing"
                    ? "finalizing"
                    : item.state === "queued" || item.serverStatus === "queued"
                      ? "queued"
                      : waitReason !== null &&
                          waitReason !== "password_required"
                        ? "waiting"
                        : "active");
    const waiting =
        item.isWaiting !== undefined
            ? item.isWaiting
            : state === "queued" ||
              state === "waiting" ||
              state === "cleanup_pending";
    return { kind, state, phase, waitReason, workspaceKind, waiting };
}

export function stagePhaseOf(item: Transfer): string {
    return normalizeStage(item).phase;
}

export function workspaceKindOf(item: Transfer): WorkspaceKind | null {
    return normalizeStage(item).workspaceKind;
}

export function stageKindOf(item: Transfer): StageKind {
    return normalizeStage(item).kind;
}

export function waitReasonOf(item: Transfer): WaitReason | null {
    return normalizeStage(item).waitReason;
}

export function stageStateOf(item: Transfer): StageState {
    return normalizeStage(item).state;
}

export function isNonUpload(item: Transfer): boolean {
    const { kind } = normalizeStage(item);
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
    return normalizeStage(item).waiting;
}

/** Active source precheck only; waiting/retry states surface metrics and Retry in Xs instead. */
export function isPrecheckingSource(item: Transfer): boolean {
    const { kind, workspaceKind, phase, waiting } = normalizeStage(item);
    return (
        !waiting &&
        (kind === "url_import" || workspaceKind === "torrent") &&
        PRECHECK_PHASES.has(phase) &&
        item.state === "uploading"
    );
}

export function isSourceWaiting(item: Transfer, now: number): boolean {
    return (
        isPrecheckingSource(item) &&
        transferStatus(item) !== "queued" &&
        now - (item.startedAt || item.createdAt || now) >= 5000
    );
}

function structuralStageLabel(item: Transfer, stage: NormalizedStage): string {
    if (item.sentElsewhere) return item.phase;
    if (item.state === "receiving") {
        if (stage.phase === "preparing") return "Preparing device upload";
        if (stage.phase === "confirming")
            return "Sent from device. Waiting for server confirmation";
        return "Uploading from device";
    }
    if (item.state === "verifying") return "Checking original file";
    if (stage.kind === "delete") return "Deleting from Telegram";
    if (stage.phase === "downloading") {
        if (stage.kind === "bot_intake") return "Receiving from Telegram bot";
        if (stage.workspaceKind === "torrent")
            return "Downloading from torrent peers";
        if (stage.workspaceKind === "pdf_password")
            return "Reading PDF from your drive";
        if (
            stage.workspaceKind === "archive" ||
            stage.workspaceKind === "extract"
        )
            return "Reading archive from your drive";
        return "Downloading from URL";
    }
    if (stage.phase === "uploading") {
        return stage.workspaceKind === "extract"
            ? "Saving extracted files to Telegram"
            : "Uploading to Telegram";
    }
    return PHASE_LABELS[stage.phase] ?? item.phase;
}

export function stageGroupDescriptor(item: Transfer) {
    const stage = normalizeStage(item);
    const meter = transferStageProgress(item);
    // Only counters with comparable units and denominators can share a percentage.
    const unit = stage.waiting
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
        stage.kind,
        stage.workspaceKind,
        stage.state,
        stage.phase,
        stage.waitReason,
        unit,
    ]);
    return {
        key,
        label: stage.waiting ? item.phase : structuralStageLabel(item, stage),
        waiting: stage.waiting,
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
            Number(b.items[0]?.state === "receiving") -
                Number(a.items[0]?.state === "receiving"),
    );
    const rows: ProgressStageRow[] = ordered.flatMap(
        ([
            key,
            { items, batches: stageBatches, waiting, label: groupLabel },
        ]) => {
            const first = items[0];
            if (!first) return [];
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
                        stagePhaseOf(first) === "uploading" &&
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
            return [
                {
                    key,
                    first,
                    waiting,
                    device,
                    folder,
                    phase,
                    label: singleBatch
                        ? phase + " · " + singleBatch.name
                        : phase,
                    title:
                        names.length === 1
                            ? (names[0] ?? "")
                            : (names[0] ?? "") +
                              " and " +
                              (names.length - 1) +
                              " more",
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
                },
            ];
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
            (item) => isNonUpload(item) || stagePhaseOf(item) === "downloading",
        ),
    );
    const activeStages = batches.map((batch) =>
        batch.items.filter(isActiveTransferStage),
    );
    const uploading = batches.filter((batch, index) => {
        const stages = activeStages[index] ?? [];
        return (
            stages.some((item) => !isWaitingStage(item)) ||
            (batchCategory(batch) === "running" &&
                stages.length === 0 &&
                batch.queued > 0)
        );
    }).length;
    const waiting = activeStages.filter(
        (items) => items.length > 0 && items.every(isWaitingStage),
    ).length;
    const queued = batches.filter(
        (batch) => batchCategory(batch) === "queued",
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
    const stage = normalizeStage(item);
    const details = transferDetails(item, now);
    const retryIn =
        stage.waitReason === "retry_backoff" &&
        item.retryAt != null &&
        Number.isFinite(item.retryAt)
            ? Math.ceil(item.retryAt - now / 1000)
            : 0;
    const bytes = transferStageProgress(item).bytes;
    const remaining =
        bytes && !stage.waiting
            ? remainingBytesHint(bytes.current, bytes.total)
            : "";
    return {
        details,
        waiting: stage.waiting,
        retryIn,
        remaining,
        isArchive: isArchiveTransfer(item),
    };
}

/** What an extraction saved when it stopped early, and what it left out. */
export function archiveFileCounts(item: Transfer): string {
    if (workspaceKindOf(item) !== "extract" || !item.archiveFiles) return "";
    const { saved, total, skipped = {} } = item.archiveFiles;
    const left = Object.values(skipped).reduce((sum, count) => sum + count, 0);
    const stopped = ["error", "cancelling", "cancelled"].includes(item.state);
    return [
        stopped && total
            ? `${saved} of ${total} ${total === 1 ? "file" : "files"} saved`
            : "",
        left ? left + " skipped" : "",
    ]
        .filter(Boolean)
        .join(" · ");
}

export function projectTransferRow(
    item: Transfer,
    now: number,
    options: {
        deviceStage: boolean;
        groupLocation?: string;
        hasOnLocate: boolean;
        /** A file inside a folder, whose name is above it. */
        child?: boolean;
    },
) {
    const stage = normalizeStage(item);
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
    const status = transferStatus(item);
    const finished = status === "completed" || status === "cancelled";
    const received = isReceivedInDeviceStage(item, options.deviceStage);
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
        stage.state !== "interrupted" &&
        !stage.waiting &&
        meter.fraction !== undefined;
    const relative = item.location?.available
        ? undefined
        : options.child
          ? relativeDirectory
          : item.relativePath;
    const folder =
        (item.state !== "cancelled" || keepsSomeFiles(item)) && displayLocation
            ? {
                  label: displayLocation,
                  title:
                      item.location?.display_path ||
                      item.location?.reason ||
                      displayLocation,
              }
            : relative
              ? { label: relative, title: item.relativePath }
              : undefined;
    // A saved file shows its folder, and every other row what happens to it.
    const phase = received
        ? "Received"
        : status === "completed" &&
            folder &&
            !botCleanupPending(item) &&
            stage.phase !== "bot_intake_reviewed"
          ? ""
          : item.phase;
    const recordedAt = item.finishedAt || item.createdAt;
    const validRecordedAt = isValidTimestampMs(recordedAt);
    const webdavLabel = item.webdav
        ? item.webdav.passwordName
            ? "WebDAV · " + item.webdav.passwordName
            : "WebDAV"
        : null;
    return {
        canRetry,
        canCancel: canCancelRow(item),
        canLocate:
            options.hasOnLocate &&
            (item.state === "completed" || keepsSomeFiles(item)) &&
            item.location?.available !== false,
        canPromptForRetryPassword,
        needsOriginal: canChooseOriginal(item),
        reviewJobId: item.botIntakeReviewRequired ? item.jobId : undefined,
        interruptionHelp: transferInterruptionHelp(item),
        folder,
        webdavLabel,
        phase,
        fileCounts: archiveFileCounts(item),
        waitsToRetry: stage.waitReason === "retry_backoff",
        meter,
        waiting: stage.waiting,
        status,
        finished,
        received,
        checkingSource,
        sourceWaiting,
        liveMetrics,
        showPercent,
        recordedAt: validRecordedAt ? recordedAt : undefined,
        validRecordedAt,
    };
}

/** Failures stay apart, so a narrow row can never cut them off. */
export function batchStatusParts(batch: TransferBatch, deviceStage: boolean) {
    const failed = batch.failed ? batch.failed + " failed" : "";
    if (batch.items.every(uploadRestartFailed)) return { progress: "", failed };
    const working = batch.device.pending || batch.active + batch.queued > 0;
    const counts = deviceStage
        ? [batch.device.pending ? "Uploading from device" : "Received"]
        : working
          ? ["Uploading to Telegram"]
          : [];
    if (batch.count > 1 && (!deviceStage || batch.device.pending))
        counts.push(
            deviceStage
                ? batch.device.received +
                      " of " +
                      batch.device.count +
                      " received"
                : batch.completed + " of " + batch.count + " uploaded",
        );
    const awaiting = (
        batch.device.pending
            ? batch.items.filter(needsDeviceUpload)
            : batch.items
    ).filter((item) => item.state === "awaiting_file").length;
    if (awaiting) counts.push(awaiting + " need originals");
    if (batch.cancelled) counts.push(batch.cancelled + " cancelled");
    return { progress: counts.join(" · "), failed };
}

export function projectBatchStatus(batch: TransferBatch, deviceStage: boolean) {
    const { progress, failed } = batchStatusParts(batch, deviceStage);
    return [progress, failed].filter(Boolean).join(" · ");
}

/** The batch state without its file counts, which change with every file. */
export function announceBatch(batch: TransferBatch, deviceStage: boolean) {
    const state = batch.pending
        ? batch.active + batch.queued > 0
            ? deviceStage
                ? batch.device.pending
                    ? "Uploading from device"
                    : "Received"
                : "Uploading to Telegram"
            : "Needs attention"
        : batch.completed === batch.count
          ? "Upload complete"
          : batch.cancelled === batch.count
            ? "Upload cancelled"
            : "Upload finished";
    return (
        batch.name +
        ": " +
        state +
        (batch.failed ? " · " + batch.failed + " failed" : "")
    );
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
        .filter(isValidTimestampMs);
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
    const activeFile = (item: Transfer) =>
        isTransferActive(item) &&
        item.state !== "awaiting_file" &&
        (!deviceStage || needsDeviceUpload(item));
    const filterFor = (item: Transfer) => {
        if (activeFile(item)) return "active";
        if (
            botCleanupPending(item) ||
            item.state === "error" ||
            item.state === "awaiting_file"
        )
            return "attention";
        if (item.state === "cancelled") return "cancelled";
        if (
            deviceStage
                ? isReceivedInDeviceStage(item, deviceStage)
                : item.state === "completed"
        )
            return "completed";
        return "attention";
    };
    const counts = { active: 0, attention: 0, completed: 0, cancelled: 0 };
    for (const item of batch.items) counts[filterFor(item)]++;
    const mixedStatuses =
        Object.values(counts).filter((count) => count > 0).length > 1;
    const filtered = batch.items.filter(
        (item) =>
            !mixedStatuses || filter === "all" || filterFor(item) === filter,
    );
    const filters = [
        { key: "all", label: "All", count: batch.count },
        { key: "active", label: "Active", count: counts.active },
        {
            key: "attention",
            label: "Needs Attention",
            count: counts.attention,
        },
        {
            key: "completed",
            label: deviceStage ? "Received" : "Done",
            count: counts.completed,
        },
        { key: "cancelled", label: "Cancelled", count: counts.cancelled },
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
        canCancel: batch.items.some(canCancelRow),
        needsFiles: batch.items.some(canChooseOriginal),
        retryable: batch.items.filter(canRetryTransfer).length,
        filtered,
        filters,
        status: batchStatusParts(batch, deviceStage),
        // A finished folder says so only when some of its files are missing.
        statusShown: batch.pending || batch.completed < batch.count,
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
    const grouped = new Map<string, TransferBatch[]>(
        categories.map(({ key }) => [key, []]),
    );
    for (const batch of sortBatches(batches))
        (grouped.get(batchCategory(batch)) ?? grouped.get("finished"))?.push(
            batch,
        );
    return categories
        .map((category) => {
            const groupedBatches = grouped.get(category.key) ?? [];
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

export function jobNeedsBotIntakeCleanup(job: Job): boolean {
    return (
        job.wait_reason === "intake_review" ||
        job.wait_reason === "intake_cleanup" ||
        job.bot_intake_cleanup_pending === true ||
        job.bot_intake_review_required === true ||
        job.phase === "bot_intake_cleanup"
    );
}

export function jobState(job: Job): TransferState {
    switch (job.status) {
        case "completed":
        case "cancelled":
            return job.status;
        case "error":
        case "failed":
        case "interrupted":
            return "error";
        case "cancelling":
        case "cancel_requested":
            return "cancelling";
        default:
            return "uploading";
    }
}

export function fromJob(job: Job, previousKind?: string): Partial<Transfer> {
    const folderDestination = job.location?.folder_path || job.destination;
    const state = jobState(job);
    let phase =
        state === "error"
            ? job.kind === "delete"
                ? "Deletion failed. Retry to finish cleanup"
                : job.phase === "backup_pending"
                  ? "Backup Needs Attention. Retry to secure this file"
                  : job.kind === "torrent"
                    ? "Torrent import failed"
                    : job.kind === "remote"
                      ? "URL import failed"
                      : "Upload failed"
            : state === "cancelled"
              ? job.replaced_by
                  ? "Interrupted by a restart. Sent again as a new upload."
                  : "Cancelled"
              : state === "completed"
                ? job.kind === "delete"
                    ? "Permanently deleted"
                    : "Available in your drive"
                : state === "cancelling"
                  ? "Cancelling and cleaning up"
                  : job.kind === "delete"
                    ? "Deleting from Telegram"
                    : job.phase === "backup_pending"
                      ? "Securing your drive backup in Telegram"
                      : job.phase === "source_retry_wait"
                        ? "Source interrupted · retrying automatically · attempt " +
                          (job.source_attempt || 2) +
                          " of " +
                          (job.source_max_attempts || 4)
                        : job.phase === "retry_wait"
                          ? "Waiting for Telegram · retries automatically"
                          : ["checking_source", "downloading"].includes(
                                  job.phase,
                              ) && job.download_mode === "waiting_storage"
                            ? "Waiting for temporary storage"
                            : job.phase === "checking_source" &&
                                job.download_mode === "queued"
                              ? "Waiting for a source connection"
                              : job.phase === "checking_source"
                                ? job.status === "queued"
                                    ? "Waiting to check source"
                                    : "Checking source…"
                                : job.phase === "downloading"
                                  ? job.kind === "telegram"
                                      ? "Receiving from Telegram bot"
                                      : job.download_mode === "warm"
                                        ? "Queued · receiving slowly"
                                        : "Downloading from URL"
                                  : job.phase === "finalizing"
                                    ? "Publishing to the channel"
                                    : job.status === "queued"
                                      ? "Queued for Telegram"
                                      : "Uploading to Telegram";
    if (job.kind === "pdf_password") {
        if (state === "error") phase = "PDF password change failed";
        else if (state === "completed")
            phase = "PDF copy available in your drive";
        else if (job.phase === "downloading" && state === "uploading")
            phase = "Reading PDF from your drive";
        else if (job.phase === "rewriting_pdf" && state === "uploading")
            phase = "Saving PDF password changes";
    } else if (job.kind === "copy") {
        if (state === "error") phase = "Copy stopped";
        else if (state === "completed") phase = "Copied";
        else if (state === "uploading") {
            phase = job.status === "queued" ? "Copy is queued" : "Copying";
            if (job.total)
                phase += ` · ${job.current.toLocaleString()} of ${job.total.toLocaleString()} files`;
        }
    } else if (isArchiveTransfer(job)) {
        if (state === "error")
            phase =
                job.kind === "archive"
                    ? "ZIP creation failed"
                    : "Extraction failed";
        else if (state === "completed")
            phase =
                job.kind === "archive"
                    ? "ZIP available in your drive"
                    : "Extracted files available in your drive";
        else if (state === "uploading") {
            if (job.status === "queued") phase = "Queued on server";
            else if (job.phase === "archiving")
                phase = "Creating ZIP on the server";
            else if (job.phase === "extracting")
                phase = "Extracting files on the server";
            else if (job.phase === "downloading")
                phase = "Reading archive from your drive";
            else if (job.phase === "verifying")
                phase = "Checking archive before saving";
            else if (job.phase === "uploading" && job.kind === "extract")
                phase = "Saving extracted files to Telegram";
        }
    }
    if (
        state === "uploading" &&
        (previousKind === "torrent" || job.kind === "torrent")
    ) {
        if (job.phase === "torrent_metadata")
            phase =
                job.status === "queued"
                    ? "Waiting to read torrent"
                    : "Reading torrent metadata…";
        else if (job.phase === "torrent_select")
            phase = "Choose files to import";
        else if (job.phase === "downloading")
            phase = "Downloading from torrent peers";
        else if (job.phase === "torrent_uploading")
            phase = "Importing files to Telegram";
        else if (job.phase === "source_retry_wait" && job.source_stalled)
            phase = "No peers are sending data · retrying automatically";
        if (job.torrent_files && job.phase === "torrent_uploading")
            phase +=
                " · " +
                job.torrent_files.completed +
                "/" +
                job.torrent_files.total +
                " files";
    }
    if (
        state === "uploading" &&
        job.status === "running" &&
        ["uploading", "finalizing"].includes(job.phase) &&
        job.telegram_parts &&
        job.telegram_parts.total > 1
    ) {
        const { stored, total } = job.telegram_parts;
        phase += " · " + stored + "/" + total + " Parts in Channel";
    }
    if (state === "uploading" && job.kind === "telegram") {
        if (job.phase === "waiting_for_staging")
            phase = "Waiting for temporary storage";
        if (job.phase === "waiting_for_telegram")
            phase = "Waiting for Telegram to reconnect";
    }
    if (state === "error" && job.phase === "interrupted")
        phase =
            job.interrupted_upload_recovery === "start_again"
                ? "Failed · interrupted by restart"
                : "Interrupted by restart";
    if (state === "error" && job.phase === "bot_intake_timeout")
        phase = "Bot import failed";
    if (jobNeedsBotIntakeCleanup(job)) {
        const cleanup = job.bot_intake_review_required
            ? "temporary copy needs review"
            : "temporary copy cleanup pending";
        phase =
            state === "completed"
                ? "File saved · " + cleanup
                : state === "cancelled"
                  ? "Cancelled · " + cleanup
                  : job.bot_intake_review_required
                    ? "Bot import needs review"
                    : "Bot import failed · " + cleanup;
    }
    if (job.phase === "bot_intake_reviewed") phase = "Intake channel reviewed";
    if (job.queue && job.queue.position > 0) {
        phase += " · Queue position " + job.queue.position;
        if (job.queue.estimated_wait_seconds != null)
            phase +=
                " · about " +
                Math.ceil(job.queue.estimated_wait_seconds) +
                "s wait";
    }
    return {
        state,
        phase,
        ...(job.kind === "torrent" ||
        previousKind === "torrent" ||
        isArchiveTransfer(job)
            ? {
                  size: job.kind === "copy" ? 0 : job.total,
                  ...(job.name ? { name: job.name, batchName: job.name } : {}),
                  ...(job.destination ? { destination: job.destination } : {}),
              }
            : {}),
        // The source can name the file only after the download has started.
        ...((job.kind === "remote" || previousKind === "remote") &&
        job.name &&
        job.name !== "Transfer"
            ? { name: job.name, batchName: job.name }
            : {}),
        ...(job.folder_upload
            ? {
                  ...folderUploadFields(job.folder_upload),
                  ...(folderDestination
                      ? { destination: folderDestination }
                      : {}),
              }
            : {}),
        ...(job.location ? { location: job.location } : {}),
        ...(job.webdav
            ? {
                  webdav: {
                      passwordName: job.webdav.password_name || null,
                  },
              }
            : {}),
        ...(previousKind === "remote" || previousKind === "torrent"
            ? { kind: previousKind }
            : job.kind
              ? { kind: job.kind }
              : {}),
        // A copy counts files, and these fields are shown as bytes.
        current: job.kind === "copy" ? 0 : (job.current ?? 0),
        total: job.kind === "copy" ? 0 : (job.total ?? 0),
        reportedPercentage: job.percentage,
        error: job.error || undefined,
        stage: job.phase,
        stageKind: job.stage_kind,
        stageState: job.stage_state,
        stagePhase: job.stage_phase,
        waitReason: job.wait_reason,
        workspaceKind: job.workspace_kind,
        isWaiting: job.is_waiting,
        isByteTransfer: job.is_byte_transfer,
        isTerminal: job.is_terminal,
        isRetryable: job.is_retryable,
        retryHelp: job.retry_help,
        botIntakeCleanupPending: job.bot_intake_cleanup_pending,
        botIntakeReviewRequired: job.bot_intake_review_required,
        interruptedUploadRecovery: job.interrupted_upload_recovery,
        archivePasswordRequired: job.archive_password_required,
        pdfPasswordOperation: job.pdf_password_operation,
        torrentChoice: job.torrent_choice,
        archiveFiles: job.archive_files,
        serverStatus: job.status,
        historyOnly: job.retained === false,
        ...(job.updated_at !== undefined
            ? { jobUpdatedAt: job.updated_at }
            : {}),
        speedBytesPerSecond: job.speed_bytes_per_second,
        etaSeconds: job.eta_seconds,
        retryAt: job.retry_at,
        progressUpdatedAt: job.progress_updated_at,
        serverObservedAt: Date.now(),
        ...(job.created_at ? { createdAt: job.created_at * 1000 } : {}),
        ...(job.started_at ? { startedAt: job.started_at * 1000 } : {}),
        ...(job.finished_at ? { finishedAt: job.finished_at * 1000 } : {}),
    };
}

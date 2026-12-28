import type { FolderUploadMetadata } from "../../shared/types";
import type { Transfer } from "./transfers";

type BotIntakeState = Pick<
    Transfer,
    "stage" | "botIntakeCleanupPending" | "botIntakeReviewRequired"
>;

export function botCleanupPending(item: BotIntakeState): boolean {
    return (
        item.botIntakeCleanupPending === true ||
        item.botIntakeReviewRequired === true ||
        item.stage === "bot_intake_cleanup"
    );
}

export function botIntakeBlocksCancel(item: BotIntakeState): boolean {
    return botCleanupPending(item) || item.stage === "bot_intake_reviewed";
}

export function uploadRestartFailed(
    item: Pick<Transfer, "interruptedUploadRecovery">,
): boolean {
    return item.interruptedUploadRecovery === "start_again";
}

/**
 * The server reports the receipts that a restart ended as failed. This tab
 * settles such an upload itself while it has the file, or once it is cancelled.
 * Another open tab does the same for a file that it has.
 */
export function settlesRestart(item: Transfer): boolean {
    return (
        !item.jobId &&
        (item.state === "cancelled" ||
            item.sentElsewhere === true ||
            (Boolean(item.file) && item.state !== "cancelling"))
    );
}

export function transferBlocksRetry(
    item: Pick<Transfer, "interruptedUploadRecovery" | "isRetryable">,
): boolean {
    return (
        // The server decides for its own jobs, including every bot import.
        item.isRetryable === false ||
        item.interruptedUploadRecovery === "original_required" ||
        item.interruptedUploadRecovery === "restore_staging" ||
        uploadRestartFailed(item)
    );
}

export function transferInterruptionHelp(item: Transfer): string | undefined {
    if (item.retryHelp) return item.retryHelp;
    switch (item.interruptedUploadRecovery) {
        case "staged":
            return "Retry uses the file already staged on the server.";
        case "finish_saving":
            return "Retry finishes saving the existing upload.";
        case "original_required":
            return "The staged file is missing. Cancel this transfer, then upload the original again.";
        case "restore_staging":
            return "Restore the staged file on the server before retrying this upload.";
        case "start_again":
            if (item.error) return;
            switch (item.kind) {
                case "remote":
                    return "Start a new URL import.";
                case "torrent":
                    return "Start a new torrent import.";
                case "telegram":
                    return "Send the file to your bot again.";
                case "archive":
                    return "Create the ZIP again from My Files.";
                case "extract":
                    return "Extract the original archive again from My Files.";
                case "copy":
                    return "Copy the items again from My Files.";
                case "pdf_password":
                    return "Start a new PDF password change from My Files.";
                default:
                    return "Start a new upload.";
            }
    }
}

export function canRetryTransfer(item: Transfer): boolean {
    return (
        item.state === "error" &&
        !item.historyOnly &&
        !transferBlocksRetry(item) &&
        Boolean(item.jobId || item.file || isServerImport(item))
    );
}

export function canChooseOriginal(item: Transfer): boolean {
    return (
        !item.jobId &&
        !item.historyOnly &&
        !item.sentElsewhere &&
        !uploadRestartFailed(item) &&
        !isServerImport(item) &&
        (item.state === "awaiting_file" ||
            (item.state === "error" && !item.file))
    );
}

export function transferStatus(
    item: Transfer,
): "completed" | "cancelled" | "error" | "queued" | "running" {
    if (item.state === "completed" || item.state === "cancelled")
        return item.state;
    if (item.state === "error" || item.state === "awaiting_file")
        return "error";
    if (
        item.state === "queued" ||
        (item.state === "uploading" &&
            (item.serverStatus === "queued" || item.stage === "queued"))
    )
        return "queued";
    return "running";
}

export function isServerImport(item: Pick<Transfer, "kind">): boolean {
    return item.kind === "remote" || item.kind === "torrent";
}

/** Work on items of the drive, which has no device upload. */
export function isArchiveTransfer(item: Pick<Transfer, "kind">): boolean {
    return (
        item.kind === "archive" ||
        item.kind === "extract" ||
        item.kind === "pdf_password" ||
        item.kind === "copy"
    );
}

/** An extraction that stopped early keeps the files it had already saved. */
export function keepsSomeFiles(item: Transfer): boolean {
    return (
        item.kind === "extract" &&
        (item.state === "error" || item.state === "cancelled") &&
        (item.archiveFiles?.saved ?? 0) > 0
    );
}

/** Match a browser receipt to its server job without replacing its row key. */
export function transferRecordId(item: Transfer): string {
    return item.jobId ?? item.uploadId ?? item.key;
}

export function olderJobState(
    incoming: number | undefined,
    current: number | undefined,
): boolean {
    return (
        incoming !== undefined && current !== undefined && incoming < current
    );
}

/** Folder selections are one task; ordinary files each keep their own identity. */
export function isFolderTransfer(item: Transfer): boolean {
    return Boolean(item.folderUpload);
}

export function transferTaskId(item: Transfer): string {
    return item.folderUpload?.id || item.key;
}

/** The final catalog id lets the server resolve a folder after it moves. */
export function transferFolderDestination(item: Transfer): string {
    return item.folderUpload?.root_path || item.destination;
}

export function folderUploadFields(folderUpload: FolderUploadMetadata) {
    return {
        folderUpload,
        batchId: folderUpload.id,
        batchName: folderUpload.name,
        batchCreatedAt: folderUpload.created_at * 1000,
    };
}

export function folderUploadLocationLabel(item: Transfer): string | undefined {
    const label = item.location?.folder_label;
    if (!item.location?.available || !label) return;
    const rootId = item.folderUpload?.root_path.split("/").at(-1);
    const folders = (item.location.folder_path || item.destination)
        .split("/")
        .filter(Boolean);
    const rootIndex = rootId ? folders.indexOf(rootId) : -1;
    return rootIndex < 0
        ? label
        : label
              .split(" / ")
              .slice(0, rootIndex + 2)
              .join(" / ");
}

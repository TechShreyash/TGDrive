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

export function botIntakeBlocksRetry(item: BotIntakeState): boolean {
    return botCleanupPending(item) || item.stage === "bot_intake_reviewed";
}

export function uploadRestartFailed(
    item: Pick<Transfer, "interruptedUploadRecovery">,
): boolean {
    return item.interruptedUploadRecovery === "start_again";
}

export function transferBlocksRetry(
    item: BotIntakeState & Pick<Transfer, "interruptedUploadRecovery">,
): boolean {
    return (
        botIntakeBlocksRetry(item) ||
        item.interruptedUploadRecovery === "original_required" ||
        uploadRestartFailed(item)
    );
}

export function isServerImport(item: Pick<Transfer, "kind">): boolean {
    return item.kind === "remote" || item.kind === "torrent";
}

export function isArchiveTransfer(item: Pick<Transfer, "kind">): boolean {
    return (
        item.kind === "archive" ||
        item.kind === "extract" ||
        item.kind === "pdf_password"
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

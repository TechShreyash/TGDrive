import type { Transfer } from "./transfers";
import {
    isArchiveTransfer,
    isServerImport,
    uploadRestartFailed,
} from "./transferTasks";

function isDeviceTransfer(item: Transfer): boolean {
    return (
        !isServerImport(item) &&
        !isArchiveTransfer(item) &&
        item.kind !== "delete" &&
        !item.historyOnly &&
        !uploadRestartFailed(item) &&
        item.initiatedHere === true
    );
}

/** Files that the server has, so their transfer has started. */
export function handedOffFiles(items: Transfer[]): number {
    let count = 0;
    for (const item of items)
        if (
            item.state !== "cancelled" &&
            isDeviceTransfer(item) &&
            !needsDeviceUpload(item)
        )
            count++;
    return count;
}

/** Device progress includes handed-off files, independent of their Telegram stage. */
export function deviceUploadProgress(items: Transfer[]) {
    const files = items.filter(
        (item) => isDeviceTransfer(item) && item.state !== "cancelled",
    );
    const pending = files.filter(needsDeviceUpload);
    const sizes = files.map((item) => item.size);
    const known = sizes.every((size) => Number.isFinite(size) && size >= 0);
    const total = known
        ? sizes.reduce((sum, size) => sum + size, 0)
        : undefined;
    const current = files.reduce((sum, item) => {
        if (!Number.isFinite(item.size) || item.size < 0) return sum;
        if (!needsDeviceUpload(item)) return sum + item.size;
        const observed =
            item.state === "receiving" && Number.isFinite(item.sentCurrent)
                ? Math.max(item.current, item.sentCurrent!)
                : item.current;
        return (
            sum +
            (Number.isFinite(observed)
                ? Math.max(0, Math.min(observed, item.size))
                : 0)
        );
    }, 0);
    const handedOff = files.filter((item) => !needsDeviceUpload(item));
    return {
        count: files.length,
        handedOff: handedOff.length,
        /** Failed files are counted once, as failed. */
        received: handedOff.filter((item) => item.state !== "error").length,
        pending: pending.length > 0,
        current,
        total,
        fraction:
            total && total > 0
                ? Math.min(pending.length ? 0.99 : 1, current / total)
                : undefined,
    };
}

/** A job ID confirms that the server owns the file and its remaining work. */
export function needsDeviceUpload(item: Transfer): boolean {
    return (
        isDeviceTransfer(item) &&
        !item.jobId &&
        item.state !== "completed" &&
        item.state !== "cancelled"
    );
}

/** Only this tab has the file, and leaving would interrupt it. */
export function leavingStopsUpload(item: Transfer): boolean {
    return (
        needsDeviceUpload(item) &&
        Boolean(item.file) &&
        ["queued", "verifying", "receiving"].includes(item.state)
    );
}

export function deviceUploadMessage(
    items: Transfer[],
    otherDeviceUploadsPending = false,
): string | null {
    const deviceItems = items.filter(
        (item) => isDeviceTransfer(item) && item.state !== "cancelled",
    );
    // Finished receipts and server-discovered transfers need no device reminder.
    if (
        !deviceItems.length ||
        deviceItems.every((item) => item.state === "completed")
    )
        return null;

    const pending = deviceItems.filter(needsDeviceUpload);
    if (pending.length)
        return pending.every((item) => item.sentElsewhere)
            ? "Uploading in another tab. Keep that tab open"
            : "Keep this tab open";

    if (otherDeviceUploadsPending)
        return "Keep this tab open for other uploads";

    return "You can close this tab";
}

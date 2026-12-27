import { useMemo, useSyncExternalStore } from "react";
import { leavingStopsUpload } from "../features/transfers/deviceUploadStatus";
import { transferTaskId } from "../features/transfers/transferTasks";
import { transfers, type Transfer } from "../features/transfers/transfers";

export interface TransferSummary {
    activeCount: number;
    mobileActiveCount: number;
    mobileUploadIssues: boolean;
    /** Changes when a transfer started here begins, ends or needs attention. */
    noticeKey: string;
    hasDeviceUploads: boolean;
}

const FINISHED = ["completed", "error", "cancelled"];

export function summarizeTransfers(
    items: readonly Transfer[],
): TransferSummary {
    const active = new Set<string>();
    const issues = new Set<string>();
    const mobileActive = new Set<string>();
    for (const item of items) {
        const taskId = transferTaskId(item);
        const finished = FINISHED.includes(item.state);
        if (!finished) active.add(taskId);
        if (!item.initiatedHere) continue;
        if (item.state === "error" || item.state === "awaiting_file")
            issues.add(taskId);
        else if (!finished) mobileActive.add(taskId);
    }
    return {
        activeCount: active.size,
        mobileActiveCount: mobileActive.size,
        mobileUploadIssues: issues.size > 0,
        noticeKey: JSON.stringify([
            [...mobileActive].sort(),
            [...issues].sort(),
        ]),
        hasDeviceUploads: items.some(leavingStopsUpload),
    };
}

let read: { items: readonly Transfer[]; summary: string } | undefined;
const summarySnapshot = () => {
    const items = transfers.snapshot();
    if (read?.items !== items)
        read = { items, summary: JSON.stringify(summarizeTransfers(items)) };
    return read.summary;
};

/**
 * What the shell needs to know about transfers. Upload progress arrives several
 * times a second; this only re-renders its reader when one of these changes.
 */
export function useTransferSummary(): TransferSummary {
    const summary = useSyncExternalStore(transfers.subscribe, summarySnapshot);
    return useMemo(() => JSON.parse(summary) as TransferSummary, [summary]);
}

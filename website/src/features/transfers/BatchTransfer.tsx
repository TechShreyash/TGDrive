import { useId, useState } from "react";
import {
    ChevronDown,
    ChevronRight,
    FileUp,
    Folder,
    FolderOpen,
    RotateCcw,
    X,
} from "lucide-react";
import {
    formatByteProgress,
    formatBytes,
    getTimezone,
} from "../../shared/types";
import { Modal } from "../../shared/components";
import { formatDuration, formatProgressPercent } from "./progress";
import type { TransferBatch } from "./transferBatches";
import { announceBatch, projectBatch } from "./TransferProjection";
import { TransferRow } from "./TransferRow";
import { canCancelTransfer, transfers, type Transfer } from "./transfers";

/** Above this many files a stray click costs too much to go unasked. */
const CONFIRM_CANCEL_ABOVE = 10;

export function BatchTransfer({
    batch,
    deviceUploadsPending,
    expanded,
    onToggleExpanded,
    now,
    run,
    onChooseFile,
    onChooseBatch,
    folderPickerSupported,
    showTimestamp = false,
    onLocate,
    resumeNotice,
}: {
    onLocate?: (item: Transfer, folder?: boolean) => void;
    batch: TransferBatch;
    deviceUploadsPending: boolean;
    expanded: boolean;
    onToggleExpanded: () => void;
    showTimestamp?: boolean;
    now: number;
    run: (task: Promise<unknown>) => void;
    onChooseFile: (key: string) => void;
    onChooseBatch: () => void;
    folderPickerSupported: boolean;
    resumeNotice?: { text: string; dismiss: () => void };
}) {
    const [filter, setFilter] = useState("all");
    const [limit, setLimit] = useState(20);
    const [confirmingCancel, setConfirmingCancel] = useState(false);
    const listId = useId();
    const view = projectBatch(
        batch,
        deviceUploadsPending,
        filter,
        Boolean(onLocate),
    );
    const cancellable = batch.items.filter(canCancelTransfer).length;
    if (!view.hasFolder)
        return (
            <>
                {batch.items.map((item) => (
                    <TransferRow
                        key={item.key}
                        item={item}
                        deviceStage={view.deviceStage}
                        onLocate={onLocate}
                        showTimestamp={showTimestamp}
                        now={now}
                        run={run}
                        onChooseFile={onChooseFile}
                    />
                ))}
            </>
        );
    return (
        <article
            className="transfer-batch"
            role="listitem"
            data-batch-id={batch.id}
            data-cancelled={batch.cancelled === batch.count || undefined}
            data-folder={view.hasFolder || undefined}
            data-expanded={expanded}
            data-stage={view.deviceStage ? "device" : "telegram"}
            data-status={view.dataStatus}
        >
            {resumeNotice && (
                <div className="transfer-notice">
                    <p role="status">
                        {batch.name}: {resumeNotice.text}
                    </p>
                    <button
                        type="button"
                        className="icon-button"
                        aria-label={"Dismiss resume result for " + batch.name}
                        onClick={resumeNotice.dismiss}
                    >
                        <X size={16} aria-hidden="true" />
                    </button>
                </div>
            )}
            <div className="transfer-batch-summary">
                <div className="transfer-batch-title">
                    <button
                        type="button"
                        className="transfer-batch-toggle"
                        aria-label={expanded ? "Hide Files" : "Show Files"}
                        aria-describedby={listId + "-name"}
                        aria-expanded={expanded}
                        aria-controls={listId}
                        onClick={onToggleExpanded}
                        onDoubleClick={(event) => {
                            event.preventDefault();
                            event.stopPropagation();
                        }}
                    >
                        {expanded ? (
                            <ChevronDown size={15} />
                        ) : (
                            <ChevronRight size={15} />
                        )}
                        <span
                            className="transfer-group-icon"
                            aria-hidden="true"
                        >
                            <Folder size={20} />
                        </span>
                        <strong
                            id={listId + "-name"}
                            className="transfer-batch-name"
                            title={batch.name}
                        >
                            {batch.name}
                        </strong>
                        {view.hasFolder && (
                            <span className="transfer-batch-count">
                                {batch.count}{" "}
                                {batch.count === 1 ? "file" : "files"}
                            </span>
                        )}
                    </button>
                    {view.showProgress && batch.progress !== undefined && (
                        <span className="transfer-batch-percent">
                            {formatProgressPercent(batch.progress)}
                        </span>
                    )}
                </div>
                {view.locationLabel && (
                    <span
                        className="transfer-batch-location"
                        title={view.locationLabel}
                    >
                        {view.locationLabel}
                    </span>
                )}
                {batch.pending && (
                    <p className="transfer-batch-status">{view.statusText}</p>
                )}
                {/* The visible line counts files. Announce only what changes state. */}
                <span className="sr-only" role="status">
                    {announceBatch(batch, view.deviceStage)}
                </span>
                {showTimestamp && view.finishedAt && (
                    <time
                        className="transfer-batch-time"
                        dateTime={new Date(view.finishedAt).toISOString()}
                        title={new Intl.DateTimeFormat(undefined, {
                            dateStyle: "full",
                            timeStyle: "short",
                            timeZone: getTimezone(),
                        }).format(view.finishedAt)}
                    >
                        {new Intl.DateTimeFormat(undefined, {
                            dateStyle: "medium",
                            timeStyle: "short",
                            timeZone: getTimezone(),
                        }).format(view.finishedAt)}
                    </time>
                )}
                {view.canShowFolder && view.folderItem && onLocate && (
                    <button
                        className="icon-button transfer-batch-locate"
                        aria-label={"Show " + batch.name + " folder"}
                        title="Show Folder"
                        onClick={() => {
                            if (view.folderItem)
                                onLocate(view.folderItem, true);
                        }}
                    >
                        <FolderOpen size={18} />
                    </button>
                )}
                {view.canCancel && (
                    <button
                        className="icon-button transfer-batch-cancel"
                        aria-label={"Cancel Upload of " + batch.name}
                        title="Cancel Upload"
                        onClick={() => {
                            if (cancellable > CONFIRM_CANCEL_ABOVE)
                                setConfirmingCancel(true);
                            else run(transfers.cancelBatch(batch.id));
                        }}
                    >
                        <X size={18} />
                    </button>
                )}
                {view.showProgress && (
                    <progress
                        aria-label={
                            (view.deviceStage
                                ? "Device upload"
                                : "Telegram upload") +
                            " progress for " +
                            batch.name
                        }
                        max={1}
                        value={batch.progress}
                    />
                )}
                <div className="transfer-batch-metrics">
                    {view.displayTotal !== undefined && (
                        <span className="transfer-batch-size">
                            {batch.pending && !view.receiptComplete
                                ? formatByteProgress(
                                      batch.displayBytes,
                                      view.displayTotal,
                                  )
                                : formatBytes(view.displayTotal)}
                        </span>
                    )}
                    <span className="transfer-batch-throughput">
                        {view.displayRate && (
                            <span className="transfer-speed">
                                {formatBytes(view.displayRate)}/s
                            </span>
                        )}
                        {view.displayEta !== undefined && (
                            <span
                                title={
                                    view.deviceStage
                                        ? "Estimated upload time from your device. Server verification may take longer."
                                        : "Estimated upload time to Telegram. Publishing and retries may take longer."
                                }
                            >
                                About{" "}
                                {formatDuration(
                                    Math.max(1, Math.ceil(view.displayEta)),
                                )}{" "}
                                remaining
                            </span>
                        )}
                    </span>
                </div>
                {(view.needsFiles || view.canRetryFailed) && (
                    <div className="transfer-batch-actions">
                        {view.needsFiles &&
                            (!view.hasFolder || folderPickerSupported) && (
                                <button
                                    type="button"
                                    className="secondary-button transfer-recovery-button"
                                    onClick={onChooseBatch}
                                >
                                    <FileUp size={15} />
                                    {view.hasFolder
                                        ? "Choose Folder"
                                        : "Choose Files"}
                                </button>
                            )}
                        {view.canRetryFailed && (
                            <button
                                type="button"
                                className="text-button"
                                onClick={() =>
                                    run(transfers.retryBatch(batch.id))
                                }
                            >
                                <RotateCcw size={14} />
                                Retry Failed
                            </button>
                        )}
                    </div>
                )}
            </div>
            {confirmingCancel && view.canCancel && (
                <Modal
                    title="Cancel Folder Upload?"
                    initialFocus="[data-keep-uploading]"
                    onClose={() => setConfirmingCancel(false)}
                >
                    <p>
                        Cancel {cancellable.toLocaleString()} unfinished files
                        in “{batch.name}”? Files already in your drive will be
                        kept.
                    </p>
                    <div className="dialog-actions">
                        <button
                            className="secondary-button"
                            data-keep-uploading
                            onClick={() => setConfirmingCancel(false)}
                        >
                            Keep Uploading
                        </button>
                        <button
                            className="danger-button"
                            onClick={() => {
                                setConfirmingCancel(false);
                                run(transfers.cancelBatch(batch.id));
                            }}
                        >
                            Cancel Uploads
                        </button>
                    </div>
                </Modal>
            )}
            {expanded && (
                <div className="transfer-batch-files" id={listId}>
                    {view.mixedStatuses && (
                        <div className="transfer-files-toolbar">
                            <div
                                className="transfer-filters"
                                role="group"
                                aria-label={"Files shown for " + batch.name}
                            >
                                {view.filters.map((entry) => (
                                    <button
                                        key={entry.key}
                                        type="button"
                                        data-filter={entry.key}
                                        aria-pressed={filter === entry.key}
                                        onClick={() => {
                                            setFilter(entry.key);
                                            setLimit(20);
                                        }}
                                    >
                                        {entry.label} <span>{entry.count}</span>
                                    </button>
                                ))}
                            </div>
                        </div>
                    )}
                    <div role="list">
                        {view.filtered.slice(0, limit).map((item) => (
                            <TransferRow
                                key={item.key}
                                item={item}
                                onLocate={onLocate}
                                compactChild
                                deviceStage={view.deviceStage}
                                groupLocation={
                                    view.hasFolder
                                        ? view.locationLabel
                                        : undefined
                                }
                                showTimestamp={false}
                                now={now}
                                run={run}
                                onChooseFile={onChooseFile}
                            />
                        ))}
                    </div>
                    {!view.filtered.length && (
                        <p className="transfer-no-files">
                            No files in this view.
                        </p>
                    )}
                    {view.filtered.length > limit && (
                        <button
                            type="button"
                            className="text-button transfer-show-more"
                            onClick={() => setLimit((value) => value + 20)}
                        >
                            Show more ({view.filtered.length - limit} remaining)
                        </button>
                    )}
                </div>
            )}
        </article>
    );
}

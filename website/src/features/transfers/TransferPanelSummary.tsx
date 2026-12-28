import { useEffect, useState, type CSSProperties } from "react";
import {
    AlertCircle,
    Archive,
    Check,
    Clock3,
    CloudUpload,
    Copy,
    Download,
    FileUp,
    Folder,
    Trash2,
    Upload,
    X,
} from "lucide-react";
import { formatByteProgress } from "../../shared/types";
import { formatDuration } from "./progress";
import { summarizeBatches, type TransferBatch } from "./transferBatches";
import {
    projectCollapsedSummary,
    projectProgressStages,
    stageKindOf,
    stagePhaseOf,
    workspaceKindOf,
} from "./TransferProjection";
import { isTransferActive, transfers, type Transfer } from "./transfers";

export function MobileTransferSummary({ items }: { items: Transfer[] }) {
    const owned = items.filter((item) => item.initiatedHere);
    const active = owned.some(isTransferActive);
    const [now, setNow] = useState(Date.now);
    useEffect(() => {
        if (!active) return;
        setNow(Date.now());
        const timer = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [active]);
    const batches = summarizeBatches(
        owned,
        now,
        transfers.batchProgressSnapshot(),
    );
    return <TransferPanelProgress batches={batches} now={now} limit={1} />;
}

function PendingTransferSummary({ batch }: { batch: TransferBatch }) {
    const blocked = batch.failed || batch.awaiting || batch.cleanup;
    const Icon = blocked ? AlertCircle : Clock3;
    return (
        <span className="transfer-panel-progress-list">
            <span className="transfer-panel-progress">
                <span className="transfer-stage-symbol">
                    <Icon size={18} />
                </span>
                <span className="transfer-panel-progress-label">
                    <strong>{batch.name}</strong>
                    <span className="transfer-stage-phase">
                        {batch.awaiting
                            ? "Choose the original file to resume"
                            : blocked
                              ? "Transfer needs attention"
                              : batch.items.find((item) =>
                                    isTransferActive(item),
                                )?.phase || "Queued"}
                    </span>
                </span>
            </span>
        </span>
    );
}

export function TransferPanelProgress({
    batches,
    now,
    limit = 2,
}: {
    batches: TransferBatch[];
    now: number;
    limit?: number;
}) {
    const { rows, blocked, pending } = projectProgressStages(batches, now);
    if (!rows.length || (limit === 1 && blocked)) {
        return pending ? <PendingTransferSummary batch={pending} /> : null;
    }
    return (
        <span className="transfer-panel-progress-list">
            {rows.slice(0, limit).map((row) => {
                const { first } = row;
                const workspace = workspaceKindOf(first);
                const StageIcon = row.waiting
                    ? Clock3
                    : row.folder
                      ? Folder
                      : row.device
                        ? FileUp
                        : stageKindOf(first) === "delete"
                          ? Trash2
                          : stageKindOf(first) === "copy"
                            ? Copy
                            : stagePhaseOf(first) === "downloading"
                              ? Download
                              : workspace === "archive" ||
                                  workspace === "extract"
                                ? Archive
                                : CloudUpload;
                return (
                    <span
                        className="transfer-panel-progress"
                        key={row.key}
                        title={row.label}
                    >
                        <span className="transfer-stage-symbol">
                            {!row.waiting && (
                                <span
                                    className="transfer-stage-ring"
                                    role="progressbar"
                                    aria-label={
                                        row.singleStage
                                            ? "Transfer panel progress"
                                            : "Transfer panel progress: " +
                                              row.phase
                                    }
                                    aria-valuenow={
                                        row.fraction === undefined
                                            ? undefined
                                            : row.fraction * 100
                                    }
                                    aria-valuetext={
                                        row.percent
                                            ? row.phase + " · " + row.percent
                                            : row.label
                                    }
                                    data-indeterminate={
                                        row.fraction === undefined
                                    }
                                    style={
                                        {
                                            "--sweep":
                                                row.fraction === undefined
                                                    ? "90deg"
                                                    : row.fraction * 360 +
                                                      "deg",
                                        } as CSSProperties
                                    }
                                />
                            )}
                            <StageIcon size={19} aria-hidden="true" />
                        </span>
                        <span className="transfer-panel-progress-label">
                            <strong title={row.title}>{row.title}</strong>
                            {row.percent && (
                                <span className="transfer-panel-progress-percent">
                                    {row.percent}
                                </span>
                            )}
                            <span className="transfer-stage-phase">
                                {row.phase}
                            </span>
                        </span>
                        <span className="transfer-panel-stage-metrics">
                            {row.fileCount && <span>{row.fileCount}</span>}
                            {row.bytes &&
                            (row.bytes.total > 0 || row.bytes.current > 0) ? (
                                <span>
                                    {formatByteProgress(
                                        row.bytes.current,
                                        row.bytes.total,
                                    )}
                                    {row.bytes.total ? "" : " transferred"}
                                </span>
                            ) : null}
                            {row.eta !== undefined && (
                                <span data-metric="eta">
                                    About {formatDuration(Math.ceil(row.eta))}{" "}
                                    left
                                </span>
                            )}
                        </span>
                    </span>
                );
            })}
            {rows.length > limit && limit > 1 && (
                <span className="transfer-panel-more-stages">
                    {rows.length - limit} more{" "}
                    {rows.length - limit === 1 ? "stage" : "stages"}
                </span>
            )}
        </span>
    );
}

export function CollapsedTransferSummary({
    batches,
    deviceMessage,
}: {
    batches: TransferBatch[];
    deviceMessage: string | null;
}) {
    const view = projectCollapsedSummary(batches, deviceMessage);
    const StatusIcon = view.attention
        ? AlertCircle
        : view.uploading
          ? Upload
          : view.waiting || view.queued
            ? Clock3
            : view.cancelling || view.cancelled
              ? X
              : view.complete
                ? Check
                : Upload;
    return (
        <span
            className="transfer-collapsed-status"
            role="status"
            aria-atomic="true"
        >
            <StatusIcon size={18} aria-hidden="true" />
            <span className="transfer-collapsed-copy">
                <span>{view.summary}</span>
                {view.guidance && (
                    <span className="transfer-collapsed-guidance">
                        {view.guidance}
                    </span>
                )}
            </span>
        </span>
    );
}

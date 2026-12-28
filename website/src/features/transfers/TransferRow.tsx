import { useEffect, useId, useRef, useState } from "react";
import {
    AlertCircle,
    Archive,
    Check,
    ChevronDown,
    ChevronUp,
    Clock3,
    FileUp,
    FolderArchive,
    FolderOpen,
    Pause,
    RotateCcw,
    Upload,
    X,
} from "lucide-react";
import { Spinner } from "../../shared/components";
import {
    formatByteProgress,
    formatBytes,
    getTimezone,
} from "../../shared/types";
import { formatProgressPercent } from "./progress";
import TorrentFilePicker from "./TorrentFilePicker";
import { TransferMetrics } from "./TransferMetrics";
import {
    projectTransferRow,
    stagePhaseOf,
    workspaceKindOf,
} from "./TransferProjection";
import {
    ArchivePasswordRetryModal,
    BotIntakeReviewModal,
} from "./TransferRowModals";
import {
    botCleanupPending,
    keepsSomeFiles,
    uploadRestartFailed,
} from "./transferTasks";
import { transfers, type Transfer } from "./transfers";

function TransferFilename({ name }: { name: string }) {
    const text = useRef<HTMLElement>(null);
    const [overflows, setOverflows] = useState(false);
    const [expanded, setExpanded] = useState(false);
    const nameId = useId();
    useEffect(() => {
        const node = text.current;
        if (!node?.closest(".transfer-page")) return;
        const measure = () => {
            const style = getComputedStyle(node);
            const wraps =
                style.whiteSpace !== "nowrap" &&
                node.scrollHeight > 2 * parseFloat(style.lineHeight) + 1;
            setOverflows(wraps);
            if (!wraps) setExpanded(false);
        };
        const observer = new ResizeObserver(measure);
        observer.observe(node);
        measure();
        return () => observer.disconnect();
    }, [name]);

    return (
        <>
            <strong
                ref={text}
                id={nameId}
                className="transfer-item-name"
                title={name}
                data-expanded={expanded || undefined}
            >
                {name}
            </strong>
            {overflows && (
                <button
                    type="button"
                    className="icon-button transfer-name-toggle"
                    aria-label={
                        expanded ? "Collapse filename" : "Show full filename"
                    }
                    aria-expanded={expanded}
                    aria-controls={nameId}
                    aria-describedby={nameId}
                    onClick={() => setExpanded(!expanded)}
                >
                    {expanded ? (
                        <ChevronUp size={16} />
                    ) : (
                        <ChevronDown size={16} />
                    )}
                </button>
            )}
        </>
    );
}

export function TransferRow({
    item,
    now,
    showTimestamp = false,
    compactChild = false,
    deviceStage = false,
    groupLocation,
    onLocate,
    run,
    onChooseFile,
}: {
    compactChild?: boolean;
    deviceStage?: boolean;
    groupLocation?: string;
    onLocate?: (item: Transfer, folder?: boolean) => void;
    item: Transfer;
    now: number;
    showTimestamp?: boolean;
    run: (task: Promise<unknown>) => void;
    onChooseFile: (key: string) => void;
}) {
    const [reviewOpen, setReviewOpen] = useState(false);
    const [retryPassword, setRetryPassword] = useState<string | null>(null);
    const [retryNewPassword, setRetryNewPassword] = useState("");
    const [retryError, setRetryError] = useState("");
    const row = projectTransferRow(item, now, {
        deviceStage,
        groupLocation,
        hasOnLocate: Boolean(onLocate),
    });
    const phase = stagePhaseOf(item);
    const workspace = workspaceKindOf(item);
    useEffect(() => {
        if (row.canPromptForRetryPassword) return;
        setRetryPassword(null);
        setRetryNewPassword("");
        setRetryError("");
    }, [row.canPromptForRetryPassword]);
    return (
        <article
            className={
                "transfer-item" + (compactChild ? " transfer-child" : "")
            }
            role="listitem"
            data-status={item.state}
            data-live-metrics={row.liveMetrics || undefined}
            onDoubleClick={(event) => {
                if (
                    row.canLocate &&
                    !(event.target as HTMLElement).closest("button,input,a")
                )
                    onLocate?.(item);
            }}
        >
            <div className="transfer-state-icon">
                {item.state === "completed" ? (
                    <Check size={19} />
                ) : item.state === "error" || botCleanupPending(item) ? (
                    <AlertCircle size={19} />
                ) : row.received ? (
                    <Check size={19} />
                ) : item.state === "awaiting_file" ? (
                    <Pause size={19} />
                ) : item.state === "cancelled" ? (
                    <X size={19} />
                ) : row.status === "queued" ? (
                    <Clock3 size={19} />
                ) : workspace === "archive" ? (
                    <Archive size={19} />
                ) : workspace === "extract" ? (
                    <FolderArchive size={19} />
                ) : (
                    <Upload size={19} />
                )}
            </div>
            <div className="transfer-copy">
                <div className="transfer-item-title">
                    <TransferFilename name={item.name} />
                    {row.showPercent &&
                        !row.liveMetrics &&
                        row.meter.fraction !== undefined && (
                            <span className="transfer-batch-percent">
                                {formatProgressPercent(row.meter.fraction)}
                            </span>
                        )}
                </div>
                {item.relativePath &&
                    !item.location?.available &&
                    (!compactChild || !!row.relativeDirectory) && (
                        <span
                            className="transfer-relative-path"
                            title={item.relativePath}
                        >
                            {compactChild
                                ? row.relativeDirectory
                                : item.relativePath}
                        </span>
                    )}
                {row.needsOriginal ? (
                    <div className="transfer-recovery">
                        <span className="transfer-recovery-message">
                            Choose the original file to resume
                        </span>
                        <button
                            className="secondary-button transfer-recovery-button"
                            onClick={() => onChooseFile(item.key)}
                        >
                            <FileUp size={16} aria-hidden="true" /> Choose File
                        </button>
                    </div>
                ) : (
                    (row.received ||
                        !row.finished ||
                        botCleanupPending(item) ||
                        phase === "bot_intake_reviewed" ||
                        phase === "replaced") && (
                        <span
                            className={
                                "transfer-phase" +
                                (item.state === "verifying" ||
                                row.checkingSource
                                    ? " transfer-verification"
                                    : "")
                            }
                            role={row.checkingSource ? "status" : undefined}
                        >
                            {!row.received &&
                                (item.state === "verifying" ||
                                    row.checkingSource) && <Spinner />}
                            {row.received ? "Received" : item.phase}
                        </span>
                    )
                )}
                {(item.state !== "cancelled" || keepsSomeFiles(item)) &&
                    item.location &&
                    row.displayLocation && (
                        <span
                            className="transfer-location"
                            title={
                                item.location.display_path ||
                                item.location.reason
                            }
                        >
                            {row.displayLocation}
                        </span>
                    )}
                {!row.checkingSource && (
                    <div className="transfer-row-details">
                        {row.showPercent &&
                            row.liveMetrics &&
                            row.meter.fraction !== undefined && (
                                <span className="transfer-batch-percent">
                                    {formatProgressPercent(row.meter.fraction)}
                                </span>
                            )}
                        {(row.received ||
                            row.finished ||
                            row.status === "queued" ||
                            (!row.waiting && row.meter.bytes)) && (
                            <span className="transfer-bytes">
                                {row.received ||
                                row.finished ||
                                row.status === "queued"
                                    ? formatBytes(item.size || item.total)
                                    : row.meter.bytes &&
                                      formatByteProgress(
                                          row.meter.bytes.current,
                                          row.meter.bytes.total,
                                      )}
                            </span>
                        )}
                        {!row.received &&
                            !row.finished &&
                            row.status !== "queued" && (
                                <TransferMetrics item={item} now={now} />
                            )}
                        {showTimestamp &&
                            row.finished &&
                            row.recordedAt !== undefined && (
                                <time
                                    className="transfer-history-time"
                                    dateTime={new Date(
                                        row.recordedAt,
                                    ).toISOString()}
                                    title={new Intl.DateTimeFormat(undefined, {
                                        dateStyle: "full",
                                        timeStyle: "short",
                                        timeZone: getTimezone(),
                                    }).format(row.recordedAt)}
                                >
                                    {new Intl.DateTimeFormat(undefined, {
                                        dateStyle: "medium",
                                        timeStyle: "short",
                                        timeZone: getTimezone(),
                                    }).format(row.recordedAt)}
                                </time>
                            )}
                    </div>
                )}
                {row.checkingSource && (
                    <div
                        className="transfer-precheck-progress"
                        role="progressbar"
                        aria-label={item.phase + " for " + item.name}
                    >
                        <span />
                    </div>
                )}
                {row.liveMetrics && !row.checkingSource && !row.waiting && (
                    <progress
                        aria-label={item.phase + " for " + item.name}
                        max={1}
                        value={row.meter.fraction}
                    />
                )}
                {row.sourceWaiting && (
                    <span className="transfer-source-wait">
                        {item.jobId
                            ? "The source is taking longer to respond. You can keep browsing."
                            : "Waiting for server confirmation. You can keep browsing."}
                    </span>
                )}
                {phase === "torrent_select" && item.torrentChoice && (
                    <TorrentFilePicker
                        name={item.name}
                        files={item.torrentChoice}
                        onChoose={(files) =>
                            transfers.chooseTorrentFiles(item.key, files)
                        }
                    />
                )}
                {row.fileCounts && (
                    <span className="transfer-file-counts">
                        {row.fileCounts}
                    </span>
                )}
                {(item.state !== "cancelled" || botCleanupPending(item)) &&
                    phase !== "bot_intake_reviewed" &&
                    item.error && (
                        <span className="transfer-error">{item.error}</span>
                    )}
                {item.state === "error" &&
                    (!item.historyOnly || uploadRestartFailed(item)) &&
                    row.interruptionHelp && (
                        <span className="transfer-device-status">
                            {row.interruptionHelp}
                        </span>
                    )}
                {row.reviewJobId && (
                    <button
                        type="button"
                        className="text-button transfer-intake-review"
                        onClick={() => setReviewOpen(true)}
                    >
                        Review temporary copy
                    </button>
                )}
                {reviewOpen && row.reviewJobId && (
                    <BotIntakeReviewModal
                        name={item.name}
                        jobId={row.reviewJobId}
                        run={run}
                        onClose={() => setReviewOpen(false)}
                    />
                )}
                {row.canPromptForRetryPassword && retryPassword !== null && (
                    <ArchivePasswordRetryModal
                        itemKey={item.key}
                        name={item.name}
                        operation={item.pdfPasswordOperation}
                        password={retryPassword}
                        newPassword={retryNewPassword}
                        error={retryError}
                        onPasswordChange={setRetryPassword}
                        onNewPasswordChange={setRetryNewPassword}
                        onErrorChange={setRetryError}
                        onClose={() => setRetryPassword(null)}
                    />
                )}
            </div>
            <div className="transfer-item-actions">
                {row.canLocate && (
                    <button
                        className="icon-button"
                        aria-label={"Show " + item.name + " in folder"}
                        title="Show in Folder"
                        onClick={() => onLocate?.(item)}
                    >
                        <FolderOpen size={18} />
                    </button>
                )}
                {row.canRetry && (
                    <button
                        className={
                            phase === "bot_intake_timeout"
                                ? "text-button transfer-recovery-button"
                                : "icon-button"
                        }
                        aria-label={"Retry " + item.name}
                        onClick={() => {
                            if (item.archivePasswordRequired) {
                                setRetryError("");
                                setRetryNewPassword("");
                                setRetryPassword("");
                            } else run(transfers.retry(item.key));
                        }}
                    >
                        <RotateCcw size={17} />
                        {phase === "bot_intake_timeout" && "Retry"}
                    </button>
                )}
                {row.canCancel && (
                    <button
                        className="icon-button"
                        aria-label={"Cancel " + item.name}
                        onClick={() => run(transfers.cancel(item.key))}
                    >
                        <X size={18} />
                    </button>
                )}
            </div>
        </article>
    );
}

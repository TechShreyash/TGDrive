import {
    memo,
    useEffect,
    useId,
    useLayoutEffect,
    useRef,
    useState,
} from "react";
import {
    AlertCircle,
    Archive,
    Check,
    ChevronDown,
    ChevronUp,
    Clock3,
    Copy,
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
    stageKindOf,
    stagePhaseOf,
    workspaceKindOf,
} from "./TransferProjection";
import {
    TransferAction,
    TransferRowFrame,
    TransferTime,
} from "./TransferRowFrame";
import {
    ArchivePasswordRetryModal,
    BotIntakeReviewModal,
} from "./TransferRowModals";
import {
    botCleanupPending,
    transferStatus,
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

interface TransferRowProps {
    compactChild?: boolean;
    deviceStage?: boolean;
    groupLocation?: string;
    onLocate?: (item: Transfer, folder?: boolean) => void;
    item: Transfer;
    now: number;
    showTimestamp?: boolean;
    run: (task: Promise<unknown>) => void;
    onChooseFile: (key: string) => void;
}

/**
 * Everything that a row shows. The store changes its items in place, so the
 * object itself does not tell whether its row has to be drawn again.
 */
export function rowVersion({
    item,
    now,
    onLocate,
    ...options
}: Omit<TransferRowProps, "run" | "onChooseFile">): string {
    // Finished and queued rows do not follow the clock, unless they count down.
    const followsClock = item.retryAt || transferStatus(item) === "running";
    return JSON.stringify([
        item,
        followsClock ? now : 0,
        transfers.isPending("retry", item.key),
        transfers.isPending("cancel", item.key),
        Boolean(onLocate),
        getTimezone(),
        options,
    ]);
}

/** Draws a row again only after a change, however often the list is updated. */
export function TransferRow(props: TransferRowProps) {
    const latest = useRef(props);
    useLayoutEffect(() => {
        latest.current = props;
    });
    const [actions] = useState(() => ({
        run: (task: Promise<unknown>) => latest.current.run(task),
        onChooseFile: (key: string) => latest.current.onChooseFile(key),
        onLocate: (item: Transfer) => latest.current.onLocate?.(item),
    }));
    return (
        <DrawnRow
            {...props}
            {...actions}
            onLocate={props.onLocate && actions.onLocate}
            version={rowVersion(props)}
        />
    );
}

const DrawnRow = memo(
    TransferRowContent,
    (before, after) =>
        before.item === after.item && before.version === after.version,
);

function TransferRowContent({
    item,
    now,
    showTimestamp = false,
    compactChild = false,
    deviceStage = false,
    groupLocation,
    onLocate,
    run,
    onChooseFile,
}: TransferRowProps & { version: string }) {
    const [reviewOpen, setReviewOpen] = useState(false);
    const [retryPassword, setRetryPassword] = useState<string | null>(null);
    const [retryNewPassword, setRetryNewPassword] = useState("");
    const [retryError, setRetryError] = useState("");
    const row = projectTransferRow(item, now, {
        deviceStage,
        groupLocation,
        hasOnLocate: Boolean(onLocate),
        child: compactChild,
    });
    useEffect(() => {
        if (row.canPromptForRetryPassword) return;
        setRetryPassword(null);
        setRetryNewPassword("");
        setRetryError("");
    }, [row.canPromptForRetryPassword]);
    const retrying = transfers.isPending("retry", item.key);
    const cancelling = transfers.isPending("cancel", item.key);
    const showsNumbers = row.received || row.finished || !row.checkingSource;
    const queued = row.status === "queued";
    const barLabel = item.phase + " for " + item.name;
    return (
        <article
            className={
                "transfer-item" + (compactChild ? " transfer-child" : "")
            }
            role="listitem"
            data-status={item.state}
            data-queued={queued || undefined}
            data-live-metrics={row.liveMetrics || undefined}
            onDoubleClick={(event) => {
                if (
                    row.canLocate &&
                    !(event.target as HTMLElement).closest("button,input,a")
                )
                    onLocate?.(item);
            }}
        >
            <TransferRowFrame
                icon={rowIcon(item, row.received, queued)}
                title={<TransferFilename name={item.name} />}
                percent={
                    row.showPercent && row.meter.fraction !== undefined
                        ? formatProgressPercent(row.meter.fraction)
                        : undefined
                }
                statusWraps={
                    item.state === "error" ||
                    Boolean(item.error) ||
                    (item.state === "cancelled" && Boolean(row.fileCounts))
                }
                status={
                    <RowStatus
                        item={item}
                        row={row}
                        onChooseFile={onChooseFile}
                        onReview={() => setReviewOpen(true)}
                    />
                }
                numbers={
                    showsNumbers && (
                        <>
                            {((item.kind !== "copy" &&
                                (row.received || row.finished || queued)) ||
                                (!row.waiting && row.meter.bytes)) && (
                                <span className="transfer-bytes">
                                    {row.received || row.finished || queued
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
                                (!queued || row.waitsToRetry) && (
                                    <TransferMetrics item={item} now={now} />
                                )}
                            {showTimestamp &&
                                row.finished &&
                                row.recordedAt !== undefined && (
                                    <TransferTime
                                        className="transfer-history-time"
                                        at={row.recordedAt}
                                    />
                                )}
                        </>
                    )
                }
                actions={
                    <>
                        {row.canLocate && (
                            <TransferAction
                                label={"Show " + item.name + " in folder"}
                                title="Show in Folder"
                                icon={<FolderOpen size={18} />}
                                onClick={() => onLocate?.(item)}
                            />
                        )}
                        {row.canRetry && (
                            <TransferAction
                                label={"Retry " + item.name}
                                text="Retry"
                                icon={<RotateCcw size={16} />}
                                pending={retrying}
                                onClick={() => {
                                    if (item.archivePasswordRequired) {
                                        setRetryError("");
                                        setRetryNewPassword("");
                                        setRetryPassword("");
                                    } else run(transfers.retry(item.key));
                                }}
                            />
                        )}
                        {row.canCancel && (
                            <TransferAction
                                label={"Cancel " + item.name}
                                icon={<X size={18} />}
                                pending={cancelling}
                                onClick={() => run(transfers.cancel(item.key))}
                            />
                        )}
                    </>
                }
                bar={
                    row.checkingSource ? (
                        <div
                            className="transfer-precheck-progress"
                            role="progressbar"
                            aria-label={barLabel}
                        >
                            <span />
                        </div>
                    ) : (
                        row.liveMetrics &&
                        !row.waiting && (
                            <progress
                                aria-label={barLabel}
                                max={1}
                                value={row.meter.fraction}
                            />
                        )
                    )
                }
            />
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
        </article>
    );
}

function rowIcon(item: Transfer, received: boolean, queued: boolean) {
    const workspace = workspaceKindOf(item);
    if (item.state === "completed" || received) return <Check size={19} />;
    if (item.state === "error" || botCleanupPending(item))
        return <AlertCircle size={19} />;
    if (item.state === "awaiting_file") return <Pause size={19} />;
    if (item.state === "cancelled") return <X size={19} />;
    if (queued) return <Clock3 size={19} />;
    if (stageKindOf(item) === "copy") return <Copy size={19} />;
    if (workspace === "archive") return <Archive size={19} />;
    if (workspace === "extract") return <FolderArchive size={19} />;
    return <Upload size={19} />;
}

/** What happens now and where the file goes, or what the owner has to do. */
function RowStatus({
    item,
    row,
    onChooseFile,
    onReview,
}: {
    item: Transfer;
    row: ReturnType<typeof projectTransferRow>;
    onChooseFile: (key: string) => void;
    onReview: () => void;
}) {
    const phase = stagePhaseOf(item);
    if (row.needsOriginal)
        return (
            <div className="transfer-recovery">
                <span className="transfer-recovery-message">
                    Choose the original file to resume
                </span>
                <button
                    type="button"
                    className="secondary-button transfer-recovery-button"
                    onClick={() => onChooseFile(item.key)}
                >
                    <FileUp size={16} aria-hidden="true" /> Choose File
                </button>
            </div>
        );
    const working = item.state === "verifying" || row.checkingSource;
    const showsError =
        (item.state !== "cancelled" || botCleanupPending(item)) &&
        phase !== "bot_intake_reviewed" &&
        Boolean(item.error);
    return (
        <>
            {row.phase && (
                <span
                    title={row.phase}
                    className={
                        "transfer-phase" +
                        (working && !row.received
                            ? " transfer-verification"
                            : "")
                    }
                    role={row.checkingSource ? "status" : undefined}
                >
                    {working && !row.received && <Spinner />}
                    {row.phase}
                </span>
            )}
            {row.fileCounts && (
                <span className="transfer-file-counts">{row.fileCounts}</span>
            )}
            {row.sourceWaiting && (
                <span className="transfer-source-wait">
                    {item.jobId
                        ? "The source is taking longer to respond. You can keep browsing."
                        : "Waiting for server confirmation. You can keep browsing."}
                </span>
            )}
            {row.webdavLabel && (
                <span className="transfer-source" title={row.webdavLabel}>
                    {row.webdavLabel}
                </span>
            )}
            {row.folder && (
                <span className="transfer-location" title={row.folder.title}>
                    {row.folder.label}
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
            {showsError && <span className="transfer-error">{item.error}</span>}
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
                    onClick={onReview}
                >
                    Review temporary copy
                </button>
            )}
        </>
    );
}

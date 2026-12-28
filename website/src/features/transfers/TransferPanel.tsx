import {
    useCallback,
    useEffect,
    useRef,
    useState,
    type ComponentProps,
    type ReactNode,
} from "react";
import {
    ChevronDown,
    ChevronRight,
    ChevronUp,
    Layers,
    Upload,
    WifiOff,
} from "lucide-react";
import { errorMessage } from "../../shared/api";
import { Modal, Spinner } from "../../shared/components";
import ErrorBoundary from "../../shared/ErrorBoundary";
import { BatchTransfer } from "./BatchTransfer";
import { deviceUploadMessage, needsDeviceUpload } from "./deviceUploadStatus";
import { isFolderPickerSupported } from "./folderPickerSupport";
import { batchCategory, summarizeBatches } from "./transferBatches";
import {
    CollapsedTransferSummary,
    TransferPanelProgress,
} from "./TransferPanelSummary";
import { isNonUpload, projectPanelGroups } from "./TransferProjection";
import { botCleanupPending } from "./transferTasks";
import {
    canCancelTransfer,
    isTransferActive,
    transfers,
    type Transfer,
} from "./transfers";
import "./TransferPanel.css";
import "./TransferRow.css";

const ROWS_PER_PAGE = 100;

/** A panel that cannot be drawn must not take the page, or its uploads, along. */
export default function TransferPanel(props: ComponentProps<typeof Panel>) {
    return (
        <ErrorBoundary
            fallback={(retry) => (
                <section
                    id="transfer-dialog"
                    className={
                        "transfer-center " +
                        (props.expandedPage ? "transfer-page" : "")
                    }
                    aria-label="Transfers"
                >
                    <div className="transfer-panel-failure">
                        <p role="alert">
                            Transfers could not be shown. Uploads from this page
                            continue.
                        </p>
                        <button
                            type="button"
                            className="secondary-button"
                            onClick={retry}
                        >
                            Try Again
                        </button>
                    </div>
                </section>
            )}
        >
            <Panel {...props} />
        </ErrorBoundary>
    );
}

function Panel({
    items,
    onError,
    expandedPage = false,
    onLocate,
    onOpenTransfers,
    pageContext = "files",
    collapsed: collapsedChoice,
    onCollapsedChange,
    finishedControls,
    finishedCount,
    onBrowseFiles,
    finishedEmpty,
}: {
    items: Transfer[];
    onError: (message: string) => void;
    expandedPage?: boolean;
    pageContext?: string;
    collapsed?: boolean;
    onCollapsedChange?: (collapsed: boolean) => void;
    onOpenTransfers?: () => void;
    onLocate?: (item: Transfer, folder?: boolean) => void;
    finishedControls?: ReactNode;
    finishedCount?: number;
    onBrowseFiles?: () => void;
    finishedEmpty?: ReactNode;
}) {
    // The Transfers page is global; the floating receipt belongs to this browser.
    const visibleItems = expandedPage
        ? items
        : items.filter((item) => item.initiatedHere === true);
    const collapsed =
        collapsedChoice ??
        (pageContext !== "files" ||
            Boolean(window.history.state?.tgdriveReveal) ||
            window.matchMedia("(max-width: 720px)").matches);
    const [notice, setNotice] = useState<{
        batchId: string;
        text: string;
        remaining: number;
    } | null>(null);
    const [expandedBatches, setExpandedBatches] = useState<Set<string>>(
        new Set(),
    );
    const [rowLimits, setRowLimits] = useState<Record<string, number>>({});
    const [cancelKeys, setCancelKeys] = useState<string[] | null>(null);
    const input = useRef<HTMLInputElement>(null);
    const bulkInput = useRef<HTMLInputElement>(null);
    const folderInput = useRef<HTMLInputElement>(null);
    const resumeKey = useRef("");
    const resumeBatch = useRef("");
    const active = visibleItems.filter(isTransferActive).length;
    const unresolved =
        active > 0 ||
        visibleItems.some(
            (item) => item.state === "error" || botCleanupPending(item),
        );
    const [floatingVisible, setFloatingVisible] = useState(unresolved);
    const attachPanel = useCallback(
        (panel: HTMLElement | null) => {
            const main = panel?.parentElement;
            if (expandedPage || !panel || !main) return;

            const syncClearance = () => {
                main.style.setProperty(
                    "--transfer-overlay-clearance",
                    panel.offsetHeight + 16 + "px",
                );
            };
            syncClearance();
            const observer = new ResizeObserver(syncClearance);
            observer.observe(panel);
            return () => {
                observer.disconnect();
                main.style.removeProperty("--transfer-overlay-clearance");
            };
        },
        [expandedPage],
    );
    useEffect(() => {
        if (expandedPage) return;
        if (unresolved) {
            setFloatingVisible(true);
            return;
        }
        // A recent upload may show its completion briefly; fetched history stays quiet.
        const timer = setTimeout(() => setFloatingVisible(false), 5000);
        return () => clearTimeout(timer);
    }, [unresolved, expandedPage]);
    const [now, setNow] = useState(Date.now);
    useEffect(() => {
        if (!active) return;
        const timer = setInterval(() => setNow(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [active]);
    const batches = summarizeBatches(
        visibleItems,
        now,
        transfers.batchProgressSnapshot(),
    );
    useEffect(() => {
        if (!notice) return;
        const currentBatches = summarizeBatches(
            visibleItems,
            Date.now(),
            transfers.batchProgressSnapshot(),
        );
        const batch = currentBatches.find(
            (current) => current.id === notice.batchId,
        );
        const remaining = batch?.items.filter(
            (item) =>
                !item.jobId && ["awaiting_file", "error"].includes(item.state),
        ).length;
        if (!batch?.pending || remaining !== notice.remaining) setNotice(null);
    }, [visibleItems, notice]);
    const deviceUploadsPending =
        visibleItems.some(needsDeviceUpload) ||
        transfers.snapshot().some(needsDeviceUpload);
    const deviceMessage = deviceUploadMessage(
        visibleItems,
        deviceUploadsPending,
    );
    const groups = projectPanelGroups(
        batches,
        expandedPage,
        Boolean(finishedControls),
    );
    const cancellable = visibleItems.filter(canCancelTransfer);
    const cancellingAll = transfers.isPending("cancelAll");
    const cancelAll = cancellable.length > 0 && (
        <button
            type="button"
            className="text-button"
            disabled={cancellingAll}
            aria-busy={cancellingAll || undefined}
            onClick={() => setCancelKeys(cancellable.map((item) => item.key))}
        >
            {cancellingAll && <Spinner />}
            Cancel All
        </button>
    );
    const CategoryHeading = expandedPage ? "h2" : "h3";
    const listHidden = collapsed && !expandedPage;
    const limitOf = (group: string) => rowLimits[group] ?? ROWS_PER_PAGE;
    const cancelSelection = new Set(cancelKeys);
    const cancelCount = cancelKeys
        ? batches.filter((batch) =>
              batch.items.some(
                  (item) =>
                      canCancelTransfer(item) && cancelSelection.has(item.key),
              ),
          ).length
        : 0;
    const hasServerOperations = visibleItems.some(isNonUpload);
    const operation = hasServerOperations ? "transfer" : "upload";
    const running = batches.filter(
        (batch) => batchCategory(batch) === "running",
    ).length;
    const queued = batches.filter(
        (batch) => batchCategory(batch) === "queued",
    ).length;
    const heading = running
        ? running +
          (running === 1
              ? " " + operation + " in progress"
              : " " + operation + "s in progress")
        : queued
          ? queued +
            (queued === 1
                ? " " + operation + " waiting"
                : " " + operation + "s waiting")
          : batches.some(
                  (batch) => batch.failed || batch.awaiting || batch.cleanup,
              )
            ? hasServerOperations
                ? "Transfers Need Attention"
                : "Uploads Need Attention"
            : "Transfers";
    const folderPickerSupported = isFolderPickerSupported();
    const run = (task: Promise<unknown>) => {
        void task.catch((error) => onError(errorMessage(error)));
    };
    const reselect = async (files: File[]) => {
        const batchId = resumeBatch.current;
        const result = await transfers.resumeBatchFiles(batchId, files);
        setNotice({
            batchId,
            remaining: result.remaining,
            text:
                result.matched +
                (result.matched === 1 ? " file" : " files") +
                " added to the resume queue." +
                (result.skipped
                    ? " " +
                      result.skipped +
                      (result.skipped === 1 ? " file did" : " files did") +
                      " not need resuming."
                    : "") +
                (result.remaining
                    ? " " +
                      result.remaining +
                      " still need their original files."
                    : "") +
                (result.unmatched
                    ? " " +
                      result.unmatched +
                      " selected files did not match this upload."
                    : "") +
                (result.errors.length ? " " + result.errors[0] : ""),
        });
    };
    if (!expandedPage && !floatingVisible) return null;
    if (!visibleItems.length && !finishedControls)
        return expandedPage ? (
            <div className="empty-state">
                <Upload size={40} aria-hidden="true" />
                <h2>No Transfers Yet</h2>
                <p>
                    Start an upload or import in My Files to track its progress
                    here.
                </p>
                <button
                    type="button"
                    className="secondary-button"
                    onClick={onBrowseFiles}
                >
                    Open My Files
                </button>
            </div>
        ) : null;
    return (
        <section
            id="transfer-dialog"
            ref={attachPanel}
            className={
                "transfer-center " + (expandedPage ? "transfer-page" : "")
            }
            aria-label="Transfers"
        >
            {expandedPage && cancellable.length > 0 && (
                <p id="transfer-summary" className="sr-only">
                    {batches.length +
                        (batches.length === 1
                            ? " transfer shown"
                            : " transfers shown")}
                </p>
            )}
            {!expandedPage && (
                <header className="transfer-heading" data-compact={collapsed}>
                    {collapsed && (
                        <TransferPanelProgress batches={batches} now={now} />
                    )}
                    <h2 id="transfer-summary">
                        <button
                            id="transfer-toggle"
                            className="transfer-disclosure"
                            aria-controls="transfer-list"
                            aria-describedby={
                                collapsed ? undefined : "transfer-heading-copy"
                            }
                            aria-label={
                                collapsed
                                    ? "Show Transfer Details"
                                    : "Hide Transfer Details"
                            }
                            aria-expanded={!collapsed}
                            onClick={() => onCollapsedChange?.(!collapsed)}
                        >
                            {collapsed ? (
                                <CollapsedTransferSummary
                                    batches={batches}
                                    deviceMessage={deviceMessage}
                                />
                            ) : (
                                <span className="transfer-queue-title">
                                    <Layers size={16} aria-hidden="true" />
                                    <span id="transfer-heading-copy">
                                        {heading}
                                        {deviceMessage && (
                                            <small className="transfer-device-status">
                                                {deviceMessage}
                                            </small>
                                        )}
                                    </span>
                                </span>
                            )}
                            {collapsed ? (
                                <ChevronUp size={17} />
                            ) : (
                                <ChevronDown size={17} />
                            )}
                        </button>
                    </h2>
                </header>
            )}
            {transfers.connectionNotice && (
                <p className="transfer-connection-notice" role="status">
                    <WifiOff size={16} aria-hidden="true" />
                    {transfers.connectionNotice}
                </p>
            )}
            <div
                id="transfer-list"
                className="transfer-list"
                hidden={listHidden}
            >
                {(listHidden ? [] : groups).map((group, index) => (
                    <section
                        className="transfer-category"
                        data-category={group.key}
                        key={group.key}
                        aria-label={group.label}
                    >
                        <header className="transfer-category-heading">
                            <CategoryHeading
                                className="transfer-category-title"
                                hidden={
                                    !expandedPage &&
                                    (groups.length === 1 ||
                                        (index === 0 &&
                                            (group.key === "running" ||
                                                group.key === "queued")))
                                }
                            >
                                {group.label}
                                <span>
                                    {group.key === "finished"
                                        ? (finishedCount ?? group.count)
                                        : group.count}
                                </span>
                            </CategoryHeading>
                            {expandedPage && index === 0 && (
                                <>
                                    {deviceMessage &&
                                        group.key !== "finished" && (
                                            <span
                                                className="transfer-page-guidance"
                                                role="status"
                                            >
                                                {deviceMessage}
                                            </span>
                                        )}
                                    {cancelAll}
                                </>
                            )}
                        </header>
                        {group.key === "finished" && finishedControls}
                        {group.key === "finished" &&
                            !group.count &&
                            finishedEmpty}
                        <div role="list">
                            {group.batches
                                .slice(0, limitOf(group.key))
                                .map((batch) => (
                                    <BatchTransfer
                                        key={batch.id}
                                        batch={batch}
                                        resumeNotice={
                                            notice?.batchId === batch.id
                                                ? {
                                                      text: notice.text,
                                                      dismiss: () =>
                                                          setNotice(null),
                                                  }
                                                : undefined
                                        }
                                        deviceUploadsPending={
                                            deviceUploadsPending
                                        }
                                        expanded={expandedBatches.has(batch.id)}
                                        onToggleExpanded={() =>
                                            setExpandedBatches((previous) => {
                                                const next = new Set(
                                                    [...previous].filter((id) =>
                                                        batches.some(
                                                            (current) =>
                                                                current.id ===
                                                                id,
                                                        ),
                                                    ),
                                                );
                                                if (next.has(batch.id))
                                                    next.delete(batch.id);
                                                else next.add(batch.id);
                                                return next;
                                            })
                                        }
                                        onLocate={
                                            onLocate
                                                ? (item, folder) => {
                                                      onCollapsedChange?.(true);
                                                      onLocate(item, folder);
                                                  }
                                                : undefined
                                        }
                                        showTimestamp={expandedPage}
                                        now={now}
                                        run={run}
                                        onChooseFile={(key) => {
                                            setNotice(null);
                                            resumeKey.current = key;
                                            input.current?.click();
                                        }}
                                        onChooseBatch={() => {
                                            setNotice(null);
                                            resumeBatch.current = batch.id;
                                            if (batch.folder)
                                                folderInput.current?.click();
                                            else bulkInput.current?.click();
                                        }}
                                        folderPickerSupported={
                                            folderPickerSupported
                                        }
                                    />
                                ))}
                        </div>
                        {group.batches.length > limitOf(group.key) && (
                            <button
                                type="button"
                                className="text-button transfer-show-more"
                                onClick={() =>
                                    setRowLimits((limits) => ({
                                        ...limits,
                                        [group.key]:
                                            limitOf(group.key) + ROWS_PER_PAGE,
                                    }))
                                }
                            >
                                Show more (
                                {group.batches.length - limitOf(group.key)}{" "}
                                remaining)
                            </button>
                        )}
                    </section>
                ))}
            </div>
            {!expandedPage && !collapsed && (
                <div className="transfer-footer">
                    {onOpenTransfers && (
                        <button
                            className="text-button transfer-open-all"
                            onClick={onOpenTransfers}
                        >
                            All transfers{" "}
                            <ChevronRight size={14} aria-hidden="true" />
                        </button>
                    )}
                    {batches.some((batch) => !batch.pending) && (
                        <button
                            id="transfer-clear"
                            className="text-button"
                            onClick={() => transfers.clearFinished()}
                            title="Remove completed and cancelled transfers from this list"
                        >
                            Clear Finished
                        </button>
                    )}
                    {cancelAll}
                </div>
            )}
            {cancelKeys !== null && (
                <Modal
                    title={
                        hasServerOperations
                            ? "Cancel All Transfers?"
                            : "Cancel All Uploads?"
                    }
                    initialFocus="[data-keep-uploading]"
                    onClose={() => setCancelKeys(null)}
                >
                    <p>
                        Cancel {cancelCount} unfinished{" "}
                        {cancelCount === 1 ? operation : operation + "s"}? Files
                        already in your drive will be kept.
                    </p>
                    <div className="dialog-actions">
                        <button
                            className="secondary-button"
                            data-keep-uploading
                            onClick={() => setCancelKeys(null)}
                        >
                            {hasServerOperations
                                ? "Keep Running"
                                : "Keep Uploading"}
                        </button>
                        <button
                            className="danger-button"
                            disabled={!cancelCount}
                            onClick={() => {
                                const keys = cancelKeys;
                                setCancelKeys(null);
                                run(transfers.cancelAll(keys));
                            }}
                        >
                            {hasServerOperations
                                ? "Cancel Transfers"
                                : "Cancel Uploads"}
                        </button>
                    </div>
                </Modal>
            )}
            {transfers.recoveryWarning && (
                <p
                    className="transfer-help transfer-storage-warning"
                    role="status"
                >
                    {transfers.recoveryWarning}
                </p>
            )}
            <input
                ref={input}
                type="file"
                hidden
                aria-label="Choose Original File to Resume"
                onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) run(transfers.resume(resumeKey.current, file));
                    event.target.value = "";
                }}
            />
            <input
                ref={bulkInput}
                type="file"
                multiple
                hidden
                aria-label="Choose Original Files to Resume"
                onChange={(event) => {
                    const files = Array.from(event.target.files || []);
                    if (files.length) run(reselect(files));
                    event.target.value = "";
                }}
            />
            <input
                ref={(node) => {
                    folderInput.current = node;
                    node?.setAttribute("webkitdirectory", "");
                }}
                type="file"
                multiple
                hidden
                aria-label="Choose Original Folder to Resume"
                onChange={(event) => {
                    const files = Array.from(event.target.files || []);
                    if (files.length) run(reselect(files));
                    event.target.value = "";
                }}
            />
        </section>
    );
}

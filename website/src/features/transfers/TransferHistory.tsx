import {
    ChevronLeft,
    ChevronRight,
    History,
    Search,
    Trash2,
} from "lucide-react";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import type { RefreshNotice } from "../../shared/useManualRefresh";
import type { HistoryFilter } from "./transferHistory";
import TransferPanel from "./TransferPanel";
import type { Transfer } from "./transfers";
import { useTransferHistory } from "./useTransferHistory";
import "./TransferHistory.css";

const filters: { key: HistoryFilter; label: string }[] = [
    { key: "all", label: "All" },
    { key: "completed", label: "Successful" },
    { key: "error", label: "Failed" },
    { key: "cancelled", label: "Cancelled" },
];
export default function TransferHistory({
    active,
    items,
    onError,
    onLocate,
    onNotice,
    onClearSearch,
    onBrowseFiles,
    query = "",
}: {
    active: boolean;
    items: Transfer[];
    onLocate: (item: Transfer, folder?: boolean) => void;
    onError: (message: string) => void;
    onNotice?: RefreshNotice;
    onClearSearch: () => void;
    onBrowseFiles: () => void;
    query?: string;
}) {
    const history = useTransferHistory({ active, items, query, onNotice });
    if (!active) return null;
    const {
        filter,
        selectFilter,
        pageNumber,
        page,
        loading,
        error,
        staleError,
        confirmClear,
        setConfirmClear,
        clearing,
        clearingRef,
        clearError,
        setClearError,
        refreshing,
        visible,
        move,
        retry,
        clearHistory,
    } = history;
    const noHistory =
        !loading &&
        !error &&
        filter === "all" &&
        !query &&
        page?.total_tasks === 0;
    const controls = (
        <div className="transfer-history-toolbar">
            <div
                className="transfer-history-filters transfer-filters"
                role="group"
                aria-label="Filter Finished Transfers"
            >
                {filters.map((entry) => (
                    <button
                        type="button"
                        key={entry.key}
                        aria-pressed={filter === entry.key}
                        onClick={() => selectFilter(entry.key)}
                    >
                        {entry.label}
                    </button>
                ))}
            </div>
            <button
                type="button"
                className="secondary-button transfer-history-clear"
                disabled={clearing || refreshing}
                onClick={() => {
                    setClearError("");
                    setConfirmClear(true);
                }}
            >
                <Trash2 size={16} aria-hidden="true" /> Clear history
            </button>
        </div>
    );
    const EmptyIcon = query ? Search : History;
    const empty = loading ? (
        <div
            className="transfer-skeleton-list"
            role="status"
            aria-label="Loading finished transfers"
        >
            <span className="sr-only">Loading finished transfers…</span>
            {Array.from({ length: 4 }, (_, i) => (
                <div
                    key={i}
                    className="transfer-skeleton-row"
                    aria-hidden="true"
                >
                    <span className="transfer-skeleton-icon skeleton-block" />
                    <div className="transfer-skeleton-info">
                        <span
                            className="skeleton-line"
                            style={{ width: `${65 - (i % 3) * 12}%` }}
                        />
                        <span className="skeleton-line short" />
                    </div>
                    <span className="transfer-skeleton-badge skeleton-block" />
                </div>
            ))}
        </div>
    ) : !error ? (
        <div className="empty-state">
            <EmptyIcon aria-hidden="true" />
            <h2>
                {query
                    ? "No Matching Finished Transfers"
                    : filter === "all"
                      ? pageNumber === 1
                          ? "No Finished Transfers Yet"
                          : "No More Finished Transfers"
                      : "No " +
                        filters.find((entry) => entry.key === filter)!.label +
                        " Transfers"}
            </h2>
            <p>
                {query
                    ? "Try another name or clear the search."
                    : filter === "all"
                      ? "Successful, failed and cancelled transfers appear here."
                      : "Try another filter to see other finished transfers."}
            </p>
            {query && (
                <button
                    className="secondary-button"
                    type="button"
                    onClick={onClearSearch}
                >
                    Reset search
                </button>
            )}
        </div>
    ) : null;
    return (
        <section className="transfer-history" aria-label="Transfer History">
            <TransferPanel
                items={visible}
                onError={onError}
                onLocate={onLocate}
                expandedPage
                onBrowseFiles={onBrowseFiles}
                finishedCount={page?.total_tasks}
                finishedControls={
                    !noHistory && (
                        <>
                            {(page || filter !== "all" || query) && controls}
                            {error && (
                                <div className="page-load-error">
                                    <ErrorNotice message={error} />
                                    {staleError && (
                                        <p>
                                            Showing the last loaded history. It
                                            may be out of date.
                                        </p>
                                    )}
                                    <button
                                        className="secondary-button"
                                        disabled={loading || refreshing}
                                        aria-busy={refreshing}
                                        onClick={() => void retry()}
                                    >
                                        {refreshing && <Spinner />}
                                        {refreshing
                                            ? "Refreshing…"
                                            : "Try Again"}
                                    </button>
                                </div>
                            )}
                        </>
                    )
                }
                finishedEmpty={empty}
            />
            {page && page.total_pages > 1 && (
                <HistoryPagination
                    page={pageNumber}
                    totalPages={page.total_pages}
                    totalTasks={page.total_tasks}
                    loading={loading}
                    onPageChange={move}
                />
            )}
            {confirmClear && (
                <Modal
                    title="Clear transfer history?"
                    initialFocus="#keep-transfer-history"
                    onClose={() => {
                        if (!clearingRef.current) setConfirmClear(false);
                    }}
                >
                    <p>
                        Remove successful, failed and cancelled transfers from
                        all history pages, including entries for deleted files?
                        This applies to every filter and search result and
                        cannot be undone.
                    </p>
                    <p>
                        Your files, active uploads and transfers waiting for a
                        file will be kept. Folders with unfinished uploads keep
                        their history until the remaining uploads finish.
                    </p>
                    <ErrorNotice message={clearError} />
                    <div className="dialog-actions">
                        <button
                            id="keep-transfer-history"
                            type="button"
                            className="secondary-button"
                            disabled={clearing}
                            onClick={() => setConfirmClear(false)}
                        >
                            Keep history
                        </button>
                        <button
                            type="button"
                            className="danger-button"
                            disabled={clearing}
                            aria-busy={clearing}
                            onClick={() => void clearHistory()}
                        >
                            {clearing && <Spinner />}
                            {clearing ? "Clearing…" : "Clear history"}
                        </button>
                    </div>
                </Modal>
            )}
        </section>
    );
}

function numberedPages(page: number, total: number): (number | "gap")[] {
    if (total <= 7)
        return Array.from({ length: total }, (_, index) => index + 1);
    const start = page <= 3 ? 2 : Math.max(2, Math.min(page - 1, total - 4));
    const end =
        page >= total - 2
            ? total - 1
            : Math.min(total - 1, Math.max(page + 1, 5));
    const pages: (number | "gap")[] = [1];
    if (start > 2) pages.push("gap");
    for (let number = start; number <= end; number++) pages.push(number);
    if (end < total - 1) pages.push("gap");
    pages.push(total);
    return pages;
}

export function HistoryPagination({
    page,
    totalPages,
    totalTasks,
    loading,
    onPageChange,
}: {
    page: number;
    totalPages: number;
    totalTasks: number;
    loading: boolean;
    onPageChange: (page: number) => void;
}) {
    const taskCount = totalTasks === 1 ? "1 task" : totalTasks + " tasks";
    if (totalPages <= 1) return null;
    return (
        <nav
            className="transfer-history-pagination"
            aria-label="Finished transfer pages"
            aria-busy={loading}
        >
            <span role="status" aria-live="polite" aria-atomic="true">
                Page {page} of {totalPages} · {taskCount}
                {loading ? " · Loading…" : ""}
            </span>
            <div className="transfer-history-page-controls">
                <button
                    type="button"
                    className="secondary-button"
                    aria-label="Previous page of finished transfers"
                    title="Previous page"
                    disabled={loading || page <= 1}
                    onClick={() => onPageChange(page - 1)}
                >
                    <ChevronLeft size={16} aria-hidden="true" />
                </button>
                <div className="transfer-history-page-numbers">
                    {numberedPages(page, totalPages).map((number, index) =>
                        number === "gap" ? (
                            <span key={"gap-" + index} aria-hidden="true">
                                …
                            </span>
                        ) : (
                            <button
                                type="button"
                                key={number}
                                className="secondary-button"
                                aria-label={
                                    "Page " + number + " of finished transfers"
                                }
                                aria-current={
                                    number === page ? "page" : undefined
                                }
                                disabled={loading}
                                onClick={() => onPageChange(number)}
                            >
                                {number}
                            </button>
                        ),
                    )}
                </div>
                <button
                    type="button"
                    className="secondary-button"
                    aria-label="Next page of finished transfers"
                    title="Next page"
                    disabled={loading || page >= totalPages}
                    onClick={() => onPageChange(page + 1)}
                >
                    <ChevronRight size={16} aria-hidden="true" />
                </button>
            </div>
        </nav>
    );
}

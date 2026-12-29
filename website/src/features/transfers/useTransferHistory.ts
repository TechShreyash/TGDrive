import {
    useCallback,
    useEffect,
    useLayoutEffect,
    useRef,
    useState,
} from "react";
import { errorMessage } from "../../shared/api";
import type { Job, TransferTaskHistoryPage } from "../../shared/types";
import {
    useManualRefresh,
    type RefreshNotice,
} from "../../shared/useManualRefresh";
import { usePolledResource } from "../../shared/usePolledResource";
import {
    hasNewWaitingUpload,
    liveHistoryRows,
    loadTaskHistoryPage,
    matchHistoryTasks,
    visibleHistory,
    waitingUploadKeys,
    type HistoryFilter,
} from "./transferHistory";
import { transferRecordId } from "./transferTasks";
import { transfers, type Transfer } from "./transfers";

export function useTransferHistory({
    active,
    items,
    query,
    onNotice,
}: {
    active: boolean;
    items: Transfer[];
    query: string;
    onNotice?: RefreshNotice;
}) {
    const [filter, setFilter] = useState<HistoryFilter>("all");
    const [pageNumber, setPageNumber] = useState(1);
    const [jobs, setJobs] = useState<Job[]>([]);
    const [localItems, setLocalItems] = useState<Transfer[]>([]);
    const [page, setPage] = useState<TransferTaskHistoryPage | null>(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState("");
    const [confirmClear, setConfirmClear] = useState(false);
    const [clearing, setClearing] = useState(false);
    const [clearError, setClearError] = useState("");
    const [historyVersion, setHistoryVersion] = useState(0);
    const clearingRef = useRef(false);
    const generation = useRef(0);
    const currentItems = useRef(items);
    useEffect(() => {
        currentItems.current = items;
    }, [items]);
    // An upload can stop while the history loads, such as when the tab with its
    // file closes, and the browser can return saved uploads late. No page has
    // those yet, so the history loads again.
    const requestedWaiting = useRef<Set<string> | null>(null);
    useEffect(() => {
        const requested = requestedWaiting.current;
        if (active && requested && hasNewWaitingUpload(items, requested))
            setHistoryVersion((version) => version + 1);
    }, [active, items, page]);
    const manual = useManualRefresh(onNotice);
    const context = JSON.stringify([filter, pageNumber, query]);
    const loadedContext = useRef<string | null>(null);
    const previousQuery = useRef(query);
    const manualContext = useRef<string | null>(null);

    const load = useCallback(
        async (signal: AbortSignal, explicit = false) => {
            if (clearingRef.current) return false;
            const version = ++generation.current;
            let redirected = false;
            requestedWaiting.current = waitingUploadKeys(currentItems.current);
            try {
                const response = await loadTaskHistoryPage(
                    currentItems.current,
                    filter,
                    pageNumber,
                    signal,
                    query,
                    (rows) => {
                        if (!signal.aborted && generation.current === version)
                            setLocalItems(rows);
                    },
                );
                if (signal.aborted || generation.current !== version)
                    return false;
                if (response.page !== pageNumber) {
                    redirected = true;
                    setJobs([]);
                    setLocalItems([]);
                    setPage(response);
                    setLoading(true);
                    setPageNumber(response.page);
                    return true;
                }
                transfers.observeHistoryJobs(response.jobs);
                setJobs(response.jobs);
                setLocalItems(response.localItems);
                setPage(response);
                loadedContext.current = context;
                setError("");
                return true;
            } catch (cause) {
                if (signal.aborted || generation.current !== version)
                    return false;
                // Keep the requested page and its pager so Try Again reloads it
                // and page 1 still reaches uploads saved in this browser.
                if (loadedContext.current !== context) setJobs([]);
                setError(errorMessage(cause));
                if (explicit) throw cause;
                return false;
            } finally {
                if (
                    !redirected &&
                    !signal.aborted &&
                    generation.current === version
                )
                    setLoading(false);
            }
        },
        [filter, pageNumber, query, context],
    );

    const move = useCallback(
        (next: number, resetTotals = false) => {
            if (next === pageNumber && !resetTotals) return;
            generation.current++;
            loadedContext.current = null;
            setLoading(true);
            setError("");
            setJobs([]);
            setLocalItems([]);
            if (resetTotals) setPage(null);
            setPageNumber(next);
        },
        [pageNumber],
    );

    useLayoutEffect(() => {
        if (previousQuery.current === query) return;
        previousQuery.current = query;
        move(1, true);
    }, [query, move]);

    const pollHistory = useCallback(
        (signal: AbortSignal) =>
            manualContext.current === context
                ? Promise.resolve(true)
                : load(signal),
        [context, load],
    );
    usePolledResource(pollHistory, 10000, active, historyVersion);

    const clearHistory = async () => {
        if (clearingRef.current) return;
        clearingRef.current = true;
        setClearing(true);
        setClearError("");
        generation.current++;
        try {
            await transfers.clearHistory();
            generation.current++;
            setJobs([]);
            setLocalItems([]);
            setPage(null);
            loadedContext.current = null;
            setPageNumber(1);
            setLoading(true);
            setError("");
            setFilter("all");
            setConfirmClear(false);
            onNotice?.("Transfer history cleared.");
        } catch (cause) {
            setClearError(errorMessage(cause));
        } finally {
            clearingRef.current = false;
            setClearing(false);
            setHistoryVersion((version) => version + 1);
        }
    };

    const retry = () =>
        manual.run(async (signal) => {
            manualContext.current = context;
            setLoading(true);
            try {
                return await load(signal, true);
            } finally {
                if (manualContext.current === context)
                    manualContext.current = null;
            }
        }, "Transfer history refreshed.");

    const selectFilter = (next: HistoryFilter) => {
        if (next === filter) return;
        move(1, true);
        setFilter(next);
    };

    const latest = new Map(items.map((item) => [item.key, item]));
    const pageItems = new Map(
        localItems.map((item) => [item.key, latest.get(item.key) || item]),
    );
    const shownJobs = jobs.filter((job) => !transfers.isSuperseded(job));
    const visibleJobIds = new Set(shownJobs.map((job) => job.id));
    for (const item of items) {
        if (visibleJobIds.has(transferRecordId(item)))
            pageItems.set(item.key, item);
    }
    for (const item of matchHistoryTasks(liveHistoryRows(items), query))
        pageItems.set(item.key, item);
    const visible = visibleHistory(
        shownJobs,
        [...pageItems.values()],
        filter,
        true,
        true,
    );

    const closeConfirmClear = useCallback(() => {
        if (!clearingRef.current) setConfirmClear(false);
    }, []);

    return {
        filter,
        selectFilter,
        pageNumber,
        page,
        loading,
        error,
        staleError: loadedContext.current === context,
        confirmClear,
        setConfirmClear,
        closeConfirmClear,
        clearing,
        clearError,
        setClearError,
        refreshing: manual.refreshing,
        visible,
        move,
        retry,
        clearHistory,
    };
}

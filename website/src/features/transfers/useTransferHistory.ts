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
    liveHistoryRows,
    loadTaskHistoryPage,
    matchHistoryTasks,
    visibleHistory,
    type HistoryFilter,
} from "./transferHistory";
import { needsDeviceUpload } from "./deviceUploadStatus";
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
    // An upload that stops, such as when the tab with its file closes, stays on
    // the page. The next load puts it in its place in the history.
    const live = liveHistoryRows(items);
    const liveKeys = useRef(new Set<string>());
    const waitingKeys = useRef<Set<string> | null>(null);
    useEffect(() => {
        const before = liveKeys.current;
        const now = new Set(live.map((item) => item.key));
        liveKeys.current = now;
        const waiting = items.filter(
            (item) => !now.has(item.key) && needsDeviceUpload(item),
        );
        const known = waitingKeys.current;
        waitingKeys.current = new Set(waiting.map((item) => item.key));
        // The browser can return saved uploads after the history was requested.
        if (
            known &&
            waiting.some(({ key }) => !known.has(key) && !before.has(key))
        )
            setHistoryVersion((version) => version + 1);
        const stopped = waiting.filter((item) => before.has(item.key));
        if (!stopped.length || pageNumber !== 1) return;
        const keys = new Set(stopped.map((item) => item.key));
        setLocalItems((rows) => [
            ...rows.filter((row) => !keys.has(row.key)),
            ...matchHistoryTasks(stopped, query),
        ]);
        // oxlint-disable-next-line react-hooks/exhaustive-deps -- `live` follows from `items`
    }, [items, pageNumber, query]);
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
    for (const item of matchHistoryTasks(live, query))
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

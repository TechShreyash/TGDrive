import { useCallback, useMemo, useRef, useState } from "react";
import {
    api,
    ApiError,
    errorMessage,
    type MarkedCounts,
    type MarkedQuery,
    type MarkedView,
} from "../../shared/api";
import type { DriveItem } from "../../shared/types";
import { reconcileDriveItems } from "./listingUpdates";

interface MarkedPages {
    key: string;
    pages: DriveItem[][];
    page: number;
    cursor: string | null;
    counts: MarkedCounts | null;
    pending: "next" | "refresh" | null;
    retryRefresh: boolean;
    error: string;
}

interface Source {
    key: string;
    view: MarkedView;
    options: MarkedQuery;
    parent: AbortSignal;
    signal: AbortSignal;
    controller: AbortController;
    refreshing: boolean;
    recovering: boolean;
    forward: AbortController | null;
}

const empty: MarkedPages = {
    key: "",
    pages: [],
    page: 0,
    cursor: null,
    counts: null,
    pending: null,
    retryRefresh: false,
    error: "",
};

export function useMarkedListing() {
    const [state, setState] = useState<MarkedPages>(empty);
    const displayed = useRef(state);
    displayed.current = state;
    const [selectionReset, setSelectionReset] = useState(0);
    const source = useRef<Source | null>(null);
    const clearSelection = useCallback(
        () => setSelectionReset((value) => value + 1),
        [],
    );

    const load = useCallback(
        async (
            key: string,
            view: MarkedView,
            options: MarkedQuery,
            parent: AbortSignal,
            background: boolean,
            recover = false,
            restorePage = 0,
            focusId = "",
        ): Promise<boolean> => {
            const previousSource = source.current;
            const recovering =
                recover ||
                (previousSource?.key === key &&
                    !previousSource.signal.aborted &&
                    previousSource.recovering);
            // A continuation validates the catalog before loading more rows. Keep the
            // pages already visited in place on an ordinary background notification.
            if (
                background &&
                displayed.current.key === key &&
                (displayed.current.pages.length > 1 ||
                    displayed.current.pending === "refresh" ||
                    (previousSource?.key === key &&
                        !previousSource.signal.aborted &&
                        previousSource.forward) ||
                    recovering)
            )
                return true;

            source.current?.controller.abort();
            const controller = new AbortController();
            const signal = AbortSignal.any([parent, controller.signal]);
            const current: Source = {
                key,
                view,
                options,
                parent,
                controller,
                signal,
                refreshing: true,
                recovering,
                forward: null,
            };
            source.current = current;
            setState((previous) => ({
                ...previous,
                pending: "refresh",
                retryRefresh: recovering,
                error: "",
            }));
            try {
                const first = await api.markedPage(view, options, signal);
                if (signal.aborted) return false;
                const restored = [first.items];
                let focused =
                    focusId && first.items.some(({ id }) => id === focusId)
                        ? 0
                        : -1;
                let cursor = first.next_cursor;
                // Replay the saved cursor chain. If the row moved past its
                // former page, check one adjoining page without scanning the list.
                while (
                    cursor &&
                    (restored.length <= restorePage ||
                        (focusId &&
                            focused < 0 &&
                            restored.length === restorePage + 1))
                ) {
                    try {
                        const result = await api.markedPage(
                            view,
                            { ...options, cursor },
                            signal,
                        );
                        if (!result.items.length) {
                            cursor = null;
                            break;
                        }
                        if (
                            focused < 0 &&
                            focusId &&
                            result.items.some(({ id }) => id === focusId)
                        )
                            focused = restored.length;
                        restored.push(result.items);
                        cursor = result.next_cursor;
                    } catch (error) {
                        if (signal.aborted) return false;
                        if (
                            error instanceof ApiError &&
                            error.code === "MARKED_CURSOR_STALE"
                        ) {
                            if (recover) {
                                restored.length = 1;
                                focused =
                                    focusId &&
                                    first.items.some(({ id }) => id === focusId)
                                        ? 0
                                        : -1;
                                cursor = first.next_cursor;
                                break;
                            }
                            return await load(
                                key,
                                view,
                                options,
                                parent,
                                false,
                                true,
                                restorePage,
                                focusId,
                            );
                        }
                        // The saved page remains usable if only the optional
                        // adjoining page failed to load.
                        if (restored.length > restorePage) break;
                        throw error;
                    }
                }
                if (signal.aborted) return false;
                setState((previous) => ({
                    ...empty,
                    key,
                    pages: restored.map((rows, index) =>
                        reconcileDriveItems(previous.pages[index] ?? [], rows),
                    ),
                    page:
                        focused < 0
                            ? Math.min(restorePage, restored.length - 1)
                            : focused,
                    cursor,
                }));
                current.recovering = false;
                if (recovering) clearSelection();

                let retryTimer: number | undefined;
                signal.addEventListener(
                    "abort",
                    () => window.clearTimeout(retryTimer),
                    { once: true },
                );
                const loadCounts = async () => {
                    try {
                        const counts = await api.markedCounts(
                            view,
                            { ...options, revision: first.revision },
                            signal,
                        );
                        if (!signal.aborted)
                            setState((previous) => ({ ...previous, counts }));
                    } catch (error) {
                        if (
                            !signal.aborted &&
                            (!(error instanceof ApiError) ||
                                !error.status ||
                                error.status === 408 ||
                                error.status === 429 ||
                                error.status >= 500)
                        ) {
                            const retryAfter =
                                error instanceof ApiError
                                    ? error.retryAfter
                                    : 0;
                            retryTimer = window.setTimeout(
                                loadCounts,
                                Math.max(3000, retryAfter * 1000),
                            );
                        }
                    }
                };
                void loadCounts();
                return true;
            } catch (error) {
                if (recovering && !signal.aborted)
                    setState((previous) => ({
                        ...previous,
                        error: errorMessage(error),
                    }));
                throw error;
            } finally {
                current.refreshing = false;
                if (!signal.aborted)
                    setState((previous) =>
                        previous.pending === "refresh"
                            ? { ...previous, pending: null }
                            : previous,
                    );
            }
        },
        [clearSelection],
    );

    const restoreVisitedPage = useCallback(
        (key: string, page: number, focusId: string) => {
            const current = source.current;
            const previous = displayed.current;
            if (
                current?.key !== key ||
                current.signal.aborted ||
                current.refreshing ||
                previous.key !== key
            )
                return;
            const focused = focusId
                ? previous.pages.findIndex((rows) =>
                      rows.some(({ id }) => id === focusId),
                  )
                : -1;
            if (
                focusId &&
                focused < 0 &&
                previous.cursor &&
                previous.pages.length <= page + 1
            ) {
                void load(
                    current.key,
                    current.view,
                    current.options,
                    current.parent,
                    false,
                    false,
                    page,
                    focusId,
                ).catch(() => false);
                return;
            }
            const wanted = focused >= 0 ? focused : page;
            if (wanted >= previous.pages.length || wanted === previous.page)
                return;
            current.forward?.abort();
            current.forward = null;
            setState((prior) => ({ ...prior, page: wanted, pending: null }));
        },
        [load],
    );

    const refreshStalePage = (current: Source) =>
        load(
            current.key,
            current.view,
            current.options,
            current.parent,
            false,
            true,
        ).catch(() => false);

    const next = async () => {
        const current = source.current;
        if (
            !current ||
            current.signal.aborted ||
            current.refreshing ||
            current.forward
        )
            return;
        if (state.retryRefresh) {
            await refreshStalePage(current);
            return;
        }
        if (state.page + 1 < state.pages.length) {
            setState((previous) => ({
                ...previous,
                page: Math.min(previous.page + 1, previous.pages.length - 1),
                error: "",
            }));
            return;
        }
        if (!state.cursor) return;

        const forward = new AbortController();
        const signal = AbortSignal.any([current.signal, forward.signal]);
        current.forward = forward;
        setState((previous) => ({ ...previous, pending: "next", error: "" }));
        try {
            const result = await api.markedPage(
                current.view,
                {
                    ...current.options,
                    cursor: state.cursor,
                },
                signal,
            );
            if (signal.aborted) return;
            setState((previous) => ({
                ...previous,
                pages: result.items.length
                    ? [...previous.pages, result.items]
                    : previous.pages,
                page: result.items.length ? previous.page + 1 : previous.page,
                cursor: result.next_cursor,
                pending: null,
            }));
        } catch (error) {
            if (signal.aborted) return;
            if (
                error instanceof ApiError &&
                error.code === "MARKED_CURSOR_STALE"
            ) {
                await refreshStalePage(current);
            } else {
                setState((previous) => ({
                    ...previous,
                    error: errorMessage(error),
                    pending: null,
                }));
            }
        } finally {
            if (current.forward === forward) current.forward = null;
        }
    };

    const previous = () => {
        const current = source.current;
        if (current?.refreshing || !state.page) return;
        current?.forward?.abort();
        if (current) current.forward = null;
        setState((prior) => ({
            ...prior,
            page: Math.max(0, prior.page - 1),
            pending: null,
            error: "",
        }));
    };

    const drop = useCallback((matches: (item: DriveItem) => boolean) => {
        source.current?.controller.abort();
        setState((prior) => ({
            ...prior,
            pages: prior.pages.map((page) =>
                page.filter((item) => !matches(item)),
            ),
            counts: null,
            pending: "refresh",
        }));
    }, []);

    const rows = useMemo(() => state.pages.flat(), [state.pages]);
    return {
        ...state,
        rows,
        load,
        restoreVisitedPage,
        next,
        previous,
        drop,
        clearSelection,
        selectionReset,
    };
}

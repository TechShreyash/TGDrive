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
        ) => {
            // A continuation validates the catalog before loading more rows. Keep the
            // pages already visited in place on an ordinary background notification.
            if (
                background &&
                displayed.current.key === key &&
                (displayed.current.pages.length > 1 ||
                    displayed.current.pending === "refresh" ||
                    displayed.current.retryRefresh)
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
                forward: null,
            };
            source.current = current;
            setState((previous) => ({
                ...previous,
                pending: "refresh",
                retryRefresh: recover,
                error: "",
            }));
            try {
                const first = await api.markedPage(view, options, signal);
                if (signal.aborted) return false;
                setState((previous) => ({
                    ...empty,
                    key,
                    pages: [
                        reconcileDriveItems(
                            previous.pages[0] ?? [],
                            first.items,
                        ),
                    ],
                    cursor: first.next_cursor,
                }));
                if (recover) clearSelection();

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
                            options,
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

    const refreshStalePage = async (current: Source) => {
        const request = load(
            current.key,
            current.view,
            current.options,
            current.parent,
            false,
            true,
        );
        const replacement = source.current;
        try {
            await request;
        } catch (error) {
            if (replacement && !replacement.signal.aborted)
                setState((previous) => ({
                    ...previous,
                    error: errorMessage(error),
                }));
        }
    };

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
        next,
        previous,
        drop,
        clearSelection,
        selectionReset,
    };
}

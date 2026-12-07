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
    pages: DriveItem[][];
    page: number;
    cursor: string | null;
    counts: MarkedCounts | null;
    pending: boolean;
    error: string;
}
const empty: MarkedPages = {
    pages: [],
    page: 0,
    cursor: null,
    counts: null,
    pending: false,
    error: "",
};

export function useMarkedListing() {
    const [state, setState] = useState<MarkedPages>(empty);
    const displayed = useRef(state);
    displayed.current = state;
    const [selectionReset, setSelectionReset] = useState(0);
    const source = useRef<{
        fetch: (cursor?: string) => ReturnType<typeof api.markedPage>;
        cancel: () => void;
        signal: AbortSignal;
        pending: boolean;
    } | null>(null);

    const load = useCallback(
        async (
            view: MarkedView,
            options: MarkedQuery,
            parent: AbortSignal,
            preservePage: boolean,
        ) => {
            source.current?.cancel();
            const controller = new AbortController();
            const signal = AbortSignal.any([parent, controller.signal]);
            const current = {
                fetch: (cursor?: string) =>
                    api.markedPage(view, { ...options, cursor }, signal),
                cancel: () => controller.abort(),
                signal,
                pending: true,
            };
            source.current = current;
            setState((previous) => ({ ...previous, pending: true, error: "" }));
            try {
                const depth = preservePage ? displayed.current.pages.length : 1;
                const first = await current.fetch();
                const pages = [first.items];
                let cursor = first.next_cursor;
                // A background refresh replaces only pages the owner already opened.
                while (!signal.aborted && cursor && pages.length < depth) {
                    const next = await current.fetch(cursor);
                    if (next.items.length) pages.push(next.items);
                    cursor = next.next_cursor;
                }
                if (signal.aborted) return false;
                setState((previous) => ({
                    ...empty,
                    page: preservePage
                        ? Math.min(previous.page, pages.length - 1)
                        : 0,
                    pages: pages.map((rows, index) =>
                        reconcileDriveItems(previous.pages[index] ?? [], rows),
                    ),
                    cursor,
                }));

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
                        )
                            retryTimer = window.setTimeout(loadCounts, 3000);
                    }
                };
                void loadCounts();
                return true;
            } finally {
                current.pending = false;
                if (!signal.aborted)
                    setState((previous) =>
                        previous.pending
                            ? { ...previous, pending: false }
                            : previous,
                    );
            }
        },
        [],
    );

    const next = async () => {
        const current = source.current;
        if (!current || current.signal.aborted || current.pending) return;
        if (state.page + 1 < state.pages.length) {
            setState((previous) => ({
                ...previous,
                page: Math.min(previous.page + 1, previous.pages.length - 1),
                error: "",
            }));
            return;
        }
        if (!state.cursor) return;

        current.pending = true;
        setState((previous) => ({ ...previous, pending: true, error: "" }));
        try {
            const result = await current.fetch(state.cursor);
            if (current.signal.aborted) return;
            setState((previous) => ({
                ...previous,
                pages: result.items.length
                    ? [...previous.pages, result.items]
                    : previous.pages,
                page: result.items.length ? previous.page + 1 : previous.page,
                cursor: result.next_cursor,
                pending: false,
            }));
        } catch (error) {
            if (!current.signal.aborted)
                setState((previous) => ({
                    ...previous,
                    error: errorMessage(error),
                    pending: false,
                }));
        } finally {
            current.pending = false;
        }
    };

    const previous = () => {
        setState((prior) =>
            prior.pending || !prior.page
                ? prior
                : {
                      ...prior,
                      page: prior.page - 1,
                      error: "",
                  },
        );
    };

    const drop = useCallback((matches: (item: DriveItem) => boolean) => {
        source.current?.cancel();
        setState((prior) => ({
            ...prior,
            pages: prior.pages.map((page) =>
                page.filter((item) => !matches(item)),
            ),
            counts: null,
            pending: true,
        }));
    }, []);

    const clearSelection = useCallback(
        () => setSelectionReset((value) => value + 1),
        [],
    );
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

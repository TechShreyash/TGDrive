import {
    ApiError,
    errorMessage,
    type MarkedCounts,
    type MarkedQuery,
    type MarkedView,
} from "../../shared/api";
import type { DriveItem, NodePage } from "../../shared/types";
import { reconcileDriveItems } from "./listingUpdates";

export interface MarkedListingState {
    key: string;
    pages: DriveItem[][];
    rows: DriveItem[];
    page: number;
    cursor: string | null;
    counts: MarkedCounts | null;
    pending: "next" | "refresh" | null;
    retryRefresh: boolean;
    error: string;
}

export const EMPTY_MARKED_STATE: MarkedListingState = {
    key: "",
    pages: [],
    rows: [],
    page: 0,
    cursor: null,
    counts: null,
    pending: null,
    retryRefresh: false,
    error: "",
};

/** A remembered listing on its restored page, waiting for its refresh. */
export function resumeMarkedState(
    state: MarkedListingState,
    page: number,
    focusId: string,
): MarkedListingState {
    const focused = focusId
        ? state.pages.findIndex((rows) => rows.some(({ id }) => id === focusId))
        : -1;
    return {
        ...state,
        page: Math.max(
            0,
            focused < 0 ? Math.min(page, state.pages.length - 1) : focused,
        ),
        pending: "refresh",
        retryRefresh: false,
        error: "",
    };
}

export interface MarkedListingTransport {
    markedPage: (
        view: MarkedView,
        query: MarkedQuery & { cursor?: string },
        signal?: AbortSignal,
    ) => Promise<
        Pick<NodePage, "items" | "next_cursor"> & { revision: number }
    >;
    markedCounts: (
        view: MarkedView,
        query: Pick<MarkedQuery, "q" | "type"> & { revision: number },
        signal?: AbortSignal,
    ) => Promise<MarkedCounts>;
}

interface MarkedSource {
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

/**
 * Server-sorted cursor pagination and exact-count loader for Starred and Trash.
 * Owned internally by `DriveListing` so mutation tracking never leaks into UI components.
 */
export function createMarkedListing(
    transport: MarkedListingTransport,
    options: {
        getState: () => MarkedListingState;
        setState: (
            updater: (current: MarkedListingState) => MarkedListingState,
        ) => void;
        onClearSelection: () => void;
    },
) {
    let source: MarkedSource | null = null;

    const load = async (
        key: string,
        view: MarkedView,
        query: MarkedQuery,
        parent: AbortSignal,
        background: boolean,
        recover = false,
        restorePage = 0,
        focusId = "",
    ): Promise<boolean> => {
        const previousSource = source;
        const recovering =
            recover ||
            (previousSource?.key === key &&
                !previousSource.signal.aborted &&
                previousSource.recovering);
        const state = options.getState();
        // A continuation validates the catalog before loading more rows. Keep the
        // pages already visited in place on an ordinary background notification.
        if (
            background &&
            state.key === key &&
            (state.pages.length > 1 ||
                state.pending === "refresh" ||
                (previousSource?.key === key &&
                    !previousSource.signal.aborted &&
                    previousSource.forward) ||
                recovering)
        )
            return true;

        source?.controller.abort();
        const controller = new AbortController();
        const signal = AbortSignal.any([parent, controller.signal]);
        const current: MarkedSource = {
            key,
            view,
            options: query,
            parent,
            controller,
            signal,
            refreshing: true,
            recovering,
            forward: null,
        };
        source = current;
        options.setState((previous) => ({
            ...previous,
            pending: "refresh",
            retryRefresh: recovering,
            error: "",
        }));
        try {
            const first = await transport.markedPage(view, query, signal);
            if (signal.aborted) return false;
            const restored = [first.items];
            let focused =
                focusId && first.items.some(({ id }) => id === focusId)
                    ? 0
                    : -1;
            let cursor = first.next_cursor;
            while (
                cursor &&
                (restored.length <= restorePage ||
                    (focusId &&
                        focused < 0 &&
                        restored.length === restorePage + 1))
            ) {
                try {
                    const result = await transport.markedPage(
                        view,
                        { ...query, cursor },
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
                            query,
                            parent,
                            false,
                            true,
                            restorePage,
                            focusId,
                        );
                    }
                    if (restored.length > restorePage) break;
                    throw error;
                }
            }
            if (signal.aborted) return false;
            options.setState((previous) => ({
                ...EMPTY_MARKED_STATE,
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
            if (recovering) options.onClearSelection();

            let countsTimer: ReturnType<typeof setTimeout> | undefined;
            signal.addEventListener(
                "abort",
                () => {
                    if (countsTimer !== undefined) clearTimeout(countsTimer);
                },
                { once: true },
            );
            const loadCounts = async () => {
                try {
                    const counts = await transport.markedCounts(
                        view,
                        {
                            q: query.q,
                            type: query.type,
                            revision: first.revision,
                        },
                        signal,
                    );
                    if (!signal.aborted)
                        options.setState((previous) => ({
                            ...previous,
                            counts,
                        }));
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
                            error instanceof ApiError ? error.retryAfter : 0;
                        countsTimer = setTimeout(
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
                options.setState((previous) => ({
                    ...previous,
                    error: errorMessage(error),
                }));
            throw error;
        } finally {
            current.refreshing = false;
            if (!signal.aborted)
                options.setState((previous) =>
                    previous.pending === "refresh"
                        ? { ...previous, pending: null }
                        : previous,
                );
        }
    };

    const refreshStalePage = (current: MarkedSource) =>
        load(
            current.key,
            current.view,
            current.options,
            current.parent,
            false,
            true,
        ).catch(() => false);

    const restoreVisitedPage = (key: string, page: number, focusId: string) => {
        const current = source;
        const previous = options.getState();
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
        if (wanted >= previous.pages.length || wanted === previous.page) return;
        current.forward?.abort();
        current.forward = null;
        options.setState((prior) => ({
            ...prior,
            page: wanted,
            pending: null,
        }));
    };

    const next = async () => {
        const current = source;
        const state = options.getState();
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
            options.setState((previous) => ({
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
        options.setState((previous) => ({
            ...previous,
            pending: "next",
            error: "",
        }));
        try {
            const result = await transport.markedPage(
                current.view,
                { ...current.options, cursor: state.cursor },
                signal,
            );
            if (signal.aborted) return;
            options.setState((previous) => ({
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
                options.setState((previous) => ({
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
        const current = source;
        const state = options.getState();
        if (current?.refreshing || !state.page) return;
        current?.forward?.abort();
        if (current) current.forward = null;
        options.setState((prior) => ({
            ...prior,
            page: Math.max(0, prior.page - 1),
            pending: null,
            error: "",
        }));
    };

    const abort = () => {
        source?.controller.abort();
        source = null;
    };

    const drop = (matches: (item: DriveItem) => boolean) => {
        abort();
        options.setState((prior) => {
            if (!prior.pages.length) return prior;
            const pages = prior.pages.map((page) =>
                page.filter((item) => !matches(item)),
            );
            return {
                ...prior,
                pages,
                rows: pages.flat(),
                counts: null,
                pending: "refresh",
            };
        });
    };

    return { load, restoreVisitedPage, next, previous, drop, abort };
}

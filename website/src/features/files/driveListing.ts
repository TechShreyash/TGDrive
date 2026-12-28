import {
    api,
    ApiError,
    errorMessage,
    type MarkedCounts,
    type MarkedQuery,
    type MarkedView,
} from "../../shared/api";
import { backoffDelay } from "../../shared/backoff";
import {
    isSharedPage,
    type Directory,
    type DriveItem,
    type NodePage,
    type NodeQuery,
    type NodeType,
    type SearchResults,
    type View,
} from "../../shared/types";
import { publicShareFailure } from "../shares/shareOutcome";
import { filterGroup, type FileFilter } from "./fileFilters";
import {
    applyPage,
    emptyFolderPages,
    firstRows,
    folderComplete,
    loadPrefix,
    nextRequest,
    pageRequest,
    reconcilePages,
    removeRows,
    type FetchPage,
    type FolderPages,
} from "./folderPages";
import { createListingCache } from "./listingCache";
import {
    createListingRefreshQueue,
    reconcileDirectory,
    reconcileDriveItems,
} from "./listingUpdates";
import {
    createMarkedListing,
    EMPTY_MARKED_STATE,
    resumeMarkedState,
    type MarkedListingState,
} from "./markedListing";
import { apiSort, type FileSort, type SortOrder } from "./fileSorting";

export const LISTING_RETRY_NOTICE =
    "Could not update your files. Retrying automatically.";

const CACHED_LISTINGS = 20;
/** A prefetch this recent counts as the listing's own first request. */
const PREFETCH_FRESH_MS = 5000;

export interface DriveListingQuery {
    view: View;
    path: string;
    auth: string;
    authenticated: boolean | null;
    recoveryOnly: boolean;
    publicShareLocked: boolean;
    folderSort: FileSort;
    folderOrder: SortOrder;
    markedSort: FileSort;
    markedOrder: SortOrder;
    searchSort: FileSort;
    searchOrder: SortOrder;
    searchOffset: number;
    scopedQuery: string;
    folderFilter: FileFilter;
    savedPage: number;
    positionKey: unknown;
    highlightId: string;
    historicalItem: string;
}

export interface DriveListingKeys {
    isPublic: boolean;
    isSearch: boolean;
    isRecent: boolean;
    isMarked: boolean;
    isFiles: boolean;
    isPaged: boolean;
    folderKey: string;
    listingScope: string;
    sortPrefix: string;
    listingPrefix: string;
    listingKey: string;
    markedSelectionKey: string | undefined;
    listingSort: FileSort;
    listingOrder: SortOrder;
}

export interface SearchListingState {
    items: DriveItem[];
    displayedOffset: number;
    hasMore: boolean;
    capped: boolean;
    nextOffset: number | null;
}

export interface DriveListingSnapshot {
    displayedKey: string;
    loading: boolean;
    loadFailure: { message: string; unavailable?: boolean } | null;
    filterFailure: string;
    pageError: string;
    plainDirectory: Directory;
    pages: FolderPages;
    marked: MarkedListingState;
    search: SearchListingState;
    selectionReset: number;
    /** Matches the items last removed; a selection must let go of them. */
    removed: ((item: DriveItem) => boolean) | null;
}

export interface DriveListingTransport {
    nodes: (
        query: NodeQuery,
        signal?: AbortSignal,
        quiet?: boolean,
    ) => Promise<NodePage>;
    recent: (
        query: { type?: NodeType; cursor?: string; limit: 25 | 50 | 100 },
        signal?: AbortSignal,
        quiet?: boolean,
    ) => Promise<Pick<NodePage, "items" | "next_cursor">>;
    sharedNodes: (
        query: NodeQuery,
        auth: string,
        signal?: AbortSignal,
    ) => Promise<NodePage>;
    search: (
        query: string,
        offset: number,
        sort: "name" | "date" | "size",
        signal?: AbortSignal,
        order?: "asc" | "desc",
    ) => Promise<SearchResults>;
    sharedSearch: (
        query: string,
        offset: number,
        sort: "name" | "date" | "size",
        auth: string,
        signal?: AbortSignal,
        order?: "asc" | "desc",
    ) => Promise<SearchResults>;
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

export interface DriveListingCallbacks {
    onShareAuthFailure?: (
        auth: string,
        kind: "password" | "unavailable",
        message: string,
    ) => void;
    onBackgroundRetryNotice?: (message: string | null) => void;
    onPageSelected?: (page: number) => void;
    onSearchOffsetReset?: () => void;
}

export const defaultDriveListingTransport: DriveListingTransport = {
    nodes: (query, signal, quiet) => api.nodes(query, signal, quiet),
    recent: (query, signal, quiet) => api.recent(query, signal, quiet),
    sharedNodes: (query, auth, signal) => api.sharedNodes(query, auth, signal),
    search: (query, offset, sort, signal, order) =>
        api.search(query, offset, sort, signal, order),
    sharedSearch: (query, offset, sort, auth, signal, order) =>
        api.sharedSearch(query, offset, sort, auth, signal, order),
    markedPage: (view, query, signal) => api.markedPage(view, query, signal),
    markedCounts: (view, query, signal) =>
        api.markedCounts(view, query, signal),
};

const EMPTY_SEARCH_STATE: SearchListingState = {
    items: [],
    displayedOffset: 0,
    hasMore: false,
    capped: false,
    nextOffset: null,
};

const INITIAL_SNAPSHOT: DriveListingSnapshot = {
    displayedKey: "",
    loading: true,
    loadFailure: null,
    filterFailure: "",
    pageError: "",
    plainDirectory: { contents: {} },
    pages: emptyFolderPages,
    marked: EMPTY_MARKED_STATE,
    search: EMPTY_SEARCH_STATE,
    selectionReset: 0,
    removed: null,
};

export function folderDirectory(pages: FolderPages): Directory {
    const folder = pages.folder;
    return {
        name: folder?.name,
        read_only: folder?.read_only,
        breadcrumbs: folder?.breadcrumbs,
        contents: Object.fromEntries(
            pages.rows.flatMap((item) => (item ? [[item.id, item]] : [])),
        ),
    };
}

/**
 * Only a few visitor searches run at a time, and one that the visitor typed
 * past still holds its place until it ends. Wait for a free place.
 */
async function searchWhenFree(
    search: () => Promise<SearchResults>,
    signal: AbortSignal,
) {
    for (let retries = 3; ; retries--) {
        try {
            return await search();
        } catch (error) {
            const busy = error instanceof ApiError && error.status === 429;
            // A longer wait means that this visitor has searched too much.
            if (!busy || !retries || error.retryAfter > 1) throw error;
        }
        await new Promise((resolve) => setTimeout(resolve, 1000));
        signal.throwIfAborted();
    }
}

export function computeListingKeys(query: DriveListingQuery): DriveListingKeys {
    const isPublic = isSharedPage(query.path, query.auth);
    const isSearch = query.path.startsWith("/search_");
    const isRecent = query.view === "recent";
    const isMarked = query.view === "trash" || query.view === "starred";
    const isFiles = query.view === "files" || isMarked || isRecent;
    const isPaged = (query.view === "files" && !isSearch) || isRecent;
    const folderKey = query.view + query.path + query.auth;
    const listingScope =
        JSON.stringify([
            query.authenticated,
            query.view,
            query.path,
            query.auth,
            isMarked ? query.scopedQuery : "",
        ]) + "\n";
    const sortPrefix =
        listingScope +
        JSON.stringify(
            isSearch
                ? [query.searchSort, query.searchOrder]
                : isMarked
                  ? [query.markedSort, query.markedOrder]
                  : isPaged && !isRecent
                    ? [query.folderSort, query.folderOrder]
                    : [],
        ) +
        "\n";
    const listingPrefix =
        sortPrefix + (isSearch ? query.searchOffset : 0) + "\n";
    const listingKey =
        listingPrefix + (isPaged || isMarked ? query.folderFilter : "");
    const markedSelectionKey = isMarked
        ? listingScope + query.folderFilter
        : undefined;
    const listingSort: FileSort = isRecent
        ? "modified"
        : isSearch
          ? query.searchSort
          : isMarked
            ? query.markedSort
            : query.folderSort;
    const listingOrder: SortOrder = isRecent
        ? "desc"
        : isSearch
          ? query.searchOrder
          : isMarked
            ? query.markedOrder
            : query.folderOrder;
    return {
        isPublic,
        isSearch,
        isRecent,
        isMarked,
        isFiles,
        isPaged,
        folderKey,
        listingScope,
        sortPrefix,
        listingPrefix,
        listingKey,
        markedSelectionKey,
        listingSort,
        listingOrder,
    };
}

export interface ListingTransition {
    listingPending: boolean;
    changingType: boolean;
    changingSort: boolean;
    keepListing: boolean;
}

export function deriveListingTransition(
    displayedKey: string,
    keys: DriveListingKeys,
): ListingTransition {
    const listingPending = displayedKey !== keys.listingKey;
    const changingType =
        keys.isPaged &&
        listingPending &&
        displayedKey.startsWith(keys.listingPrefix);
    const changingSort =
        listingPending &&
        (keys.isPaged || keys.isSearch) &&
        displayedKey.startsWith(keys.listingScope) &&
        !displayedKey.startsWith(keys.sortPrefix);
    return {
        listingPending,
        changingType,
        changingSort,
        keepListing: changingType || changingSort,
    };
}

export function deriveDisplayDirectory(
    snapshot: DriveListingSnapshot,
    keys: DriveListingKeys,
    keepListing: boolean,
): Directory {
    const listingPending = snapshot.displayedKey !== keys.listingKey;
    if (keys.isMarked || (listingPending && !keepListing)) {
        return { contents: {} };
    }
    return keys.isPaged
        ? folderDirectory(snapshot.pages)
        : snapshot.plainDirectory;
}

export function deriveLocalTypeRows(
    snapshot: DriveListingSnapshot,
    keys: DriveListingKeys,
    folderFilter: FileFilter,
    changingType: boolean,
): DriveItem[] | null {
    return changingType &&
        !keys.isRecent &&
        snapshot.displayedKey === keys.listingPrefix + "all" &&
        folderComplete(snapshot.pages)
        ? snapshot.pages.rows.filter(
              (item): item is DriveItem =>
                  !!item && filterGroup(item) === folderFilter,
          )
        : null;
}

interface PageSource {
    fetch: FetchPage;
    pending: Set<string>;
    onError: (error: unknown) => void;
}

/** A listing that is not on screen, kept so that opening it shows it at once. */
type CachedListing = Pick<
    DriveListingSnapshot,
    "pages" | "marked" | "plainDirectory" | "search"
> & {
    /** Set by a prefetch: when its response arrived. */
    fetchedAt?: number;
};

interface Prefetch {
    key: string;
    controller: AbortController;
    /** Null when it failed or was cancelled. */
    result: Promise<FolderPages | null>;
}

/** Requests for one folder or Recent, under one sort and type filter. */
function folderFetcher(
    transport: DriveListingTransport,
    query: DriveListingQuery,
    keys: DriveListingKeys,
    signal: AbortSignal,
    quiet?: boolean,
): FetchPage {
    const type = query.folderFilter === "all" ? undefined : query.folderFilter;
    if (keys.isRecent)
        return (request) =>
            transport.recent(
                { type, cursor: request.cursor, limit: 100 },
                signal,
                quiet,
            );
    const base = {
        parent_id: keys.isPublic
            ? "/" +
              (query.path.slice(7).split("/").filter(Boolean).at(-1) || "")
            : query.path,
        sort: apiSort(query.folderSort),
        order: query.folderOrder,
        type,
    } satisfies Omit<NodeQuery, "limit">;
    return (request) =>
        keys.isPublic
            ? transport.sharedNodes({ ...base, ...request }, query.auth, signal)
            : transport.nodes({ ...base, ...request }, signal, quiet);
}

export interface DriveListingController {
    subscribe: (listener: () => void) => () => void;
    getSnapshot: () => DriveListingSnapshot;
    syncQuery: (query: DriveListingQuery) => void;
    /** Load a folder that is likely to be opened next. */
    prefetch: (query: DriveListingQuery) => void;
    /** Refresh after a change. Every other remembered listing is dropped. */
    reload: (options?: { catalogChanged?: boolean }) => Promise<boolean>;
    ensurePage: (page: number) => Promise<void>;
    /** Load the rest of the open folder and return all its rows. */
    loadAll: () => Promise<DriveItem[] | null>;
    fetchAround: (targetId: string) => Promise<number | null>;
    lookupItem: (itemId: string) => Promise<DriveItem | null>;
    nextMarkedPage: () => Promise<void>;
    previousMarkedPage: () => void;
    restoreMarkedPage: (key: string, page: number, focusId: string) => void;
    dropItems: (
        matches: (item: DriveItem) => boolean,
        options?: { clearSelection?: boolean; updateMarked?: boolean },
    ) => void;
    /** Show an accepted or expected change before the next refresh. */
    updateItem: (id: string, change: Partial<DriveItem>) => void;
    /** Take items that moved elsewhere out of the selection. */
    deselect: (items: readonly DriveItem[]) => void;
    clearSelection: () => void;
    dispose: () => void;
}

export function createDriveListing(
    transport: DriveListingTransport = defaultDriveListingTransport,
    callbacks: DriveListingCallbacks = {},
): DriveListingController {
    let snapshot: DriveListingSnapshot = INITIAL_SNAPSHOT;
    const listeners = new Set<() => void>();
    let activeQuery: DriveListingQuery | null = null;
    let activeKeys: DriveListingKeys | null = null;
    let loadedListing: string | null = null;
    let restoredPosition: unknown = null;
    let markedMutation = 0;
    let displayedMarkedMutation = 0;
    let folderPage = 0;
    let controller: AbortController | null = null;
    let queue: ReturnType<typeof createListingRefreshQueue> | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let pageSource: PageSource | null = null;
    let prefetching: Prefetch | null = null;
    let retryNoticed = false;
    const cache = createListingCache<CachedListing>(CACHED_LISTINGS);

    const cancelPrefetch = (keep?: string) => {
        if (!prefetching || prefetching.key === keep) return;
        prefetching.controller.abort();
        prefetching = null;
    };
    const forget = () => {
        cache.clear();
        cancelPrefetch();
    };

    const emit = (next: DriveListingSnapshot) => {
        if (next === snapshot) return;
        snapshot = next;
        for (const listener of listeners) listener();
    };

    const patchSnapshot = (
        updater: (current: DriveListingSnapshot) => DriveListingSnapshot,
    ) => emit(updater(snapshot));

    const clearSelection = () => {
        patchSnapshot((current) => ({
            ...current,
            selectionReset: current.selectionReset + 1,
        }));
    };

    const marked = createMarkedListing(transport, {
        getState: () => snapshot.marked,
        setState: (updater) => {
            const nextMarked = updater(snapshot.marked);
            if (nextMarked === snapshot.marked) return;
            const rows =
                nextMarked.pages === snapshot.marked.pages
                    ? snapshot.marked.rows
                    : nextMarked.pages.flat();
            patchSnapshot((current) => ({
                ...current,
                marked: { ...nextMarked, rows },
            }));
        },
        onClearSelection: clearSelection,
    });

    const teardownActive = (resetIdentity = true) => {
        clearTimeout(retryTimer);
        retryTimer = undefined;
        controller?.abort();
        controller = null;
        marked.abort();
        pageSource = null;
        queue?.dispose();
        queue = null;
        if (resetIdentity) {
            forget();
            activeQuery = null;
            activeKeys = null;
            loadedListing = null;
        }
    };

    const startForQuery = (
        query: DriveListingQuery,
        keys: DriveListingKeys,
    ) => {
        // Taken before the listing being left can push it out.
        const remembered = cache.take(keys.listingKey);
        if (loadedListing && loadedListing === snapshot.displayedKey) {
            const { pages, marked, plainDirectory, search } = snapshot;
            cache.set(loadedListing, { pages, marked, plainDirectory, search });
        }
        teardownActive(false);
        activeQuery = query;
        activeKeys = keys;

        const signedOut = query.authenticated === false && !keys.isPublic;
        if (signedOut || query.recoveryOnly || query.publicShareLocked)
            forget();
        else cancelPrefetch(keys.listingKey);
        if (
            query.recoveryOnly ||
            (!query.authenticated && !keys.isPublic) ||
            !keys.isFiles ||
            query.publicShareLocked
        ) {
            loadedListing = null;
            patchSnapshot((current) => ({
                ...(signedOut
                    ? {
                          ...INITIAL_SNAPSHOT,
                          selectionReset: current.selectionReset,
                      }
                    : current),
                displayedKey: "",
                loading: false,
            }));
            return;
        }

        const localController = new AbortController();
        controller = localController;
        const { isPublic, isSearch, isRecent, isPaged, listingKey } = keys;
        const fetchPage = isPaged
            ? folderFetcher(transport, query, keys, localController.signal)
            : null;
        let retries = 0;
        // Only this listing's own remembered rows are shown, and only when they
        // hold the page being opened. They stay until its first response
        // confirms or replaces them.
        const prefetched =
            remembered?.fetchedAt !== undefined &&
            Date.now() - remembered.fetchedAt < PREFETCH_FRESH_MS;
        const cachedPage =
            restoredPosition === query.positionKey ? 0 : query.savedPage;
        const cached =
            remembered &&
            !(isPaged && pageRequest(remembered.pages, cachedPage))
                ? remembered
                : undefined;
        let confirming = Boolean(cached);
        let early: Promise<FolderPages | null> | null = cached
            ? null
            : prefetched
              ? Promise.resolve(remembered.pages)
              : prefetching?.key === listingKey
                ? prefetching.result
                : null;

        const createPageSource = (fetch: FetchPage): PageSource => ({
            fetch,
            pending: new Set(),
            onError(error) {
                const shareFailure = isPublic
                    ? publicShareFailure(error)
                    : null;
                if (shareFailure && shareFailure.kind !== "retry") {
                    failed(error, false);
                } else {
                    patchSnapshot((current) => ({
                        ...current,
                        pageError: shareFailure?.message ?? errorMessage(error),
                    }));
                }
            },
        });

        const retryLater = (error: unknown) => {
            if (!retryNoticed) {
                retryNoticed = true;
                callbacks.onBackgroundRetryNotice?.(LISTING_RETRY_NOTICE);
            }
            const wait = backoffDelay(++retries);
            const retryAfter =
                error instanceof ApiError ? error.retryAfter * 1000 : 0;
            const retry = () => {
                // A hidden tab waits until it is looked at again.
                if (typeof document !== "undefined" && document.hidden)
                    document.addEventListener("visibilitychange", retry, {
                        once: true,
                        signal: localController.signal,
                    });
                else void queue?.request();
            };
            retryTimer = setTimeout(retry, Math.max(wait, retryAfter));
        };
        const confirmed = () => {
            retries = 0;
            retryNoticed = false;
            confirming = false;
            loadedListing = listingKey;
            restoredPosition = query.positionKey;
            callbacks.onBackgroundRetryNotice?.(null);
        };

        const failed = (error: unknown, background: boolean) => {
            if (
                localController.signal.aborted ||
                (error instanceof Error && error.name === "AbortError")
            )
                return false;
            const shareFailure = isPublic ? publicShareFailure(error) : null;
            if (shareFailure && shareFailure.kind !== "retry") {
                localController.abort();
                pageSource = null;
                forget();
                patchSnapshot((current) => ({ ...current, loading: false }));
                callbacks.onShareAuthFailure?.(
                    query.auth,
                    shareFailure.kind,
                    shareFailure.message,
                );
            }
            const status = error instanceof ApiError ? error.status : 0;
            const temporary =
                !status || status === 408 || status === 429 || status >= 500;
            const { keepListing } = deriveListingTransition(
                snapshot.displayedKey,
                keys,
            );
            if (keepListing && !background && temporary) {
                patchSnapshot((current) => ({
                    ...current,
                    filterFailure: shareFailure?.message ?? errorMessage(error),
                }));
                return false;
            }
            if (background && temporary) {
                retryLater(error);
                return false;
            }
            loadedListing = null;
            patchSnapshot((current) => ({
                ...current,
                displayedKey: listingKey,
                loadFailure: {
                    unavailable: shareFailure?.kind === "unavailable",
                    message: shareFailure?.message ?? errorMessage(error),
                },
                plainDirectory: { contents: {} },
                pages: emptyFolderPages,
                search: isSearch ? EMPTY_SEARCH_STATE : current.search,
            }));
            return false;
        };

        const runLoad = async (): Promise<boolean> => {
            if (localController.signal.aborted) return false;
            clearTimeout(retryTimer);
            const background = loadedListing === listingKey;
            const savedPage = confirming
                ? cachedPage
                : !background && restoredPosition !== query.positionKey
                  ? query.savedPage
                  : 0;
            const { changingType } = deriveListingTransition(
                snapshot.displayedKey,
                keys,
            );
            if (!background) loadedListing = null;
            patchSnapshot((current) => ({
                ...current,
                filterFailure: "",
                loading: !background,
                loadFailure: null,
                pageError: "",
            }));

            if (fetchPage) {
                if (!background) pageSource = null;
                const target = query.highlightId;
                const loadFolder = async () => {
                    let around: number | undefined;
                    const wanted = (pages: FolderPages) =>
                        Math.min(
                            background ? folderPage : (around ?? savedPage),
                            Math.max(0, Math.ceil(pages.total / 100) - 1),
                        );
                    const first = await early;
                    early = null;
                    if (first) cache.take(listingKey);
                    const start = background ? folderPage : savedPage;
                    // Only the first rows and the open page are refreshed.
                    // Other pages load again when they are visited.
                    let next =
                        first ??
                        (await loadPrefix(
                            fetchPage,
                            isRecent ? (start + 1) * 100 : firstRows(start),
                        ));
                    const findTarget =
                        !background &&
                        target &&
                        !next.rows.some((item) => item?.id === target);
                    if (findTarget && isRecent && next.cursor) {
                        const req = { cursor: next.cursor, limit: 100 };
                        const adjacent = await fetchPage(req).catch(() => null);
                        if (adjacent) next = applyPage(next, req, adjacent);
                    }
                    if (findTarget && !isRecent && !changingType) {
                        const found = await fetchPage({
                            around: target,
                            limit: 1,
                        }).catch(() => null);
                        if (found?.index !== undefined)
                            around = Math.floor(found.index / 100);
                    }
                    // The open page can change while these requests run.
                    for (let attempt = 0; attempt < 3; attempt++) {
                        const req = pageRequest(next, wanted(next));
                        if (!req) break;
                        next = applyPage(next, req, await fetchPage(req));
                    }
                    return next;
                };
                try {
                    const next = await loadFolder();
                    if (localController.signal.aborted) return false;
                    confirmed();
                    const merged = reconcilePages(snapshot.pages, next);
                    pageSource = createPageSource(fetchPage);
                    patchSnapshot((current) => ({
                        ...current,
                        pages: merged,
                        displayedKey: listingKey,
                    }));
                    return true;
                } catch (error) {
                    return failed(error, background);
                } finally {
                    if (!localController.signal.aborted)
                        patchSnapshot((current) => ({
                            ...current,
                            loading: false,
                        }));
                }
            }

            const publish = (
                update: (current: DriveListingSnapshot) => DriveListingSnapshot,
            ) => {
                if (localController.signal.aborted) return false;
                confirmed();
                patchSnapshot((current) => ({
                    ...update(current),
                    displayedKey: listingKey,
                }));
                return true;
            };

            try {
                if (query.view === "starred" || query.view === "trash") {
                    const mutation = markedMutation;
                    const loaded = await marked.load(
                        listingKey,
                        query.view,
                        {
                            q: query.scopedQuery,
                            sort: apiSort(query.markedSort),
                            order: query.markedOrder,
                            type:
                                query.folderFilter === "all"
                                    ? undefined
                                    : query.folderFilter,
                        },
                        localController.signal,
                        background &&
                            !confirming &&
                            mutation === displayedMarkedMutation,
                        false,
                        savedPage,
                        query.historicalItem,
                    );
                    if (!loaded) return false;
                    displayedMarkedMutation = mutation;
                    return publish((current) => current);
                }
                const term = query.path.slice(8);
                const sort = apiSort(query.searchSort);
                const result = await (isPublic
                    ? searchWhenFree(
                          () =>
                              transport.sharedSearch(
                                  term,
                                  query.searchOffset,
                                  sort,
                                  query.auth,
                                  localController.signal,
                                  query.searchOrder,
                              ),
                          localController.signal,
                      )
                    : transport.search(
                          term,
                          query.searchOffset,
                          sort,
                          localController.signal,
                          query.searchOrder,
                      ));
                const resetOffset =
                    !result.items.length && query.searchOffset > 0;
                const ok = publish((current) => ({
                    ...current,
                    search: {
                        displayedOffset: query.searchOffset,
                        hasMore: result.has_more,
                        capped: Boolean(result.capped),
                        nextOffset: result.next_offset,
                        items: reconcileDriveItems(
                            current.search.items,
                            result.items,
                        ),
                    },
                    plainDirectory: reconcileDirectory(current.plainDirectory, {
                        name: "Search Results",
                        share_home: result.share_home,
                        contents: Object.fromEntries(
                            result.items.map((item) => [item.id, item]),
                        ),
                    }),
                }));
                if (ok && resetOffset) callbacks.onSearchOffsetReset?.();
                return ok;
            } catch (error) {
                return failed(error, background);
            } finally {
                if (!localController.signal.aborted)
                    patchSnapshot((current) => ({
                        ...current,
                        loading: false,
                    }));
            }
        };

        queue = createListingRefreshQueue(runLoad);
        if (cached) {
            loadedListing = listingKey;
            folderPage = cachedPage;
            if (fetchPage) pageSource = createPageSource(fetchPage);
            patchSnapshot((current) => ({
                ...current,
                displayedKey: listingKey,
                loading: false,
                loadFailure: null,
                filterFailure: "",
                pageError: "",
                pages: cached.pages,
                plainDirectory: cached.plainDirectory,
                search: cached.search,
                marked: keys.isMarked
                    ? resumeMarkedState(
                          cached.marked,
                          cachedPage,
                          query.historicalItem,
                      )
                    : current.marked,
            }));
        }
        if (cached && prefetched) confirmed();
        else void queue.request();
    };

    const prefetch = (query: DriveListingQuery) => {
        const keys = computeListingKeys(query);
        const key = keys.listingKey;
        if (
            !keys.isPaged ||
            keys.isPublic ||
            query.recoveryOnly ||
            loadedListing === key ||
            prefetching?.key === key ||
            cache.has(key)
        )
            return;
        cancelPrefetch();
        const controller = new AbortController();
        const { signal } = controller;
        const started: Prefetch = {
            key,
            controller,
            result: loadPrefix(
                folderFetcher(transport, query, keys, signal, true),
                keys.isRecent ? 100 : undefined,
            )
                .then((pages) => {
                    if (signal.aborted) return null;
                    cache.set(key, {
                        pages,
                        marked: EMPTY_MARKED_STATE,
                        plainDirectory: { contents: {} },
                        search: EMPTY_SEARCH_STATE,
                        fetchedAt: Date.now(),
                    });
                    return pages;
                })
                .catch(() => null)
                .finally(() => {
                    if (prefetching === started) prefetching = null;
                }),
        };
        prefetching = started;
    };

    const syncQuery = (query: DriveListingQuery) => {
        const nextKeys = computeListingKeys(query);
        const unchanged =
            activeQuery !== null &&
            activeKeys !== null &&
            activeKeys.listingKey === nextKeys.listingKey &&
            activeQuery.recoveryOnly === query.recoveryOnly &&
            activeQuery.publicShareLocked === query.publicShareLocked &&
            activeQuery.authenticated === query.authenticated;
        activeQuery = query;
        activeKeys = nextKeys;
        if (!unchanged) startForQuery(query, nextKeys);
    };

    const reload = (options?: { catalogChanged?: boolean }) => {
        if (options?.catalogChanged) markedMutation++;
        forget();
        return queue ? queue.request() : Promise.resolve(false);
    };

    const ensurePage = async (page: number) => {
        folderPage = page;
        callbacks.onPageSelected?.(page);
        const source = pageSource;
        const req = source && pageRequest(snapshot.pages, page);
        if (!source || !req) return;
        const key = JSON.stringify(req);
        if (source.pending.has(key)) return;
        source.pending.add(key);
        patchSnapshot((current) => ({ ...current, pageError: "" }));
        try {
            const result = await source.fetch(req);
            if (pageSource === source) {
                patchSnapshot((current) => ({
                    ...current,
                    pages: applyPage(current.pages, req, result),
                }));
            }
        } catch (error) {
            if (pageSource === source) source.onError(error);
        } finally {
            source.pending.delete(key);
        }
    };

    const loadAll = async (): Promise<DriveItem[] | null> => {
        const source = pageSource;
        const key = loadedListing;
        if (!source || !key) return null;
        for (;;) {
            const req = nextRequest(snapshot.pages);
            if (!req || folderComplete(snapshot.pages)) break;
            const before = snapshot.pages.loaded;
            const result = await source.fetch(req);
            if (loadedListing !== key) return null;
            patchSnapshot((current) => ({
                ...current,
                pages: applyPage(current.pages, req, result),
            }));
            // A refresh replaced the prefix; continue from the new one.
            if (snapshot.pages.loaded <= before && !result.items.length) break;
        }
        return snapshot.pages.rows.filter((item) => item !== undefined);
    };

    const fetchAround = async (targetId: string): Promise<number | null> => {
        const source = pageSource;
        if (!source) return null;
        try {
            const found = await source.fetch({ around: targetId, limit: 1 });
            return found?.index ?? null;
        } catch {
            return null;
        }
    };

    const lookupItem = async (itemId: string): Promise<DriveItem | null> => {
        const source = pageSource;
        if (!source) return null;
        try {
            const page = await source.fetch({ around: itemId, limit: 1 });
            const found = page.items[0];
            return found?.id === itemId && found.type === "file" ? found : null;
        } catch {
            return null;
        }
    };

    const dropItems = (
        matches: (item: DriveItem) => boolean,
        options?: { clearSelection?: boolean; updateMarked?: boolean },
    ) => {
        forget();
        if (options?.updateMarked !== false) {
            marked.drop(matches);
        }
        patchSnapshot((current) => {
            const nextPages = removeRows(current.pages, matches);
            const nextContents = Object.fromEntries(
                Object.entries(current.plainDirectory.contents).filter(
                    ([, item]) => !matches(item),
                ),
            );
            const nextSearchItems = current.search.items.filter(
                (item) => !matches(item),
            );
            return {
                ...current,
                pages: nextPages,
                plainDirectory: {
                    ...current.plainDirectory,
                    contents: nextContents,
                },
                search:
                    nextSearchItems.length === current.search.items.length
                        ? current.search
                        : { ...current.search, items: nextSearchItems },
                removed: matches,
                selectionReset: options?.clearSelection
                    ? current.selectionReset + 1
                    : current.selectionReset,
            };
        });
    };

    const updateItem = (id: string, change: Partial<DriveItem>) => {
        forget();
        const update = <T extends DriveItem | undefined>(item: T): T =>
            item?.id === id ? { ...item, ...change } : item;
        patchSnapshot((current) => {
            const listed = current.plainDirectory.contents[id];
            return {
                ...current,
                pages: {
                    ...current.pages,
                    // `map` keeps the holes that offset pages leave.
                    rows: current.pages.rows.map(update),
                },
                plainDirectory: listed
                    ? {
                          ...current.plainDirectory,
                          contents: {
                              ...current.plainDirectory.contents,
                              [id]: { ...listed, ...change },
                          },
                      }
                    : current.plainDirectory,
                search: {
                    ...current.search,
                    items: current.search.items.map(update),
                },
            };
        });
    };

    const deselect = (items: readonly DriveItem[]) => {
        const ids = new Set(items.map((item) => item.id));
        patchSnapshot((current) => ({
            ...current,
            removed: (item) => ids.has(item.id),
        }));
    };

    return {
        subscribe(listener) {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        getSnapshot: () => snapshot,
        syncQuery,
        prefetch,
        reload,
        ensurePage,
        loadAll,
        fetchAround,
        lookupItem,
        nextMarkedPage: marked.next,
        previousMarkedPage: marked.previous,
        restoreMarkedPage: marked.restoreVisitedPage,
        dropItems,
        updateItem,
        deselect,
        clearSelection,
        dispose: teardownActive,
    };
}

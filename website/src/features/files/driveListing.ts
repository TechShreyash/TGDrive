import {
    api,
    ApiError,
    errorMessage,
    type MarkedCounts,
    type MarkedQuery,
    type MarkedView,
} from "../../shared/api";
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
    folderComplete,
    loadPrefix,
    pageRequest,
    reconcilePages,
    removeRows,
    type FetchPage,
    type FolderPages,
} from "./folderPages";
import {
    createListingRefreshQueue,
    reconcileDirectory,
    reconcileDriveItems,
} from "./listingUpdates";
import {
    createMarkedListing,
    EMPTY_MARKED_STATE,
    type MarkedListingState,
} from "./markedListing";
import { apiSort, type FileSort, type SortOrder } from "./fileSorting";

export const LISTING_RETRY_NOTICE =
    "Could not update your files. Retrying automatically.";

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
}

export interface DriveListingTransport {
    nodes: (query: NodeQuery, signal?: AbortSignal) => Promise<NodePage>;
    recent: (
        query: { type?: NodeType; cursor?: string; limit: 25 | 50 | 100 },
        signal?: AbortSignal,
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
    nodes: (query, signal) => api.nodes(query, signal),
    recent: (query, signal) => api.recent(query, signal),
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
            if (!busy || !retries) throw error;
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

export interface DriveListingController {
    subscribe: (listener: () => void) => () => void;
    getSnapshot: () => DriveListingSnapshot;
    syncQuery: (query: DriveListingQuery) => void;
    reload: (options?: { catalogChanged?: boolean }) => Promise<boolean>;
    ensurePage: (page: number) => Promise<void>;
    fetchAround: (targetId: string) => Promise<number | null>;
    lookupItem: (itemId: string) => Promise<DriveItem | null>;
    nextMarkedPage: () => Promise<void>;
    previousMarkedPage: () => void;
    restoreMarkedPage: (key: string, page: number, focusId: string) => void;
    dropItems: (
        matches: (item: DriveItem) => boolean,
        options?: { clearSelection?: boolean; updateMarked?: boolean },
    ) => void;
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
            activeQuery = null;
            activeKeys = null;
            loadedListing = null;
        }
    };

    const startForQuery = (
        query: DriveListingQuery,
        keys: DriveListingKeys,
    ) => {
        teardownActive(false);
        activeQuery = query;
        activeKeys = keys;

        if (
            query.recoveryOnly ||
            (!query.authenticated && !keys.isPublic) ||
            !keys.isFiles ||
            query.publicShareLocked
        ) {
            loadedListing = null;
            patchSnapshot((current) => ({
                ...current,
                displayedKey: "",
                loading: false,
            }));
            return;
        }

        const localController = new AbortController();
        controller = localController;
        const { isPublic, isSearch, isRecent, isPaged, listingKey } = keys;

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
                callbacks.onBackgroundRetryNotice?.(LISTING_RETRY_NOTICE);
                retryTimer = setTimeout(() => {
                    void reload();
                }, 3000);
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
            const savedPage =
                !background && restoredPosition !== query.positionKey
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

            if (isPaged) {
                pageSource = background ? pageSource : null;
                const base = {
                    parent_id: isPublic
                        ? "/" +
                          (query.path
                              .slice(7)
                              .split("/")
                              .filter(Boolean)
                              .at(-1) || "")
                        : query.path,
                    sort: apiSort(query.folderSort),
                    order: query.folderOrder,
                    type:
                        query.folderFilter === "all"
                            ? undefined
                            : query.folderFilter,
                } satisfies Omit<NodeQuery, "limit">;
                const fetchPage: FetchPage = (request) =>
                    isRecent
                        ? transport.recent(
                              {
                                  type: base.type,
                                  cursor: request.cursor,
                                  limit: 100,
                              },
                              localController.signal,
                          )
                        : isPublic
                          ? transport.sharedNodes(
                                { ...base, ...request },
                                query.auth,
                                localController.signal,
                            )
                          : transport.nodes(
                                { ...base, ...request },
                                localController.signal,
                            );
                const loadFolder = async () => {
                    let next = await loadPrefix(
                        background ? snapshot.pages : emptyFolderPages,
                        fetchPage,
                        isRecent ? (savedPage + 1) * 100 : undefined,
                    );
                    const target = query.highlightId;
                    if (
                        !background &&
                        isRecent &&
                        target &&
                        next.cursor &&
                        !next.rows.some((row) => row?.id === target)
                    ) {
                        const req = { cursor: next.cursor, limit: 100 };
                        const adjacent = await fetchPage(req).catch(() => null);
                        if (adjacent) next = applyPage(next, req, adjacent);
                    }
                    let wanted = Math.min(
                        background ? folderPage : savedPage,
                        Math.max(0, Math.ceil(next.total / 100) - 1),
                    );
                    if (
                        !background &&
                        !changingType &&
                        !isRecent &&
                        target &&
                        !next.rows.some((item) => item?.id === target)
                    ) {
                        const found = await fetchPage({
                            around: target,
                            limit: 1,
                        }).catch(() => null);
                        if (found?.index !== undefined)
                            wanted = Math.floor(found.index / 100);
                    }
                    const req = pageRequest(next, wanted);
                    if (req) next = applyPage(next, req, await fetchPage(req));
                    return next;
                };
                try {
                    const next = await loadFolder();
                    if (localController.signal.aborted) return false;
                    loadedListing = listingKey;
                    restoredPosition = query.positionKey;
                    callbacks.onBackgroundRetryNotice?.(null);
                    const merged = reconcilePages(snapshot.pages, next);
                    pageSource = {
                        fetch: fetchPage,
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
                                    pageError:
                                        shareFailure?.message ??
                                        errorMessage(error),
                                }));
                            }
                        },
                    };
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
                loadedListing = listingKey;
                restoredPosition = query.positionKey;
                callbacks.onBackgroundRetryNotice?.(null);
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
                        background && mutation === displayedMarkedMutation,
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
        void queue.request();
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
                selectionReset: options?.clearSelection
                    ? current.selectionReset + 1
                    : current.selectionReset,
            };
        });
    };

    return {
        subscribe(listener) {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        getSnapshot: () => snapshot,
        syncQuery,
        reload,
        ensurePage,
        fetchAround,
        lookupItem,
        nextMarkedPage: marked.next,
        previousMarkedPage: marked.previous,
        restoreMarkedPage: marked.restoreVisitedPage,
        dropItems,
        clearSelection,
        dispose: teardownActive,
    };
}

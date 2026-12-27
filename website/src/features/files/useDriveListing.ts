import {
    useCallback,
    useEffect,
    useLayoutEffect,
    useMemo,
    useRef,
    useState,
    useSyncExternalStore,
} from "react";
import {
    isSharedPage,
    type Directory,
    type DriveItem,
    type NodeType,
} from "../../shared/types";
import { MARKED_PAGE_SIZE } from "../../shared/api";
import { sessionHint } from "../../shared/sessionHint";
import {
    browserLocation,
    listingPosition,
    rememberListing,
    searchHistoryOffset,
    writeSearchOffset,
} from "../../app/location";

type LocationState = ReturnType<typeof browserLocation>;
import {
    computeListingKeys,
    createDriveListing,
    deriveDisplayDirectory,
    deriveListingTransition,
    deriveLocalTypeRows,
    type DriveListingCallbacks,
    type DriveListingQuery,
} from "./driveListing";
import { folderComplete } from "./folderPages";
import type { FileFilter } from "./fileFilters";
import {
    DEFAULT_FILE_SORT,
    defaultSortOrder,
    type FileSort,
    type SortOrder,
} from "./fileSorting";

export type ListingPaginationKind = "offset" | "cursor" | "search" | "local";

export interface ListingPagination {
    kind: ListingPaginationKind;
    page: number;
    pageSize: number;
    offset: number;
    total?: number;
    hasMore: boolean;
    capped?: boolean;
    pending: boolean;
    refreshing: boolean;
    error: string;
    complete: boolean;
    typeCounts?: Partial<Record<NodeType, number>>;
    onPrevious: () => void;
    onNext: () => void;
    onPage?: (page: number) => void;
    /** Load the rest of the folder and return every row. */
    onLoadAll?: () => Promise<DriveItem[] | null>;
}

export interface ListingViewModel {
    listingKey: string;
    selectionKey: string;
    selectionReset?: number;
    /** Matches items that just left; see DriveListingSnapshot. */
    removed?: ((item: DriveItem) => boolean) | null;
    folderKey: string;
    directory: Directory;
    rows: (DriveItem | undefined)[];
    serverManaged: boolean;
    sort: FileSort;
    order: SortOrder;
    onSort: (sort: FileSort, order: SortOrder) => void;
    filter: FileFilter;
    onFilter: (filter: FileFilter) => void;
    isPublic: boolean;
    isTrash: boolean;
    isStarred: boolean;
    isRecent: boolean;
    isSearch: boolean;
    searchQuery: string;
    loading: boolean;
    typePending: boolean;
    sortPending: boolean;
    staleTypeRows: boolean;
    typeError: string;
    error: string;
    onRetryType: () => void;
    highlightId: string;
    pageRestore: { page: number };
    onReturnFocus?: () => void;
    onItemFocus: (id: string) => void;
    /** The pointer or the keyboard is on a folder that may open next. */
    onFolderIntent?: (folder: DriveItem) => void;
    pagination: ListingPagination;
}

export interface UseWorkspaceListingOptions {
    location: LocationState;
    authenticated: boolean | null;
    recoveryOnly: boolean;
    publicShareLocked: boolean;
    onShareAuthFailure?: DriveListingCallbacks["onShareAuthFailure"];
    onBackgroundRetryNotice?: DriveListingCallbacks["onBackgroundRetryNotice"];
    onReturnFocus?: () => void;
    onPreviewFound?: (item: DriveItem) => void;
}

export function useDriveListing(
    query: DriveListingQuery,
    callbacks: DriveListingCallbacks,
) {
    const callbacksRef = useRef(callbacks);
    callbacksRef.current = callbacks;

    const controller = useMemo(
        () =>
            createDriveListing(undefined, {
                onShareAuthFailure: (auth, kind, message) =>
                    callbacksRef.current.onShareAuthFailure?.(
                        auth,
                        kind,
                        message,
                    ),
                onBackgroundRetryNotice: (message) =>
                    callbacksRef.current.onBackgroundRetryNotice?.(message),
                onPageSelected: (page) =>
                    callbacksRef.current.onPageSelected?.(page),
                onSearchOffsetReset: () =>
                    callbacksRef.current.onSearchOffsetReset?.(),
            }),
        [],
    );

    const snapshot = useSyncExternalStore(
        controller.subscribe,
        controller.getSnapshot,
        controller.getSnapshot,
    );

    const {
        view,
        path,
        auth,
        authenticated,
        recoveryOnly,
        publicShareLocked,
        folderSort,
        folderOrder,
        markedSort,
        markedOrder,
        searchSort,
        searchOrder,
        searchOffset,
        scopedQuery,
        folderFilter,
        savedPage,
        positionKey,
        highlightId,
        historicalItem,
    } = query;
    // Before paint, so that a folder opened from memory never shows a skeleton.
    useLayoutEffect(() => {
        controller.syncQuery({
            view,
            path,
            auth,
            authenticated,
            recoveryOnly,
            publicShareLocked,
            folderSort,
            folderOrder,
            markedSort,
            markedOrder,
            searchSort,
            searchOrder,
            searchOffset,
            scopedQuery,
            folderFilter,
            savedPage,
            positionKey,
            highlightId,
            historicalItem,
        });
    }, [
        controller,
        view,
        path,
        auth,
        authenticated,
        recoveryOnly,
        publicShareLocked,
        folderSort,
        folderOrder,
        markedSort,
        markedOrder,
        searchSort,
        searchOrder,
        searchOffset,
        scopedQuery,
        folderFilter,
        savedPage,
        positionKey,
        highlightId,
        historicalItem,
    ]);

    useEffect(() => () => controller.dispose(), [controller]);

    return { controller, snapshot };
}

export function useWorkspaceListing({
    location,
    authenticated,
    recoveryOnly,
    publicShareLocked,
    onShareAuthFailure,
    onBackgroundRetryNotice,
    onReturnFocus,
    onPreviewFound,
}: UseWorkspaceListingOptions) {
    const [[markedSort, markedOrder], setMarkedSort] = useState<
        [FileSort, SortOrder]
    >(() => [
        location.position.sort ?? DEFAULT_FILE_SORT,
        location.position.order ?? defaultSortOrder(DEFAULT_FILE_SORT),
    ]);
    const [folderSort, setFolderSort] = useState<FileSort>(
        location.position.sort ?? DEFAULT_FILE_SORT,
    );
    const [folderOrder, setFolderOrder] = useState<SortOrder>(
        location.position.order ?? defaultSortOrder(DEFAULT_FILE_SORT),
    );
    const [folderFilterState, setFolderFilterState] = useState<{
        path: string;
        filter: FileFilter;
    }>(() => ({
        path: location.view + location.path + location.auth,
        filter: location.position.filter ?? "all",
    }));
    const [scopedSearch, setScopedSearch] = useState({
        view: location.view,
        query: location.position.query,
    });
    const scopedQuery =
        scopedSearch.view === location.view ? scopedSearch.query : "";
    const [searchOffset, setSearchOffset] = useState(() =>
        searchHistoryOffset(),
    );
    const [searchSort, setSearchSort] = useState<FileSort>(
        location.position.sort ?? DEFAULT_FILE_SORT,
    );
    const [searchOrder, setSearchOrder] = useState<SortOrder>(
        location.position.order ?? defaultSortOrder(DEFAULT_FILE_SORT),
    );

    const view = location.view;
    const currentPath = location.path;
    const isPublic = isSharedPage(currentPath, location.auth);
    const isSearch = currentPath.startsWith("/search_");
    const folderKey = view + currentPath + location.auth;
    // A type filter belongs to the folder it was chosen in.
    const folderFilter =
        folderFilterState.path === folderKey ? folderFilterState.filter : "all";

    const initialListingKeys = computeListingKeys({
        view,
        path: currentPath,
        auth: location.auth,
        authenticated,
        recoveryOnly,
        publicShareLocked,
        folderSort,
        folderOrder,
        markedSort,
        markedOrder,
        searchSort,
        searchOrder,
        searchOffset,
        scopedQuery,
        folderFilter,
        savedPage: 0,
        positionKey: location.position,
        highlightId: location.highlightId,
        historicalItem: "",
    });
    const {
        isRecent,
        isMarked,
        isFiles,
        isPaged,
        listingSort,
        listingOrder,
        listingKey,
        markedSelectionKey,
    } = initialListingKeys;
    const matchesSavedListing =
        (location.position.sort === undefined ||
            location.position.sort === listingSort) &&
        (location.position.order === undefined ||
            location.position.order === listingOrder) &&
        (location.position.filter === undefined ||
            location.position.filter === folderFilter) &&
        (!isMarked || location.position.query === scopedQuery);
    const restoredPage = matchesSavedListing ? location.position.page : 0;
    const historicalItem = location.previewFromListing
        ? location.previewId
        : location.returningToListing
          ? location.highlightId
          : "";
    const listingQuery: DriveListingQuery = {
        view,
        path: currentPath,
        auth: location.auth,
        authenticated,
        recoveryOnly,
        publicShareLocked,
        folderSort,
        folderOrder,
        markedSort,
        markedOrder,
        searchSort,
        searchOrder,
        searchOffset,
        scopedQuery,
        folderFilter,
        savedPage: restoredPage,
        positionKey: location.position,
        highlightId: location.highlightId,
        historicalItem,
    };

    const { controller: listing, snapshot: listingSnapshot } = useDriveListing(
        listingQuery,
        {
            onShareAuthFailure,
            onBackgroundRetryNotice,
            onPageSelected: (page) => {
                if (!browserLocation().previewId) rememberListing({ page });
            },
            onSearchOffsetReset: () => setSearchOffset(0),
        },
    );

    // Opening the drive starts its first listing together with the session
    // check. The server still decides: signed out, this request is refused.
    const latestQuery = useRef(listingQuery);
    useLayoutEffect(() => {
        latestQuery.current = listingQuery;
    });
    const checkingSession = authenticated === null && !isPublic;
    useEffect(() => {
        if (checkingSession && sessionHint())
            listing.prefetch({ ...latestQuery.current, authenticated: true });
    }, [checkingSession, listing]);

    const onFolderIntent = useCallback(
        (folder: DriveItem) =>
            listing.prefetch({
                ...latestQuery.current,
                view: "files",
                path: "/" + folder.id,
                auth: "",
                scopedQuery: "",
                folderFilter: "all",
                savedPage: 0,
                highlightId: "",
                historicalItem: "",
            }),
        [listing],
    );

    const {
        displayedKey,
        loading,
        loadFailure,
        filterFailure,
        pageError,
        pages,
        marked,
        search,
        selectionReset,
        removed,
    } = listingSnapshot;
    const { listingPending, changingType, changingSort, keepListing } =
        deriveListingTransition(displayedKey, initialListingKeys);
    const showingMarked = !listingPending && marked.key === listingKey;

    const restoredEntry = useRef<{
        position: unknown;
        previewId: string;
    } | null>(null);
    useEffect(() => {
        if (!isMarked || (location.previewId && !location.previewFromListing))
            return;
        const last = restoredEntry.current;
        if (
            last &&
            last.position === location.position &&
            last.previewId === location.previewId
        )
            return;
        restoredEntry.current = {
            position: location.position,
            previewId: location.previewId,
        };
        listing.restoreMarkedPage(
            listingKey,
            location.position.page,
            historicalItem,
        );
    }, [
        historicalItem,
        isMarked,
        listing,
        listingKey,
        location.position,
        location.previewFromListing,
        location.previewId,
    ]);

    useEffect(() => {
        if (showingMarked && !location.previewId)
            rememberListing({ page: marked.page });
    }, [showingMarked, marked.page, location.previewId]);

    useEffect(() => {
        if (!isFiles || location.previewId) return;
        const current = listingPosition();
        const query = isMarked ? scopedQuery : "";
        const changed =
            current.sort !== undefined &&
            (current.sort !== listingSort ||
                current.order !== listingOrder ||
                current.filter !== folderFilter ||
                current.query !== query);
        rememberListing({
            sort: listingSort,
            order: listingOrder,
            filter: folderFilter,
            query,
            ...(changed ? { page: 0, focus: "" } : {}),
        });
    }, [
        isFiles,
        isMarked,
        currentPath,
        view,
        location.previewId,
        listingSort,
        listingOrder,
        folderFilter,
        scopedQuery,
    ]);

    useEffect(() => {
        if (!isSearch) return;
        writeSearchOffset(searchOffset);
    }, [isSearch, searchOffset]);

    useEffect(() => {
        const pop = () => {
            setSearchOffset(searchHistoryOffset());
            const next = browserLocation();
            const { sort, order, filter, query } = next.position;
            if (next.view === "starred" || next.view === "trash") {
                if (sort && order) setMarkedSort([sort, order]);
                setScopedSearch({ view: next.view, query });
            } else if (next.path.startsWith("/search_")) {
                if (sort && order) {
                    setSearchSort(sort);
                    setSearchOrder(order);
                }
            } else if (next.view === "files" && sort && order) {
                setFolderSort(sort);
                setFolderOrder(order);
            }
            setFolderFilterState({
                path: next.view + next.path + next.auth,
                filter: filter ?? "all",
            });
        };
        window.addEventListener("popstate", pop);
        return () => window.removeEventListener("popstate", pop);
    }, []);

    const ensurePage = useCallback(
        (page: number) => {
            void listing.ensurePage(page);
        },
        [listing],
    );

    const loadAll = useCallback(() => listing.loadAll(), [listing]);

    const highlightLookup = useRef("");
    useLayoutEffect(() => {
        highlightLookup.current = "";
    }, [listingKey, location.highlightId]);
    useEffect(() => {
        // Same-folder reveal doesn't trigger a listing reload.
        const target = location.highlightId;
        if (
            !target ||
            loading ||
            listingPending ||
            !isPaged ||
            isRecent ||
            pages.rows.some((item) => item?.id === target)
        )
            return;
        const lookupKey = listingKey + target;
        if (highlightLookup.current === lookupKey) return;
        highlightLookup.current = lookupKey;
        let active = true;
        void listing.fetchAround(target).then((index) => {
            if (active && index !== null) ensurePage(Math.floor(index / 100));
        });
        return () => {
            active = false;
            if (highlightLookup.current === lookupKey)
                highlightLookup.current = "";
        };
    }, [
        location.highlightId,
        listingKey,
        listingPending,
        loading,
        isPaged,
        isRecent,
        pages,
        listing,
        ensurePage,
    ]);

    const directory = useMemo(
        () =>
            deriveDisplayDirectory(
                listingSnapshot,
                initialListingKeys,
                keepListing,
            ),
        // oxlint-disable-next-line react-hooks/exhaustive-deps -- initialListingKeys is recreated every render; depend on the specific fields read by deriveDisplayDirectory
        [
            listingSnapshot.displayedKey,
            listingSnapshot.pages,
            listingSnapshot.plainDirectory,
            initialListingKeys.isMarked,
            initialListingKeys.isPaged,
            initialListingKeys.listingKey,
            keepListing,
        ],
    );

    const onPreviewFoundRef = useRef(onPreviewFound);
    onPreviewFoundRef.current = onPreviewFound;
    const previewLookup = useRef("");
    useEffect(() => {
        if (!location.previewId) previewLookup.current = "";
        if (
            !location.previewId ||
            loading ||
            listingPending ||
            (view !== "files" && !(isMarked && location.previewFromListing))
        )
            return;
        const item = isMarked
            ? marked.rows.find((row) => row.id === location.previewId)
            : directory.contents[location.previewId];
        if (item?.type === "file") onPreviewFoundRef.current?.(item);
        const lookup = listingKey + location.previewId;
        if (item || !isPaged || previewLookup.current === lookup) return;
        // A preview link to an item beyond the loaded rows.
        previewLookup.current = lookup;
        let active = true;
        void listing.lookupItem(location.previewId).then((found) => {
            if (active && previewLookup.current === lookup && found)
                onPreviewFoundRef.current?.(found);
        });
        return () => {
            active = false;
            if (previewLookup.current === lookup) previewLookup.current = "";
        };
    }, [
        location.previewId,
        location.previewFromListing,
        directory.contents,
        view,
        isMarked,
        marked.rows,
        loading,
        listingPending,
        isPaged,
        listingKey,
        listing,
    ]);

    const localTypeRows = useMemo(
        () =>
            deriveLocalTypeRows(
                listingSnapshot,
                initialListingKeys,
                folderFilter,
                changingType,
            ),
        // oxlint-disable-next-line react-hooks/exhaustive-deps -- initialListingKeys is recreated every render; depend on the specific fields read by deriveLocalTypeRows
        [
            changingType,
            listingSnapshot,
            initialListingKeys.isRecent,
            initialListingKeys.listingPrefix,
            folderFilter,
        ],
    );

    const onRetryType = useCallback(() => {
        void listing.reload();
    }, [listing]);

    const onItemFocus = useCallback(
        (focus: string) => {
            if (!location.previewId) rememberListing({ focus });
        },
        [location.previewId],
    );

    const handleSort = useCallback(
        (sort: FileSort, order: SortOrder) => {
            if (isMarked) {
                setMarkedSort([sort, order]);
            } else if (isSearch) {
                setSearchSort(sort);
                setSearchOrder(order);
                setSearchOffset(0);
            } else if (isPaged && !isRecent) {
                setFolderSort(sort);
                setFolderOrder(order);
            }
        },
        [isMarked, isPaged, isRecent, isSearch],
    );

    const handleFilter = useCallback(
        (filter: FileFilter) => {
            setFolderFilterState({ path: folderKey, filter });
        },
        [folderKey],
    );

    const pagination: ListingPagination = useMemo(() => {
        if (isMarked) {
            return {
                kind: "cursor",
                page: showingMarked ? marked.page : 0,
                pageSize: MARKED_PAGE_SIZE,
                offset: 0,
                total: showingMarked
                    ? (marked.counts?.total ??
                      (marked.cursor ? undefined : marked.rows.length))
                    : undefined,
                hasMore:
                    showingMarked &&
                    (marked.page + 1 < marked.pages.length || !!marked.cursor),
                pending: showingMarked && marked.pending !== null,
                refreshing: showingMarked && marked.pending === "refresh",
                error: showingMarked ? marked.error : "",
                complete: showingMarked && !marked.cursor,
                typeCounts: showingMarked
                    ? marked.counts?.type_counts
                    : undefined,
                onPrevious: () => listing.previousMarkedPage(),
                onNext: () => void listing.nextMarkedPage(),
            };
        }
        if (isSearch) {
            return {
                kind: "search",
                page: 0,
                pageSize: 100,
                offset: changingSort ? search.displayedOffset : searchOffset,
                total: undefined,
                hasMore: search.hasMore,
                capped: search.capped,
                pending: false,
                refreshing: false,
                error: "",
                complete: !search.hasMore,
                onPrevious: () =>
                    setSearchOffset(Math.max(0, searchOffset - 100)),
                onNext: () => {
                    if (search.nextOffset !== null)
                        setSearchOffset(search.nextOffset);
                },
            };
        }
        return {
            kind: "offset",
            page: 0,
            pageSize: 100,
            offset: 0,
            total:
                localTypeRows?.length ??
                (listingPending && !keepListing ? 0 : pages.total),
            hasMore: !listingPending && !folderComplete(pages),
            pending: false,
            refreshing: false,
            error: listingPending ? "" : pageError,
            complete: !listingPending && folderComplete(pages),
            onPrevious: () => {},
            onNext: () => {},
            onPage: keepListing ? undefined : ensurePage,
            onLoadAll: keepListing || localTypeRows ? undefined : loadAll,
        };
    }, [
        changingSort,
        ensurePage,
        isMarked,
        isSearch,
        keepListing,
        listing,
        listingPending,
        loadAll,
        localTypeRows,
        marked,
        pageError,
        pages,
        search.capped,
        search.displayedOffset,
        search.hasMore,
        search.nextOffset,
        searchOffset,
        showingMarked,
    ]);

    const rows: (DriveItem | undefined)[] = isMarked
        ? showingMarked
            ? (marked.pages[marked.page] ?? [])
            : []
        : isSearch
          ? listingPending && !keepListing
              ? []
              : search.items
          : (localTypeRows ??
            (listingPending && !keepListing ? [] : pages.rows));

    const viewModel: ListingViewModel = {
        listingKey,
        selectionKey: markedSelectionKey ?? listingKey,
        selectionReset: isMarked ? selectionReset : undefined,
        removed,
        folderKey,
        directory,
        rows,
        serverManaged: isMarked || isPaged || isSearch,
        sort: listingSort,
        order: listingOrder,
        onSort: handleSort,
        filter: folderFilter,
        onFilter: handleFilter,
        isPublic,
        isTrash: view === "trash",
        isStarred: view === "starred",
        isRecent,
        isSearch,
        searchQuery: isMarked ? scopedQuery : "",
        loading: !keepListing && (loading || listingPending),
        typePending: changingType,
        sortPending: changingSort,
        staleTypeRows:
            (changingType && !localTypeRows) ||
            (changingSort &&
                isPaged &&
                !displayedKey.endsWith("\n" + folderFilter)),
        typeError: keepListing ? filterFailure : "",
        error: listingPending ? "" : loadFailure?.message || "",
        onRetryType,
        highlightId: location.highlightId,
        pageRestore: location.position,
        onReturnFocus,
        onItemFocus,
        onFolderIntent:
            isPublic || view === "trash" ? undefined : onFolderIntent,
        pagination,
    };

    return {
        controller: listing,
        snapshot: listingSnapshot,
        viewModel,
        directory,
        isFiles,
        isMarked,
        isRecent,
        isPaged,
        markedSelectionKey,
        listingPending,
        keepListing,
        scopedQuery,
        setScopedSearch,
        searchOffset,
        setSearchOffset,
    };
}

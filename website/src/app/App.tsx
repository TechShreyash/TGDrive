import BrandLogo from "../shared/BrandLogo";
import GitHubMark from "../shared/GitHubMark";
import ThemeControl from "../shared/ThemeControl";
import {
    Activity,
    lazy,
    Suspense,
    useCallback,
    useEffect,
    useLayoutEffect,
    useMemo,
    useRef,
    useState,
    useSyncExternalStore,
    type FormEvent,
    type MouseEvent,
} from "react";
import { useMediaQuery } from "@mantine/hooks";
import { UnstyledButton } from "@mantine/core";
import {
    Star,
    Clock,
    FolderClosed,
    ArrowDownUp,
    Logs as LogsIcon,
    ChartNoAxesCombined,
    Server,
    Database,
    Gauge,
    FolderPlus,
    FolderUp,
    HardDrive,
    Search,
    Trash2,
    Upload,
    Plus,
    Link,
    ChevronRight,
    BookOpen,
    X,
    Plug,
    Globe,
    Magnet,
    ShieldCheck,
    ShieldAlert,
    Menu,
    SlidersHorizontal,
    Settings as SettingsIcon,
} from "lucide-react";
import { api, ApiError, errorMessage } from "../shared/api";
import { useShareOpen } from "../features/shares/useShareOpen";
import SharedUnlock from "../features/shares/SharedUnlock";
import { publicShareFailure } from "../features/shares/shareOutcome";
import {
    itemLink,
    itemPath,
    formatBytes,
    setTimezone,
    type DriveItem,
    type Directory,
    type NodeQuery,
    type View,
} from "../shared/types";
import { transfers, type Transfer } from "../features/transfers/transfers";
import {
    transferFolderDestination,
    transferTaskId,
} from "../features/transfers/transferTasks";
import { needsDeviceUpload } from "../features/transfers/deviceUploadStatus";
import {
    createListingRefreshQueue,
    reconcileDirectory,
    reconcileDriveItems,
} from "../features/files/listingUpdates";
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
} from "../features/files/folderPages";
import { useMarkedListing } from "../features/files/useMarkedListing";
import {
    ErrorNotice,
    Modal,
    Spinner,
    ToastNotice as Toast,
} from "../shared/components";
import Login from "./Login";
import SharesView from "../features/shares/SharesView";
import Preloads from "../features/performance/Preloads";
import FileBrowser, {
    filterGroup,
    type FileFilter,
} from "../features/files/FileBrowser";
import {
    COMPACT_LAYOUT_QUERY,
    NAVIGATION_DRAWER_QUERY,
} from "../shared/responsive";
import { SORT_OPTIONS, type FileSort } from "../features/files/SortMenu";
import {
    DEFAULT_FILE_SORT,
    defaultSortOrder,
    type SortOrder,
} from "../features/files/fileSorting";
import ActionDialog, {
    type ActionDialogState,
} from "../features/files/ActionDialog";
import TransferPanel, {
    MobileTransferSummary,
} from "../features/transfers/TransferPanel";
import TransferHistory from "../features/transfers/TransferHistory";
import FolderUpload from "../features/transfers/FolderUpload";
import DeletionNotice from "../features/transfers/DeletionNotice";
import SidebarLogout from "./SidebarLogout";
import { useManualRefresh } from "../shared/useManualRefresh";
import { startStatusPolling } from "./statusPolling";
function OwnerPageUnavailable() {
    return (
        <div className="page-load-error">
            <ErrorNotice message="This page could not load. Check your connection and try again." />
            <button
                className="secondary-button"
                type="button"
                onClick={() => window.location.reload()}
            >
                Reload Page
            </button>
        </div>
    );
}

function OwnerPageLoading() {
    return (
        <p className="workspace-loading" role="status">
            <Spinner /> Loading page…
        </p>
    );
}

const ownerPageUnavailable = () => ({ default: OwnerPageUnavailable });
const StorageView = lazy(() =>
    import("../features/settings/StorageView").catch(ownerPageUnavailable),
);
const SettingsManagement = lazy(() =>
    import("../features/settings/SettingsManagement").catch(
        ownerPageUnavailable,
    ),
);
const PerformancePanel = lazy(() =>
    import("../features/performance/PerformancePanel").catch(
        ownerPageUnavailable,
    ),
);
const OwnerLogs = lazy(() =>
    import("../features/logs/OwnerLogs").catch(ownerPageUnavailable),
);
const ChannelBackup = lazy(() =>
    import("../features/backup/ChannelBackup").catch(ownerPageUnavailable),
);

interface ListingPosition {
    page: number;
    focus: string;
    sort?: FileSort;
    order?: SortOrder;
    filter?: FileFilter;
    query: string;
}

function listingPosition(): ListingPosition {
    const position = window.history.state?.tgdriveListing;
    return {
        page:
            Number.isSafeInteger(position?.page) && position.page >= 0
                ? position.page
                : 0,
        focus: typeof position?.focus === "string" ? position.focus : "",
        sort: SORT_OPTIONS.find(({ value }) => value === position?.sort)?.value,
        order:
            position?.order === "asc" || position?.order === "desc"
                ? position.order
                : undefined,
        filter: ["all", "folder", "media", "docs", "audio", "other"].find(
            (value): value is FileFilter => value === position?.filter,
        ),
        query: typeof position?.query === "string" ? position.query : "",
    };
}

function rememberListing(update: Partial<ListingPosition>) {
    const current = listingPosition();
    if (
        Object.entries(update).every(
            ([key, value]) => current[key as keyof ListingPosition] === value,
        )
    )
        return;
    const next = { ...current, ...update };
    if (next.page !== current.page && update.focus === undefined)
        next.focus = "";
    window.history.replaceState(
        { ...window.history.state, tgdriveListing: next },
        "",
    );
}

function getLocation() {
    const url = new URL(window.location.href);
    const path = url.searchParams.get("path") || "/";
    const requested = url.searchParams.get("view");
    const section = url.searchParams.get("section");
    const view: View = path.startsWith("/share_")
        ? "files"
        : path === "/trash"
          ? "trash"
          : [
                  "activity",
                  "logs",
                  "recent",
                  "starred",
                  "shares",
                  "connections",
                  "storage",
                  "settings",
                  "preloads",
                  "performance",
              ].includes(requested || "")
            ? (requested as View)
            : "files";
    return {
        path,
        auth: url.searchParams.get("auth") || "",
        view,
        settingsSection: ["cache", "transfers", "regional"].includes(
            section || "",
        )
            ? section!
            : "cache",
        previewId: url.searchParams.get("preview") || "",
        previewFromListing: window.history.state?.tgdrivePreview === true,
        position: listingPosition(),
        returningToListing: false,
        highlightId:
            typeof window.history.state?.tgdriveHighlight === "string"
                ? window.history.state.tgdriveHighlight
                : "",
    };
}
const TOOLS_NAVIGATION = {
    label: "Tools and settings",
    links: [
        {
            view: "performance",
            label: "Performance",
            icon: ChartNoAxesCombined,
        },
        { view: "preloads", label: "Preloads", icon: Server },
        { view: "settings", label: "Settings", icon: SettingsIcon },
        { view: "connections", label: "Connections", icon: Plug },
        {
            view: "storage",
            label: "Backups",
            icon: ShieldCheck,
        },
    ],
} as const;
const DRIVE_NAVIGATION = [
    {
        label: "Files",
        links: [
            { view: "files", label: "My Files", icon: FolderClosed },
            { view: "recent", label: "Recent", icon: Clock },
            { view: "starred", label: "Starred", icon: Star },
            { view: "trash", label: "Trash", icon: Trash2, path: "/trash" },
        ],
    },
    {
        label: "Activity",
        links: [
            { view: "activity", label: "Transfers", icon: ArrowDownUp },
            { view: "logs", label: "Logs", icon: LogsIcon },
            { view: "shares", label: "Shared Links", icon: Link },
        ],
    },
    TOOLS_NAVIGATION,
] as const;
const ROOT_CRUMB = { path: "/", name: "My Files" };
function folderDirectory(pages: FolderPages): Directory {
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
const SETTINGS_SECTIONS = [
    { section: "cache", label: "Cache", icon: Database },
    { section: "transfers", label: "Transfer limits", icon: Gauge },
    { section: "regional", label: "Timezone", icon: Globe },
] as const;
function searchHistoryOffset() {
    const value = window.history.state?.tgdriveSearchOffset;
    return Number.isSafeInteger(value) && value >= 0 && value % 100 === 0
        ? value
        : 0;
}
function handleLocalLink(event: MouseEvent<HTMLAnchorElement>) {
    if (
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
    ) {
        return false;
    }
    event.preventDefault();
    return true;
}

export default function App() {
    const [location, setLocation] = useState(getLocation);
    const [authenticated, setAuthenticated] = useState<boolean | null>(null);
    const [admissionPaused, setAdmissionPaused] = useState(false);
    const [telegramWarning, setTelegramWarning] = useState<{
        detail: string;
        reconnecting: boolean;
    } | null>(null);
    const [config, setConfig] = useState<{
        max_file_size: number;
        demo_data?: boolean;
        demo_mode?: boolean;
        demo_read_only?: boolean;
        demo_admin?: boolean;
        recovery_only?: boolean;
    }>({ max_file_size: 0, recovery_only: false });
    const demoReadOnly = Boolean(config.demo_read_only ?? config.demo_mode);
    const [configLoad, setConfigLoad] = useState<"loading" | "ready" | "error">(
        "loading",
    );
    const [configError, setConfigError] = useState("");
    const [configReady, setConfigReady] = useState(false);
    const configGeneration = useRef(0);
    const loadConfig = useCallback(async () => {
        const generation = ++configGeneration.current;
        // Refreshing the same session must not unmount unsaved settings drafts.
        setConfigLoad((current) => (current === "ready" ? current : "loading"));
        setConfigError("");
        try {
            const value = await api.config();
            if (generation !== configGeneration.current) return;
            setConfig(value);
            setTimezone(value.timezone || "Asia/Kolkata");
            setConfigLoad("ready");
            setConfigReady(true);
        } catch (cause) {
            if (generation !== configGeneration.current) return;
            setConfigError(errorMessage(cause));
            setConfigLoad("error");
        }
    }, []);
    const [plainDirectory, setDirectory] = useState<Directory>({
        contents: {},
    });
    const [pages, setPages] = useState<FolderPages>(emptyFolderPages);
    // Rows and errors are displayed only under the listing that produced them.
    const [displayedKey, setDisplayedKey] = useState("");
    const [filterFailure, setFilterFailure] = useState("");
    const [pageError, setPageError] = useState("");
    const pagesRef = useRef(pages);
    pagesRef.current = pages;
    // The current folder listing's page fetcher; null while it first loads.
    const pageSource = useRef<{
        fetch: FetchPage;
        pending: Set<string>;
        onError: (error: unknown) => void;
    } | null>(null);
    const folderPage = useRef(0);
    const marked = useMarkedListing();
    const loadMarked = marked.load;
    const restoreVisitedMarkedPage = marked.restoreVisitedPage;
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
    const [loading, setLoading] = useState(true);
    const [loadFailure, setLoadFailure] = useState<{
        message: string;
        unavailable?: boolean;
    } | null>(null);
    const [lockedShare, setLockedShare] = useState("");
    const [refresh, setRefresh] = useState(0);
    const [metadataRefresh, setMetadataRefresh] = useState(0);
    const [dialog, setDialog] = useState<ActionDialogState | null>(null);
    const activeDialog = useRef(dialog);
    useLayoutEffect(() => {
        activeDialog.current = dialog;
    }, [dialog]);
    const [demoFilesReadOnly, setDemoFilesReadOnly] = useState(false);
    const [query, setQuery] = useState("");
    const [scopedSearch, setScopedSearch] = useState({
        view: location.view,
        query: location.position.query,
    });
    const scopedQuery =
        scopedSearch.view === location.view ? scopedSearch.query : "";
    const [searchOffset, setSearchOffset] = useState(searchHistoryOffset);
    const [searchSort, setSearchSort] = useState<FileSort>(
        location.position.sort ?? DEFAULT_FILE_SORT,
    );
    const [searchOrder, setSearchOrder] = useState<SortOrder>(
        location.position.order ?? defaultSortOrder(DEFAULT_FILE_SORT),
    );
    const [displayedSearchOffset, setDisplayedSearchOffset] = useState(0);
    const [searchMore, setSearchMore] = useState(false);
    const [searchCapped, setSearchCapped] = useState(false);
    const [searchItems, setSearchItems] = useState<DriveItem[]>([]);
    const [nextSearchOffset, setNextSearchOffset] = useState<number | null>(
        null,
    );
    const searchInput = useRef<HTMLInputElement>(null);
    const searchTrigger = useRef<HTMLButtonElement>(null);
    const [searchExpanded, setSearchExpanded] = useState(false);
    const requestedSearchFocus = useRef<{ select: boolean } | null>(null);
    const revealSearch = useCallback((select = false) => {
        setSearchExpanded(true);
        const input = searchInput.current;
        if (input && input.getClientRects().length) {
            input.focus();
            if (select) input.select();
        } else requestedSearchFocus.current = { select };
    }, []);
    const searchTimer = useRef<ReturnType<typeof setTimeout> | undefined>(
        undefined,
    );
    const searchComposing = useRef(false);
    const pendingRemovals = useRef(new Set<string>());
    const ownSearchNavigation = useRef<string | null>(null);
    const searchOrigin = useRef<string | null>(
        typeof window.history.state?.tgdriveSearchOrigin === "string"
            ? window.history.state.tgdriveSearchOrigin
            : null,
    );
    const lastFolder = useRef("/");
    const [toast, setToast] = useState<{
        message: string;
        error: boolean;
    } | null>(null);
    const [newOpen, setNewOpen] = useState(false);
    const newInvoker = useRef<HTMLButtonElement | null>(null);
    const closeNewMenu = useCallback(() => {
        setNewOpen(false);
        const invoker = newInvoker.current;
        const target =
            invoker?.isConnected && !invoker.closest("[inert]")
                ? invoker
                : document.getElementById("compact-new-button");
        target?.focus({ preventScroll: true });
    }, []);
    useEffect(() => {
        if (!newOpen) return;
        const menu = document.getElementById("new-menu");
        const buttons = () =>
            Array.from(
                menu?.querySelectorAll<HTMLButtonElement>(
                    "button:not(:disabled)",
                ) || [],
            );
        buttons()[0]?.focus();
        const keydown = (event: KeyboardEvent) => {
            if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                closeNewMenu();
                return;
            }
            if (!menu?.contains(event.target as Node)) return;
            if (event.key === "Tab") {
                closeNewMenu();
                return;
            }
            const actions = buttons();
            const current = actions.indexOf(
                document.activeElement as HTMLButtonElement,
            );
            let next = current;
            if (event.key === "ArrowDown")
                next = (current + 1) % actions.length;
            else if (event.key === "ArrowUp")
                next = (current + actions.length - 1) % actions.length;
            else if (event.key === "Home") next = 0;
            else if (event.key === "End") next = actions.length - 1;
            else return;
            event.preventDefault();
            actions[next]?.focus();
        };
        document.addEventListener("keydown", keydown, true);
        return () => document.removeEventListener("keydown", keydown, true);
    }, [closeNewMenu, newOpen]);
    const [mobileNav, setMobileNav] = useState(false);
    const navigationReturn = useRef<HTMLElement | null>(null);
    useEffect(() => {
        if (!mobileNav) return;
        const navigation = document.getElementById("drive-navigation");
        const controls = () =>
            Array.from(
                navigation?.querySelectorAll<HTMLElement>(
                    "a[href],button:not(:disabled),summary",
                ) || [],
            ).filter((element) => element.getClientRects().length > 0);
        (
            navigation?.querySelector<HTMLElement>('[aria-current="page"]') ||
            controls()[0]
        )?.focus({ preventScroll: true });
        const keydown = (event: KeyboardEvent) => {
            if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                setMobileNav(false);
            } else if (event.key === "Tab") {
                const available = controls();
                const first = available[0],
                    last = available.at(-1);
                if (
                    event.shiftKey &&
                    (document.activeElement === first ||
                        !navigation?.contains(document.activeElement))
                ) {
                    event.preventDefault();
                    last?.focus();
                } else if (
                    !event.shiftKey &&
                    (document.activeElement === last ||
                        !navigation?.contains(document.activeElement))
                ) {
                    event.preventDefault();
                    first?.focus();
                }
            }
        };
        document.addEventListener("keydown", keydown, true);
        return () => {
            document.removeEventListener("keydown", keydown, true);
            const target = navigationReturn.current;
            if (target?.isConnected) target.focus({ preventScroll: true });
        };
    }, [mobileNav]);

    const mobile = useMediaQuery(COMPACT_LAYOUT_QUERY, false, {
        getInitialValueInEffect: false,
    });
    const navigationDrawer = useMediaQuery(NAVIGATION_DRAWER_QUERY, false, {
        getInitialValueInEffect: false,
    });
    const routineUploadsInTabBar = useMediaQuery(
        "(max-height: 320px), (orientation: landscape) and (max-height: 440px) and (max-width: 1000px) and (pointer: coarse)",
        false,
        { getInitialValueInEffect: false },
    );
    useEffect(() => {
        if (!navigationDrawer) setMobileNav(false);
    }, [navigationDrawer]);
    const [crumbs, setCrumbs] = useState([ROOT_CRUMB]);
    const [crumbsExpanded, setCrumbsExpanded] = useState(false);
    useEffect(() => setCrumbsExpanded(false), [location.path]);
    const fileInput = useRef<HTMLInputElement>(null);
    const folderInput = useRef<HTMLInputElement>(null);
    const [folderSupported] = useState(
        () => "webkitdirectory" in document.createElement("input"),
    );
    const folderDestination = useRef({ path: "/", name: "My Files" });
    const [folderSelection, setFolderSelection] = useState<{
        files: File[];
        destination: string;
        name: string;
    } | null>(null);
    const currentPath = location.path;
    const isPublic = currentPath.startsWith("/share_");
    const publicShareLocked =
        isPublic && Boolean(lockedShare) && lockedShare === location.auth;
    const isSearch = currentPath.startsWith("/search_");
    const view = location.view;
    const [LoadedSettingsPage, setSettingsPage] = useState<
        | typeof import("../features/performance/PerformanceSettings").default
        | null
    >(null);
    const loadSettingsPage = useCallback(() => {
        if (LoadedSettingsPage) return;
        void import("../features/performance/PerformanceSettings")
            .catch(ownerPageUnavailable)
            .then(({ default: Page }) => setSettingsPage(() => Page));
    }, [LoadedSettingsPage]);
    useEffect(() => {
        if (authenticated && !isPublic && view === "settings")
            loadSettingsPage();
    }, [authenticated, isPublic, view, loadSettingsPage]);
    const SettingsPage = LoadedSettingsPage ?? OwnerPageLoading;
    const activeTool = TOOLS_NAVIGATION.links.find(
        (tool) => tool.view === view,
    );
    const [toolsOverride, setToolsOverride] = useState<{
        view: View;
        expanded: boolean;
    }>();
    const toolsExpanded =
        toolsOverride?.view === view
            ? toolsOverride.expanded
            : Boolean(activeTool);
    const sidebarScroll = useRef<HTMLDivElement>(null);
    useLayoutEffect(() => {
        const scroll = sidebarScroll.current;
        const active = scroll?.querySelector('[aria-current="page"]');
        if (
            (navigationDrawer && !mobileNav) ||
            !scroll ||
            !active?.getClientRects().length
        )
            return;
        const reveal = () => {
            const visible = scroll.getBoundingClientRect();
            const link = active.getBoundingClientRect();
            if (link.top < visible.top)
                scroll.scrollTop += link.top - visible.top;
            else if (link.bottom > visible.bottom)
                scroll.scrollTop += link.bottom - visible.bottom;
        };
        reveal();
        const resize = new ResizeObserver(reveal);
        resize.observe(scroll);
        return () => resize.disconnect();
    }, [
        authenticated,
        config.recovery_only,
        isPublic,
        navigationDrawer,
        mobileNav,
        view,
    ]);
    const searchLabel =
        view === "files"
            ? "Search Files and Folders"
            : view === "trash"
              ? "Search Trash"
              : view === "starred"
                ? "Search Starred"
                : view === "activity"
                  ? "Search Transfers"
                  : view === "shares"
                    ? "Search Shared Links"
                    : view === "preloads"
                      ? "Search cached files"
                      : "";
    useLayoutEffect(() => {
        const requested = requestedSearchFocus.current;
        const input = searchInput.current;
        if (!requested || !input?.getClientRects().length) return;
        requestedSearchFocus.current = null;
        input.focus();
        if (requested.select) input.select();
    }, [searchExpanded, mobile, query, searchLabel]);
    const isRecent = view === "recent";
    const isMarked = view === "trash" || view === "starred";
    const isFiles = view === "files" || isMarked || isRecent;
    const isPaged = (view === "files" && !isSearch) || isRecent;
    const folderKey = view + currentPath + location.auth;
    // A type filter belongs to the folder it was chosen in.
    const folderFilter =
        folderFilterState.path === folderKey ? folderFilterState.filter : "all";
    const listingScope =
        JSON.stringify([
            authenticated,
            view,
            currentPath,
            location.auth,
            isMarked ? scopedQuery : "",
        ]) + "\n";
    const sortPrefix =
        listingScope +
        JSON.stringify(
            isSearch
                ? [searchSort, searchOrder]
                : isMarked
                  ? [markedSort, markedOrder]
                  : isPaged && !isRecent
                    ? [folderSort, folderOrder]
                    : [],
        ) +
        "\n";
    const listingPrefix = sortPrefix + (isSearch ? searchOffset : 0) + "\n";
    const listingKey =
        listingPrefix + (isPaged || isMarked ? folderFilter : "");
    const markedSelectionKey = isMarked
        ? listingScope + folderFilter
        : undefined;
    const markedVisit = useMemo(
        () => ({ key: markedSelectionKey, view: isMarked ? view : undefined }),
        [isMarked, markedSelectionKey, view],
    );
    const activeMarkedVisit = useRef(markedVisit);
    useLayoutEffect(() => {
        activeMarkedVisit.current = markedVisit;
    }, [markedVisit]);
    const listingPending = displayedKey !== listingKey;
    const showingMarked = !listingPending && marked.key === listingKey;
    const historicalItem = location.previewFromListing
        ? location.previewId
        : location.returningToListing
          ? location.highlightId
          : "";
    useEffect(() => {
        if (isMarked && (!location.previewId || location.previewFromListing))
            restoreVisitedMarkedPage(
                listingKey,
                location.position.page,
                historicalItem,
            );
        // Restore the entry once, using the current listing key.
    }, [location.position, location.previewId]);
    useEffect(() => {
        if (showingMarked && !location.previewId)
            rememberListing({ page: marked.page });
    }, [showingMarked, marked.page, location.previewId]);
    const listingSort = isRecent
        ? "modified"
        : isSearch
          ? searchSort
          : isMarked
            ? markedSort
            : folderSort;
    const listingOrder = isRecent
        ? "desc"
        : isSearch
          ? searchOrder
          : isMarked
            ? markedOrder
            : folderOrder;
    const matchesSavedListing =
        (location.position.sort === undefined ||
            location.position.sort === listingSort) &&
        (location.position.order === undefined ||
            location.position.order === listingOrder) &&
        (location.position.filter === undefined ||
            location.position.filter === folderFilter) &&
        (!isMarked || location.position.query === scopedQuery);
    const restoredPage = matchesSavedListing ? location.position.page : 0;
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
    const changingType =
        isPaged && listingPending && displayedKey.startsWith(listingPrefix);
    const changingSort =
        listingPending &&
        (isPaged || isSearch) &&
        displayedKey.startsWith(listingScope) &&
        !displayedKey.startsWith(sortPrefix);
    const keepListing = changingType || changingSort;
    const localTypeRows = useMemo(
        () =>
            changingType &&
            !isRecent &&
            displayedKey === listingPrefix + "all" &&
            folderComplete(pages)
                ? pages.rows.filter(
                      (item): item is DriveItem =>
                          !!item && filterGroup(item) === folderFilter,
                  )
                : null,
        [
            changingType,
            displayedKey,
            folderFilter,
            isRecent,
            listingPrefix,
            pages,
        ],
    );
    useShareOpen(
        isPublic &&
            view === "files" &&
            !listingPending &&
            !loading &&
            !loadFailure &&
            lockedShare !== location.auth,
        location.auth,
        currentPath,
    );
    const directory = useMemo(
        () =>
            isMarked || (listingPending && !keepListing)
                ? { contents: {} }
                : isPaged
                  ? folderDirectory(pages)
                  : plainDirectory,
        [isMarked, listingPending, keepListing, isPaged, pages, plainDirectory],
    );
    const loadedListing = useRef<string | null>(null);
    const restoredPosition = useRef<ListingPosition | null>(null);
    const listingRefresh = useRef<ReturnType<
        typeof createListingRefreshQueue
    > | null>(null);
    const workspace = useRef<HTMLElement>(null);
    useLayoutEffect(() => {
        if (workspace.current) workspace.current.scrollTop = 0;
    }, [currentPath, view, location.settingsSection, searchOffset]);
    const items = useSyncExternalStore(transfers.subscribe, transfers.snapshot);
    const deletionProgress = useSyncExternalStore(
        transfers.subscribe,
        transfers.deletionSnapshot,
    );
    const activeCount = new Set(
        items
            .filter(
                (item) =>
                    !["completed", "error", "cancelled"].includes(item.state),
            )
            .map(transferTaskId),
    ).size;
    const [dismissedTransferNotice, setDismissedTransferNotice] = useState("");
    const [transferPanelCollapsed, setTransferPanelCollapsed] =
        useState<boolean>();
    const mobileTransfersButton = useRef<HTMLButtonElement>(null);
    const mobileIssueTasks = new Set(
        items
            .filter(
                (item) =>
                    item.initiatedHere &&
                    ["error", "awaiting_file"].includes(item.state),
            )
            .map(transferTaskId),
    );
    const mobileActiveTasks = new Set(
        items
            .filter(
                (item) =>
                    item.initiatedHere &&
                    ![
                        "completed",
                        "error",
                        "cancelled",
                        "awaiting_file",
                    ].includes(item.state),
            )
            .map(transferTaskId),
    );
    const mobileUploadIssues = mobileIssueTasks.size > 0;
    const mobileActiveCount = mobileActiveTasks.size;
    const transferNoticeKey = JSON.stringify([
        [...mobileActiveTasks].sort(),
        [...mobileIssueTasks].sort(),
    ]);
    const deviceUploadPending =
        authenticated === true && !isPublic && items.some(needsDeviceUpload);
    useEffect(() => {
        if (!deviceUploadPending) return;
        const beforeUnload = (event: BeforeUnloadEvent) => {
            event.preventDefault();
            event.returnValue = "";
        };
        window.addEventListener("beforeunload", beforeUnload);
        return () => window.removeEventListener("beforeunload", beforeUnload);
    }, [deviceUploadPending]);
    const notify = useCallback(
        (message: string, error = false) => setToast({ message, error }),
        [],
    );
    const endSession = useCallback(() => {
        setConfig((value) => ({
            ...value,
            demo_read_only: Boolean(value.demo_mode),
            demo_admin: false,
        }));
        setAuthenticated(false);
        setDialog(null);
        setFolderSelection(null);
        setDemoFilesReadOnly(false);
        setConfigLoad("loading");
        setConfigReady(false);
        void loadConfig();
    }, [loadConfig]);
    const listingRefreshAction = useManualRefresh(notify);
    useEffect(() => {
        if (
            !deletionProgress.completed ||
            deletionProgress.jobs.some(
                (job) =>
                    ![
                        "completed",
                        "cancelled",
                        "error",
                        "failed",
                        "interrupted",
                    ].includes(job.status),
            )
        )
            return;
        notify(
            "Permanently deleted " +
                deletionProgress.completed +
                (deletionProgress.completed === 1 ? " item." : " items."),
        );
        // Acknowledge the result once so later polls and page changes cannot replay it.
        transfers.dismissDeletionResult();
    }, [deletionProgress, notify]);
    const reload = useCallback(() => setRefresh((value) => value + 1), []);
    const markedMutation = useRef(0);
    const displayedMarkedMutation = useRef(0);
    const reloadAfterChange = useCallback(() => {
        markedMutation.current++;
        reload();
    }, [reload]);
    const invalidateMetadata = useCallback(() => {
        setMetadataRefresh((value) => value + 1);
    }, []);
    const reloadMetadata = useCallback(() => {
        invalidateMetadata();
        reloadAfterChange();
    }, [invalidateMetadata, reloadAfterChange]);
    const navigate = useCallback(
        (
            path: string,
            view: View = "files",
            auth = "",
            replace = false,
            state: Record<string, unknown> = {},
            settingsSection = "cache",
        ) => {
            clearTimeout(searchTimer.current);
            const params = new URLSearchParams();
            if (path !== "/")
                params.set(
                    "path",
                    path.startsWith("/search_") ? path : itemLink(path),
                );
            if (view !== "files" && view !== "trash") params.set("view", view);
            if (view === "settings") params.set("section", settingsSection);
            if (auth) params.set("auth", auth);
            const target = "/" + (params.size ? "?" + params.toString() : "");
            if (replace) window.history.replaceState(state, "", target);
            else window.history.pushState(state, "", target);
            setLocation(getLocation());
            setDialog(null);
            setNewOpen(false);
            navigationReturn.current = document.getElementById("main-content");
            setMobileNav(false);
        },
        [],
    );
    useEffect(() => {
        const pop = () => {
            clearTimeout(searchTimer.current);
            ownSearchNavigation.current = null;
            searchOrigin.current =
                typeof window.history.state?.tgdriveSearchOrigin === "string"
                    ? window.history.state.tgdriveSearchOrigin
                    : null;
            setSearchOffset(searchHistoryOffset());
            const next = getLocation();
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
            setLocation(
                !next.previewId && next.position.focus
                    ? {
                          ...next,
                          highlightId: next.position.focus,
                          returningToListing: true,
                      }
                    : next,
            );
            setDialog(null);
            setNewOpen(false);
            setMobileNav(false);
        };
        window.addEventListener("popstate", pop);
        return () => window.removeEventListener("popstate", pop);
    }, []);
    useEffect(() => {
        setConfigLoad("loading");
        setConfigReady(false);
        void loadConfig();
        return () => {
            ++configGeneration.current;
        };
    }, [isPublic, loadConfig]);
    useEffect(() => {
        if (isPublic) {
            setAuthenticated(false);
            return;
        }
        void api
            .session()
            .then((result) => setAuthenticated(result.authenticated))
            .catch(() => setAuthenticated(false));
    }, [isPublic]);
    useEffect(() => {
        if (authenticated !== true || isPublic) {
            setAdmissionPaused(false);
            setTelegramWarning(null);
            return;
        }
        return startStatusPolling((status) => {
            setAdmissionPaused(Boolean(status.admission_paused));
            const issues = status.telegram_issues ?? [];
            const detail =
                issues[0]?.detail ||
                (status.telegram_ready === false &&
                !status.demo &&
                !status.recovery_only
                    ? "No usable Telegram account is connected. Open Connections and Refresh to check bot tokens, Premium sessions and channel permissions. Existing files and saved upload progress are preserved."
                    : "");
            setTelegramWarning(
                detail
                    ? {
                          detail,
                          reconnecting:
                              issues.length > 0 &&
                              issues.every(
                                  (issue) =>
                                      issue.code === "TELEGRAM_RECONNECTING",
                              ),
                      }
                    : null,
            );
        });
    }, [authenticated, isPublic]);
    useEffect(() => {
        const saved = (event: Event) => {
            const detail = (
                event as CustomEvent<{ admission_paused?: boolean }>
            ).detail;
            setAdmissionPaused(Boolean(detail?.admission_paused));
            setNewOpen(false);
        };
        window.addEventListener("tgdrive:settings-saved", saved);
        return () =>
            window.removeEventListener("tgdrive:settings-saved", saved);
    }, []);
    useEffect(() => {
        transfers.setAdmissionPaused(admissionPaused);
    }, [admissionPaused]);
    useEffect(() => {
        transfers.setEnabled(
            authenticated === true && !isPublic && !config.recovery_only,
        );
        return () => transfers.setEnabled(false);
    }, [authenticated, isPublic, config.recovery_only]);
    useEffect(() => {
        const expired = () => {
            endSession();
            notify("Your session expired. Log in to continue.", true);
        };
        const filesChanged = (event: Event) => {
            if (
                view === "trash" &&
                (event as CustomEvent<{ deletion?: boolean }>).detail?.deletion
            )
                reloadAfterChange();
            else reload();
        };
        window.addEventListener("tgdrive:auth-required", expired);
        window.addEventListener("tgdrive:files-changed", filesChanged);
        return () => {
            window.removeEventListener("tgdrive:auth-required", expired);
            window.removeEventListener("tgdrive:files-changed", filesChanged);
        };
    }, [endSession, notify, reload, reloadAfterChange, view]);
    useEffect(() => {
        const refused = () => {
            setDialog(null);
            setFolderSelection(null);
            setNewOpen(false);
            setDemoFilesReadOnly(true);
        };
        window.addEventListener("tgdrive:demo-files-read-only", refused);
        return () =>
            window.removeEventListener("tgdrive:demo-files-read-only", refused);
    }, []);
    useEffect(() => {
        if (ownSearchNavigation.current === currentPath) {
            ownSearchNavigation.current = null;
        } else {
            setQuery(isSearch ? currentPath.slice(8) : "");
            setScopedSearch({
                view: location.view,
                query: listingPosition().query,
            });
            setSearchExpanded(false);
        }
        if (!isSearch && !isPublic && view === "files")
            lastFolder.current = currentPath;
    }, [isSearch, currentPath, isPublic, view]);
    useEffect(() => {
        if (!isSearch) return;
        window.history.replaceState(
            { ...window.history.state, tgdriveSearchOffset: searchOffset },
            "",
            window.location.href,
        );
    }, [isSearch, searchOffset]);
    useEffect(() => {
        const shortcut = (event: KeyboardEvent) => {
            if (
                isPublic ||
                !searchLabel ||
                authenticated !== true ||
                document.querySelector("dialog[open]")
            )
                return;
            const target = event.target as HTMLElement | null;
            const editing = target?.closest(
                "input,textarea,select,[contenteditable=true]",
            );
            const command =
                (event.ctrlKey || event.metaKey) &&
                !event.altKey &&
                event.key.toLowerCase() === "k";
            const slash =
                event.key === "/" &&
                !event.ctrlKey &&
                !event.metaKey &&
                !event.altKey;
            if (
                (!command && !slash) ||
                (editing && !(command && target === searchInput.current))
            )
                return;
            event.preventDefault();
            revealSearch(command);
        };
        window.addEventListener("keydown", shortcut);
        return () => {
            clearTimeout(searchTimer.current);
            window.removeEventListener("keydown", shortcut);
        };
    }, [authenticated, isPublic, searchLabel, revealSearch]);
    useEffect(() => {
        listingRefresh.current?.request();
    }, [refresh]);
    useEffect(() => {
        if (
            config.recovery_only ||
            (!authenticated && !isPublic) ||
            !isFiles ||
            publicShareLocked
        ) {
            loadedListing.current = null;
            setDisplayedKey("");
            setLoading(false);
            return;
        }
        const controller = new AbortController();
        // Keep the current table mounted when uploads update the same listing.
        let retryTimer: ReturnType<typeof setTimeout> | undefined;
        const retryNotice =
            "Could not update your files. Retrying automatically.";
        const queue = createListingRefreshQueue(async () => {
            if (controller.signal.aborted) return false;
            clearTimeout(retryTimer);
            const background = loadedListing.current === listingKey;
            const savedPage =
                !background && restoredPosition.current !== location.position
                    ? restoredPage
                    : 0;
            setFilterFailure("");
            if (!background) loadedListing.current = null;
            setLoading(!background);
            setLoadFailure(null);
            setPageError("");
            if (isPaged) {
                pageSource.current = background ? pageSource.current : null;
                const base = {
                    parent_id: isPublic
                        ? "/" +
                          (currentPath
                              .slice(7)
                              .split("/")
                              .filter(Boolean)
                              .at(-1) || "")
                        : currentPath,
                    sort: folderSort === "modified" ? "date" : folderSort,
                    order: folderOrder,
                    type: folderFilter === "all" ? undefined : folderFilter,
                } satisfies Omit<NodeQuery, "limit">;
                // shortcut: Recent ignores offset and around (it has neither);
                // its pages are only ever reached by continuing the cursor.
                const fetchPage: FetchPage = (request) =>
                    isRecent
                        ? api.recent(
                              {
                                  type: base.type,
                                  cursor: request.cursor,
                                  limit: 100,
                              },
                              controller.signal,
                          )
                        : isPublic
                          ? api.sharedNodes(
                                { ...base, ...request },
                                location.auth,
                                controller.signal,
                            )
                          : api.nodes(
                                { ...base, ...request },
                                controller.signal,
                            );
                const loadFolder = async () => {
                    let next = await loadPrefix(
                        background ? pagesRef.current : emptyFolderPages,
                        fetchPage,
                        isRecent ? (savedPage + 1) * 100 : undefined,
                    );
                    const target = location.highlightId;
                    // Recent has no item lookup. Check the adjoining page when an
                    // insertion has shifted the row just beyond the saved page.
                    if (
                        !background &&
                        isRecent &&
                        target &&
                        next.cursor &&
                        !next.rows.some((row) => row?.id === target)
                    ) {
                        const request = { cursor: next.cursor, limit: 100 };
                        const adjacent = await fetchPage(request).catch(
                            () => null,
                        );
                        if (adjacent) next = applyPage(next, request, adjacent);
                    }
                    let wanted = Math.min(
                        background ? folderPage.current : savedPage,
                        Math.max(0, Math.ceil(next.total / 100) - 1),
                    );
                    if (
                        !background &&
                        !changingType &&
                        !isRecent &&
                        target &&
                        !next.rows.some((item) => item?.id === target)
                    ) {
                        // "Show in folder" for an item beyond the first rows.
                        const found = await fetchPage({
                            around: target,
                            limit: 1,
                        }).catch(() => null);
                        if (found?.index !== undefined)
                            wanted = Math.floor(found.index / 100);
                    }
                    const request = pageRequest(next, wanted);
                    if (request)
                        next = applyPage(
                            next,
                            request,
                            await fetchPage(request),
                        );
                    return next;
                };
                return await loadFolder()
                    .then((next) => {
                        if (controller.signal.aborted) return false;
                        loadedListing.current = listingKey;
                        restoredPosition.current = location.position;
                        setToast((current) =>
                            current?.message === retryNotice ? null : current,
                        );
                        const merged = reconcilePages(pagesRef.current, next);
                        pagesRef.current = merged;
                        setPages(merged);
                        setDisplayedKey(listingKey);
                        pageSource.current = {
                            fetch: fetchPage,
                            pending: new Set(),
                            onError(error) {
                                const shareFailure = isPublic
                                    ? publicShareFailure(error)
                                    : null;
                                if (
                                    shareFailure &&
                                    shareFailure.kind !== "retry"
                                ) {
                                    failed(error, false);
                                } else {
                                    setPageError(
                                        shareFailure?.message ??
                                            errorMessage(error),
                                    );
                                }
                            },
                        };
                        return true;
                    })
                    .catch((error) => failed(error, background))
                    .finally(() => {
                        if (!controller.signal.aborted) setLoading(false);
                    });
            }
            const publish = (update: () => void) => {
                if (controller.signal.aborted) return false;
                update();
                loadedListing.current = listingKey;
                restoredPosition.current = location.position;
                setDisplayedKey(listingKey);
                setToast((current) =>
                    current?.message === retryNotice ? null : current,
                );
                return true;
            };
            const loadResults = async () => {
                if (view === "starred" || view === "trash") {
                    const mutation = markedMutation.current;
                    const loaded = await loadMarked(
                        listingKey,
                        view,
                        {
                            q: scopedQuery,
                            sort:
                                markedSort === "modified" ? "date" : markedSort,
                            order: markedOrder,
                            type:
                                folderFilter === "all"
                                    ? undefined
                                    : folderFilter,
                        },
                        controller.signal,
                        background &&
                            mutation === displayedMarkedMutation.current,
                        false,
                        savedPage,
                        historicalItem,
                    );
                    return (
                        loaded &&
                        publish(() => {
                            displayedMarkedMutation.current = mutation;
                        })
                    );
                }
                const result = await api.search(
                    currentPath.slice(8),
                    searchOffset,
                    searchSort === "modified" ? "date" : searchSort,
                    controller.signal,
                    searchOrder,
                );
                return publish(() => {
                    setDisplayedSearchOffset(searchOffset);
                    setSearchMore(result.has_more);
                    setSearchCapped(Boolean(result.capped));
                    setNextSearchOffset(result.next_offset);
                    setSearchItems((previous) =>
                        reconcileDriveItems(previous, result.items),
                    );
                    if (!result.items.length && searchOffset > 0)
                        setSearchOffset(0);
                    setDirectory((previous) =>
                        reconcileDirectory(previous, {
                            name: "Search Results",
                            contents: Object.fromEntries(
                                result.items.map((item) => [item.id, item]),
                            ),
                        }),
                    );
                });
            };
            return await loadResults()
                .catch((error) => failed(error, background))
                .finally(() => {
                    if (!controller.signal.aborted) setLoading(false);
                });
        });
        const failed = (error: unknown, background: boolean) => {
            if (
                controller.signal.aborted ||
                (error instanceof Error && error.name === "AbortError")
            )
                return false;
            const shareFailure = isPublic ? publicShareFailure(error) : null;
            if (shareFailure && shareFailure.kind !== "retry") {
                // Reject any other page still loading with the old access.
                controller.abort();
                pageSource.current = null;
                setLoading(false);
                setDialog(null);
                if (shareFailure.kind === "password")
                    setLockedShare(location.auth);
            }
            const status = error instanceof ApiError ? error.status : 0;
            const temporary =
                !status || status === 408 || status === 429 || status >= 500;
            if (keepListing && !background && temporary) {
                setFilterFailure(shareFailure?.message ?? errorMessage(error));
                return false;
            }
            if (background && temporary) {
                notify(retryNotice, true);
                retryTimer = setTimeout(reload, 3000);
                return false;
            }
            loadedListing.current = null;
            setDisplayedKey(listingKey);
            if (isSearch) {
                setSearchItems([]);
                setSearchMore(false);
                setSearchCapped(false);
                setNextSearchOffset(null);
            }
            setLoadFailure({
                unavailable: shareFailure?.kind === "unavailable",
                message: shareFailure?.message ?? errorMessage(error),
            });
            setDirectory({ contents: {} });
            pagesRef.current = emptyFolderPages;
            setPages(emptyFolderPages);
            return false;
        };
        listingRefresh.current = queue;
        queue.request();
        return () => {
            clearTimeout(retryTimer);
            controller.abort();
            pageSource.current = null;
            queue.dispose();
            if (listingRefresh.current === queue) listingRefresh.current = null;
        };
    }, [
        authenticated,
        isPublic,
        isFiles,
        isSearch,
        currentPath,
        location.auth,
        searchOffset,
        searchSort,
        searchOrder,
        scopedQuery,
        listingKey,
        notify,
        config.recovery_only,
        publicShareLocked,
        reload,
        isPaged,
        folderSort,
        markedSort,
        markedOrder,
        loadMarked,
        folderOrder,
        folderFilter,
    ]);
    const ensurePage = useCallback((page: number) => {
        folderPage.current = page;
        if (!getLocation().previewId) rememberListing({ page });
        const source = pageSource.current;
        const request = source && pageRequest(pagesRef.current, page);
        if (!source || !request) return;
        const key = JSON.stringify(request);
        if (source.pending.has(key)) return;
        source.pending.add(key);
        setPageError("");
        void source
            .fetch(request)
            .then((result) => {
                if (pageSource.current === source)
                    setPages((current) => applyPage(current, request, result));
            })
            .catch((error) => {
                if (pageSource.current === source) source.onError(error);
            })
            .finally(() => source.pending.delete(key));
    }, []);
    const highlightLookup = useRef<{
        source: NonNullable<typeof pageSource.current>;
    } | null>(null);
    useLayoutEffect(() => {
        highlightLookup.current = null;
    }, [listingKey, location.highlightId]);
    useEffect(() => {
        // Same-folder reveal doesn't trigger a listing reload. Follow the
        // currently owned fetcher if a refresh replaces it mid-lookup.
        const target = location.highlightId;
        if (
            !target ||
            loading ||
            !isPaged ||
            isRecent ||
            pages.rows.some((item) => item?.id === target)
        )
            return;
        const lookup = () => {
            const source = pageSource.current;
            if (!source || highlightLookup.current?.source === source) return;
            const request = { source };
            highlightLookup.current = request;
            void source
                .fetch({ around: target, limit: 1 })
                .catch(() => null)
                .then((found) => {
                    if (highlightLookup.current !== request) return;
                    if (pageSource.current !== source) lookup();
                    else if (found?.index !== undefined)
                        ensurePage(Math.floor(found.index / 100));
                });
        };
        lookup();
    }, [
        location.highlightId,
        listingKey,
        loading,
        isPaged,
        isRecent,
        pages,
        ensurePage,
    ]);
    const previewLookup = useRef("");
    useEffect(() => {
        if (!isFiles || isSearch || view === "trash" || view === "starred")
            return;
        // The server returns the folder's breadcrumbs with its listing, so the
        // path never needs one request per ancestor, at any depth.
        const trail = directory.breadcrumbs || [];
        if (isPublic)
            setCrumbs(
                trail.map((crumb, index) => ({
                    path: "/share_" + crumb.id,
                    name: index ? crumb.name : "Shared Files",
                })),
            );
        else
            setCrumbs([
                ROOT_CRUMB,
                ...trail.slice(1).map((crumb) => ({
                    path: "/" + crumb.id,
                    name: crumb.name,
                })),
            ]);
    }, [directory.breadcrumbs, isPublic, isFiles, isSearch, view]);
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
        if (item?.type === "file") setDialog({ type: "preview", item });
        const source = pageSource.current;
        const lookup = listingKey + location.previewId;
        if (item || !isPaged || !source || previewLookup.current === lookup)
            return;
        // A preview link to an item beyond the loaded rows.
        previewLookup.current = lookup;
        let active = true;
        void source
            .fetch({ around: location.previewId, limit: 1 })
            .then((page) => {
                const found = page.items[0];
                // A refresh replaces the page source, so match the request instead.
                if (
                    active &&
                    previewLookup.current === lookup &&
                    found?.id === location.previewId &&
                    found.type === "file"
                )
                    setDialog({ type: "preview", item: found });
            })
            .catch(() => {});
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
    ]);
    const closeDialog = () => {
        if (dialog?.type !== "preview") {
            if (
                dialog &&
                !isMarked &&
                !["url", "torrent", "prepare", "archive", "extract"].includes(
                    dialog.type,
                )
            )
                reloadMetadata();
            setDialog(null);
            return;
        }
        setDialog(null);
        if (window.history.state?.tgdrivePreview) {
            window.history.back();
        } else {
            const url = new URL(window.location.href);
            url.searchParams.delete("preview");
            window.history.replaceState({}, "", url.pathname + url.search);
            setLocation(getLocation());
        }
    };
    const title =
        view === "starred" || view === "logs"
            ? view === "logs"
                ? "Logs"
                : "Starred"
            : isRecent
              ? "Recent"
              : view === "preloads"
                ? "Preloads"
                : view === "performance"
                  ? "Performance"
                  : view === "trash"
                    ? "Trash"
                    : view === "activity"
                      ? "Transfers"
                      : view === "shares"
                        ? "Shared Links"
                        : view === "connections"
                          ? "Connections"
                          : view === "storage"
                            ? "Backups"
                            : view === "settings"
                              ? "Settings"
                              : isSearch
                                ? "Search Results"
                                : isPublic
                                  ? directory.name && directory.name !== "/"
                                      ? directory.name
                                      : "Shared Files"
                                  : currentPath === "/"
                                    ? "My Files"
                                    : directory.name || "Folder";
    useEffect(() => {
        document.title =
            (config.recovery_only ? "Storage recovery" : title) + " · TGDrive";
    }, [title, config.recovery_only]);
    const destination = isSearch || view === "trash" ? "/" : currentPath;
    const addFiles = (files: File[]) => {
        if (!authenticated || isPublic) return;
        if (admissionPaused) {
            notify(
                "File changes and new uploads are paused. You can still browse, preview and download.",
                true,
            );
            return;
        }
        const rejected = transfers.add(
            files,
            destination,
            config.max_file_size || Number.MAX_SAFE_INTEGER,
        );
        if (rejected.length) notify(rejected.join("; "), true);
        setNewOpen(false);
    };
    const pickFiles = () => {
        if (newOpen) closeNewMenu();
        if (admissionPaused) {
            notify(
                "File changes and new uploads are paused. You can still browse, preview and download.",
                true,
            );
            return;
        }
        if (destination !== currentPath)
            notify("Files will be uploaded to My Files.");
        fileInput.current?.click();
    };
    const pickFolder = () => {
        if (!authenticated || isPublic) return;
        if (admissionPaused) {
            notify(
                "File changes and new uploads are paused. You can still browse, preview and download.",
                true,
            );
            return;
        }
        closeNewMenu();
        folderDestination.current = {
            path: destination,
            name:
                destination === currentPath && view === "files" && !isSearch
                    ? title
                    : "My Files",
        };
        if (!folderSupported) {
            setFolderSelection({
                files: [],
                destination,
                name: folderDestination.current.name,
            });
            return;
        }
        folderInput.current?.click();
    };
    const locateTransfer = async (item: Transfer, folder = false) => {
        if (item.state !== "completed") return;
        try {
            const destination = folder
                ? transferFolderDestination(item)
                : item.destination;
            const target = await api.transferLocation(
                folder ? undefined : item.jobId,
                destination,
                !folder &&
                    !["torrent", "extract"].includes(item.kind || "") &&
                    item.state === "completed",
            );
            if (!target.available || !target.folder_path) {
                notify(
                    target.reason || "Location is no longer available",
                    true,
                );
                return;
            }
            let parent = target.folder_path;
            let highlight = target.item_id || "";
            if (folder && parent !== "/") {
                highlight = parent.split("/").pop() || "";
                parent = parent.slice(0, parent.lastIndexOf("/")) || "/";
            }
            navigate(parent, "files", "", false, {
                tgdriveHighlight: highlight,
                tgdriveReveal: true,
            });
        } catch (cause) {
            notify(errorMessage(cause), true);
        }
    };
    const finishListingReturn = useCallback(() => {
        setLocation((current) =>
            current.returningToListing
                ? { ...current, highlightId: "", returningToListing: false }
                : current,
        );
    }, []);
    const open = (item: DriveItem) => {
        rememberListing({ focus: item.id });
        if (item.type === "folder") {
            navigate(
                (isPublic ? "/share_" : "/") + item.id,
                "files",
                location.auth,
            );
        } else {
            const url = new URL(window.location.href);
            if (isRecent) {
                url.search = new URLSearchParams({
                    path: itemLink(item.path),
                }).toString();
            }
            url.searchParams.set("preview", item.id);
            window.history.pushState(
                isRecent
                    ? { tgdrivePreview: true }
                    : { ...window.history.state, tgdrivePreview: true },
                "",
                url.pathname + url.search,
            );
            setLocation(getLocation());
            setDialog({ type: "preview", item });
        }
    };
    const action = async (
        type: "trash" | "restore" | "delete",
        targets: DriveItem[],
        allowPublic = false,
    ) => {
        const removals = pendingRemovals.current;
        if (type !== "restore") {
            targets = targets.filter((item) => !removals.has(itemPath(item)));
            if (!targets.length) return;
            targets.forEach((item) => removals.add(itemPath(item)));
            notify(
                type === "delete" ? "Requesting deletion…" : "Moving to Trash…",
            );
        }
        const updateMarkedSelection = () =>
            markedVisit.key !== undefined &&
            activeMarkedVisit.current === markedVisit;
        const refreshAfterAction = () => {
            if (
                type === "delete" &&
                activeMarkedVisit.current.view === "starred"
            ) {
                invalidateMetadata();
                reload();
            } else {
                reloadMetadata();
            }
        };
        let acceptedDeletion = false;
        const targetNames = new Map(
            targets.map((item) => [itemPath(item), item.name]),
        );
        try {
            const response = await api.bulk(
                targets.map(itemPath),
                type,
                allowPublic,
            );
            if (type === "delete") {
                const accepted = new Set(
                    (response.results || [])
                        .filter((result) => result.id)
                        .map((result) => result.path),
                );
                acceptedDeletion = accepted.size > 0;
                if (acceptedDeletion && updateMarkedSelection()) {
                    marked.drop((item) => accepted.has(itemPath(item)));
                    marked.clearSelection();
                }
                const next = removeRows(pagesRef.current, (item) =>
                    accepted.has(itemPath(item)),
                );
                pagesRef.current = next;
                setPages(next);
                setDirectory((current) => ({
                    ...current,
                    contents: Object.fromEntries(
                        Object.entries(current.contents).filter(
                            ([, item]) => !accepted.has(itemPath(item)),
                        ),
                    ),
                }));
                transfers.trackDeletions(
                    (response.results || []).flatMap((result) =>
                        result.id
                            ? [
                                  {
                                      id: result.id,
                                      name:
                                          targetNames.get(result.path) ||
                                          "Item",
                                  },
                              ]
                            : [],
                    ),
                );
            }
            const failed =
                response.results?.filter(
                    (result) => result.error || result.status === "error",
                ) || [];
            if (failed.length)
                throw new Error(
                    failed.length +
                        " item(s) could not be processed. " +
                        (isMarked
                            ? failed
                                  .map(
                                      (failure) =>
                                          targetNames.get(failure.path) ??
                                          failure.path,
                                  )
                                  .join(", ") + ". "
                            : "") +
                        (failed[0].error || "Refresh and try again."),
                );
            if (type !== "delete" && updateMarkedSelection()) {
                const accepted = new Set(targets.map(itemPath));
                const trashedFolders =
                    type === "trash"
                        ? targets
                              .filter((item) => item.type === "folder")
                              .map((item) => itemPath(item) + "/")
                        : [];
                marked.drop((item) => {
                    const path = itemPath(item);
                    return (
                        accepted.has(path) ||
                        trashedFolders.some((folder) => path.startsWith(folder))
                    );
                });
                marked.clearSelection();
            }
            notify(
                type === "trash"
                    ? "Moved to trash. Public access has been removed."
                    : type === "restore"
                      ? "Restored to your drive."
                      : "Deletion started.",
            );
            refreshAfterAction();
        } catch (error) {
            if (
                type === "restore" &&
                error instanceof ApiError &&
                error.code.includes("PUBLIC_EXPOSURE")
            ) {
                if (!allowPublic) {
                    if (activeDialog.current)
                        notify(
                            "Restore needs confirmation. Close the open dialog and try Restore again in Trash.",
                            true,
                        );
                    else if (!isMarked || updateMarkedSelection())
                        setDialog({ type: "restore", items: targets });
                    else
                        notify(
                            "Restore needs confirmation. Try Restore again in Trash.",
                            true,
                        );
                }
            } else if (!allowPublic) notify(errorMessage(error), true);
            if (
                !isMarked ||
                acceptedDeletion ||
                (error instanceof ApiError &&
                    (!error.status || error.status >= 500))
            )
                refreshAfterAction();
            throw error;
        } finally {
            if (type !== "restore")
                targets.forEach((item) => removals.delete(itemPath(item)));
        }
    };
    const clearSearch = () => {
        clearTimeout(searchTimer.current);
        setQuery("");
        setScopedSearch({ view, query: "" });
        setSearchOffset(0);
        if (view === "files" && isSearch) {
            const origin = searchOrigin.current || lastFolder.current;
            searchOrigin.current = null;
            ownSearchNavigation.current = null;
            navigate(origin, "files", "", true);
        }
        searchInput.current?.focus();
    };
    const applySearch = (raw: string, commit = false) => {
        const term = raw.trim().normalize("NFC");
        if (!term) {
            clearSearch();
            return;
        }
        if ([...term].length > 255) {
            notify("Search names with at most 255 characters.", true);
            return;
        }
        if (view !== "files") {
            setScopedSearch({ view, query: term });
            return;
        }
        const path = "/search_" + term;
        if (path === currentPath && view === "files") return;
        if (!isSearch)
            searchOrigin.current =
                view === "files" ? currentPath : lastFolder.current;
        const origin = searchOrigin.current || "/";
        ownSearchNavigation.current = path;
        setSearchOffset(0);
        navigate(path, "files", "", isSearch && !commit, {
            tgdriveSearchOrigin: origin,
        });
    };
    const changeSearch = (value: string) => {
        setQuery(value);
        clearTimeout(searchTimer.current);
        if (searchComposing.current) return;
        if (!value.trim()) {
            clearSearch();
            return;
        }
        searchTimer.current = setTimeout(() => applySearch(value), 300);
    };
    const onSearch = (event: FormEvent) => {
        event.preventDefault();
        if (searchComposing.current) return;
        clearTimeout(searchTimer.current);
        applySearch(query, true);
    };
    const navigationLink = (item: {
        view: View;
        label: string;
        icon: typeof HardDrive;
        path?: string;
        section?: string;
    }) => {
        if (item.view === "logs" && (!configReady || demoReadOnly)) return null;
        const params = new URLSearchParams();
        if (item.view === "trash") params.set("path", "/trash");
        else if (item.view !== "files") params.set("view", item.view);
        if (item.section) params.set("section", item.section);
        const current =
            view === item.view &&
            (!item.section || location.settingsSection === item.section);
        const onSettingsIntent =
            item.view === "settings" && !item.section
                ? loadSettingsPage
                : undefined;
        return (
            <a
                key={item.label}
                href={"/" + (params.size ? "?" + params.toString() : "")}
                aria-current={current ? "page" : undefined}
                onPointerEnter={onSettingsIntent}
                onFocus={onSettingsIntent}
                onClick={(event) => {
                    if (!handleLocalLink(event)) return;
                    navigate(
                        item.path || "/",
                        item.view,
                        "",
                        false,
                        {},
                        item.section,
                    );
                }}
            >
                <item.icon size={19} aria-hidden="true" />
                <span>{item.label}</span>
                {item.view === "activity" && activeCount > 0 && (
                    <span className="nav-count">{activeCount}</span>
                )}
            </a>
        );
    };
    const pageHeading = (
        <div className="page-heading">
            <div>
                {isFiles &&
                    (!listingPending || keepListing) &&
                    !isSearch &&
                    view !== "trash" &&
                    view !== "starred" &&
                    !isRecent &&
                    crumbs.length > 1 && (
                        <nav className="breadcrumbs" aria-label="Breadcrumb">
                            {crumbs.slice(0, -1).map((crumb, index, shown) =>
                                // Deep paths show the first and last two
                                // folders; the button reveals the rest.
                                !crumbsExpanded &&
                                shown.length > 5 &&
                                index > 0 &&
                                index < shown.length - 2 ? (
                                    index === 1 && (
                                        <span key="collapsed">
                                            <ChevronRight
                                                size={14}
                                                aria-hidden="true"
                                            />
                                            <button
                                                type="button"
                                                className="text-button"
                                                aria-label={
                                                    "Show " +
                                                    (shown.length - 3) +
                                                    " hidden folders"
                                                }
                                                onClick={() =>
                                                    setCrumbsExpanded(true)
                                                }
                                            >
                                                …
                                            </button>
                                        </span>
                                    )
                                ) : (
                                    <span key={crumb.path}>
                                        {index > 0 && (
                                            <ChevronRight
                                                size={14}
                                                aria-hidden="true"
                                            />
                                        )}
                                        <a
                                            href={
                                                "/?" +
                                                new URLSearchParams({
                                                    path: crumb.path,
                                                    ...(location.auth
                                                        ? {
                                                              auth: location.auth,
                                                          }
                                                        : {}),
                                                })
                                            }
                                            onClick={(event) => {
                                                if (!handleLocalLink(event))
                                                    return;
                                                navigate(
                                                    crumb.path,
                                                    "files",
                                                    location.auth,
                                                );
                                            }}
                                            aria-current={
                                                index === crumbs.length - 1
                                                    ? "page"
                                                    : undefined
                                            }
                                        >
                                            {crumb.name}
                                        </a>
                                    </span>
                                ),
                            )}
                        </nav>
                    )}
                <div className="page-title-line">
                    <h1 title={isFiles ? title : undefined}>{title}</h1>
                    {config.demo_data && (
                        <span
                            className="demo-marker"
                            title="Synthetic local preview content and metrics"
                        >
                            Demo
                        </span>
                    )}
                </div>
                {isSearch && (
                    <p className="page-subtitle">
                        Files and folders matching “{currentPath.slice(8)}”
                        across your drive
                    </p>
                )}
                {view === "trash" && (
                    <p className="page-subtitle">
                        Trashed items cannot be opened through public links.
                    </p>
                )}
            </div>
            {!isPublic && searchLabel && mobile && (
                <button
                    ref={searchTrigger}
                    type="button"
                    className="icon-button compact-search-trigger"
                    aria-label={searchLabel}
                    aria-controls="page-search-form"
                    aria-expanded={searchExpanded || Boolean(query)}
                    onClick={() => revealSearch()}
                >
                    <Search size={19} aria-hidden="true" />
                </button>
            )}
            {!isPublic && searchLabel && (
                <form
                    id="page-search-form"
                    hidden={mobile && !searchExpanded && !query}
                    className={
                        "search-form" +
                        (isSearch && loading ? " search-pending" : "")
                    }
                    role="search"
                    aria-label={searchLabel}
                    onSubmit={onSearch}
                    onBlur={(event) => {
                        if (
                            mobile &&
                            !query &&
                            !event.currentTarget.contains(event.relatedTarget)
                        )
                            setSearchExpanded(false);
                    }}
                    aria-busy={isSearch && loading}
                >
                    <button
                        type="submit"
                        className="icon-button"
                        aria-label="Search"
                    >
                        <Search size={18} aria-hidden="true" />
                    </button>
                    <label className="sr-only" htmlFor="file-search">
                        {searchLabel}
                    </label>
                    <input
                        id="file-search"
                        ref={searchInput}
                        type="search"
                        maxLength={255}
                        aria-describedby="search-help"
                        value={query}
                        onFocus={() => setSearchExpanded(true)}
                        onChange={(event) => changeSearch(event.target.value)}
                        onCompositionStart={() => {
                            searchComposing.current = true;
                            clearTimeout(searchTimer.current);
                        }}
                        onCompositionEnd={(event) => {
                            searchComposing.current = false;
                            changeSearch(event.currentTarget.value);
                        }}
                        onKeyDown={(event) => {
                            if (
                                event.key === "Escape" &&
                                !searchComposing.current
                            ) {
                                event.preventDefault();
                                clearSearch();
                                if (mobile) {
                                    requestedSearchFocus.current = null;
                                    setSearchExpanded(false);
                                    searchTrigger.current?.focus();
                                }
                            }
                        }}
                        placeholder={searchLabel}
                    />
                    <span id="search-help" className="sr-only">
                        {view === "files"
                            ? "Search names across your drive. Press Escape to return to the previous folder."
                            : "Search this page. Press Escape to clear the search."}
                    </span>
                    {mobile && !query && (
                        <button
                            className="icon-button"
                            type="button"
                            aria-label="Close Search"
                            onClick={() => {
                                requestedSearchFocus.current = null;
                                setSearchExpanded(false);
                                searchTrigger.current?.focus();
                            }}
                        >
                            <X size={17} aria-hidden="true" />
                        </button>
                    )}
                    {query && (
                        <button
                            className="icon-button"
                            type="button"
                            aria-label="Clear Search"
                            onClick={clearSearch}
                        >
                            <X size={17} />
                        </button>
                    )}
                </form>
            )}
            {(!navigationDrawer || isPublic) && !mobile && <ThemeControl />}
        </div>
    );
    const configGate = (
        <div
            className="deployment-config-state settings-section"
            role={configLoad === "error" ? "alert" : "status"}
            aria-busy={configLoad === "loading"}
        >
            {configLoad === "error" ? (
                <>
                    <p>
                        Configuration and management are unavailable until
                        TGDrive’s configuration can be loaded. You can continue
                        using file features.
                    </p>
                    <p className="settings-help">{configError}</p>
                    <button
                        type="button"
                        className="secondary-button"
                        onClick={() => void loadConfig()}
                    >
                        Try Again
                    </button>
                </>
            ) : (
                <div
                    className="config-skeleton"
                    role="status"
                    aria-label="Loading configuration"
                >
                    <span className="sr-only">Loading configuration…</span>
                    <span
                        className="skeleton-block"
                        style={{ height: "80px", borderRadius: "10px" }}
                    />
                </div>
            )}
        </div>
    );
    if (publicShareLocked)
        return (
            <SharedUnlock
                key={location.auth}
                auth={location.auth}
                onUnlocked={() => setLockedShare("")}
            />
        );
    if (authenticated === null && !isPublic)
        return (
            <div className="startup" role="status">
                <BrandLogo size="large" />
                <span className="startup-status">
                    <span className="startup-pulse" />
                    <span className="sr-only">Opening TGDrive…</span>
                </span>
            </div>
        );
    if (authenticated === false && !isPublic)
        return (
            <>
                <Login
                    onSuccess={() => {
                        setConfigLoad("loading");
                        setConfigReady(false);
                        void loadConfig();
                        setAuthenticated(true);
                        reload();
                        setToast(null);
                    }}
                />
                {toast && <Toast toast={toast} close={() => setToast(null)} />}
            </>
        );
    const logsPage = demoReadOnly ? (
        <ErrorNotice message="Logs are available to the owner." />
    ) : (
        <Suspense fallback={<OwnerPageLoading />}>
            <OwnerLogs onNotice={notify} />
        </Suspense>
    );
    if (config.recovery_only && !isPublic)
        return (
            <div className="channel-recovery-shell">
                <header className="channel-recovery-topbar">
                    <a href="/" className="brand">
                        <BrandLogo />
                    </a>
                    <div>
                        {!demoReadOnly && (
                            <a
                                className="text-button"
                                href={view === "logs" ? "/" : "/?view=logs"}
                            >
                                {view === "logs" ? "Storage recovery" : "Logs"}
                            </a>
                        )}
                        <ThemeControl />
                        <SidebarLogout onLoggedOut={endSession} />
                    </div>
                </header>
                <main id="main-content" className="channel-recovery-main">
                    {view === "logs" ? (
                        <>
                            <h1>Logs</h1>
                            {logsPage}
                        </>
                    ) : (
                        <>
                            <h1>Storage recovery</h1>
                            <p className="channel-recovery-intro">
                                File changes are paused. Preserve your backups
                                and ENCRYPTION_KEY. Review the recovery status
                                and available actions below.
                            </p>
                            {configLoad === "ready" ? (
                                <Suspense fallback={<OwnerPageLoading />}>
                                    <ChannelBackup
                                        recoveryOnly
                                        demoMode={demoReadOnly}
                                        onNotice={notify}
                                    />
                                </Suspense>
                            ) : (
                                configGate
                            )}
                        </>
                    )}
                </main>
                {toast && <Toast toast={toast} close={() => setToast(null)} />}
            </div>
        );
    return (
        <div
            className={"app-shell " + (isPublic ? "public-shell" : "")}
            data-tablet-drawer={
                (navigationDrawer && !mobile && !isPublic) || undefined
            }
        >
            <a className="skip-link" href="#main-content">
                Skip to main content
            </a>
            {!isPublic && (
                <aside
                    id="drive-navigation"
                    role={navigationDrawer && mobileNav ? "dialog" : undefined}
                    aria-modal={
                        navigationDrawer && mobileNav ? true : undefined
                    }
                    className={"sidebar " + (mobileNav ? "nav-open" : "")}
                    aria-label="Drive navigation"
                    inert={navigationDrawer && !mobileNav}
                    data-drawer={navigationDrawer || undefined}
                >
                    <a
                        className="brand"
                        href="/"
                        onClick={(event) => {
                            if (handleLocalLink(event)) navigate("/");
                        }}
                    >
                        <BrandLogo />
                    </a>
                    {navigationDrawer && (
                        <div className="mobile-nav-heading">
                            <span className="mobile-drawer-brand">
                                <BrandLogo />
                            </span>
                            <button
                                className="icon-button"
                                aria-label="Close Navigation"
                                onClick={() => setMobileNav(false)}
                            >
                                <X size={20} aria-hidden="true" />
                            </button>
                        </div>
                    )}
                    <button
                        id="new-button"
                        disabled={admissionPaused}
                        className="new-button"
                        aria-expanded={newOpen}
                        aria-controls="new-menu"
                        onClick={(event) => {
                            newInvoker.current = event.currentTarget;
                            if (view !== "files") {
                                navigate("/", "files");
                                setNewOpen(true);
                            } else setNewOpen(!newOpen);
                        }}
                    >
                        <Plus size={23} /> New
                    </button>
                    <div className="sidebar-scroll" ref={sidebarScroll}>
                        <nav className="drive-nav" aria-label="Drive pages">
                            {DRIVE_NAVIGATION.map((group) => (
                                <div
                                    className="nav-group"
                                    role="group"
                                    aria-label={group.label}
                                    key={group.label}
                                >
                                    {group === TOOLS_NAVIGATION ? (
                                        <>
                                            <UnstyledButton
                                                className="nav-tools-toggle"
                                                aria-expanded={toolsExpanded}
                                                aria-controls="drive-tool-links"
                                                aria-description={
                                                    activeTool && !toolsExpanded
                                                        ? "Current page is " +
                                                          activeTool.label
                                                        : undefined
                                                }
                                                data-active={
                                                    Boolean(
                                                        activeTool &&
                                                        !toolsExpanded,
                                                    ) || undefined
                                                }
                                                onClick={() =>
                                                    setToolsOverride({
                                                        view,
                                                        expanded:
                                                            !toolsExpanded,
                                                    })
                                                }
                                            >
                                                <SlidersHorizontal
                                                    size={18}
                                                    aria-hidden="true"
                                                />
                                                {group.label}
                                                <ChevronRight
                                                    size={15}
                                                    aria-hidden="true"
                                                />
                                            </UnstyledButton>
                                            <div
                                                id="drive-tool-links"
                                                className="nav-tool-links"
                                                hidden={!toolsExpanded}
                                            >
                                                {group.links.map(
                                                    navigationLink,
                                                )}
                                            </div>
                                        </>
                                    ) : (
                                        <>
                                            <span
                                                className="nav-section-label"
                                                aria-hidden="true"
                                            >
                                                {group.label}
                                            </span>
                                            {group.links.map(navigationLink)}
                                        </>
                                    )}
                                </div>
                            ))}
                        </nav>
                        <div className="sidebar-bottom">
                            {config.demo_data && (
                                <small className="demo-data-label">
                                    Local demo · sample content and metrics
                                </small>
                            )}
                            <div className="sidebar-support">
                                <a
                                    className="sidebar-help"
                                    href="https://github.com/TechShreyash/TGDrive/blob/main/docs/README.md"
                                    target="_blank"
                                    rel="noopener noreferrer"
                                >
                                    <BookOpen size={18} aria-hidden="true" />{" "}
                                    Documentation
                                </a>
                                <a
                                    className="sidebar-project"
                                    href="https://github.com/TechShreyash/TGDrive"
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    aria-label="TGDrive on GitHub"
                                    title="View TGDrive on GitHub"
                                >
                                    <GitHubMark />
                                </a>
                            </div>
                            <SidebarLogout
                                onLoggedOut={() => {
                                    setMobileNav(false);
                                    setNewOpen(false);
                                    endSession();
                                    notify(
                                        "Logged out. Server transfers continue.",
                                    );
                                }}
                            />
                        </div>
                    </div>
                </aside>
            )}
            {navigationDrawer && mobileNav && (
                <button
                    className="nav-dismiss"
                    tabIndex={-1}
                    aria-label="Close Navigation"
                    onClick={() => setMobileNav(false)}
                />
            )}
            <main
                id="main-content"
                className="main-content"
                tabIndex={-1}
                inert={navigationDrawer && mobileNav}
                onDragOver={(event) => {
                    if (event.dataTransfer.types.includes("Files"))
                        event.preventDefault();
                }}
                onDrop={(event) => {
                    if (!event.dataTransfer.files.length) return;
                    event.preventDefault();
                    if (isPublic) return;
                    if (
                        view !== "files" ||
                        isSearch ||
                        dialog ||
                        folderSelection
                    ) {
                        notify(
                            "Open a folder in My Files before dropping files.",
                            true,
                        );
                        return;
                    }
                    if (
                        Array.from(event.dataTransfer.items).some(
                            (item) => item.webkitGetAsEntry?.()?.isDirectory,
                        )
                    ) {
                        notify(
                            "Use New → Upload Folder to keep the folder structure.",
                            true,
                        );
                        return;
                    }
                    addFiles(Array.from(event.dataTransfer.files));
                }}
            >
                <header
                    className="topbar"
                    hidden={!navigationDrawer && !isPublic}
                >
                    {isPublic ? (
                        <a href="/" className="brand">
                            <BrandLogo />
                        </a>
                    ) : (
                        <>
                            <button
                                id="navigation-toggle"
                                className="icon-button mobile-menu"
                                aria-controls="drive-navigation"
                                aria-label="Toggle Navigation"
                                aria-expanded={mobileNav}
                                onClick={(event) => {
                                    navigationReturn.current =
                                        event.currentTarget;
                                    setMobileNav(!mobileNav);
                                }}
                            >
                                <Menu size={22} />
                            </button>
                        </>
                    )}
                    {navigationDrawer && !isPublic && (
                        <>
                            <a
                                className="mobile-brand"
                                href="/"
                                onClick={(event) => {
                                    if (handleLocalLink(event)) navigate("/");
                                }}
                            >
                                <BrandLogo size="compact" />
                            </a>
                            {view === "files" && !isSearch && (
                                <button
                                    id="compact-new-button"
                                    type="button"
                                    disabled={admissionPaused}
                                    className="mobile-new primary-button"
                                    aria-label="New"
                                    onClick={(event) => {
                                        newInvoker.current =
                                            event.currentTarget;
                                        setNewOpen(!newOpen);
                                    }}
                                    aria-expanded={newOpen}
                                    aria-controls="new-menu"
                                >
                                    <Plus size={22} aria-hidden="true" />
                                </button>
                            )}
                        </>
                    )}
                    {(mobile || (navigationDrawer && !isPublic)) && (
                        <ThemeControl />
                    )}
                    {isPublic && (
                        <span className="public-label">
                            <Globe size={16} /> Read-Only Shared Folder
                        </span>
                    )}
                </header>
                <section
                    ref={workspace}
                    className={"workspace" + (isFiles ? " file-workspace" : "")}
                    aria-label={title}
                >
                    {!isPublic && admissionPaused && (
                        <div className="restart-required-banner" role="status">
                            <ShieldAlert size={20} />
                            <div>
                                <strong>File changes are paused</strong>
                                <p>
                                    File changes and new uploads are paused. You
                                    can still browse, preview and download.
                                </p>
                            </div>
                            {view !== "connections" && (
                                <button
                                    type="button"
                                    className="text-button"
                                    onClick={() => navigate("/", "connections")}
                                >
                                    Open Connections
                                </button>
                            )}
                        </div>
                    )}
                    {!isPublic && telegramWarning && view !== "connections" && (
                        <div className="restart-required-banner" role="status">
                            <ShieldAlert size={20} />
                            <div>
                                <strong>
                                    {telegramWarning.reconnecting
                                        ? "Reconnecting automatically"
                                        : "A Telegram connection needs attention"}
                                </strong>
                                <p>{telegramWarning.detail}</p>
                            </div>
                            <button
                                type="button"
                                className="text-button"
                                onClick={() => navigate("/", "connections")}
                            >
                                Open Connections
                            </button>
                        </div>
                    )}
                    {!isFiles && pageHeading}
                    {!isPublic && view === "settings" && (
                        <nav
                            className="settings-sections"
                            aria-label="Settings sections"
                        >
                            {SETTINGS_SECTIONS.map((entry) =>
                                navigationLink({ ...entry, view: "settings" }),
                            )}
                        </nav>
                    )}
                    {!isPublic && view === "trash" && (
                        <DeletionNotice
                            jobs={deletionProgress.jobs}
                            completed={deletionProgress.completed}
                            progressError={deletionProgress.error}
                        />
                    )}
                    {isFiles ? (
                        <FileBrowser
                            onClearSearch={clearSearch}
                            header={pageHeading}
                            searchQuery={
                                ["trash", "starred"].includes(view)
                                    ? scopedQuery
                                    : ""
                            }
                            directory={directory}
                            listingKey={listingKey}
                            selectionKey={markedSelectionKey}
                            selectionReset={
                                isMarked ? marked.selectionReset : undefined
                            }
                            shareRefreshKey={String(metadataRefresh)}
                            highlightId={location.highlightId}
                            pageRestore={location.position}
                            onReturnFocus={
                                location.returningToListing
                                    ? finishListingReturn
                                    : undefined
                            }
                            onItemFocus={(focus) => {
                                if (!location.previewId)
                                    rememberListing({ focus });
                            }}
                            loading={
                                !keepListing && (loading || listingPending)
                            }
                            typePending={changingType}
                            sortPending={changingSort}
                            staleTypeRows={
                                (changingType && !localTypeRows) ||
                                (changingSort &&
                                    isPaged &&
                                    !displayedKey.endsWith("\n" + folderFilter))
                            }
                            typeError={keepListing ? filterFailure : ""}
                            onRetryType={() =>
                                void listingRefresh.current?.request()
                            }
                            refreshing={listingRefreshAction.refreshing}
                            error={
                                listingPending ? "" : loadFailure?.message || ""
                            }
                            isPublic={isPublic}
                            progressMode={
                                isPublic
                                    ? "share"
                                    : configLoad !== "ready"
                                      ? undefined
                                      : demoReadOnly
                                        ? "demo"
                                        : "server"
                            }
                            thumbnailsPaused={dialog?.type === "preview"}
                            isTrash={view === "trash"}
                            isStarred={view === "starred"}
                            isRecent={isRecent}
                            onLocate={
                                isRecent
                                    ? (item) =>
                                          navigate(
                                              item.path,
                                              "files",
                                              "",
                                              false,
                                              {
                                                  tgdriveHighlight: item.id,
                                                  tgdriveReveal: true,
                                              },
                                          )
                                    : undefined
                            }
                            onStar={(item) => {
                                void api
                                    .star(itemPath(item), !item.starred)
                                    .then(() => {
                                        if (
                                            view === "starred" &&
                                            item.starred &&
                                            activeMarkedVisit.current ===
                                                markedVisit
                                        ) {
                                            marked.drop(
                                                (row) => row.id === item.id,
                                            );
                                            marked.clearSelection();
                                        }
                                        notify(
                                            item.starred
                                                ? "Removed from Starred."
                                                : "Added to Starred.",
                                        );
                                        if (
                                            activeMarkedVisit.current.view ===
                                            "starred"
                                        )
                                            reloadAfterChange();
                                        else reload();
                                    })
                                    .catch((error) =>
                                        notify(errorMessage(error), true),
                                    );
                            }}
                            isSearch={isSearch}
                            auth={location.auth}
                            onReload={
                                loadFailure?.unavailable
                                    ? undefined
                                    : () =>
                                          void listingRefreshAction.run(
                                              async () => {
                                                  invalidateMetadata();
                                                  return (
                                                      listingRefresh.current?.request() ??
                                                      false
                                                  );
                                              },
                                              view === "trash"
                                                  ? "Trash refreshed."
                                                  : view === "starred"
                                                    ? "Starred files refreshed."
                                                    : "Files refreshed.",
                                          )
                            }
                            onUpload={pickFiles}
                            onOpen={open}
                            onDialog={setDialog}
                            onAction={(type, targets) =>
                                void action(type, targets).catch(() => {})
                            }
                            searchPagination={
                                isSearch
                                    ? {
                                          offset: changingSort
                                              ? displayedSearchOffset
                                              : searchOffset,
                                          hasMore: searchMore,
                                          capped: searchCapped,
                                          onPrevious: () =>
                                              setSearchOffset(
                                                  Math.max(
                                                      0,
                                                      searchOffset - 100,
                                                  ),
                                              ),
                                          onNext: () => {
                                              if (nextSearchOffset !== null)
                                                  setSearchOffset(
                                                      nextSearchOffset,
                                                  );
                                          },
                                      }
                                    : undefined
                            }
                            searchItems={
                                isSearch
                                    ? listingPending && !keepListing
                                        ? []
                                        : searchItems
                                    : undefined
                            }
                            paging={
                                isMarked
                                    ? {
                                          rows: showingMarked
                                              ? marked.rows
                                              : [],
                                          total: showingMarked
                                              ? marked.rows.length
                                              : 0,
                                          complete:
                                              showingMarked && !marked.cursor,
                                          error: "",
                                          folderKey,
                                          sort: markedSort,
                                          order: markedOrder,
                                          filter: folderFilter,
                                          onSort: (sort, order) =>
                                              setMarkedSort([sort, order]),
                                          onFilter: (filter) =>
                                              setFolderFilterState({
                                                  path: folderKey,
                                                  filter,
                                              }),
                                          cursor: {
                                              rows: !showingMarked
                                                  ? []
                                                  : (marked.pages[
                                                        marked.page
                                                    ] ?? []),
                                              page: !showingMarked
                                                  ? 0
                                                  : marked.page,
                                              total: !showingMarked
                                                  ? undefined
                                                  : (marked.counts?.total ??
                                                    (marked.cursor
                                                        ? undefined
                                                        : marked.rows.length)),
                                              typeCounts: !showingMarked
                                                  ? undefined
                                                  : marked.counts?.type_counts,
                                              pending:
                                                  showingMarked &&
                                                  marked.pending !== null,
                                              refreshing:
                                                  showingMarked &&
                                                  marked.pending === "refresh",
                                              error: !showingMarked
                                                  ? ""
                                                  : marked.error,
                                              hasNext:
                                                  showingMarked &&
                                                  (marked.page + 1 <
                                                      marked.pages.length ||
                                                      !!marked.cursor),
                                              onPrevious: marked.previous,
                                              onNext: () => void marked.next(),
                                          },
                                      }
                                    : isPaged
                                      ? {
                                            rows:
                                                localTypeRows ??
                                                (listingPending && !keepListing
                                                    ? []
                                                    : pages.rows),
                                            total:
                                                localTypeRows?.length ??
                                                (listingPending && !keepListing
                                                    ? 0
                                                    : pages.total),
                                            error: listingPending
                                                ? ""
                                                : pageError,
                                            complete:
                                                !listingPending &&
                                                folderComplete(pages),
                                            folderKey,
                                            // Recent has one fixed order, newest activity first.
                                            sort: isRecent
                                                ? "modified"
                                                : folderSort,
                                            order: isRecent
                                                ? "desc"
                                                : folderOrder,
                                            filter: folderFilter,
                                            onSort: (sort, order) => {
                                                if (isRecent) return;
                                                setFolderSort(sort);
                                                setFolderOrder(order);
                                            },
                                            onFilter: (filter) =>
                                                setFolderFilterState({
                                                    path: folderKey,
                                                    filter,
                                                }),
                                            onPage: keepListing
                                                ? undefined
                                                : ensurePage,
                                        }
                                      : undefined
                            }
                            searchSort={isSearch ? searchSort : undefined}
                            searchOrder={isSearch ? searchOrder : undefined}
                            onSearchOrder={(value) => {
                                setSearchOrder(value);
                                setSearchOffset(0);
                            }}
                            onSearchSort={(value) => {
                                setSearchSort(value);
                                setSearchOffset(0);
                            }}
                        />
                    ) : view === "shares" ? (
                        <SharesView
                            onClearSearch={clearSearch}
                            query={scopedQuery}
                            refresh={refresh}
                            onError={(message) => notify(message, true)}
                            onNotice={notify}
                            onChange={reloadMetadata}
                            onBrowseFiles={() => navigate("/", "files")}
                            onLocate={(share) =>
                                navigate(
                                    share.folder_path ||
                                        share.path.slice(
                                            0,
                                            share.path.lastIndexOf("/"),
                                        ) ||
                                        "/",
                                    "files",
                                    "",
                                    false,
                                    {
                                        tgdriveHighlight:
                                            share.node_id ||
                                            share.path.split("/").pop(),
                                        tgdriveReveal: true,
                                    },
                                )
                            }
                        />
                    ) : view === "logs" ? (
                        logsPage
                    ) : view === "preloads" ? (
                        <Preloads
                            query={scopedQuery}
                            onError={(message) => notify(message, true)}
                            onNotice={notify}
                        />
                    ) : view === "performance" ? (
                        <Suspense fallback={<OwnerPageLoading />}>
                            <PerformancePanel
                                maxFileSizeBytes={config.max_file_size}
                            />
                        </Suspense>
                    ) : ["connections", "storage", "settings"].includes(
                          view,
                      ) ? (
                        !configReady ? (
                            configGate
                        ) : (
                            <>
                                {configLoad !== "ready" && configGate}
                                <fieldset
                                    style={{ display: "contents" }}
                                    disabled={configLoad !== "ready"}
                                    inert={configLoad !== "ready"}
                                >
                                    <Suspense fallback={<OwnerPageLoading />}>
                                        {view === "connections" ? (
                                            <SettingsManagement
                                                demoMode={demoReadOnly}
                                                onNotice={notify}
                                            />
                                        ) : view === "storage" ? (
                                            <StorageView
                                                demoMode={demoReadOnly}
                                                onNotice={notify}
                                            />
                                        ) : view === "settings" ? (
                                            <SettingsPage
                                                demoMode={demoReadOnly}
                                                onNotice={notify}
                                                category={
                                                    location.settingsSection ===
                                                    "transfers"
                                                        ? "transfers"
                                                        : location.settingsSection ===
                                                            "regional"
                                                          ? "regional"
                                                          : "cache"
                                                }
                                                onSaved={(value) => {
                                                    setTimezone(value.timezone);
                                                    void loadConfig();
                                                    notify(
                                                        "Performance settings saved.",
                                                    );
                                                    reload();
                                                }}
                                            />
                                        ) : null}
                                    </Suspense>
                                </fieldset>
                            </>
                        )
                    ) : null}
                    {!isPublic && (
                        <Activity
                            mode={view === "activity" ? "visible" : "hidden"}
                        >
                            <TransferHistory
                                onBrowseFiles={() => navigate("/", "files")}
                                onClearSearch={clearSearch}
                                active={view === "activity"}
                                onNotice={notify}
                                query={view === "activity" ? scopedQuery : ""}
                                items={items}
                                onLocate={(item, folder) =>
                                    void locateTransfer(item, folder)
                                }
                                onError={(message) => notify(message, true)}
                            />
                        </Activity>
                    )}
                </section>
                {!mobile && !isPublic && view !== "activity" && (
                    <TransferPanel
                        pageContext={view}
                        collapsed={transferPanelCollapsed}
                        onCollapsedChange={setTransferPanelCollapsed}
                        onOpenTransfers={() => navigate("/", "activity")}
                        items={items}
                        onLocate={(item, folder) =>
                            void locateTransfer(item, folder)
                        }
                        onError={(message) => notify(message, true)}
                    />
                )}
                {mobile &&
                    !isPublic &&
                    view !== "activity" &&
                    dismissedTransferNotice !== transferNoticeKey &&
                    (mobileUploadIssues ||
                        (!routineUploadsInTabBar && mobileActiveCount > 0)) && (
                        <div className="mobile-transfer-status">
                            <button
                                type="button"
                                className="mobile-transfer-open"
                                onClick={() => navigate("/", "activity")}
                                aria-label="Open transfer progress"
                                aria-describedby="mobile-transfer-description"
                            >
                                <span id="mobile-transfer-description">
                                    <MobileTransferSummary items={items} />
                                </span>
                                <ChevronRight size={18} aria-hidden="true" />
                            </button>
                            <button
                                type="button"
                                className="icon-button mobile-transfer-dismiss"
                                aria-label="Dismiss transfer notice"
                                onClick={() => {
                                    setDismissedTransferNotice(
                                        transferNoticeKey,
                                    );
                                    mobileTransfersButton.current?.focus();
                                }}
                            >
                                <X size={18} aria-hidden="true" />
                            </button>
                        </div>
                    )}
                {mobile && !isPublic && (
                    <nav className="mobile-tabbar" aria-label="Sections">
                        {[
                            {
                                view: "files" as View,
                                label: "Files",
                                icon: FolderClosed,
                            },
                            {
                                view: "starred" as View,
                                label: "Starred",
                                icon: Star,
                            },
                            {
                                view: "activity" as View,
                                label: "Transfers",
                                icon: ArrowDownUp,
                            },
                        ].map((tab) => (
                            <button
                                key={tab.view}
                                type="button"
                                ref={
                                    tab.view === "activity"
                                        ? mobileTransfersButton
                                        : undefined
                                }
                                aria-current={
                                    view === tab.view ? "page" : undefined
                                }
                                onClick={() => navigate("/", tab.view)}
                            >
                                <span className="mobile-tab-icon">
                                    <tab.icon size={21} aria-hidden="true" />
                                    {tab.view === "activity" &&
                                        activeCount > 0 && (
                                            <span className="mobile-tab-count">
                                                {activeCount}
                                            </span>
                                        )}
                                </span>
                                {tab.label}
                            </button>
                        ))}
                        <button
                            type="button"
                            aria-current={
                                !["files", "starred", "activity"].includes(view)
                                    ? "page"
                                    : undefined
                            }
                            aria-controls="drive-navigation"
                            aria-expanded={mobileNav}
                            onClick={(event) => {
                                navigationReturn.current = event.currentTarget;
                                setMobileNav(true);
                            }}
                        >
                            <span className="mobile-tab-icon">
                                <Menu size={21} aria-hidden="true" />
                            </span>
                            More
                        </button>
                    </nav>
                )}
            </main>
            {newOpen && (
                <>
                    <button
                        className="menu-dismiss"
                        aria-label="Close New Item Menu"
                        tabIndex={-1}
                        onClick={closeNewMenu}
                    />
                    <div
                        id="new-menu"
                        className="new-menu"
                        role="group"
                        aria-label="New Item Actions"
                    >
                        <button id="file-upload-action" onClick={pickFiles}>
                            <Upload size={18} /> Upload Files
                        </button>
                        <button id="folder-upload-action" onClick={pickFolder}>
                            <FolderUp size={18} /> Upload Folder
                        </button>
                        <button
                            onClick={() => {
                                closeNewMenu();
                                setDialog({ type: "folder" });
                            }}
                        >
                            <FolderPlus size={18} /> New Folder
                        </button>
                        <button
                            onClick={() => {
                                closeNewMenu();
                                setDialog({ type: "url" });
                            }}
                        >
                            <Globe size={18} /> Upload from URL
                        </button>
                        <button
                            onClick={() => {
                                closeNewMenu();
                                setDialog({ type: "torrent" });
                            }}
                        >
                            <Magnet size={18} /> Import torrent
                        </button>
                    </div>
                </>
            )}
            <input
                id="file-input"
                ref={fileInput}
                type="file"
                multiple
                hidden
                onChange={(event) => {
                    addFiles(Array.from(event.target.files || []));
                    event.target.value = "";
                }}
            />
            <input
                id="folder-input"
                ref={(node) => {
                    folderInput.current = node;
                    if (node) node.webkitdirectory = true;
                }}
                type="file"
                multiple
                hidden
                aria-label="Choose Folder to Upload"
                onChange={(event) => {
                    const selected = Array.from(event.target.files || []);
                    event.target.value = "";
                    setFolderSelection({
                        files: selected,
                        destination: folderDestination.current.path,
                        name: folderDestination.current.name,
                    });
                }}
            />
            {folderSelection && !isPublic && authenticated && (
                <FolderUpload
                    files={folderSelection.files}
                    destination={folderSelection.destination}
                    destinationName={folderSelection.name}
                    maxSize={config.max_file_size || Number.MAX_SAFE_INTEGER}
                    supported={folderSupported}
                    onClose={() => setFolderSelection(null)}
                    onChanged={reload}
                    onFilesFallback={pickFiles}
                    onQueued={(root, count) => {
                        setFolderSelection(null);
                        notify(
                            count.toLocaleString() +
                                " files queued in “" +
                                root.name +
                                "”. Track each file in Transfers.",
                        );
                    }}
                />
            )}
            {dialog && (
                <ActionDialog
                    key={dialog.type + ("item" in dialog ? dialog.item.id : "")}
                    dialog={dialog}
                    destination={destination}
                    destinationName={destination === "/" ? "My Files" : title}
                    auth={location.auth}
                    progressMode={
                        isPublic || configLoad !== "ready"
                            ? undefined
                            : demoReadOnly
                              ? "demo"
                              : "server"
                    }
                    onClose={closeDialog}
                    onChanged={() => {
                        const affectsMarkedRows =
                            dialog.type === "rename" || dialog.type === "move";
                        if (
                            isMarked &&
                            (!affectsMarkedRows ||
                                activeMarkedVisit.current.view !==
                                    markedVisit.view)
                        ) {
                            invalidateMetadata();
                            reload();
                        } else {
                            reloadMetadata();
                        }
                        if (dialog.type !== "download-link")
                            setDialog((current) =>
                                current === dialog ? null : current,
                            );
                    }}
                    onMoveComplete={
                        view === "starred"
                            ? (skipped) => {
                                  if (
                                      activeMarkedVisit.current === markedVisit
                                  ) {
                                      marked.clearSelection();
                                      setDialog((current) =>
                                          current === dialog ? null : current,
                                      );
                                      if (skipped.length)
                                          notify(
                                              "Skipped existing items: " +
                                                  skipped.join(", ") +
                                                  ".",
                                          );
                                  }
                                  if (
                                      activeMarkedVisit.current.view ===
                                      "starred"
                                  ) {
                                      reloadMetadata();
                                  } else {
                                      invalidateMetadata();
                                      reload();
                                  }
                              }
                            : undefined
                    }
                    onNotice={notify}
                    onDelete={(targets) => {
                        closeDialog();
                        void action("delete", targets).catch(() => {});
                    }}
                    onRestore={(targets) => action("restore", targets, true)}
                />
            )}
            {demoFilesReadOnly && (
                <Modal
                    title="Demo Files is read-only"
                    initialFocus="#demo-files-dismiss"
                    onClose={() => setDemoFilesReadOnly(false)}
                >
                    <p>
                        Demo Files and its contents are read-only for demo
                        visitors. You can open, preview and download them. Open
                        My Files to upload files, create folders and try changes
                        outside Demo Files.
                    </p>
                    <div className="dialog-actions">
                        <button
                            id="demo-files-dismiss"
                            type="button"
                            className="secondary-button"
                            onClick={() => setDemoFilesReadOnly(false)}
                        >
                            Close
                        </button>
                        <button
                            type="button"
                            className="primary-button"
                            onClick={() => {
                                setDemoFilesReadOnly(false);
                                navigate("/");
                            }}
                        >
                            Open My Files
                        </button>
                    </div>
                </Modal>
            )}
            {toast && <Toast toast={toast} close={() => setToast(null)} />}
        </div>
    );
}

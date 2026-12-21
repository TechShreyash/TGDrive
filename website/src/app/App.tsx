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
import { api, errorMessage } from "../shared/api";
import { useShareOpen } from "../features/shares/useShareOpen";
import SharedUnlock from "../features/shares/SharedUnlock";
import { setTimezone, type DriveItem, type View } from "../shared/types";
import { transfers, type Transfer } from "../features/transfers/transfers";
import {
    transferFolderDestination,
    transferTaskId,
} from "../features/transfers/transferTasks";
import { needsDeviceUpload } from "../features/transfers/deviceUploadStatus";
import {
    LISTING_RETRY_NOTICE,
    type DriveListingController,
} from "../features/files/driveListing";
import { useWorkspaceListing } from "../features/files/useDriveListing";
import {
    browserLocation,
    clearPreviewLocation,
    defaultLocationHost,
    listingPosition,
    navigateLocation,
    pushPreviewLocation,
    rememberListing,
    searchHistoryOrigin,
} from "./location";
import {
    ErrorNotice,
    Modal,
    Spinner,
    ToastNotice as Toast,
} from "../shared/components";
import Login from "./Login";
import SharesView from "../features/shares/SharesView";
import Preloads from "../features/performance/Preloads";
import FileBrowser from "../features/files/FileBrowser";
import {
    COMPACT_LAYOUT_QUERY,
    NAVIGATION_DRAWER_QUERY,
} from "../shared/responsive";
import ActionDialog, {
    type ActionDialogState,
} from "../features/files/ActionDialog";
import TransferPanel from "../features/transfers/TransferPanel";
import { MobileTransferSummary } from "../features/transfers/TransferPanelSummary";
import TransferHistory from "../features/transfers/TransferHistory";
import FolderUpload from "../features/transfers/FolderUpload";
import DeletionNotice from "../features/transfers/DeletionNotice";
import SidebarLogout from "./SidebarLogout";
import { useManualRefresh } from "../shared/useManualRefresh";
import { useDriveSession } from "./useDriveSession";
import { useCatalogActions } from "./useCatalogActions";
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
const SETTINGS_SECTIONS = [
    { section: "cache", label: "Cache", icon: Database },
    { section: "transfers", label: "Transfer limits", icon: Gauge },
    { section: "regional", label: "Timezone", icon: Globe },
] as const;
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
    const [location, setLocation] = useState(browserLocation);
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
    const [toast, setToast] = useState<{
        message: string;
        error: boolean;
    } | null>(null);
    const notify = useCallback(
        (message: string, error = false) => setToast({ message, error }),
        [],
    );
    const listingRef = useRef<DriveListingController | null>(null);
    const reload = useCallback(() => {
        setRefresh((value) => value + 1);
        void listingRef.current?.reload();
    }, []);
    const reloadAfterChange = useCallback(() => {
        setRefresh((value) => value + 1);
        void listingRef.current?.reload({ catalogChanged: true });
    }, []);
    const invalidateMetadata = useCallback(() => {
        setMetadataRefresh((value) => value + 1);
    }, []);
    const reloadMetadata = useCallback(() => {
        invalidateMetadata();
        reloadAfterChange();
    }, [invalidateMetadata, reloadAfterChange]);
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
    const ownSearchNavigation = useRef<string | null>(null);
    const searchOrigin = useRef<string | null>(searchHistoryOrigin());
    const lastFolder = useRef("/");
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
    const items = useSyncExternalStore(transfers.subscribe, transfers.snapshot);
    const deletionProgress = useSyncExternalStore(
        transfers.subscribe,
        transfers.deletionSnapshot,
    );
    const hasDeviceUploads = items.some(needsDeviceUpload);
    const onEndSessionReset = useCallback(() => {
        setDialog(null);
        setFolderSelection(null);
        setDemoFilesReadOnly(false);
    }, []);
    const onSettingsSaved = useCallback(() => {
        setNewOpen(false);
    }, []);
    const onDemoFilesReadOnly = useCallback(() => {
        setDialog(null);
        setFolderSelection(null);
        setNewOpen(false);
        setDemoFilesReadOnly(true);
    }, []);
    const {
        authenticated,
        config,
        demoReadOnly,
        configLoad,
        configError,
        configReady,
        admissionPaused,
        telegramWarning,
        loadConfig,
        endSession,
        onLoginSuccess,
    } = useDriveSession({
        isPublic,
        view,
        hasDeviceUploads,
        notify,
        onReload: reload,
        onReloadAfterChange: reloadAfterChange,
        onEndSessionReset,
        onSettingsSaved,
        onDemoFilesReadOnly,
    });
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
    const finishListingReturn = useCallback(() => {
        setLocation((current) =>
            current.returningToListing
                ? { ...current, highlightId: "", returningToListing: false }
                : current,
        );
    }, []);
    const {
        controller: listing,
        snapshot: listingSnapshot,
        viewModel: listingViewModel,
        directory,
        isFiles,
        isMarked,
        isRecent,
        markedSelectionKey,
        listingPending,
        keepListing,
        scopedQuery,
        setScopedSearch,
        searchOffset,
        setSearchOffset,
    } = useWorkspaceListing({
        location,
        authenticated,
        recoveryOnly: Boolean(config.recovery_only),
        publicShareLocked,
        onShareAuthFailure: (auth, kind) => {
            setDialog(null);
            if (kind === "password") setLockedShare(auth);
        },
        onBackgroundRetryNotice: (message) => {
            if (message) notify(message, true);
            else
                setToast((current) =>
                    current?.message === LISTING_RETRY_NOTICE ? null : current,
                );
        },
        onReturnFocus: location.returningToListing
            ? finishListingReturn
            : undefined,
        onPreviewFound: (item) => setDialog({ type: "preview", item }),
    });
    listingRef.current = listing;
    const { loading, loadFailure } = listingSnapshot;
    const { action, onStar, onDialogChanged, onMoveComplete } =
        useCatalogActions({
            view,
            isMarked,
            markedSelectionKey,
            activeDialog,
            listing,
            notify,
            reload,
            reloadAfterChange,
            invalidateMetadata,
            reloadMetadata,
            setDialog,
        });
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
    const workspace = useRef<HTMLElement>(null);
    useLayoutEffect(() => {
        if (workspace.current) workspace.current.scrollTop = 0;
    }, [currentPath, view, location.settingsSection, searchOffset]);
    const {
        activeCount,
        mobileUploadIssues,
        mobileActiveCount,
        transferNoticeKey,
    } = useMemo(() => {
        const active = new Set<string>();
        const issueTasks = new Set<string>();
        const mobileActive = new Set<string>();
        for (const item of items) {
            const taskId = transferTaskId(item);
            if (!["completed", "error", "cancelled"].includes(item.state))
                active.add(taskId);
            if (item.initiatedHere) {
                if (["error", "awaiting_file"].includes(item.state))
                    issueTasks.add(taskId);
                else if (
                    ![
                        "completed",
                        "error",
                        "cancelled",
                        "awaiting_file",
                    ].includes(item.state)
                )
                    mobileActive.add(taskId);
            }
        }
        return {
            activeCount: active.size,
            mobileUploadIssues: issueTasks.size > 0,
            mobileActiveCount: mobileActive.size,
            transferNoticeKey: JSON.stringify([
                [...mobileActive].sort(),
                [...issueTasks].sort(),
            ]),
        };
    }, [items]);
    const [dismissedTransferNotice, setDismissedTransferNotice] = useState("");
    const [transferPanelCollapsed, setTransferPanelCollapsed] =
        useState<boolean>();
    const mobileTransfersButton = useRef<HTMLButtonElement>(null);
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
    const navigate = useCallback(
        (
            path: string,
            view: View = "files",
            auth = "",
            replace = false,
            state: Record<string, unknown> = {},
            settingsSection: "cache" | "transfers" | "regional" = "cache",
        ) => {
            clearTimeout(searchTimer.current);
            setLocation(
                navigateLocation(
                    defaultLocationHost,
                    path,
                    view,
                    auth,
                    replace,
                    state,
                    settingsSection,
                ),
            );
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
            searchOrigin.current = searchHistoryOrigin();
            const next = browserLocation();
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
    }, [isSearch, currentPath, isPublic, view, location.view, setScopedSearch]);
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
        const next = clearPreviewLocation(defaultLocationHost);
        if (next) setLocation(next);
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
    const open = (item: DriveItem) => {
        rememberListing({ focus: item.id });
        if (item.type === "folder") {
            navigate(
                (isPublic ? "/share_" : "/") + item.id,
                "files",
                location.auth,
            );
        } else {
            setLocation(
                pushPreviewLocation(
                    defaultLocationHost,
                    item.id,
                    item.path,
                    isRecent,
                ),
            );
            setDialog({ type: "preview", item });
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
        section?: "cache" | "transfers" | "regional";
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
                        onLoginSuccess();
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
                            listing={listingViewModel}
                            header={pageHeading}
                            auth={location.auth}
                            shareRefreshKey={String(metadataRefresh)}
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
                            refreshing={listingRefreshAction.refreshing}
                            onReload={
                                loadFailure?.unavailable
                                    ? undefined
                                    : () =>
                                          void listingRefreshAction.run(
                                              async () => {
                                                  invalidateMetadata();
                                                  return listing.reload();
                                              },
                                              view === "trash"
                                                  ? "Trash refreshed."
                                                  : view === "starred"
                                                    ? "Starred files refreshed."
                                                    : "Files refreshed.",
                                          )
                            }
                            onClearSearch={clearSearch}
                            onUpload={pickFiles}
                            onOpen={open}
                            onDialog={setDialog}
                            onAction={(type, targets) =>
                                void action(type, targets).catch(() => {})
                            }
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
                            onStar={onStar}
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
                                    {view === "connections" ? (
                                        <Suspense
                                            fallback={<OwnerPageLoading />}
                                        >
                                            <SettingsManagement
                                                demoMode={demoReadOnly}
                                                onNotice={notify}
                                            />
                                        </Suspense>
                                    ) : view === "storage" ? (
                                        <Suspense
                                            fallback={<OwnerPageLoading />}
                                        >
                                            <StorageView
                                                demoMode={demoReadOnly}
                                                onNotice={notify}
                                            />
                                        </Suspense>
                                    ) : view === "settings" ? (
                                        <SettingsPage
                                            demoMode={demoReadOnly}
                                            onNotice={notify}
                                            category={location.settingsSection}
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
                    onChanged={() => onDialogChanged(dialog)}
                    onMoveComplete={
                        view === "starred"
                            ? (skipped) => onMoveComplete(dialog, skipped)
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

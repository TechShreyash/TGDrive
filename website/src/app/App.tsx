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
    type ComponentProps,
    type DragEvent,
    type FormEvent,
} from "react";
import { useMediaQuery } from "@mantine/hooks";
import { api, errorMessage } from "../shared/api";
import { useShareOpen } from "../features/shares/useShareOpen";
import SharedUnlock from "../features/shares/SharedUnlock";
import {
    isSharedPage,
    setTimezone,
    type DriveItem,
    type View,
} from "../shared/types";
import { transfers, type Transfer } from "../features/transfers/transfers";
import {
    keepsSomeFiles,
    transferFolderDestination,
} from "../features/transfers/transferTasks";
import {
    describeRejectedFiles,
    readDroppedFolder,
} from "../features/transfers/droppedFolder";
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
    replacePreviewLocation,
    rememberListing,
    searchHistoryOrigin,
    signInLocation,
} from "./location";
import {
    ErrorNotice,
    Modal,
    Spinner,
    ToastNotice as Toast,
    type ToastMessage,
} from "../shared/components";
import ErrorBoundary from "../shared/ErrorBoundary";
import {
    lazyPage,
    PageLoading,
    PageUnavailable,
    whenIdle,
} from "../shared/lazyPage";
import FileBrowser from "../features/files/FileBrowser";
import { previewSiblings } from "../features/previews/previewSiblings";
import { sessionHint } from "../shared/sessionHint";
import {
    COMPACT_LAYOUT_QUERY,
    NAVIGATION_DRAWER_QUERY,
} from "../shared/responsive";
import type { ActionDialogState } from "../features/files/ActionDialog";
import DeletionNotice from "../features/transfers/DeletionNotice";
import { useManualRefresh } from "../shared/useManualRefresh";
import { useDriveSession } from "./useDriveSession";
import { useCatalogActions } from "./useCatalogActions";
import { createFolderTrails, folderCrumbs } from "./folderTrails";
import { useTransferSummary } from "./transferSummary";
import AppShell, {
    PageHeading,
    SETTINGS_SECTIONS,
    renderNavigationLink,
    type AppShellHandle,
    type SettingsSection,
} from "./AppShell";
import RecoveryShell from "./RecoveryShell";
import StartupScreen from "./StartupScreen";

function DialogUnavailable({ onClose = () => {} }: { onClose?: () => void }) {
    return (
        <Modal title="Could Not Open This" onClose={onClose}>
            <p>
                Something went wrong. Check your connection, then reload the
                page to try again.
            </p>
            <div className="dialog-actions">
                <button
                    type="button"
                    className="secondary-button"
                    onClick={onClose}
                >
                    Close
                </button>
                <button
                    type="button"
                    className="primary-button"
                    onClick={() => window.location.reload()}
                >
                    Reload Page
                </button>
            </div>
        </Modal>
    );
}

const Login = lazyPage(() => import("./Login"));
const SharesView = lazyPage(() => import("../features/shares/SharesView"));
const Preloads = lazyPage(() => import("../features/performance/Preloads"));
const TransferHistory = lazyPage(
    () => import("../features/transfers/TransferHistory"),
);
const FolderUpload = lazyPage(
    () => import("../features/transfers/FolderUpload"),
    DialogUnavailable,
);
const ActionDialog = lazyPage(
    () => import("../features/files/ActionDialog"),
    DialogUnavailable,
);
const Preview = lazyPage(
    () => import("../features/previews/Preview"),
    DialogUnavailable,
);
const ownerPageUnavailable = () => ({ default: PageUnavailable });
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

function DialogLoading() {
    return (
        <div className="dialog-loading" role="status">
            <Spinner /> Opening…
        </div>
    );
}

/** Reads the transfer list itself, so its progress does not re-render the page. */
function LiveTransferHistory(
    props: Omit<ComponentProps<typeof TransferHistory>, "items">,
) {
    const items = useSyncExternalStore(transfers.subscribe, transfers.snapshot);
    return <TransferHistory {...props} items={items} />;
}

export default function App() {
    const [location, setLocation] = useState(browserLocation);
    const [lockedShare, setLockedShare] = useState("");
    const [refresh, setRefresh] = useState(0);
    const [metadataRefresh, setMetadataRefresh] = useState(0);
    const [dialog, setDialog] = useState<ActionDialogState | null>(null);
    /** Opens when the browser has left the page of the preview. */
    const followingDialog = useRef<ActionDialogState | null>(null);
    const activeDialog = useRef(dialog);
    useLayoutEffect(() => {
        activeDialog.current = dialog;
    }, [dialog]);
    const [demoFilesReadOnly, setDemoFilesReadOnly] = useState(false);
    const [query, setQuery] = useState("");
    const [toast, setToast] = useState<ToastMessage | null>(null);
    const notify = useCallback(
        (message: string, error = false, action?: ToastMessage["action"]) =>
            setToast({ message, error, action }),
        [],
    );
    const shellRef = useRef<AppShellHandle | null>(null);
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
    const shownLocation = useRef(location);
    shownLocation.current = location;
    /** The row the viewer was opened from. */
    const openedFile = useRef("");
    const lastFolder = useRef("/");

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

    const [trails] = useState(createFolderTrails);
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
    const isPublic = isSharedPage(currentPath, location.auth);
    const publicShareLocked =
        isPublic && Boolean(lockedShare) && lockedShare === location.auth;
    const isSearch = currentPath.startsWith("/search_");
    const view = location.view;
    const isFolder = view === "files" && !isSearch;
    const transferSummary = useTransferSummary();
    const deletionProgress = useSyncExternalStore(
        transfers.subscribe,
        transfers.deletionSnapshot,
    );
    const onEndSessionReset = useCallback(() => {
        trails.clear();
        setDialog(null);
        setFolderSelection(null);
        setDemoFilesReadOnly(false);
    }, [trails]);
    const onSettingsSaved = useCallback(() => {
        shellRef.current?.dismissMenus();
    }, []);
    const onDemoFilesReadOnly = useCallback(() => {
        setDialog(null);
        setFolderSelection(null);
        shellRef.current?.dismissMenus();
        setDemoFilesReadOnly(true);
    }, []);
    const {
        authenticated,
        sessionError,
        retrySession,
        connectionLost,
        config,
        demoReadOnly,
        openDemo,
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
        ownerSignIn: location.signIn,
        hasDeviceUploads: transferSummary.hasDeviceUploads,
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
    const SettingsPage = LoadedSettingsPage ?? PageLoading;

    const searchLabel =
        view === "files"
            ? isPublic
                ? "Search Shared Folder"
                : "Search Files and Folders"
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
        onPreviewFound: (item) =>
            setDialog((current) =>
                current?.type === "preview" && current.item.id === item.id
                    ? { ...current, item }
                    : {
                          type: "preview",
                          item,
                          siblings: previewSiblings(
                              listingViewModel.rows,
                              item.id,
                          ),
                      },
            ),
    });
    listingRef.current = listing;
    const { loading, loadFailure } = listingSnapshot;
    // Transfer history stays mounted between visits, once it has been opened.
    const [transfersOpened, setTransfersOpened] = useState(false);
    useEffect(() => {
        if (view === "activity") setTransfersOpened(true);
    }, [view]);
    // Dialogs and players load once the file list is on screen, so opening the
    // first one does not wait for its script.
    const previewLinked = Boolean(location.previewId);
    useEffect(() => {
        if (previewLinked) Preview.preload();
    }, [previewLinked]);
    const listingShown = isFiles && !listingPending && !loading;
    useEffect(() => {
        if (!listingShown) return;
        return whenIdle(() => {
            if (!isPublic) ActionDialog.preload();
            Preview.preload();
        });
    }, [listingShown, isPublic]);
    useEffect(() => {
        // Without an earlier sign-in here, the login form comes next.
        if (!isPublic && !sessionHint()) Login.preload();
    }, [isPublic]);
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
            !isSearch &&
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

    const [transferPanelCollapsed, setTransferPanelCollapsed] =
        useState<boolean>();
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
            nextView: View = "files",
            auth = "",
            replace = false,
            state: Record<string, unknown> = {},
            settingsSection: SettingsSection = "cache",
        ) => {
            clearTimeout(searchTimer.current);
            setLocation(
                navigateLocation(
                    defaultLocationHost,
                    path,
                    nextView,
                    auth,
                    replace,
                    state,
                    settingsSection,
                ),
            );
            setDialog(null);
            shellRef.current?.dismissMenus(true);
        },
        [],
    );

    useEffect(() => {
        const pop = () => {
            clearTimeout(searchTimer.current);
            ownSearchNavigation.current = null;
            searchOrigin.current = searchHistoryOrigin();
            let next = browserLocation();
            const left = shownLocation.current;
            if (
                left.previewFromListing &&
                left.previewId &&
                !next.previewId &&
                next.position.focus &&
                next.position.focus ===
                    (openedFile.current || left.position.focus)
            ) {
                // Return to the file the viewer went on to.
                rememberListing({ focus: left.previewId });
                next = browserLocation();
            }
            openedFile.current = "";
            setLocation(
                !next.previewId && next.position.focus
                    ? {
                          ...next,
                          highlightId: next.position.focus,
                          returningToListing: true,
                      }
                    : next,
            );
            setDialog(followingDialog.current);
            followingDialog.current = null;
            shellRef.current?.dismissMenus();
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
                !searchLabel ||
                publicShareLocked ||
                (!isPublic && authenticated !== true) ||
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
    }, [authenticated, isPublic, publicShareLocked, searchLabel, revealSearch]);

    // The server returns the folder's breadcrumbs with its listing, so the
    // path never needs one request per ancestor, at any depth. Until they
    // arrive, the names already seen on the way here are shown.
    const folderReady = !listingPending || keepListing;
    const loadedCrumbs = useMemo(
        () =>
            folderReady && isFolder
                ? folderCrumbs(directory.breadcrumbs || [], isPublic)
                : null,
        [folderReady, isFolder, directory.breadcrumbs, isPublic],
    );
    const knownTrail =
        isFolder && !folderReady
            ? trails.find(location.auth, currentPath)
            : undefined;
    const crumbs = loadedCrumbs ?? knownTrail?.crumbs ?? [];
    useEffect(() => {
        if (loadedCrumbs && directory.breadcrumbs?.length)
            trails.loaded(
                location.auth,
                loadedCrumbs,
                directory.name && directory.name !== "/"
                    ? directory.name
                    : (loadedCrumbs.at(-1)?.name ?? ""),
            );
    }, [
        trails,
        loadedCrumbs,
        directory.breadcrumbs,
        directory.name,
        location.auth,
    ]);

    const closeDialog = () => leaveDialog(null);
    const leaveDialog = (following: ActionDialogState | null) => {
        if (dialog?.type !== "preview") {
            setDialog(following);
            return;
        }
        const next = clearPreviewLocation(defaultLocationHost);
        if (next) setLocation(next);
        // Going back in the history closes every dialog, so that opens it.
        else followingDialog.current = following;
        setDialog(next && following);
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
                                      : knownTrail?.name || "Shared Files"
                                  : currentPath === "/"
                                    ? "My Files"
                                    : directory.name ||
                                      knownTrail?.name ||
                                      "Folder";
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
        if (rejected.length) notify(describeRejectedFiles(rejected), true);
        shellRef.current?.dismissMenus();
    };
    const pickFiles = () => {
        shellRef.current?.closeNewMenu();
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
        shellRef.current?.closeNewMenu();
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
    const dropLabel = isPublic
        ? null
        : !isFolder
          ? "Open a folder in My Files to upload"
          : admissionPaused
            ? "Uploads are paused"
            : "Drop to upload to " + title;
    const onDropFiles = (event: DragEvent<HTMLElement>) => {
        if (!event.dataTransfer.files.length) return;
        event.preventDefault();
        if (isPublic) return;
        if (view !== "files" || isSearch || dialog || folderSelection) {
            notify("Open a folder in My Files before dropping files.", true);
            return;
        }
        const entries = Array.from(event.dataTransfer.items, (item) =>
            item.webkitGetAsEntry?.(),
        );
        if (entries.some((entry) => entry?.isDirectory)) {
            if (entries.length > 1) {
                notify("Drop one folder at a time, without other files.", true);
                return;
            }
            if (admissionPaused) {
                notify(
                    "File changes and new uploads are paused. You can still browse, preview and download.",
                    true,
                );
                return;
            }
            void readDroppedFolder(entries[0] as FileSystemDirectoryEntry).then(
                (files) =>
                    setFolderSelection({ files, destination, name: title }),
                () =>
                    notify(
                        "This folder could not be read. Use New → Upload Folder instead.",
                        true,
                    ),
            );
            return;
        }
        addFiles(Array.from(event.dataTransfer.files));
    };

    const locateTransfer = async (item: Transfer, folder = false) => {
        if (item.state !== "completed" && !keepsSomeFiles(item)) return;
        try {
            const targetDestination = folder
                ? transferFolderDestination(item)
                : item.destination;
            const target = await api.transferLocation(
                folder ? undefined : item.jobId,
                targetDestination,
                !folder &&
                    !["torrent", "extract", "copy"].includes(item.kind || "") &&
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
            const path = (isPublic ? "/share_" : "/") + item.id;
            trails.opening(
                location.auth,
                { path, name: item.name },
                loadedCrumbs ?? [],
            );
            navigate(path, "files", location.auth);
        } else {
            setLocation(
                pushPreviewLocation(
                    defaultLocationHost,
                    item.id,
                    item.path,
                    isRecent,
                ),
            );
            openedFile.current = item.id;
            setDialog({
                type: "preview",
                item,
                siblings: previewSiblings(listingViewModel.rows, item.id),
                recent: isRecent,
            });
        }
    };
    const openSibling = (item: DriveItem) => {
        if (dialog?.type !== "preview") return;
        setLocation(
            replacePreviewLocation(
                defaultLocationHost,
                item.id,
                dialog.recent ? item.path : undefined,
            ),
        );
        setDialog({ ...dialog, item });
    };

    // A copied results link leaves no folder to go back to, so the results
    // name the shared one.
    const shareHome = directory.share_home;
    const defaultSearchOrigin = !isPublic
        ? lastFolder.current
        : shareHome
          ? "/share_" + (shareHome.split("/").at(-1) || "root")
          : "";
    const clearSearch = () => {
        clearTimeout(searchTimer.current);
        if (
            isPublic &&
            isSearch &&
            !searchOrigin.current &&
            !defaultSearchOrigin
        ) {
            setQuery(currentPath.slice(8));
            return;
        }
        setQuery("");
        setScopedSearch({ view, query: "" });
        setSearchOffset(0);
        if (view === "files" && isSearch) {
            const origin = searchOrigin.current || defaultSearchOrigin;
            searchOrigin.current = null;
            ownSearchNavigation.current = null;
            navigate(origin, "files", isPublic ? location.auth : "", true);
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
        const origin = searchOrigin.current || defaultSearchOrigin;
        ownSearchNavigation.current = path;
        setSearchOffset(0);
        navigate(
            path,
            "files",
            isPublic ? location.auth : "",
            isSearch && !commit,
            { tgdriveSearchOrigin: origin },
        );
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

    const pageHeading = (
        <PageHeading
            title={title}
            view={view}
            currentPath={currentPath}
            auth={location.auth}
            isPublic={isPublic}
            isFiles={isFiles}
            isSearch={isSearch}
            isRecent={isRecent}
            showCrumbs={isFolder}
            crumbs={crumbs}
            crumbsExpanded={crumbsExpanded}
            onExpandCrumbs={() => setCrumbsExpanded(true)}
            demoData={config.demo_data}
            mobile={mobile}
            navigationDrawer={navigationDrawer}
            search={{
                label: isPublic && loadFailure?.unavailable ? "" : searchLabel,
                query,
                expanded: searchExpanded,
                loading,
                inputRef: searchInput,
                triggerRef: searchTrigger,
                onReveal: revealSearch,
                onExpandedChange: (expanded) => {
                    if (!expanded) requestedSearchFocus.current = null;
                    setSearchExpanded(expanded);
                },
                onSubmit: onSearch,
                onChange: changeSearch,
                onClear: clearSearch,
                onCompositionStart: () => {
                    searchComposing.current = true;
                    clearTimeout(searchTimer.current);
                },
                onCompositionEnd: (value) => {
                    searchComposing.current = false;
                    changeSearch(value);
                },
                onEscape: () => {
                    if (searchComposing.current) return;
                    clearSearch();
                    if (mobile) {
                        requestedSearchFocus.current = null;
                        setSearchExpanded(false);
                        searchTrigger.current?.focus();
                    }
                },
            }}
            onNavigate={(path, nextView, auth) =>
                navigate(path, nextView, auth)
            }
        />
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
    if (
        !isPublic &&
        (authenticated === null ||
            (location.signIn && configLoad === "loading" && !configReady))
    )
        return <StartupScreen error={sessionError} onRetry={retrySession} />;
    // A visitor of an open demo can sign in as its owner at any time.
    const ownerSignIn = location.signIn && openDemo && demoReadOnly;
    if (!isPublic && (authenticated === false || ownerSignIn))
        return (
            <>
                <Suspense fallback={<StartupScreen />}>
                    <Login
                        openDemo={openDemo}
                        onSuccess={() => {
                            setLocation(signInLocation(false));
                            onLoginSuccess();
                            setToast(null);
                        }}
                    />
                </Suspense>
                {toast && <Toast toast={toast} close={() => setToast(null)} />}
            </>
        );

    const openSignIn = () => setLocation(signInLocation(true));
    const progressMode =
        isPublic || configLoad !== "ready"
            ? undefined
            : demoReadOnly
              ? "demo"
              : "server";
    const logsPage = demoReadOnly ? (
        <ErrorNotice message="Logs are available to the owner." />
    ) : (
        <Suspense fallback={<PageLoading />}>
            <OwnerLogs onNotice={notify} />
        </Suspense>
    );

    if (config.recovery_only && !isPublic)
        return (
            <RecoveryShell
                view={view}
                demoReadOnly={demoReadOnly}
                configLoad={configLoad}
                configGate={configGate}
                logsPage={logsPage}
                recoveryContent={
                    <Suspense fallback={<PageLoading />}>
                        <ChannelBackup
                            recoveryOnly
                            demoMode={demoReadOnly}
                            onNotice={notify}
                        />
                    </Suspense>
                }
                toast={toast}
                onCloseToast={() => setToast(null)}
                onOwnerSignIn={
                    openDemo && demoReadOnly ? openSignIn : undefined
                }
                onLoggedOut={endSession}
            />
        );

    return (
        <>
            <AppShell
                shellRef={shellRef}
                workspaceRef={workspace}
                title={title}
                mobile={mobile}
                navigationDrawer={navigationDrawer}
                routineUploadsInTabBar={routineUploadsInTabBar}
                navigation={{
                    view,
                    settingsSection: location.settingsSection,
                    isPublic,
                    isFiles,
                    isSearch,
                    configReady,
                    demoReadOnly,
                    demoData: config.demo_data,
                    admissionPaused,
                    telegramWarning,
                    connectionLost,
                    onNavigate: navigate,
                    onLoadSettingsPage: loadSettingsPage,
                    onOwnerSignIn:
                        openDemo && demoReadOnly ? openSignIn : undefined,
                    onLoggedOut: () => {
                        endSession();
                        notify("Logged out. Server transfers continue.");
                    },
                }}
                transfers={{
                    ...transferSummary,
                    collapsed: transferPanelCollapsed,
                    onCollapsedChange: setTransferPanelCollapsed,
                    onLocate: (item, folder) =>
                        void locateTransfer(item, folder),
                    onError: (message) => notify(message, true),
                }}
                newMenu={{
                    onPickFiles: pickFiles,
                    onPickFolder: pickFolder,
                    onNewFolder: () => setDialog({ type: "folder" }),
                    onUploadUrl: () => setDialog({ type: "url" }),
                    onImportTorrent: () => setDialog({ type: "torrent" }),
                }}
                dropLabel={dropLabel}
                onDropFiles={onDropFiles}
            >
                {!isFiles && pageHeading}
                {!isPublic && view === "settings" && (
                    <nav
                        className="settings-sections"
                        aria-label="Settings sections"
                    >
                        {SETTINGS_SECTIONS.map((entry) =>
                            renderNavigationLink(
                                { ...entry, view: "settings" },
                                {
                                    view,
                                    settingsSection: location.settingsSection,
                                    configReady,
                                    demoReadOnly,
                                    activeCount: transferSummary.activeCount,
                                    onLoadSettingsPage: loadSettingsPage,
                                    onNavigate: navigate,
                                },
                            ),
                        )}
                    </nav>
                )}
                <ErrorBoundary resetKey={view + location.auth + currentPath}>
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
                            refreshKey={String(metadataRefresh)}
                            progressMode={isPublic ? "share" : progressMode}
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
                        <Suspense fallback={<PageLoading />}>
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
                        </Suspense>
                    ) : view === "logs" ? (
                        logsPage
                    ) : view === "preloads" ? (
                        <Suspense fallback={<PageLoading />}>
                            <Preloads
                                query={scopedQuery}
                                onError={(message) => notify(message, true)}
                                onNotice={notify}
                                demoMode={demoReadOnly}
                            />
                        </Suspense>
                    ) : view === "performance" ? (
                        <Suspense fallback={<PageLoading />}>
                            <PerformancePanel
                                maxFileSizeBytes={config.max_file_size}
                                demoMode={demoReadOnly}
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
                                        <Suspense fallback={<PageLoading />}>
                                            <SettingsManagement
                                                demoMode={demoReadOnly}
                                                onNotice={notify}
                                            />
                                        </Suspense>
                                    ) : view === "storage" ? (
                                        <Suspense fallback={<PageLoading />}>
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
                    {!isPublic && (transfersOpened || view === "activity") && (
                        <Activity
                            mode={view === "activity" ? "visible" : "hidden"}
                        >
                            <Suspense fallback={<PageLoading />}>
                                <LiveTransferHistory
                                    onBrowseFiles={() => navigate("/", "files")}
                                    onClearSearch={clearSearch}
                                    active={view === "activity"}
                                    onNotice={notify}
                                    query={
                                        view === "activity" ? scopedQuery : ""
                                    }
                                    onLocate={(item, folder) =>
                                        void locateTransfer(item, folder)
                                    }
                                    onError={(message) => notify(message, true)}
                                />
                            </Suspense>
                        </Activity>
                    )}
                </ErrorBoundary>
            </AppShell>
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
            <ErrorBoundary
                resetKey={dialog ?? folderSelection}
                fallback={() => (
                    <DialogUnavailable
                        onClose={() => {
                            setFolderSelection(null);
                            closeDialog();
                        }}
                    />
                )}
            >
                <Suspense fallback={<DialogLoading />}>
                    {folderSelection && !isPublic && authenticated && (
                        <FolderUpload
                            files={folderSelection.files}
                            destination={folderSelection.destination}
                            destinationName={folderSelection.name}
                            maxSize={
                                config.max_file_size || Number.MAX_SAFE_INTEGER
                            }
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
                    {dialog?.type === "preview" ? (
                        <Preview
                            item={dialog.item}
                            siblings={dialog.siblings}
                            onNavigate={openSibling}
                            onExtract={
                                authenticated &&
                                !isPublic &&
                                !directory.read_only &&
                                !dialog.item.read_only
                                    ? (item) =>
                                          leaveDialog({ type: "extract", item })
                                    : undefined
                            }
                            auth={location.auth}
                            progressMode={progressMode}
                            onClose={closeDialog}
                        />
                    ) : dialog ? (
                        <ActionDialog
                            key={
                                dialog.type +
                                ("item" in dialog ? dialog.item.id : "")
                            }
                            dialog={dialog}
                            destination={destination}
                            destinationName={
                                destination === "/" ? "My Files" : title
                            }
                            onClose={closeDialog}
                            onChanged={() => onDialogChanged(dialog)}
                            onShared={reload}
                            onFolderCreated={reloadAfterChange}
                            onMoveComplete={
                                view === "starred"
                                    ? (skipped) =>
                                          onMoveComplete(dialog, skipped)
                                    : undefined
                            }
                            onNotice={notify}
                            onDelete={(targets) => {
                                closeDialog();
                                void action("delete", targets).catch(() => {});
                            }}
                            onRestore={(targets) =>
                                action("restore", targets, true)
                            }
                            onTrash={(targets) => {
                                // The notice with Undo closes with an open dialog.
                                closeDialog();
                                void action("trash", targets, true).catch(
                                    () => {},
                                );
                            }}
                        />
                    ) : null}
                </Suspense>
            </ErrorBoundary>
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
        </>
    );
}

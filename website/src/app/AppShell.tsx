import {
    useCallback,
    useEffect,
    useImperativeHandle,
    useLayoutEffect,
    useRef,
    useState,
    useSyncExternalStore,
    type ComponentProps,
    type DragEvent,
    type FormEvent,
    type MouseEvent,
    type ReactNode,
    type RefObject,
} from "react";
import { UnstyledButton } from "@mantine/core";
import {
    ArrowDownUp,
    ArrowLeft,
    BookOpen,
    Bot,
    ChartNoAxesCombined,
    ChevronRight,
    Clock,
    Database,
    FolderClosed,
    Gauge,
    Globe,
    HardDrive,
    Laptop,
    Link,
    Logs as LogsIcon,
    Menu,
    Plug,
    Plus,
    Search,
    Server,
    Settings as SettingsIcon,
    ShieldAlert,
    ShieldCheck,
    SlidersHorizontal,
    Star,
    Trash2,
    Upload,
    WifiOff,
    X,
} from "lucide-react";
import BrandLogo from "../shared/BrandLogo";
import GitHubMark from "../shared/GitHubMark";
import ThemeControl from "../shared/ThemeControl";
import type { View } from "../shared/types";
import {
    transfers as transferStore,
    type Transfer,
} from "../features/transfers/transfers";
import TransferPanel from "../features/transfers/TransferPanel";
import { MobileTransferSummary } from "../features/transfers/TransferPanelSummary";
import DemoVisitNotice from "./DemoVisitNotice";
import OwnerSignIn from "./OwnerSignIn";
import SidebarLogout from "./SidebarLogout";
import NewItemMenu from "./NewItemMenu";
import type { TelegramWarning } from "./useDriveSession";

export type SettingsSection =
    "cache" | "transfers" | "bot-imports" | "webdav" | "regional";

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

export const SETTINGS_SECTIONS = [
    { section: "cache", label: "Cache", icon: Database },
    { section: "transfers", label: "Transfer limits", icon: Gauge },
    { section: "bot-imports", label: "Bot imports", icon: Bot },
    { section: "webdav", label: "WebDAV", icon: Laptop },
    { section: "regional", label: "Timezone", icon: Globe },
] as const;

export function handleLocalLink(event: MouseEvent<HTMLAnchorElement>) {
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

export interface NavigationLinkItem {
    view: View;
    label: string;
    icon: typeof HardDrive;
    path?: string;
    section?: SettingsSection;
}

export function renderNavigationLink(
    item: NavigationLinkItem,
    options: {
        view: View;
        settingsSection: SettingsSection;
        configReady: boolean;
        demoReadOnly: boolean;
        activeCount: number;
        onLoadSettingsPage: () => void;
        onNavigate: (
            path: string,
            view?: View,
            auth?: string,
            replace?: boolean,
            state?: Record<string, unknown>,
            settingsSection?: SettingsSection,
        ) => void;
    },
) {
    if (item.view === "logs" && (!options.configReady || options.demoReadOnly))
        return null;
    const params = new URLSearchParams();
    if (item.view === "trash") params.set("path", "/trash");
    else if (item.view !== "files") params.set("view", item.view);
    if (item.section) params.set("section", item.section);
    const current =
        options.view === item.view &&
        (!item.section || options.settingsSection === item.section);
    const onSettingsIntent =
        item.view === "settings" && !item.section
            ? options.onLoadSettingsPage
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
                options.onNavigate(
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
            {item.view === "activity" && options.activeCount > 0 && (
                <span className="nav-count">{options.activeCount}</span>
            )}
        </a>
    );
}

export interface PageHeadingSearch {
    label: string;
    query: string;
    expanded: boolean;
    loading: boolean;
    inputRef: RefObject<HTMLInputElement | null>;
    triggerRef: RefObject<HTMLButtonElement | null>;
    onReveal: (select?: boolean) => void;
    onExpandedChange: (expanded: boolean) => void;
    onSubmit: (event: FormEvent) => void;
    onChange: (value: string) => void;
    onClear: () => void;
    onCompositionStart: () => void;
    onCompositionEnd: (value: string) => void;
    onEscape: () => void;
}

export interface PageHeadingProps {
    title: string;
    view: View;
    currentPath: string;
    auth: string;
    isPublic: boolean;
    isFiles: boolean;
    isSearch: boolean;
    isRecent: boolean;
    showCrumbs: boolean;
    crumbs: Array<{ path: string; name: string }>;
    crumbsExpanded: boolean;
    onExpandCrumbs: () => void;
    demoData?: boolean;
    mobile: boolean;
    navigationDrawer: boolean;
    search: PageHeadingSearch;
    onNavigate: (path: string, view?: View, auth?: string) => void;
}

export function PageHeading({
    title,
    view,
    currentPath,
    auth,
    isPublic,
    isFiles,
    isSearch,
    isRecent,
    showCrumbs,
    crumbs,
    crumbsExpanded,
    onExpandCrumbs,
    demoData,
    mobile,
    navigationDrawer,
    search,
    onNavigate,
}: PageHeadingProps) {
    const showBreadcrumbs =
        showCrumbs &&
        !isSearch &&
        view !== "trash" &&
        view !== "starred" &&
        !isRecent &&
        crumbs.length > 1;
    const parentCrumb = showBreadcrumbs ? crumbs.at(-2) : undefined;
    const parentLabel = parentCrumb ? "Back to " + parentCrumb.name : "";
    return (
        <div className="page-heading">
            <div>
                {showBreadcrumbs && (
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
                                            onClick={onExpandCrumbs}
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
                                                ...(auth ? { auth } : {}),
                                            })
                                        }
                                        onClick={(event) => {
                                            if (!handleLocalLink(event)) return;
                                            onNavigate(
                                                crumb.path,
                                                "files",
                                                auth,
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
                    {parentCrumb && (
                        <button
                            type="button"
                            className="icon-button folder-back-button"
                            aria-label={parentLabel}
                            title={parentLabel}
                            onClick={() =>
                                onNavigate(parentCrumb.path, "files", auth)
                            }
                        >
                            <ArrowLeft size={18} aria-hidden="true" />
                        </button>
                    )}
                    <h1 title={isFiles ? title : undefined}>{title}</h1>
                    {demoData && (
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
                        Files and folders matching “{currentPath.slice(8)}”{" "}
                        {isPublic
                            ? "in this shared folder"
                            : "across your drive"}
                    </p>
                )}
                {view === "trash" && (
                    <p className="page-subtitle">
                        Trashed items cannot be opened through public links.
                    </p>
                )}
            </div>
            {search.label && mobile && (
                <button
                    ref={search.triggerRef}
                    type="button"
                    className="icon-button compact-search-trigger"
                    aria-label={search.label}
                    aria-controls="page-search-form"
                    aria-expanded={search.expanded || Boolean(search.query)}
                    onClick={() => search.onReveal()}
                >
                    <Search size={19} aria-hidden="true" />
                </button>
            )}
            {search.label && (
                <form
                    id="page-search-form"
                    hidden={mobile && !search.expanded && !search.query}
                    className={
                        "search-form" +
                        (isSearch && search.loading ? " search-pending" : "")
                    }
                    role="search"
                    aria-label={search.label}
                    onSubmit={search.onSubmit}
                    onBlur={(event) => {
                        if (
                            mobile &&
                            !search.query &&
                            !event.currentTarget.contains(event.relatedTarget)
                        )
                            search.onExpandedChange(false);
                    }}
                    aria-busy={isSearch && search.loading}
                >
                    <button
                        type="submit"
                        className="icon-button"
                        aria-label="Search"
                    >
                        <Search size={18} aria-hidden="true" />
                    </button>
                    <label className="sr-only" htmlFor="file-search">
                        {search.label}
                    </label>
                    <input
                        id="file-search"
                        ref={search.inputRef}
                        type="search"
                        maxLength={255}
                        aria-describedby="search-help"
                        value={search.query}
                        onFocus={() => search.onExpandedChange(true)}
                        onChange={(event) =>
                            search.onChange(event.target.value)
                        }
                        onCompositionStart={search.onCompositionStart}
                        onCompositionEnd={(event) =>
                            search.onCompositionEnd(event.currentTarget.value)
                        }
                        onKeyDown={(event) => {
                            if (event.key === "Escape") {
                                event.preventDefault();
                                search.onEscape();
                            }
                        }}
                        placeholder={search.label}
                    />
                    <span id="search-help" className="sr-only">
                        {view === "files"
                            ? isPublic
                                ? "Search names in this shared folder. Press Escape to return to the previous folder."
                                : "Search names across your drive. Press Escape to return to the previous folder."
                            : "Search this page. Press Escape to clear the search."}
                    </span>
                    {mobile && !search.query && (
                        <button
                            className="icon-button"
                            type="button"
                            aria-label="Close Search"
                            onClick={() => {
                                search.onExpandedChange(false);
                                search.triggerRef.current?.focus();
                            }}
                        >
                            <X size={17} aria-hidden="true" />
                        </button>
                    )}
                    {search.query && (
                        <button
                            className="icon-button"
                            type="button"
                            aria-label="Clear Search"
                            onClick={search.onClear}
                        >
                            <X size={17} />
                        </button>
                    )}
                </form>
            )}
            {(!navigationDrawer || isPublic) && !mobile && <ThemeControl />}
        </div>
    );
}

export interface AppShellHandle {
    closeNewMenu: () => void;
    dismissMenus: (returnToMain?: boolean) => void;
}

export interface AppShellNavigation {
    view: View;
    settingsSection: SettingsSection;
    isPublic: boolean;
    isFiles: boolean;
    isSearch: boolean;
    configReady: boolean;
    demoReadOnly: boolean;
    demoData?: boolean;
    admissionPaused: boolean;
    telegramWarning: TelegramWarning | null;
    connectionLost: boolean;
    onNavigate: (
        path: string,
        view?: View,
        auth?: string,
        replace?: boolean,
        state?: Record<string, unknown>,
        settingsSection?: SettingsSection,
    ) => void;
    onLoadSettingsPage: () => void;
    /** Set while someone visits an open demo without a password. */
    onOwnerSignIn?: () => void;
    onLoggedOut: () => void;
}

export interface AppShellTransfers {
    activeCount: number;
    mobileUploadIssues: boolean;
    mobileActiveCount: number;
    noticeKey: string;
    collapsed: boolean | undefined;
    onCollapsedChange: (collapsed: boolean) => void;
    onLocate: (item: Transfer, folder?: boolean) => void;
    onError: (message: string) => void;
}

export interface AppShellNewMenuActions {
    onPickFiles: () => void;
    onPickFolder: () => void;
    onNewFolder: () => void;
    onUploadUrl: () => void;
    onImportTorrent: () => void;
}

export interface AppShellProps {
    shellRef?: RefObject<AppShellHandle | null>;
    workspaceRef?: RefObject<HTMLElement | null>;
    title: string;
    mobile: boolean;
    navigationDrawer: boolean;
    routineUploadsInTabBar: boolean;
    navigation: AppShellNavigation;
    transfers: AppShellTransfers;
    newMenu: AppShellNewMenuActions;
    /** What dropping files here does. Null when this page takes no files. */
    dropLabel: string | null;
    onDropFiles: (event: DragEvent<HTMLElement>) => void;
    children: ReactNode;
}

const useTransferItems = () =>
    useSyncExternalStore(transferStore.subscribe, transferStore.snapshot);

// These read the transfer list themselves. Upload progress arrives several
// times a second and must not re-render the page around them.
function LiveTransferPanel(
    props: Omit<ComponentProps<typeof TransferPanel>, "items">,
) {
    return <TransferPanel {...props} items={useTransferItems()} />;
}

function LiveMobileTransferSummary() {
    return <MobileTransferSummary items={useTransferItems()} />;
}

export default function AppShell({
    shellRef,
    workspaceRef,
    title,
    mobile,
    navigationDrawer,
    routineUploadsInTabBar,
    navigation,
    transfers,
    newMenu,
    dropLabel,
    onDropFiles,
    children,
}: AppShellProps) {
    const { view, isPublic, isFiles, isSearch } = navigation;
    const [newOpen, setNewOpen] = useState(false);
    const newOpenRef = useRef(newOpen);
    useLayoutEffect(() => {
        newOpenRef.current = newOpen;
    }, [newOpen]);
    const newInvoker = useRef<HTMLButtonElement | null>(null);
    const closeNewMenu = useCallback(() => {
        if (!newOpenRef.current) return;
        setNewOpen(false);
        const invoker = newInvoker.current;
        const target =
            invoker?.isConnected && !invoker.closest("[inert]")
                ? invoker
                : document.getElementById("compact-new-button");
        target?.focus({ preventScroll: true });
    }, []);

    const [mobileNav, setMobileNav] = useState(false);
    const navigationReturn = useRef<HTMLElement | null>(null);
    useEffect(() => {
        if (!navigationDrawer) setMobileNav(false);
    }, [navigationDrawer]);
    useEffect(() => {
        if (!mobileNav) return;
        const nav = document.getElementById("drive-navigation");
        const controls = () =>
            Array.from(
                nav?.querySelectorAll<HTMLElement>(
                    "a[href],button:not(:disabled),summary",
                ) || [],
            ).filter((element) => element.getClientRects().length > 0);
        (
            nav?.querySelector<HTMLElement>('[aria-current="page"]') ||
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
                        !nav?.contains(document.activeElement))
                ) {
                    event.preventDefault();
                    last?.focus();
                } else if (
                    !event.shiftKey &&
                    (document.activeElement === last ||
                        !nav?.contains(document.activeElement))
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

    const dismissMenus = useCallback((returnToMain = false) => {
        setNewOpen(false);
        if (returnToMain)
            navigationReturn.current = document.getElementById("main-content");
        setMobileNav(false);
    }, []);
    useImperativeHandle(shellRef, () => ({ closeNewMenu, dismissMenus }), [
        closeNewMenu,
        dismissMenus,
    ]);

    const activeTool = TOOLS_NAVIGATION.links.find(
        (tool) => tool.view === view,
    );
    const [toolsOverride, setToolsOverride] = useState<{
        view: View;
        expanded: boolean;
    }>();
    // Opening or closing the group by hand counts until the page changes. Otherwise
    // it would open by itself when somebody returns to that page later.
    if (toolsOverride && toolsOverride.view !== view)
        setToolsOverride(undefined);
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
    }, [isPublic, navigationDrawer, mobileNav, view]);

    const [dismissedTransferNotice, setDismissedTransferNotice] = useState("");
    const [draggingFiles, setDraggingFiles] = useState(false);
    const mobileTransfersButton = useRef<HTMLButtonElement>(null);

    const navLinkOptions = {
        view,
        settingsSection: navigation.settingsSection,
        configReady: navigation.configReady,
        demoReadOnly: navigation.demoReadOnly,
        activeCount: transfers.activeCount,
        onLoadSettingsPage: navigation.onLoadSettingsPage,
        onNavigate: navigation.onNavigate,
    };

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
                            if (handleLocalLink(event))
                                navigation.onNavigate("/");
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
                        disabled={navigation.admissionPaused}
                        className="new-button"
                        aria-expanded={newOpen}
                        aria-controls="new-menu"
                        onClick={(event) => {
                            newInvoker.current = event.currentTarget;
                            if (view !== "files") {
                                navigation.onNavigate("/", "files");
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
                                                {group.links.map((item) =>
                                                    renderNavigationLink(
                                                        item,
                                                        navLinkOptions,
                                                    ),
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
                                            {group.links.map((item) =>
                                                renderNavigationLink(
                                                    item,
                                                    navLinkOptions,
                                                ),
                                            )}
                                        </>
                                    )}
                                </div>
                            ))}
                        </nav>
                        <div className="sidebar-bottom">
                            {navigation.demoData && (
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
                            {navigation.onOwnerSignIn ? (
                                <OwnerSignIn
                                    onOpen={navigation.onOwnerSignIn}
                                />
                            ) : (
                                <SidebarLogout
                                    onLoggedOut={() => {
                                        setMobileNav(false);
                                        setNewOpen(false);
                                        navigation.onLoggedOut();
                                    }}
                                />
                            )}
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
                    if (!event.dataTransfer.types.includes("Files")) return;
                    event.preventDefault();
                    setDraggingFiles(true);
                }}
                onDragLeave={(event) => {
                    const entered = event.relatedTarget as Node | null;
                    if (!event.currentTarget.contains(entered))
                        setDraggingFiles(false);
                }}
                onDrop={(event) => {
                    setDraggingFiles(false);
                    onDropFiles(event);
                }}
            >
                {draggingFiles && dropLabel && (
                    <div className="drop-overlay" aria-hidden="true">
                        <span>
                            <Upload size={20} /> {dropLabel}
                        </span>
                    </div>
                )}
                <header
                    className="topbar"
                    hidden={!navigationDrawer && !isPublic}
                >
                    {isPublic ? (
                        <a href="/" className="brand">
                            <BrandLogo />
                        </a>
                    ) : (
                        <button
                            id="navigation-toggle"
                            className="icon-button mobile-menu"
                            aria-controls="drive-navigation"
                            aria-label="Toggle Navigation"
                            aria-expanded={mobileNav}
                            onClick={(event) => {
                                navigationReturn.current = event.currentTarget;
                                setMobileNav(!mobileNav);
                            }}
                        >
                            <Menu size={22} />
                        </button>
                    )}
                    {navigationDrawer && !isPublic && (
                        <>
                            <a
                                className="mobile-brand"
                                href="/"
                                onClick={(event) => {
                                    if (handleLocalLink(event))
                                        navigation.onNavigate("/");
                                }}
                            >
                                <BrandLogo size="compact" />
                            </a>
                            {view === "files" && !isSearch && (
                                <button
                                    id="compact-new-button"
                                    type="button"
                                    disabled={navigation.admissionPaused}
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
                    ref={workspaceRef}
                    className={"workspace" + (isFiles ? " file-workspace" : "")}
                    aria-label={title}
                >
                    {navigation.connectionLost && (
                        <p className="connection-lost" role="status">
                            <WifiOff size={16} aria-hidden="true" />
                            Could not reach TGDrive. Reconnecting…
                        </p>
                    )}
                    {navigation.onOwnerSignIn && <DemoVisitNotice />}
                    {!isPublic && navigation.admissionPaused && (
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
                                    onClick={() =>
                                        navigation.onNavigate(
                                            "/",
                                            "connections",
                                        )
                                    }
                                >
                                    Open Connections
                                </button>
                            )}
                        </div>
                    )}
                    {!isPublic &&
                        navigation.telegramWarning &&
                        view !== "connections" && (
                            <div
                                className="restart-required-banner"
                                role="status"
                            >
                                <ShieldAlert size={20} />
                                <div>
                                    <strong>
                                        {navigation.telegramWarning.reconnecting
                                            ? "Reconnecting automatically"
                                            : "A Telegram connection needs attention"}
                                    </strong>
                                    <p>{navigation.telegramWarning.detail}</p>
                                </div>
                                <button
                                    type="button"
                                    className="text-button"
                                    onClick={() =>
                                        navigation.onNavigate(
                                            "/",
                                            "connections",
                                        )
                                    }
                                >
                                    Open Connections
                                </button>
                            </div>
                        )}
                    {children}
                </section>
                {!mobile && !isPublic && view !== "activity" && (
                    <LiveTransferPanel
                        pageContext={view}
                        collapsed={transfers.collapsed}
                        onCollapsedChange={transfers.onCollapsedChange}
                        onOpenTransfers={() =>
                            navigation.onNavigate("/", "activity")
                        }
                        onLocate={transfers.onLocate}
                        onError={transfers.onError}
                    />
                )}
                {mobile &&
                    !isPublic &&
                    view !== "activity" &&
                    dismissedTransferNotice !== transfers.noticeKey &&
                    (transfers.mobileUploadIssues ||
                        (!routineUploadsInTabBar &&
                            transfers.mobileActiveCount > 0)) && (
                        <div className="mobile-transfer-status">
                            <button
                                type="button"
                                className="mobile-transfer-open"
                                onClick={() =>
                                    navigation.onNavigate("/", "activity")
                                }
                                aria-label="Open transfer progress"
                                aria-describedby="mobile-transfer-description"
                            >
                                <span id="mobile-transfer-description">
                                    <LiveMobileTransferSummary />
                                </span>
                                <ChevronRight size={18} aria-hidden="true" />
                            </button>
                            <button
                                type="button"
                                className="icon-button mobile-transfer-dismiss"
                                aria-label="Dismiss transfer notice"
                                onClick={() => {
                                    setDismissedTransferNotice(
                                        transfers.noticeKey,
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
                                onClick={() =>
                                    navigation.onNavigate("/", tab.view)
                                }
                            >
                                <span className="mobile-tab-icon">
                                    <tab.icon size={21} aria-hidden="true" />
                                    {tab.view === "activity" &&
                                        transfers.activeCount > 0 && (
                                            <span className="mobile-tab-count">
                                                {transfers.activeCount}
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
            <NewItemMenu
                open={newOpen}
                onClose={closeNewMenu}
                onPickFiles={newMenu.onPickFiles}
                onPickFolder={newMenu.onPickFolder}
                onNewFolder={newMenu.onNewFolder}
                onUploadUrl={newMenu.onUploadUrl}
                onImportTorrent={newMenu.onImportTorrent}
            />
        </div>
    );
}

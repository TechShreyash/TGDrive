import {
    useCallback,
    useEffect,
    useMemo,
    useRef,
    useState,
    type CSSProperties,
    type ReactNode,
    type SetStateAction,
} from "react";
import { useMediaQuery } from "@mantine/hooks";
import {
    Select,
    SelectContent,
    SelectItem,
    SelectItemIndicator,
    SelectTrigger,
    SelectValue,
} from "@ui-sdk/react/select";
import { Toggle, ToggleGroup } from "@ui-sdk/react/toggle";
import {
    Check,
    ChevronDown,
    ListFilter,
    Clock,
    Search,
    Star,
    AlertCircle,
    Folder,
    Upload,
    Move,
    Trash2,
    RefreshCw,
    ChevronRight,
    ChevronLeft,
    List,
    LayoutGrid,
    ArrowUp,
    ArrowDown,
    SquareCheck,
    Archive,
    Image,
    FileText,
    Music,
    FolderOpen,
} from "lucide-react";
import type { ActionDialogState } from "./ActionDialog";
import {
    formatBytes,
    formatDate,
    formatShortDate,
    type DriveItem,
    type NodeType,
} from "../../shared/types";
import { MARKED_PAGE_SIZE } from "../../shared/api";
import { FileIcon, Spinner } from "../../shared/components";
import SortMenu from "./SortMenu";
import FileThumbnail from "./FileThumbnail";
import type { ReaderProgressMode } from "../previews/ReaderProgress";
import { thumbnailCandidate } from "./thumbnails";
import "./FileBrowser.css";
import { COMPACT_LAYOUT_QUERY } from "../../shared/responsive";
import {
    DEFAULT_FILE_SORT,
    defaultSortOrder,
    sortDriveItems,
    type FileSort,
    type SortOrder,
} from "./fileSorting";
import { filterGroup, type FileFilter } from "./fileFilters";
import SelectAllCheckbox from "./SelectAllCheckbox";
import FileRowActions from "./FileRowActions";
import { hideItemMenus, useItemContextMenu } from "./useItemContextMenu";
import { useFileRowEnrichment } from "./useFileRowEnrichment";
import { ROW_CONTROL, useFileSelection } from "./useFileSelection";
import type { ListingViewModel } from "./useDriveListing";

export type { FileFilter };
export { filterGroup };

const FILE_FILTERS: [FileFilter, string, typeof Folder | null][] = [
    ["all", "All", null],
    ["folder", "Folders", Folder],
    ["media", "Photos and videos", Image],
    ["docs", "Documents", FileText],
    ["audio", "Audio", Music],
    ["other", "Other", Archive],
];
const EMPTY_FILTER_TITLES: Record<NodeType, string> = {
    folder: "No Folders Here",
    media: "No Photos or Videos Here",
    docs: "No Documents Here",
    audio: "No Audio Here",
    other: "No Other Files Here",
};

function rowDate(item: DriveItem, recent: boolean) {
    return (recent && item.active_at) || item.upload_date;
}

function MobileFileMetadata({
    item,
    recent,
}: {
    item: DriveItem;
    recent: boolean;
}) {
    const date = formatShortDate(rowDate(item, recent));

    return (
        <span className="file-mobile-meta">
            <span>
                {item.type === "folder" ? "Folder" : formatBytes(item.size)}
            </span>
            {date && (
                <span className="file-mobile-date">
                    <span aria-hidden="true"> · </span>
                    <span className="sr-only">
                        {recent ? "Activity " : "Added "}
                    </span>
                    {date}
                </span>
            )}
        </span>
    );
}

export interface FileBrowserProps {
    listing: ListingViewModel;
    header?: ReactNode;
    auth: string;
    shareRefreshKey: string;
    progressMode?: ReaderProgressMode;
    thumbnailsPaused: boolean;
    refreshing?: boolean;
    onReload?: () => void;
    onClearSearch: () => void;
    onUpload: () => void;
    onOpen: (item: DriveItem) => void;
    onDialog: (dialog: ActionDialogState) => void;
    onAction: (action: "trash" | "restore", items: DriveItem[]) => void;
    onLocate?: (item: DriveItem) => void;
    onStar?: (item: DriveItem) => void;
}

export default function FileBrowser({
    listing,
    header,
    auth,
    shareRefreshKey,
    progressMode,
    thumbnailsPaused,
    refreshing = false,
    onReload,
    onClearSearch,
    onUpload,
    onOpen,
    onDialog,
    onAction,
    onLocate,
    onStar,
}: FileBrowserProps) {
    const {
        directory,
        listingKey,
        selectionKey,
        selectionReset,
        folderKey,
        rows: listingRows,
        serverManaged,
        sort: listingSort,
        order: listingOrder,
        onSort: onListingSort,
        filter: listingFilter,
        onFilter: onListingFilter,
        isPublic,
        isTrash,
        isStarred,
        isRecent,
        isSearch,
        searchQuery,
        loading,
        typePending,
        sortPending,
        staleTypeRows,
        typeError,
        error,
        onRetryType,
        highlightId,
        pageRestore,
        onReturnFocus,
        onItemFocus,
        pagination,
    } = listing;
    const isCursor = pagination.kind === "cursor";
    const isOffset = pagination.kind === "offset";
    const isSearchPagination = pagination.kind === "search";
    const isServerPaged = isCursor || isOffset;
    const [localSort, setLocalSort] = useState<FileSort>(DEFAULT_FILE_SORT);
    const [localOrder, setLocalOrder] = useState<SortOrder>(
        defaultSortOrder(DEFAULT_FILE_SORT),
    );
    const compact = useMediaQuery(COMPACT_LAYOUT_QUERY, false, {
        getInitialValueInEffect: false,
    });
    const narrow = useMediaQuery("(max-width: 480px)", false, {
        getInitialValueInEffect: false,
    });
    const [layout, setLayout] = useState<"list" | "grid">(() => {
        try {
            if (localStorage.getItem("tgdrive.file-view") === "grid") {
                return "grid";
            }
        } catch {
            // The explorer can still open if browser storage is unavailable.
        }
        return "list";
    });
    const [pageState, setPageState] = useState({
        key: listingKey,
        restore: pageRestore,
        page: pageRestore.page,
    });
    const pageChanged =
        pageState.key !== listingKey || pageState.restore !== pageRestore;
    const localPage = pageChanged
        ? pageState.restore !== pageRestore
            ? pageRestore.page
            : 0
        : pageState.page;
    useEffect(() => {
        setPageState((current) => {
            if (current.key === listingKey && current.restore === pageRestore) {
                return current;
            }
            const nextPage =
                current.restore !== pageRestore ? pageRestore.page : 0;
            return { key: listingKey, restore: pageRestore, page: nextPage };
        });
    }, [listingKey, pageRestore]);
    const setPage = useCallback(
        (update: SetStateAction<number>) => {
            setPageState((current) => {
                const basePage =
                    current.key !== listingKey ||
                    current.restore !== pageRestore
                        ? current.restore !== pageRestore
                            ? pageRestore.page
                            : 0
                        : current.page;
                const page =
                    typeof update === "function" ? update(basePage) : update;
                if (
                    current.key === listingKey &&
                    current.restore === pageRestore &&
                    page === current.page
                ) {
                    return current;
                }
                return { key: listingKey, restore: pageRestore, page };
            });
        },
        [listingKey, pageRestore],
    );
    const page = isCursor ? pagination.page : localPage;

    const sort = serverManaged ? listingSort : localSort;
    const order = serverManaged ? listingOrder : localOrder;
    const setOrder = (value: SortOrder) => {
        if (serverManaged) onListingSort(sort, value);
        else setLocalOrder(value);
        setPage(0);
    };
    const setSort = (value: FileSort, toggle = false) => {
        const direction =
            toggle && value === sort
                ? order === "asc"
                    ? "desc"
                    : "asc"
                : value === sort
                  ? order
                  : defaultSortOrder(value);
        if (serverManaged) onListingSort(value, direction);
        else {
            setLocalSort(value);
            setLocalOrder(direction);
        }
        setPage(0);
    };
    const setView = (value: "list" | "grid") => {
        setLayout(value);
        try {
            localStorage.setItem("tgdrive.file-view", value);
        } catch {}
        hideItemMenus();
    };

    const allItems = useMemo(() => {
        if (isServerPaged) {
            return listingRows.filter((item): item is DriveItem =>
                Boolean(item),
            );
        }
        const items = (
            isSearchPagination
                ? listingRows.filter((item): item is DriveItem => Boolean(item))
                : Object.values(directory.contents || {})
        ).slice();
        return isSearchPagination ? items : sortDriveItems(items, sort, order);
    }, [
        isServerPaged,
        isSearchPagination,
        listingRows,
        directory.contents,
        sort,
        order,
    ]);
    const onPage = isOffset ? pagination.onPage : undefined;
    // Rows also change after refreshes, which may drop a page loaded by offset.
    useEffect(() => {
        if (!loading) onPage?.(page);
    }, [onPage, page, listingRows, loading]);
    const keepsSelection = isCursor;
    useEffect(() => {
        if (keepsSelection || loading) return;
        setPage((current) =>
            Math.min(
                current,
                Math.max(
                    0,
                    Math.ceil(
                        ((isServerPaged ? pagination.total : undefined) ??
                            allItems.length) / 100,
                    ) - 1,
                ),
            ),
        );
    }, [
        allItems.length,
        isServerPaged,
        pagination.total,
        keepsSelection,
        loading,
        setPage,
    ]);
    useEffect(() => {
        const list = document.querySelector<HTMLElement>(".file-list-scroll");
        const scroller = window.matchMedia(COMPACT_LAYOUT_QUERY).matches
            ? list?.closest(".workspace")
            : list;
        scroller?.scrollTo({ top: 0 });
    }, [page, listingKey, layout]);

    const [localFilter, setLocalFilter] = useState<FileFilter>("all");
    useEffect(() => setLocalFilter("all"), [listingKey]);
    const filter = isServerPaged ? listingFilter : localFilter;
    const emptySearch = isSearch || Boolean(searchQuery);
    const EmptyIcon = emptySearch
        ? Search
        : isRecent
          ? Clock
          : isTrash
            ? Trash2
            : isStarred
              ? Star
              : FolderOpen;
    const FilterIcon =
        FILE_FILTERS.find(([value]) => value === filter)?.[2] ?? ListFilter;
    const setFilter = isServerPaged ? onListingFilter : setLocalFilter;
    const filterCounts = useMemo(() => {
        const counts = new Map<FileFilter, number>();
        for (const item of allItems) {
            const group = filterGroup(item);
            counts.set(group, (counts.get(group) || 0) + 1);
        }
        return counts;
    }, [allItems]);
    // Counts need every row; a partly loaded folder offers every type and
    // remembers the types it found when it was last fully loaded.
    const [knownGroups, setKnownGroups] = useState<{
        key: string;
        counts: Map<FileFilter, number>;
    } | null>(null);
    const pagingCompleteAll = Boolean(
        isServerPaged && pagination.complete && listingFilter === "all",
    );
    useEffect(() => {
        if (pagingCompleteAll && folderKey) {
            setKnownGroups({ key: folderKey, counts: filterCounts });
        }
    }, [pagingCompleteAll, folderKey, filterCounts]);
    const chipCounts = isCursor
        ? pagination.typeCounts
            ? new Map(
                  Object.entries(pagination.typeCounts) as [NodeType, number][],
              )
            : null
        : !isServerPaged
          ? filterCounts
          : pagingCompleteAll
            ? filterCounts
            : knownGroups?.key === folderKey
              ? knownGroups.counts
              : null;
    const availableFilters = FILE_FILTERS.filter(
        ([value]) =>
            !(isRecent && value === "folder") &&
            (value === "all" ||
                !chipCounts ||
                chipCounts.has(value) ||
                value === filter),
    );
    const [showListingProgress, setShowListingProgress] = useState(false);
    useEffect(() => {
        setShowListingProgress(false);
        if (
            (!typePending &&
                !sortPending &&
                !(isCursor && pagination.pending)) ||
            typeError
        )
            return;
        const timer = window.setTimeout(
            () => setShowListingProgress(true),
            200,
        );
        return () => window.clearTimeout(timer);
    }, [
        filter,
        sort,
        order,
        typePending,
        sortPending,
        typeError,
        isCursor,
        pagination.pending,
    ]);
    const filteredItems =
        isServerPaged || filter === "all"
            ? allItems
            : allItems.filter((item) => filterGroup(item) === filter);
    const itemCount = isServerPaged
        ? (pagination.total ?? 0)
        : filteredItems.length;
    const showTypeFilter =
        !error &&
        (isCursor ||
            ((!loading ||
                (isServerPaged && (filter !== "all" || chipCounts))) &&
                (!chipCounts || chipCounts.size > 1 || filter !== "all")));
    const count = isRecent ? allItems.length : itemCount;
    const markedRange =
        isCursor && allItems.length
            ? `Showing ${page * MARKED_PAGE_SIZE + 1}–${page * MARKED_PAGE_SIZE + allItems.length}${pagination.total === undefined ? "" : ` of ${pagination.total}`}`
            : "0 items";
    const fileCountLabel = loading
        ? isSearch
            ? "Searching…"
            : "Loading files…"
        : isCursor
          ? error
              ? ""
              : markedRange
          : isSearchPagination
            ? allItems.length
                ? `Showing ${pagination.offset + 1}–${pagination.offset + allItems.length}${pagination.hasMore ? " · More available" : ""}`
                : "No Results"
            : `${count} ${count === 1 ? "item" : "items"}${isRecent && !pagination.complete ? " · More available" : ""}`;
    const sorting = sortPending && showListingProgress && !typeError;
    const fileCount = (
        <>
            <span className={sorting ? "sort-count-hidden" : undefined}>
                {fileCountLabel}
                {isPublic ? " · Read-only" : ""}
            </span>
            {sorting && (
                <span className="file-sort-progress" role="status">
                    Sorting…
                </span>
            )}
        </>
    );
    const pageSlots = isOffset
        ? Array.from(
              {
                  length: Math.max(
                      0,
                      Math.min(itemCount, (page + 1) * 100) - page * 100,
                  ),
              },
              (_, index) => listingRows[page * 100 + index],
          )
        : [];
    const pageMissing = pageSlots.some((item) => !item);
    const visibleItems = isCursor
        ? allItems
        : isOffset
          ? pageMissing
              ? []
              : (pageSlots as DriveItem[])
          : filteredItems.slice(page * 100, (page + 1) * 100);

    const { sharing, visibleVideoProgress } = useFileRowEnrichment({
        visibleItems,
        listingKey,
        shareRefreshKey,
        isPublic,
        isTrash,
        loading,
        error,
        progressMode,
    });

    const {
        selected,
        selectionMode,
        chosen,
        pointerKind,
        selectButton,
        doneSelectingButton,
        setSelected,
        setSelectionMode,
        clearSelection,
        enterManualSelection,
        exitSelection,
        cancelTouchHold,
        toggleItem,
        chooseItem,
        openPrimary,
        clickItem,
        rowPointerHandlers,
    } = useFileSelection({
        allItems,
        visibleItems,
        listingKey,
        selectionKey,
        selectionReset,
        keepsSelection,
        isPublic,
        page,
        filter,
        sort,
        order,
        resultOffset: isSearchPagination ? pagination.offset : undefined,
        onOpen,
        isTrash,
        onTouchHoldStart: hideItemMenus,
    });

    const { closeItemMenus, openContextMenu } = useItemContextMenu({
        isPublic,
        selectionMode,
        chooseItem,
        onScroll: cancelTouchHold,
    });

    const showDialog = (dialog: ActionDialogState) => {
        closeItemMenus();
        onDialog(dialog);
    };

    const highlighted = useRef("");
    useEffect(() => {
        if (!highlightId) {
            highlighted.current = "";
            return;
        }
        if (loading) return;
        const target = JSON.stringify([
            listingKey,
            highlightId,
            sort,
            order,
            layout,
        ]);
        if (highlighted.current === target) return;
        const index = (isOffset ? listingRows : allItems).findIndex(
            (item) => item?.id === highlightId,
        );
        if (index < 0) return;
        const targetPage = isCursor ? page : Math.floor(index / 100);
        if (page !== targetPage) {
            setPage(targetPage);
            return;
        }
        if (!onReturnFocus) {
            setSelected(new Set([highlightId]));
            setSelectionMode(null);
        }
        const frame = requestAnimationFrame(() => {
            const row = document.querySelector<HTMLElement>(
                '[data-item-id="' + CSS.escape(highlightId) + '"]',
            );
            if (!row) return;
            highlighted.current = target;
            row.scrollIntoView({
                block: onReturnFocus ? "nearest" : "center",
            });
            if (!onReturnFocus || !row.contains(document.activeElement)) {
                row.querySelector<HTMLButtonElement>(
                    ".item-name-button",
                )?.focus({
                    preventScroll: true,
                });
            }
            onReturnFocus?.();
        });
        return () => cancelAnimationFrame(frame);
    }, [
        allItems,
        isOffset,
        isCursor,
        listingRows,
        listingKey,
        highlightId,
        page,
        onReturnFocus,
        loading,
        setPage,
        setSelected,
        setSelectionMode,
        sort,
        order,
        layout,
    ]);

    const changeFilter = (value: FileFilter) => {
        if (value === filter) return;
        hideItemMenus();
        clearSelection();
        setFilter(value);
        setPage(0);
    };

    const groupedGrid =
        layout === "grid" &&
        !isSearchPagination &&
        visibleItems.some((item) => item.type === "folder");
    const gridSection = (item: DriveItem, index: number) =>
        groupedGrid &&
        (index === 0 || visibleItems[index - 1]?.type !== item.type) ? (
            <li key={"section-" + item.type} className="file-grid-section">
                <h2>{item.type === "folder" ? "Folders" : "Files"}</h2>
            </li>
        ) : null;
    const Collection = layout === "grid" ? "div" : "table";
    const CollectionBody = layout === "grid" ? "ul" : "tbody";
    const Row = layout === "grid" ? "li" : "tr";
    const Cell = layout === "grid" ? "div" : "td";

    return (
        <div className="file-browser" {...rowPointerHandlers}>
            <div
                className="file-toolbar"
                data-selection={selectionMode && !isPublic ? "true" : undefined}
            >
                {header}
                <div className="file-toolbar-controls">
                    {selectionMode && !isPublic ? (
                        <div
                            className="file-selection-bar"
                            role="group"
                            aria-label="Selection actions"
                        >
                            {layout === "grid" && (
                                <SelectAllCheckbox
                                    className="grid-select-all"
                                    visibleItems={visibleItems}
                                    selected={selected}
                                    onChange={setSelected}
                                />
                            )}
                            <span className="selection-count" role="status">
                                {chosen.length} selected
                            </span>
                            <button
                                ref={doneSelectingButton}
                                type="button"
                                className="text-button"
                                onClick={exitSelection}
                            >
                                Done
                            </button>
                            <div className="toolbar-divider" />
                            {isTrash ? (
                                <>
                                    <button
                                        className="text-button file-bulk-action"
                                        disabled={
                                            loading ||
                                            Boolean(error) ||
                                            !chosen.length
                                        }
                                        aria-label="Restore"
                                        title="Restore"
                                        onClick={() =>
                                            onAction("restore", chosen)
                                        }
                                    >
                                        <RefreshCw size={16} />{" "}
                                        <span>Restore</span>
                                    </button>
                                    <button
                                        className="text-button danger-text file-bulk-action"
                                        disabled={
                                            loading ||
                                            Boolean(error) ||
                                            !chosen.length
                                        }
                                        aria-label="Delete Permanently"
                                        title="Delete Permanently"
                                        onClick={() =>
                                            showDialog({
                                                type: "delete",
                                                items: chosen,
                                            })
                                        }
                                    >
                                        <Trash2 size={16} />{" "}
                                        <span>Delete Permanently</span>
                                    </button>
                                </>
                            ) : (
                                <>
                                    <button
                                        className="text-button file-bulk-action"
                                        disabled={
                                            loading ||
                                            Boolean(error) ||
                                            !chosen.length ||
                                            directory.read_only ||
                                            chosen.some(
                                                (item) => item.read_only,
                                            )
                                        }
                                        aria-label="Create ZIP"
                                        title="Create ZIP"
                                        onClick={() =>
                                            showDialog({
                                                type: "archive",
                                                items: chosen,
                                            })
                                        }
                                    >
                                        <Archive size={16} aria-hidden="true" />{" "}
                                        <span>Create ZIP</span>
                                    </button>
                                    <button
                                        className="text-button file-bulk-action"
                                        disabled={
                                            loading ||
                                            Boolean(error) ||
                                            !chosen.length
                                        }
                                        aria-label="Move"
                                        title="Move"
                                        onClick={() =>
                                            showDialog({
                                                type: "move",
                                                items: chosen,
                                            })
                                        }
                                    >
                                        <Move size={16} /> <span>Move</span>
                                    </button>
                                    <button
                                        className="text-button file-bulk-action"
                                        disabled={
                                            loading ||
                                            Boolean(error) ||
                                            !chosen.length
                                        }
                                        aria-label="Trash"
                                        title="Trash"
                                        onClick={() =>
                                            onAction("trash", chosen)
                                        }
                                    >
                                        <Trash2 size={16} /> <span>Trash</span>
                                    </button>
                                </>
                            )}
                        </div>
                    ) : (
                        <>
                            {!narrow && (
                                <span className="file-item-count">
                                    {fileCount}
                                </span>
                            )}
                            <div className="file-toolbar-actions">
                                {!isPublic &&
                                    !error &&
                                    (loading || visibleItems.length > 0) && (
                                        <button
                                            ref={selectButton}
                                            type="button"
                                            className="text-button file-selection-toggle"
                                            disabled={loading || staleTypeRows}
                                            title={
                                                compact
                                                    ? "Select files and folders"
                                                    : "Shift-click for a range. Ctrl-click or Command-click to toggle an item."
                                            }
                                            onClick={enterManualSelection}
                                        >
                                            <SquareCheck
                                                size={18}
                                                aria-hidden="true"
                                            />
                                            <span>Select</span>
                                        </button>
                                    )}
                                <SortMenu
                                    fixedSort={isRecent}
                                    value={sort}
                                    order={order}
                                    onChange={(value) => setSort(value)}
                                    onOrderChange={setOrder}
                                    view={layout}
                                    onViewChange={setView}
                                />
                            </div>
                        </>
                    )}
                    {isCursor && selectionMode && (
                        <SortMenu
                            value={sort}
                            order={order}
                            onChange={(value) => setSort(value)}
                            onOrderChange={setOrder}
                            view={layout}
                            onViewChange={setView}
                        />
                    )}
                    <ToggleGroup
                        className="file-view-toggle"
                        aria-label="File view"
                        value={[layout]}
                        deselectable={false}
                        onValueChange={([next]) => {
                            if (next) setView(next);
                        }}
                    >
                        <Toggle
                            value="list"
                            className="icon-button"
                            aria-label="List view"
                            title="List view"
                        >
                            <List size={16} aria-hidden="true" /> List
                        </Toggle>
                        <Toggle
                            value="grid"
                            className="icon-button"
                            aria-label="Grid view"
                            title="Grid view"
                        >
                            <LayoutGrid size={16} aria-hidden="true" /> Grid
                        </Toggle>
                    </ToggleGroup>
                </div>
            </div>
            {!isPublic && directory.read_only && (
                <p
                    className="settings-help demo-files-read-only-note"
                    role="note"
                >
                    Demo Files is read-only. You can open, preview and download
                    these files. Use My Files to upload files, create folders
                    and try changes.
                </p>
            )}
            {/* Keep the filter in place while server results reload. */}
            {showTypeFilter && (
                <div
                    className="file-filters"
                    role="group"
                    aria-label="Filter by type"
                >
                    {availableFilters.map(([value, label, Icon]) => (
                        <button
                            key={value}
                            type="button"
                            className="file-filter-chip"
                            aria-pressed={filter === value}
                            onClick={() => changeFilter(value)}
                        >
                            {Icon && <Icon size={15} aria-hidden="true" />}
                            {label}
                        </button>
                    ))}
                </div>
            )}
            {(showTypeFilter || narrow) && (
                <div className="file-compact-browse-bar">
                    {showTypeFilter && (
                        <Select
                            items={availableFilters.map(([value, label]) => ({
                                value,
                                label: value === "all" ? "All types" : label,
                            }))}
                            value={filter}
                            onValueChange={(value) => {
                                if (value !== null)
                                    changeFilter(value as FileFilter);
                            }}
                        >
                            <SelectTrigger
                                className="file-type-trigger"
                                aria-label="Type"
                                data-filtered={filter !== "all" || undefined}
                            >
                                <ListFilter size={16} aria-hidden="true" />
                                <SelectValue />
                                <ChevronDown size={14} aria-hidden="true" />
                            </SelectTrigger>
                            <SelectContent
                                className="file-type-options"
                                aria-label="File type"
                                align="start"
                                sideOffset={6}
                                collisionPadding={12}
                            >
                                {availableFilters.map(([value, label]) => (
                                    <SelectItem key={value} value={value}>
                                        <span>
                                            {value === "all"
                                                ? "All types"
                                                : label}
                                        </span>
                                        <SelectItemIndicator>
                                            <Check
                                                size={16}
                                                aria-hidden="true"
                                            />
                                        </SelectItemIndicator>
                                    </SelectItem>
                                ))}
                            </SelectContent>
                        </Select>
                    )}
                    {narrow && (
                        <span className="file-item-count file-mobile-item-count">
                            {fileCount}
                        </span>
                    )}
                </div>
            )}
            {typeError ? (
                <div className="file-type-status">
                    <span role="alert">
                        {sortPending
                            ? "Could not sort files."
                            : "Could not load " +
                              FILE_FILTERS.find(
                                  ([value]) => value === filter,
                              )?.[1].toLowerCase() +
                              "."}{" "}
                        {typeError}
                    </span>
                    <button className="text-button" onClick={onRetryType}>
                        Retry
                    </button>
                    {!sortPending && filter !== "all" && (
                        <button
                            className="text-button"
                            onClick={() => changeFilter("all")}
                        >
                            Clear filter
                        </button>
                    )}
                </div>
            ) : typePending && showListingProgress ? (
                <p className="file-type-status" role="status">
                    Updating files…
                </p>
            ) : null}
            <div
                className={
                    "file-list-scroll" +
                    (layout === "grid" ? " file-grid-scroll" : "")
                }
                tabIndex={-1}
                role="region"
                aria-label="File list"
                aria-busy={(typePending || sortPending) && !typeError}
                inert={staleTypeRows}
            >
                {error ? (
                    <div className="empty-state">
                        <AlertCircle size={38} />
                        <h2>
                            {isPublic
                                ? "Shared Folder Unavailable"
                                : "Could Not Load Your Files"}
                        </h2>
                        <p role="alert">{error}</p>
                        {onReload && (
                            <button
                                className="secondary-button"
                                disabled={loading || refreshing}
                                onClick={onReload}
                            >
                                {refreshing && <Spinner />}
                                {refreshing ? "Refreshing…" : "Try Again"}
                            </button>
                        )}
                    </div>
                ) : pageMissing && isOffset && pagination.error ? (
                    <div className="empty-state">
                        <AlertCircle size={38} />
                        <h2>Could Not Load This Page</h2>
                        <p role="alert">{pagination.error}</p>
                        <button
                            className="secondary-button"
                            onClick={() => pagination.onPage?.(page)}
                        >
                            Try Again
                        </button>
                        {page > 0 && (
                            <button
                                className="text-button"
                                onClick={() => setPage(page - 1)}
                            >
                                Previous Page
                            </button>
                        )}
                    </div>
                ) : loading ||
                  pageMissing ||
                  (isCursor && pagination.pending && !visibleItems.length) ? (
                    <div
                        className="loading-state file-skeleton"
                        data-layout={layout}
                        role="status"
                    >
                        <span className="sr-only">Loading files…</span>
                        {Array.from(
                            { length: layout === "grid" ? 10 : 8 },
                            (_, i) => (
                                <span
                                    key={i}
                                    className="skeleton-item"
                                    aria-hidden="true"
                                >
                                    <span className="skeleton-block" />
                                    <span className="skeleton-line" />
                                    <span className="skeleton-line short" />
                                </span>
                            ),
                        )}
                    </div>
                ) : !staleTypeRows && filter !== "all" && !itemCount ? (
                    <div className="empty-state">
                        <FilterIcon aria-hidden="true" />
                        <h2>{EMPTY_FILTER_TITLES[filter]}</h2>
                        <p>
                            {isRecent
                                ? "Choose All to see every recent file."
                                : "Choose All to see everything in this folder."}
                        </p>
                        <button
                            className="secondary-button"
                            onClick={() => changeFilter("all")}
                        >
                            Clear filter
                        </button>
                    </div>
                ) : allItems.length === 0 ? (
                    <div className="empty-state">
                        <EmptyIcon aria-hidden="true" />
                        <h2>
                            {isRecent
                                ? "No Recent Files Yet"
                                : isStarred
                                  ? searchQuery
                                      ? "No Matching Starred Items"
                                      : "No Starred Items Yet"
                                  : isTrash && searchQuery
                                    ? "No Matching Trashed Items"
                                    : isTrash
                                      ? "Trash Is Empty"
                                      : isSearch
                                        ? "No Matching Files or Folders"
                                        : "Nothing Here Yet"}
                        </h2>
                        <p>
                            {isRecent
                                ? "Files you open or upload appear here."
                                : isStarred
                                  ? searchQuery
                                      ? "Try another name or clear the search to see your starred items."
                                      : "Star a file or folder from its actions menu to find it here."
                                  : isTrash && searchQuery
                                    ? "Try another name or clear the search. This search stays in Trash."
                                    : isTrash
                                      ? "Items you trash stay here until you restore or permanently delete them."
                                      : isSearch
                                        ? "Try another file or folder name."
                                        : isPublic
                                          ? "The owner has not added any files to this folder."
                                          : "Upload your first file or create a folder to get started."}
                        </p>
                        {emptySearch && (
                            <button
                                className="secondary-button"
                                type="button"
                                onClick={onClearSearch}
                            >
                                {isSearch ? "Back to folder" : "Reset search"}
                            </button>
                        )}
                        {!isPublic &&
                            !isTrash &&
                            !isSearch &&
                            !isStarred &&
                            !isRecent && (
                                <button
                                    className="primary-button"
                                    onClick={onUpload}
                                >
                                    <Upload size={17} /> Upload Files
                                </button>
                            )}
                    </div>
                ) : (
                    <>
                        <div className="file-table-wrap">
                            <Collection
                                className={
                                    "file-table" +
                                    (layout === "grid" ? " file-grid" : "")
                                }
                            >
                                {layout === "list" && (
                                    <thead>
                                        <tr>
                                            <th
                                                scope="col"
                                                aria-sort={
                                                    sort === "name"
                                                        ? order === "asc"
                                                            ? "ascending"
                                                            : "descending"
                                                        : undefined
                                                }
                                            >
                                                <div className="name-header-content">
                                                    {!isPublic &&
                                                        selectionMode && (
                                                            <span className="file-selection-slot">
                                                                <SelectAllCheckbox
                                                                    visibleItems={
                                                                        visibleItems
                                                                    }
                                                                    selected={
                                                                        selected
                                                                    }
                                                                    onChange={
                                                                        setSelected
                                                                    }
                                                                />
                                                            </span>
                                                        )}
                                                    <span
                                                        className="file-icon-spacer"
                                                        aria-hidden="true"
                                                    />
                                                    <button
                                                        type="button"
                                                        className="column-sort-button"
                                                        aria-label="Sort by Name"
                                                        disabled={isRecent}
                                                        onClick={() => {
                                                            setSort(
                                                                "name",
                                                                true,
                                                            );
                                                            setPage(0);
                                                        }}
                                                    >
                                                        Name{" "}
                                                        {sort === "name" &&
                                                            (order === "asc" ? (
                                                                <ArrowUp
                                                                    size={12}
                                                                    aria-hidden="true"
                                                                />
                                                            ) : (
                                                                <ArrowDown
                                                                    size={12}
                                                                    aria-hidden="true"
                                                                />
                                                            ))}
                                                    </button>
                                                </div>
                                            </th>
                                            <th
                                                scope="col"
                                                className="date-cell"
                                                aria-sort={
                                                    sort === "modified"
                                                        ? order === "asc"
                                                            ? "ascending"
                                                            : "descending"
                                                        : undefined
                                                }
                                            >
                                                <button
                                                    type="button"
                                                    className="column-sort-button"
                                                    aria-label={
                                                        isRecent
                                                            ? undefined
                                                            : "Sort by Date Added"
                                                    }
                                                    disabled={isRecent}
                                                    onClick={() => {
                                                        setSort(
                                                            "modified",
                                                            true,
                                                        );
                                                        setPage(0);
                                                    }}
                                                >
                                                    {isRecent
                                                        ? "Activity"
                                                        : "Added"}
                                                </button>
                                            </th>
                                            <th
                                                scope="col"
                                                className="size-cell"
                                                aria-sort={
                                                    sort === "size"
                                                        ? order === "asc"
                                                            ? "ascending"
                                                            : "descending"
                                                        : undefined
                                                }
                                            >
                                                <button
                                                    type="button"
                                                    className="column-sort-button"
                                                    aria-label="Sort by File Size"
                                                    disabled={isRecent}
                                                    onClick={() => {
                                                        setSort("size", true);
                                                        setPage(0);
                                                    }}
                                                >
                                                    Size
                                                </button>
                                            </th>
                                            <th
                                                scope="col"
                                                className="actions-cell"
                                            >
                                                <span className="sr-only">
                                                    Actions
                                                </span>
                                            </th>
                                        </tr>
                                    </thead>
                                )}
                                <CollectionBody
                                    aria-label={
                                        layout === "grid"
                                            ? "Files and folders"
                                            : undefined
                                    }
                                >
                                    {visibleItems.flatMap((item, index) => {
                                        const itemShare =
                                            !isPublic && !isTrash
                                                ? sharing(item)
                                                : "";
                                        const rowLocation = (
                                            isPublic
                                                ? item.parent_names?.length
                                                    ? item.parent_names
                                                    : ["Shared Files"]
                                                : [
                                                      "My Files",
                                                      ...(item.parent_names ||
                                                          []),
                                                  ]
                                        ).join(" / ");
                                        return [
                                            gridSection(item, index),
                                            <Row
                                                key={item.id}
                                                className={
                                                    "file-row " +
                                                    (selected.has(item.id)
                                                        ? "selected"
                                                        : "")
                                                }
                                                data-item-id={item.id}
                                                data-kind={item.type}
                                                style={
                                                    {
                                                        "--i": Math.min(
                                                            index,
                                                            14,
                                                        ),
                                                    } as CSSProperties
                                                }
                                                onClick={(event) =>
                                                    clickItem(event, item)
                                                }
                                                onContextMenu={(event) => {
                                                    if (
                                                        pointerKind.current ===
                                                            "touch" ||
                                                        (
                                                            event.target as Element
                                                        ).closest(
                                                            "a,input,label,.action-menu",
                                                        )
                                                    )
                                                        return;
                                                    if (
                                                        openContextMenu(
                                                            event.currentTarget,
                                                            item,
                                                            {
                                                                x: event.clientX,
                                                                y: event.clientY,
                                                            },
                                                        )
                                                    )
                                                        event.preventDefault();
                                                }}
                                                onKeyDown={(event) => {
                                                    if (
                                                        (event.key ===
                                                            "ContextMenu" ||
                                                            (event.shiftKey &&
                                                                event.key ===
                                                                    "F10")) &&
                                                        (
                                                            event.target as Element
                                                        ).closest(
                                                            ".item-name-button, summary",
                                                        ) &&
                                                        openContextMenu(
                                                            event.currentTarget,
                                                            item,
                                                        )
                                                    )
                                                        event.preventDefault();
                                                }}
                                                onDoubleClick={(event) => {
                                                    if (
                                                        selectionMode ===
                                                            "manual" ||
                                                        event.shiftKey ||
                                                        event.ctrlKey ||
                                                        event.metaKey ||
                                                        pointerKind.current !==
                                                            "mouse" ||
                                                        (
                                                            event.target as Element
                                                        ).closest(ROW_CONTROL)
                                                    )
                                                        return;
                                                    openPrimary(item);
                                                }}
                                            >
                                                {layout === "grid" &&
                                                    item.type !== "folder" && (
                                                        <FileThumbnail
                                                            item={item}
                                                            progress={visibleVideoProgress?.get(
                                                                item.id,
                                                            )}
                                                            auth={auth}
                                                            disabled={isTrash}
                                                            paused={
                                                                thumbnailsPaused
                                                            }
                                                        />
                                                    )}
                                                <Cell className="name-cell">
                                                    <div className="name-cell-content">
                                                        {!isPublic &&
                                                            selectionMode && (
                                                                <span className="file-selection-slot">
                                                                    <label className="file-checkbox-target">
                                                                        <input
                                                                            type="checkbox"
                                                                            aria-label={
                                                                                "Select " +
                                                                                item.name
                                                                            }
                                                                            checked={selected.has(
                                                                                item.id,
                                                                            )}
                                                                            onChange={() =>
                                                                                toggleItem(
                                                                                    item.id,
                                                                                )
                                                                            }
                                                                        />
                                                                    </label>
                                                                </span>
                                                            )}
                                                        {layout === "list" &&
                                                        thumbnailCandidate(
                                                            item,
                                                        ) ? (
                                                            <FileThumbnail
                                                                item={item}
                                                                progress={visibleVideoProgress?.get(
                                                                    item.id,
                                                                )}
                                                                auth={auth}
                                                                disabled={
                                                                    isTrash
                                                                }
                                                                paused={
                                                                    thumbnailsPaused
                                                                }
                                                                compact
                                                            />
                                                        ) : (
                                                            <FileIcon
                                                                name={item.name}
                                                                folder={
                                                                    item.type ===
                                                                    "folder"
                                                                }
                                                                inline={
                                                                    layout ===
                                                                    "grid"
                                                                }
                                                            />
                                                        )}
                                                        <div className="file-name-details">
                                                            <div className="file-title-line">
                                                                <button
                                                                    className="file-name item-name-button"
                                                                    onFocus={() =>
                                                                        onItemFocus(
                                                                            item.id,
                                                                        )
                                                                    }
                                                                    aria-keyshortcuts="Shift+F10"
                                                                    title={
                                                                        item.name
                                                                    }
                                                                >
                                                                    {item.name}
                                                                </button>
                                                                {!isPublic &&
                                                                    ((!isStarred &&
                                                                        item.starred) ||
                                                                        itemShare ||
                                                                        item.read_only) && (
                                                                        <span className="file-item-status">
                                                                            {item.read_only && (
                                                                                <span
                                                                                    className="file-status-label demo-files-read-only-label"
                                                                                    title="Read-only in the public demo"
                                                                                >
                                                                                    Read-only
                                                                                </span>
                                                                            )}
                                                                            {!isStarred &&
                                                                                item.starred && (
                                                                                    <span className="file-status-label file-status-starred">
                                                                                        Starred
                                                                                    </span>
                                                                                )}
                                                                            {itemShare && (
                                                                                <span
                                                                                    className="file-status-label file-status-shared"
                                                                                    title={
                                                                                        itemShare
                                                                                    }
                                                                                >
                                                                                    Shared
                                                                                </span>
                                                                            )}
                                                                        </span>
                                                                    )}
                                                            </div>
                                                            {layout ===
                                                                "list" &&
                                                                compact && (
                                                                    <MobileFileMetadata
                                                                        item={
                                                                            item
                                                                        }
                                                                        recent={
                                                                            isRecent
                                                                        }
                                                                    />
                                                                )}
                                                            {(isSearch ||
                                                                isTrash ||
                                                                isStarred ||
                                                                isRecent) && (
                                                                <span
                                                                    className="search-result-location"
                                                                    title={
                                                                        rowLocation
                                                                    }
                                                                >
                                                                    {isTrash
                                                                        ? "Deleted from: "
                                                                        : ""}
                                                                    {
                                                                        rowLocation
                                                                    }
                                                                </span>
                                                            )}
                                                        </div>
                                                        {item.type ===
                                                            "folder" &&
                                                            (layout ===
                                                                "grid" ||
                                                                !compact) && (
                                                                <span className="sr-only">
                                                                    Folder
                                                                </span>
                                                            )}
                                                    </div>
                                                </Cell>
                                                {layout === "list" && (
                                                    <>
                                                        <Cell className="date-cell">
                                                            {formatDate(
                                                                rowDate(
                                                                    item,
                                                                    isRecent,
                                                                ),
                                                            )}
                                                        </Cell>
                                                        <Cell className="size-cell">
                                                            {item.type ===
                                                            "folder"
                                                                ? "—"
                                                                : formatBytes(
                                                                      item.size,
                                                                  )}
                                                        </Cell>
                                                    </>
                                                )}
                                                <Cell className="actions-cell">
                                                    <FileRowActions
                                                        item={item}
                                                        isPublic={isPublic}
                                                        isTrash={isTrash}
                                                        compact={compact}
                                                        auth={auth}
                                                        directoryReadOnly={Boolean(
                                                            directory.read_only,
                                                        )}
                                                        onOpen={onOpen}
                                                        onLocate={onLocate}
                                                        onStar={onStar}
                                                        onAction={onAction}
                                                        showDialog={showDialog}
                                                        closeItemMenus={
                                                            closeItemMenus
                                                        }
                                                    />
                                                </Cell>
                                            </Row>,
                                        ];
                                    })}
                                </CollectionBody>
                            </Collection>
                        </div>
                        {isSearchPagination && pagination.capped && (
                            <p className="search-capped" role="note">
                                More than 1,000 matches. Add a word to narrow
                                the search.
                            </p>
                        )}
                        {isSearchPagination &&
                            (pagination.offset > 0 || pagination.hasMore) && (
                                <div className="pagination">
                                    <span>
                                        Results {pagination.offset + 1}–
                                        {pagination.offset + allItems.length}
                                    </span>
                                    <button
                                        type="button"
                                        className="secondary-button"
                                        disabled={
                                            sortPending || !pagination.offset
                                        }
                                        onClick={pagination.onPrevious}
                                    >
                                        Previous Results
                                    </button>
                                    <button
                                        type="button"
                                        className="secondary-button"
                                        disabled={
                                            sortPending || !pagination.hasMore
                                        }
                                        onClick={pagination.onNext}
                                    >
                                        Next Results
                                    </button>
                                </div>
                            )}
                        {isCursor &&
                            (pagination.hasMore ||
                                page > 0 ||
                                pagination.error) && (
                                <div className="pagination">
                                    <span>{markedRange}</span>
                                    <button
                                        className="icon-button"
                                        disabled={
                                            !page || pagination.refreshing
                                        }
                                        aria-label="Previous Page"
                                        onClick={pagination.onPrevious}
                                    >
                                        <ChevronLeft size={18} />
                                    </button>
                                    <button
                                        className="icon-button"
                                        disabled={
                                            !pagination.hasMore ||
                                            pagination.pending
                                        }
                                        aria-label="Next Page"
                                        onClick={pagination.onNext}
                                    >
                                        <ChevronRight size={18} />
                                    </button>
                                    {pagination.pending &&
                                        showListingProgress && (
                                            <span role="status">
                                                Loading page…
                                            </span>
                                        )}
                                    {pagination.error && (
                                        <>
                                            <span role="alert">
                                                {pagination.error}
                                            </span>
                                            <button
                                                className="text-button"
                                                onClick={pagination.onNext}
                                            >
                                                Try Again
                                            </button>
                                        </>
                                    )}
                                </div>
                            )}
                        {!isCursor &&
                            !isSearchPagination &&
                            itemCount > 100 && (
                                <div className="pagination">
                                    <span>
                                        Showing {page * 100 + 1}–
                                        {Math.min((page + 1) * 100, itemCount)}
                                        {isRecent ? "" : " of " + itemCount}
                                    </span>
                                    <button
                                        className="icon-button"
                                        disabled={!page}
                                        aria-label="Previous Page"
                                        onClick={() => {
                                            setPage(page - 1);
                                            setSelected(new Set());
                                        }}
                                    >
                                        <ChevronLeft size={18} />
                                    </button>
                                    <button
                                        className="icon-button"
                                        disabled={(page + 1) * 100 >= itemCount}
                                        aria-label="Next Page"
                                        onClick={() => {
                                            setPage(page + 1);
                                            setSelected(new Set());
                                        }}
                                    >
                                        <ChevronRight size={18} />
                                    </button>
                                </div>
                            )}
                    </>
                )}
            </div>
        </div>
    );
}

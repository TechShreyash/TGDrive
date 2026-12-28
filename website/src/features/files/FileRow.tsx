import {
    memo,
    type CSSProperties,
    type KeyboardEvent,
    type MouseEvent,
    type PointerEvent,
} from "react";
import {
    formatBytes,
    formatDate,
    formatShortDate,
    type DriveItem,
} from "../../shared/types";
import { FileIcon } from "../../shared/components";
import type { VideoPosition } from "../previews/video/videoProgressHelpers";
import type { ActionDialogState } from "./ActionDialog";
import FileRowActions from "./FileRowActions";
import FileThumbnail from "./FileThumbnail";
import { thumbnailCandidate } from "./thumbnails";

/** One object for every row, so that a row only renders when its file changes. */
export interface FileRowHandlers {
    onClick: (event: MouseEvent<HTMLElement>, item: DriveItem) => void;
    onDoubleClick: (event: MouseEvent<HTMLElement>, item: DriveItem) => void;
    onContextMenu: (event: MouseEvent<HTMLElement>, item: DriveItem) => void;
    onKeyDown: (event: KeyboardEvent<HTMLElement>, item: DriveItem) => void;
    onFocus: (item: DriveItem) => void;
    /** The pointer or the focus rests on a row, or null when it leaves. */
    onIntent: (item: DriveItem | null) => void;
    onToggle: (id: string) => void;
    onOpen: (item: DriveItem) => void;
    onLocate: (item: DriveItem) => void;
    onStar: (item: DriveItem) => void;
    onAction: (action: "trash" | "restore", items: DriveItem[]) => void;
    showDialog: (dialog: ActionDialogState) => void;
    closeItemMenus: () => void;
}

export interface FileRowProps {
    item: DriveItem;
    index: number;
    grid: boolean;
    compact: boolean;
    auth: string;
    selected: boolean;
    /** Whether checkboxes are shown. */
    selecting: boolean;
    /** "Shared by Link", "Shared Through Parent Folder", or nothing. */
    share: string;
    progress?: VideoPosition;
    thumbnailsPaused: boolean;
    directoryReadOnly: boolean;
    isPublic: boolean;
    isTrash: boolean;
    isStarred: boolean;
    isRecent: boolean;
    showLocation: boolean;
    canLocate: boolean;
    canStar: boolean;
    /** Dates are written in this zone. Unused here, but a change redraws them. */
    timezone: string;
    handlers: FileRowHandlers;
}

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

function FileRow({
    item,
    index,
    grid,
    compact,
    auth,
    selected,
    selecting,
    share,
    progress,
    thumbnailsPaused,
    directoryReadOnly,
    isPublic,
    isTrash,
    isStarred,
    isRecent,
    showLocation,
    canLocate,
    canStar,
    handlers,
}: FileRowProps) {
    const Row = grid ? "li" : "tr";
    const Cell = grid ? "div" : "td";
    const folder = item.type === "folder";
    // A visitor's path starts at the shared folder, never above it.
    const folders = item.parent_names || [];
    const location = (
        !isPublic
            ? ["My Files", ...folders]
            : folders.length
              ? folders
              : ["Shared Files"]
    ).join(" / ");
    const starred = !isStarred && item.starred;
    const thumbnail = (
        <FileThumbnail
            item={item}
            progress={progress}
            auth={auth}
            disabled={isTrash}
            paused={thumbnailsPaused}
            compact={!grid}
        />
    );
    return (
        <Row
            className={"file-row " + (selected ? "selected" : "")}
            data-item-id={item.id}
            data-kind={item.type}
            style={{ "--i": Math.min(index, 14) } as CSSProperties}
            onClick={(event: MouseEvent<HTMLElement>) =>
                handlers.onClick(event, item)
            }
            onContextMenu={(event: MouseEvent<HTMLElement>) =>
                handlers.onContextMenu(event, item)
            }
            onKeyDown={(event: KeyboardEvent<HTMLElement>) =>
                handlers.onKeyDown(event, item)
            }
            onDoubleClick={(event: MouseEvent<HTMLElement>) =>
                handlers.onDoubleClick(event, item)
            }
            onPointerEnter={(event: PointerEvent<HTMLElement>) => {
                if (event.pointerType === "mouse") handlers.onIntent(item);
            }}
            onPointerLeave={() => handlers.onIntent(null)}
        >
            {grid && !folder && thumbnail}
            <Cell className="name-cell">
                <div className="name-cell-content">
                    {selecting && (
                        <span className="file-selection-slot">
                            <label className="file-checkbox-target">
                                <input
                                    type="checkbox"
                                    aria-label={"Select " + item.name}
                                    checked={selected}
                                    onChange={() => handlers.onToggle(item.id)}
                                />
                            </label>
                        </span>
                    )}
                    {!grid && thumbnailCandidate(item) ? (
                        thumbnail
                    ) : (
                        <FileIcon
                            name={item.name}
                            folder={folder}
                            inline={grid}
                        />
                    )}
                    <div className="file-name-details">
                        <div className="file-title-line">
                            <button
                                className="file-name item-name-button"
                                onFocus={() => {
                                    handlers.onFocus(item);
                                    handlers.onIntent(item);
                                }}
                                onBlur={() => handlers.onIntent(null)}
                                aria-keyshortcuts={
                                    isPublic
                                        ? "Shift+F10"
                                        : isTrash
                                          ? "Shift+F10 Space Delete"
                                          : "Shift+F10 Space F2 Delete"
                                }
                                title={item.name}
                            >
                                {item.name}
                            </button>
                            {!isPublic &&
                                (starred || share || item.read_only) && (
                                    <span className="file-item-status">
                                        {item.read_only && (
                                            <span
                                                className="file-status-label demo-files-read-only-label"
                                                title="Read-only in the public demo"
                                            >
                                                Read-only
                                            </span>
                                        )}
                                        {starred && (
                                            <span className="file-status-label file-status-starred">
                                                Starred
                                            </span>
                                        )}
                                        {share && (
                                            <span
                                                className="file-status-label file-status-shared"
                                                title={share}
                                            >
                                                Shared
                                            </span>
                                        )}
                                    </span>
                                )}
                        </div>
                        {!grid && compact && (
                            <MobileFileMetadata item={item} recent={isRecent} />
                        )}
                        {showLocation && (
                            <span
                                className="search-result-location"
                                title={location}
                            >
                                {isTrash ? "Deleted from: " : ""}
                                {location}
                            </span>
                        )}
                    </div>
                    {folder && (grid || !compact) && (
                        <span className="sr-only">Folder</span>
                    )}
                </div>
            </Cell>
            {!grid && (
                <>
                    <Cell className="date-cell">
                        {formatDate(rowDate(item, isRecent))}
                    </Cell>
                    <Cell className="size-cell">
                        {folder ? "—" : formatBytes(item.size)}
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
                    directoryReadOnly={directoryReadOnly}
                    onOpen={handlers.onOpen}
                    onLocate={canLocate ? handlers.onLocate : undefined}
                    onStar={canStar ? handlers.onStar : undefined}
                    onAction={handlers.onAction}
                    showDialog={handlers.showDialog}
                    closeItemMenus={handlers.closeItemMenus}
                />
            </Cell>
        </Row>
    );
}

export default memo(FileRow);

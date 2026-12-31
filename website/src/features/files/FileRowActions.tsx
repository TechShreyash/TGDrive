import { useCallback, useRef, useState, type ReactNode } from "react";
import { flushSync } from "react-dom";
import {
    Archive,
    ChevronRight,
    Copy,
    Download,
    Eye,
    FolderArchive,
    FolderOpen,
    Link,
    LockKeyhole,
    MoreHorizontal,
    Move,
    Pencil,
    RefreshCw,
    Server,
    Star,
    Trash2,
} from "lucide-react";
import type { ActionDialogState } from "./ActionDialog";
import { isExtractableArchive } from "./archiveApi";
import { positionItemMenu, registerItemMenu } from "./useItemContextMenu";
import { fileUrl, itemPath, type DriveItem } from "../../shared/types";

function closeWithoutFocus(menu: HTMLDetailsElement, focused: Node | null) {
    if (!menu.open || menu.contains(focused)) return;
    menu.open = false;
    positionItemMenu(menu);
}

function ItemActions({
    name,
    contextOnly = false,
    children,
}: {
    name: string;
    contextOnly?: boolean;
    /** Called when the menu first opens, not for every row of a page. */
    children: () => ReactNode;
}) {
    const [drawn, setDrawn] = useState(false);
    const requested = useRef(false);
    const register = useCallback((details: HTMLDetailsElement | null) => {
        if (!details) return;
        registerItemMenu(details, () => {
            if (requested.current) return;
            requested.current = true;
            flushSync(() => setDrawn(true));
        });
    }, []);
    return (
        <details
            ref={register}
            className={
                "item-actions" + (contextOnly ? " public-context-actions" : "")
            }
            name="file-actions"
            onBlur={({ currentTarget, relatedTarget }) => {
                if (relatedTarget instanceof Node)
                    closeWithoutFocus(currentTarget, relatedTarget);
            }}
            onKeyDown={({ currentTarget, key }) => {
                // Behind the last row, Tab leaves the page and names no next element.
                if (key === "Tab")
                    setTimeout(() =>
                        closeWithoutFocus(
                            currentTarget,
                            document.activeElement,
                        ),
                    );
            }}
            onToggle={({ currentTarget, target }) => {
                if (target === currentTarget) positionItemMenu(currentTarget);
            }}
        >
            <summary
                className="icon-button"
                aria-label={"Actions for " + name}
                hidden={contextOnly}
            >
                <MoreHorizontal size={20} aria-hidden="true" />
            </summary>
            <div className="action-menu" popover="manual">
                {drawn && children()}
            </div>
        </details>
    );
}

export default function FileRowActions({
    item,
    isPublic,
    isTrash,
    compact,
    auth,
    directoryReadOnly,
    onOpen,
    onLocate,
    onStar,
    onAction,
    showDialog,
    closeItemMenus,
}: {
    item: DriveItem;
    isPublic: boolean;
    isTrash: boolean;
    compact: boolean;
    auth: string;
    directoryReadOnly: boolean;
    onOpen: (item: DriveItem) => void;
    onLocate?: (item: DriveItem) => void;
    onStar?: (item: DriveItem) => void;
    onAction: (action: "trash" | "restore", items: DriveItem[]) => void;
    showDialog: (dialog: ActionDialogState) => void;
    closeItemMenus: () => void;
}) {
    if (isPublic) {
        return (
            <>
                <a
                    className="icon-button"
                    href={
                        item.type === "file"
                            ? fileUrl(itemPath(item), auth, true)
                            : "/?" +
                              new URLSearchParams({
                                  path: "/share_" + itemPath(item).slice(1),
                                  auth,
                              })
                    }
                    download={item.type === "file" ? item.name : undefined}
                    aria-label={
                        (item.type === "file" ? "Download " : "Open ") +
                        item.name
                    }
                    onClick={
                        item.type === "folder"
                            ? (event) => {
                                  event.preventDefault();
                                  onOpen(item);
                              }
                            : undefined
                    }
                >
                    {item.type === "file" ? (
                        <Download size={18} />
                    ) : (
                        <ChevronRight size={18} />
                    )}
                </a>
                <ItemActions name={item.name} contextOnly>
                    {() => (
                        <>
                            <button
                                onClick={() => {
                                    closeItemMenus();
                                    onOpen(item);
                                }}
                            >
                                <Eye size={16} aria-hidden="true" /> Open
                            </button>
                            {item.type === "file" && (
                                <a
                                    href={fileUrl(itemPath(item), auth, true)}
                                    download={item.name}
                                    onClick={closeItemMenus}
                                >
                                    <Download size={16} aria-hidden="true" />{" "}
                                    Download
                                </a>
                            )}
                        </>
                    )}
                </ItemActions>
            </>
        );
    }

    const writeDisabled = item.read_only || directoryReadOnly;

    return (
        <ItemActions name={item.name}>
            {() => (
                <>
                    {compact && <p className="file-action-name">{item.name}</p>}
                    {isTrash ? (
                        <>
                            <button
                                onClick={() => {
                                    closeItemMenus();
                                    onAction("restore", [item]);
                                }}
                            >
                                <RefreshCw size={16} /> Restore
                            </button>
                            <hr />
                            <button
                                className="danger-text"
                                onClick={() =>
                                    showDialog({
                                        type: "delete",
                                        items: [item],
                                    })
                                }
                            >
                                <Trash2 size={16} /> Delete Permanently
                            </button>
                        </>
                    ) : (
                        <>
                            <button
                                onClick={() => {
                                    closeItemMenus();
                                    onOpen(item);
                                }}
                            >
                                <Eye size={16} /> Open
                            </button>
                            {item.type === "file" && (
                                <>
                                    <a
                                        href={fileUrl(itemPath(item), "", true)}
                                        download={item.name}
                                        onClick={closeItemMenus}
                                    >
                                        <Download size={16} /> Download
                                    </a>
                                    <button
                                        onClick={() =>
                                            showDialog({
                                                type: "download-link",
                                                item,
                                            })
                                        }
                                    >
                                        <Link size={16} /> Copy Download Link
                                    </button>
                                    <button
                                        title="Cache the whole file on the server for faster streaming and downloads"
                                        onClick={() =>
                                            showDialog({
                                                type: "prepare",
                                                item,
                                            })
                                        }
                                    >
                                        <Server size={16} aria-hidden="true" />{" "}
                                        Preload file
                                    </button>
                                </>
                            )}
                            <hr />
                            {onLocate && (
                                <button
                                    onClick={() => {
                                        closeItemMenus();
                                        onLocate(item);
                                    }}
                                >
                                    <FolderOpen size={16} aria-hidden="true" />{" "}
                                    Show in Folder
                                </button>
                            )}
                            {onStar && (
                                <button
                                    onClick={() => {
                                        closeItemMenus();
                                        onStar(item);
                                    }}
                                >
                                    <Star
                                        size={16}
                                        fill={
                                            item.starred
                                                ? "currentColor"
                                                : "none"
                                        }
                                    />
                                    {item.starred
                                        ? "Remove from Starred"
                                        : "Add to Starred"}
                                </button>
                            )}
                            {item.type === "file" &&
                                item.name.toLowerCase().endsWith(".pdf") && (
                                    <button
                                        disabled={writeDisabled}
                                        onClick={() =>
                                            showDialog({
                                                type: "pdf-password",
                                                item,
                                            })
                                        }
                                    >
                                        <LockKeyhole
                                            size={16}
                                            aria-hidden="true"
                                        />{" "}
                                        PDF password
                                    </button>
                                )}
                            {isExtractableArchive(item) && (
                                <button
                                    disabled={writeDisabled}
                                    onClick={() =>
                                        showDialog({
                                            type: "extract",
                                            item,
                                        })
                                    }
                                >
                                    <FolderArchive
                                        size={16}
                                        aria-hidden="true"
                                    />{" "}
                                    Extract archive
                                </button>
                            )}
                            <button
                                disabled={writeDisabled}
                                onClick={() =>
                                    showDialog({
                                        type: "archive",
                                        items: [item],
                                    })
                                }
                            >
                                <Archive size={16} aria-hidden="true" /> Create
                                ZIP
                            </button>
                            <button
                                onClick={() =>
                                    showDialog({
                                        type: "rename",
                                        item,
                                    })
                                }
                            >
                                <Pencil size={16} /> Rename
                            </button>
                            <button
                                onClick={() =>
                                    showDialog({
                                        type: "move",
                                        items: [item],
                                    })
                                }
                            >
                                <Move size={16} /> Move
                            </button>
                            <button
                                onClick={() =>
                                    showDialog({
                                        type: "copy",
                                        items: [item],
                                    })
                                }
                            >
                                <Copy size={16} aria-hidden="true" /> Copy
                            </button>
                            <button
                                onClick={() =>
                                    showDialog({
                                        type: "share",
                                        item,
                                    })
                                }
                            >
                                <Link size={16} /> Share Link
                            </button>
                            <hr />
                            <button
                                className="danger-text"
                                onClick={() => {
                                    closeItemMenus();
                                    onAction("trash", [item]);
                                }}
                            >
                                <Trash2 size={16} /> Move to Trash
                            </button>
                        </>
                    )}
                </>
            )}
        </ItemActions>
    );
}

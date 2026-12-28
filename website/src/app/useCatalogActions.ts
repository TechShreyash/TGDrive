import {
    useCallback,
    useLayoutEffect,
    useMemo,
    useRef,
    type Dispatch,
    type RefObject,
    type SetStateAction,
} from "react";
import { api, ApiError, errorMessage } from "../shared/api";
import type { ToastMessage } from "../shared/components";
import { itemPath, type DriveItem, type View } from "../shared/types";
import { transfers } from "../features/transfers/transfers";
import type { DriveListingController } from "../features/files/driveListing";
import { isPublicExposureError } from "../features/files/PublicExposureNotice";
import type { ActionDialogState } from "../features/files/ActionDialog";

const DELETE_BATCH = 100;

/**
 * Deleting reports each item, so a long list is sent in parts. A part that
 * fails is reported like any item that could not be processed.
 */
export async function bulkDelete(paths: string[]) {
    const results: Awaited<ReturnType<typeof api.bulk>>["results"] = [];
    for (let start = 0; start < paths.length; start += DELETE_BATCH) {
        const part = paths.slice(start, start + DELETE_BATCH);
        try {
            const response = await api.bulk(part, "delete");
            results.push(...(response.results ?? []));
        } catch (cause) {
            if (!start) throw cause;
            const error = errorMessage(cause);
            results.push(
                ...paths
                    .slice(start)
                    .map((path) => ({ path, status: "error", error })),
            );
            break;
        }
    }
    return { results };
}

export interface MarkedVisit {
    key: string | undefined;
    view: View | undefined;
}

export interface UseCatalogActionsOptions {
    view: View;
    isMarked: boolean;
    markedSelectionKey: string | undefined;
    activeDialog: RefObject<ActionDialogState | null>;
    listing: Pick<
        DriveListingController,
        "dropItems" | "updateItem" | "deselect" | "clearSelection"
    >;
    notify: (
        message: string,
        error?: boolean,
        action?: ToastMessage["action"],
    ) => void;
    reload: () => void;
    reloadAfterChange: () => void;
    invalidateMetadata: () => void;
    reloadMetadata: () => void;
    setDialog: Dispatch<SetStateAction<ActionDialogState | null>>;
}

export function useCatalogActions({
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
}: UseCatalogActionsOptions) {
    const pendingRemovals = useRef(new Set<string>());
    const markedVisit = useMemo<MarkedVisit>(
        () => ({ key: markedSelectionKey, view: isMarked ? view : undefined }),
        [isMarked, markedSelectionKey, view],
    );
    const activeMarkedVisit = useRef(markedVisit);
    useLayoutEffect(() => {
        activeMarkedVisit.current = markedVisit;
    }, [markedVisit]);

    // Undo runs from a notice that can outlive the page it was shown on.
    const undoTrash = useRef<(targets: DriveItem[]) => void>(() => {});

    const action = useCallback(
        async (
            type: "trash" | "restore" | "delete",
            targets: DriveItem[],
            confirmed = false,
        ) => {
            const removals = pendingRemovals.current;
            if (type !== "restore") {
                targets = targets.filter(
                    (item) => !removals.has(itemPath(item)),
                );
                if (!targets.length) return;
                targets.forEach((item) => removals.add(itemPath(item)));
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
            const askFirst = (
                dialog: ActionDialogState,
                action: string,
                retry: string,
            ) => {
                if (activeDialog.current)
                    notify(
                        `${action} needs confirmation. Close the open dialog and try ${retry}.`,
                        true,
                    );
                else if (!isMarked || updateMarkedSelection())
                    setDialog(dialog);
                else
                    notify(`${action} needs confirmation. Try ${retry}.`, true);
            };
            let acceptedDeletion = false;
            const targetNames = new Map(
                targets.map((item) => [itemPath(item), item.name]),
            );
            try {
                const paths = targets.map(itemPath);
                if (type === "trash" && !confirmed) {
                    const { active_links: links } =
                        await api.activeLinks(paths);
                    if (links) {
                        askFirst(
                            { type: "trash", items: targets, links },
                            "Move to Trash",
                            "Move to Trash again",
                        );
                        return;
                    }
                }
                if (type !== "restore")
                    notify(
                        type === "delete"
                            ? "Requesting deletion…"
                            : "Moving to Trash…",
                    );
                const response =
                    type === "delete"
                        ? await bulkDelete(paths)
                        : await api.bulk(
                              paths,
                              type,
                              type === "restore" && confirmed,
                          );
                if (type === "delete") {
                    const accepted = new Set(
                        (response.results || [])
                            .filter((result) => result.id)
                            .map((result) => result.path),
                    );
                    acceptedDeletion = accepted.size > 0;
                    if (acceptedDeletion) {
                        const updateMarked = updateMarkedSelection();
                        listing.dropItems(
                            (item) => accepted.has(itemPath(item)),
                            {
                                clearSelection: updateMarked,
                                updateMarked,
                            },
                        );
                    }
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
                            (failed[0]?.error || "Refresh and try again."),
                    );
                const marked = updateMarkedSelection();
                if (type === "trash" || (type === "restore" && marked)) {
                    const accepted = new Set(targets.map(itemPath));
                    const trashedFolders =
                        type === "trash"
                            ? targets
                                  .filter((item) => item.type === "folder")
                                  .map((item) => itemPath(item) + "/")
                            : [];
                    listing.dropItems(
                        (item) => {
                            const path = itemPath(item);
                            return (
                                accepted.has(path) ||
                                trashedFolders.some((folder) =>
                                    path.startsWith(folder),
                                )
                            );
                        },
                        { clearSelection: marked, updateMarked: marked },
                    );
                }
                if (type === "trash")
                    notify(
                        confirmed
                            ? "Moved to Trash. The links no longer work."
                            : "Moved to Trash.",
                        false,
                        {
                            label: "Undo",
                            run: () => undoTrash.current(targets),
                        },
                    );
                else
                    notify(
                        type === "restore"
                            ? "Restored to your drive."
                            : "Deletion started.",
                    );
                refreshAfterAction();
            } catch (error) {
                if (type === "restore" && isPublicExposureError(error)) {
                    if (!confirmed)
                        askFirst(
                            { type: "restore", items: targets },
                            "Restore",
                            "Restore again in Trash",
                        );
                } else if (type !== "restore" || !confirmed)
                    // Only the restore dialog stays open and shows it itself.
                    notify(errorMessage(error), true);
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
        },
        [
            activeDialog,
            invalidateMetadata,
            isMarked,
            listing,
            markedVisit,
            notify,
            reload,
            reloadMetadata,
            setDialog,
        ],
    );

    undoTrash.current = (targets) =>
        void action("restore", targets).catch(() => {});

    const onStar = useCallback(
        (item: DriveItem) => {
            // The star changes at once and goes back if the server refuses.
            listing.updateItem(item.id, { starred: !item.starred });
            void api
                .star(itemPath(item), !item.starred)
                .then(() => {
                    if (
                        view === "starred" &&
                        item.starred &&
                        activeMarkedVisit.current === markedVisit
                    ) {
                        listing.dropItems((row) => row.id === item.id, {
                            clearSelection: true,
                        });
                    }
                    notify(
                        item.starred
                            ? "Removed from Starred."
                            : "Added to Starred.",
                    );
                    if (activeMarkedVisit.current.view === "starred")
                        reloadAfterChange();
                    else reload();
                })
                .catch((error) => {
                    listing.updateItem(item.id, { starred: item.starred });
                    notify(errorMessage(error), true);
                });
        },
        [listing, markedVisit, notify, reload, reloadAfterChange, view],
    );

    const onDialogChanged = useCallback(
        (dialog: ActionDialogState) => {
            const affectsMarkedRows =
                dialog.type === "rename" || dialog.type === "move";
            if (
                isMarked &&
                (!affectsMarkedRows ||
                    activeMarkedVisit.current.view !== markedVisit.view)
            ) {
                invalidateMetadata();
                reload();
            } else {
                reloadMetadata();
            }
            if (dialog.type === "move" || dialog.type === "copy")
                listing.deselect(dialog.items);
            if (dialog.type !== "download-link")
                setDialog((current) => (current === dialog ? null : current));
        },
        [
            invalidateMetadata,
            isMarked,
            listing,
            markedVisit.view,
            reload,
            reloadMetadata,
            setDialog,
        ],
    );

    const onMoveComplete = useCallback(
        (dialog: ActionDialogState, skipped: string[]) => {
            if (activeMarkedVisit.current === markedVisit) {
                listing.clearSelection();
                setDialog((current) => (current === dialog ? null : current));
                if (skipped.length)
                    notify(
                        "Skipped existing items: " + skipped.join(", ") + ".",
                    );
            }
            if (activeMarkedVisit.current.view === "starred") {
                reloadMetadata();
            } else {
                invalidateMetadata();
                reload();
            }
        },
        [
            invalidateMetadata,
            listing,
            markedVisit,
            notify,
            reload,
            reloadMetadata,
            setDialog,
        ],
    );

    return {
        action,
        onStar,
        onDialogChanged,
        onMoveComplete,
    };
}

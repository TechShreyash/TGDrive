import { useEffect, useRef, useState } from "react";
import { NativeSelect, TextInput } from "@mantine/core";
import { ArrowUp, ChevronRight, Copy, Folder, Move } from "lucide-react";
import { api, ApiError, errorMessage } from "../../shared/api";
import { itemPath, type DriveItem } from "../../shared/types";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import InlineNewFolder, {
    createdFolderCrumb,
} from "../../shared/InlineNewFolder";
import {
    breadcrumbsFromFolder,
    initialMoveTrail,
    initialSourceNames,
    type BreadcrumbCrumb,
} from "./dialogBreadcrumbs";
import {
    isPublicExposureError,
    PUBLIC_EXPOSURE_COPY_MESSAGE,
    PUBLIC_EXPOSURE_MOVE_MESSAGE,
    PublicExposureConfirmation,
} from "./PublicExposureNotice";

/** Lists shorter than this are read faster than they are searched. */
const FILTER_FROM = 10;

export function matchingFolders(folders: DriveItem[], text: string) {
    const wanted = text.trim().normalize("NFC").toLocaleLowerCase();
    return wanted
        ? folders.filter((folder) =>
              folder.name.normalize("NFC").toLocaleLowerCase().includes(wanted),
          )
        : folders;
}

/** Choose a folder for items that move there, or that are copied there. */
export default function MoveDialog({
    items,
    copying = false,
    onCopied,
    onClose,
    onChanged,
    onFolderCreated,
    onMoveComplete,
}: {
    items: DriveItem[];
    copying?: boolean;
    /** `continues` says that a very large copy goes on in Transfers. */
    onCopied?: (folder: string, continues: boolean) => void;
    onClose: () => void;
    onChanged: () => void;
    onFolderCreated: () => void;
    onMoveComplete?: (skipped: string[]) => void;
}) {
    const sameParent = items.every(
        (item) => (item.path || "/") === (items[0]?.path || "/"),
    );
    const initialPath = sameParent ? items[0]?.path || "/" : "/";
    const [path, setPath] = useState(initialPath);
    const [folders, setFolders] = useState<DriveItem[]>([]);
    const [trail, setTrail] = useState<BreadcrumbCrumb[]>(() =>
        initialMoveTrail(items, initialPath),
    );
    const [source, setSource] = useState<string[]>(() =>
        initialSourceNames(items, initialPath),
    );
    const [loading, setLoading] = useState(true);
    const [listingFailed, setListingFailed] = useState(false);
    const [destinationMissing, setDestinationMissing] = useState(false);
    const [listingAttempt, setListingAttempt] = useState(0);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [conflict, setConflict] = useState("keep_both");
    const [exposure, setExposure] = useState(false);
    const [allow, setAllow] = useState(false);
    const [folderPending, setFolderPending] = useState(false);
    const [filter, setFilter] = useState("");
    const shownFolders = matchingFolders(folders, filter);
    const parent = trail.at(-2);
    const atSource = sameParent && initialPath === path;
    // A copy can stay beside its original, except in the read-only Demo Files.
    const unavailable =
        atSource && (!copying || items.some((item) => item.read_only));
    const unavailableHelp = copying
        ? "This folder is read-only. Choose another folder."
        : "These items are already here. Choose another folder.";
    const destinationCrumb = useRef<HTMLButtonElement>(null);
    const focusDestination = useRef(false);

    const selectDestination = (next: BreadcrumbCrumb[]) => {
        setLoading(true);
        setFolders([]);
        setFilter("");
        setError("");
        setAllow(false);
        setExposure(false);
        const nextPath = next.at(-1)?.path ?? "/";
        if (nextPath === path) setListingAttempt((attempt) => attempt + 1);
        else focusDestination.current = true;
        setPath(nextPath);
        setTrail(next);
    };

    useEffect(() => {
        if (!focusDestination.current) return;
        focusDestination.current = false;
        destinationCrumb.current?.focus({ preventScroll: true });
    }, [path]);

    useEffect(() => {
        if (path !== initialPath || initialPath === "/") return;
        let ignore = false;
        void api
            .nodes({ parent_id: initialPath, limit: 1, type: "folder" })
            .then((result) => {
                if (!ignore && result.folder?.breadcrumbs) {
                    const resolved = breadcrumbsFromFolder(
                        result.folder.breadcrumbs,
                    );
                    setSource(resolved.sourceNames);
                    setTrail(resolved.trail);
                }
            })
            .catch(() => {});
        return () => {
            ignore = true;
        };
    }, [initialPath, path]);

    useEffect(() => {
        let ignore = false;
        setListingFailed(false);
        setDestinationMissing(false);
        setExposure(false);
        setAllow(false);
        void api
            .folders(path)
            .then((result) => {
                if (!ignore) {
                    setError("");
                    setFolders(
                        result.filter(
                            (item) =>
                                !items.some(
                                    (selected) =>
                                        itemPath(item) === itemPath(selected) ||
                                        itemPath(item).startsWith(
                                            itemPath(selected) + "/",
                                        ),
                                ),
                        ),
                    );
                }
            })
            .catch((cause) => {
                if (!ignore) {
                    setListingFailed(true);
                    const missing =
                        cause instanceof ApiError && cause.status === 404;
                    setDestinationMissing(missing);
                    setError(
                        missing
                            ? "This destination is no longer available."
                            : errorMessage(cause),
                    );
                }
            })
            .finally(() => {
                if (!ignore) setLoading(false);
            });
        return () => {
            ignore = true;
        };
    }, [path, items, listingAttempt]);

    const move = async () => {
        setBusy(true);
        setError("");
        try {
            if (copying) {
                const { continues } = await api.copy(
                    items.map(itemPath),
                    path,
                    allow,
                );
                onCopied?.(trail.at(-1)?.name ?? "My Files", continues);
                return;
            }
            const result = await api.move(
                items.map(itemPath),
                path,
                conflict,
                allow,
            );
            const failed = result.results?.filter(
                (entry) => entry.error || entry.status === "error",
            );
            if (failed?.length)
                throw new Error(
                    failed.length +
                        " item(s) could not be moved. " +
                        (failed[0]?.error || "Refresh and try again."),
                );
            if (onMoveComplete) {
                const names = new Map(
                    items.map((item) => [itemPath(item), item.name]),
                );
                const skipped = (result.results ?? [])
                    .filter((item) => item.status === "skipped")
                    .map((item) => names.get(item.path) ?? item.path);
                if (
                    skipped.length &&
                    !result.results?.some((item) => item.status === "moved")
                ) {
                    setError(
                        "Skipped existing items: " + skipped.join(", ") + ".",
                    );
                    return;
                }
                onMoveComplete(skipped);
            } else {
                onChanged();
            }
        } catch (cause) {
            if (isPublicExposureError(cause)) {
                setExposure(true);
                setError(
                    copying
                        ? PUBLIC_EXPOSURE_COPY_MESSAGE
                        : PUBLIC_EXPOSURE_MOVE_MESSAGE,
                );
            } else if (cause instanceof ApiError && cause.status === 404) {
                try {
                    await api.nodes({
                        parent_id: path,
                        limit: 1,
                        type: "folder",
                    });
                    setError(errorMessage(cause));
                } catch (checkError) {
                    if (
                        checkError instanceof ApiError &&
                        checkError.status === 404
                    ) {
                        setListingFailed(true);
                        setDestinationMissing(true);
                        setFolders([]);
                        setExposure(false);
                        setAllow(false);
                        setError("This destination is no longer available.");
                    } else setError(errorMessage(cause));
                }
            } else setError(errorMessage(cause));
        } finally {
            setBusy(false);
        }
    };

    return (
        <Modal
            title={
                (copying ? "Copy " : "Move ") +
                (items.length === 1 && items[0]
                    ? "“" + items[0].name + "”"
                    : items.length + " items")
            }
            initialFocus=".move-up, .move-breadcrumbs [aria-current]"
            onClose={() => {
                if (!busy) onClose();
            }}
        >
            <dl className="move-source">
                <dt>From</dt>
                <dd>{sameParent ? source.join(" / ") : "Different folders"}</dd>
            </dl>
            <div className="move-destination-label">Destination</div>
            <nav
                className="move-breadcrumbs"
                aria-label="Destination breadcrumb"
            >
                {trail.map((crumb, index) => (
                    <button
                        key={crumb.path}
                        ref={
                            index === trail.length - 1
                                ? destinationCrumb
                                : undefined
                        }
                        className="text-button"
                        aria-current={
                            index === trail.length - 1 ? "location" : undefined
                        }
                        disabled={busy}
                        onClick={() => {
                            if (crumb.path !== path)
                                selectDestination(trail.slice(0, index + 1));
                        }}
                    >
                        {index > 0 && (
                            <ChevronRight size={13} aria-hidden="true" />
                        )}
                        <span>{crumb.name}</span>
                    </button>
                ))}
            </nav>
            {parent && (
                <button
                    type="button"
                    className="text-button move-up"
                    disabled={busy}
                    onClick={() => selectDestination(trail.slice(0, -1))}
                >
                    <ArrowUp size={16} aria-hidden="true" />
                    <span>Up to {parent.name}</span>
                </button>
            )}
            {unavailable && !loading && folders.length > 0 && (
                <p className="move-folder-status muted">{unavailableHelp}</p>
            )}
            {!loading && !listingFailed && folders.length > FILTER_FROM && (
                <TextInput
                    type="search"
                    className="move-filter"
                    aria-label="Filter folders"
                    placeholder={`Filter ${folders.length.toLocaleString()} folders`}
                    value={filter}
                    disabled={busy}
                    onChange={(event) => setFilter(event.currentTarget.value)}
                />
            )}
            <div
                className={
                    folders.length || loading
                        ? "folder-picker move-folders"
                        : "move-folder-status"
                }
                aria-busy={loading}
            >
                {loading ? (
                    <p>
                        <Spinner /> Loading folders…
                    </p>
                ) : listingFailed ? (
                    <ErrorNotice message={error} />
                ) : folders.length && !shownFolders.length ? (
                    <p className="muted" role="status">
                        No folder here matches “{filter.trim()}”.
                    </p>
                ) : folders.length ? (
                    shownFolders.map((folder) => (
                        <button
                            key={folder.id}
                            disabled={busy}
                            onClick={() =>
                                selectDestination([
                                    ...trail,
                                    {
                                        path: itemPath(folder),
                                        name: folder.name,
                                    },
                                ])
                            }
                        >
                            <Folder size={19} />
                            <span>{folder.name}</span>
                            <ChevronRight size={17} />
                        </button>
                    ))
                ) : (
                    <p className="muted">
                        {unavailable
                            ? unavailableHelp
                            : "This folder has no subfolders."}
                    </p>
                )}
            </div>
            {!listingFailed && (
                <InlineNewFolder
                    parentPath={path}
                    disabled={busy || loading}
                    onPendingChange={setFolderPending}
                    onCreated={(created) => {
                        selectDestination([
                            ...trail,
                            createdFolderCrumb(created),
                        ]);
                        onFolderCreated();
                    }}
                />
            )}
            {!listingFailed && !copying && (
                <NativeSelect
                    className="move-conflict"
                    label="If a name already exists"
                    value={conflict}
                    disabled={busy}
                    data={[
                        { value: "keep_both", label: "Keep both" },
                        { value: "skip", label: "Skip existing" },
                    ]}
                    description={
                        conflict === "keep_both"
                            ? "Add a number to the moved item’s name."
                            : "Leave matching items in their original folder."
                    }
                    onChange={(event) => setConflict(event.currentTarget.value)}
                />
            )}
            {folderPending && (
                <p className="move-folder-status muted" role="status">
                    Create or cancel the new folder before{" "}
                    {copying ? "copying" : "moving"}.
                </p>
            )}
            {!listingFailed && <ErrorNotice message={error} />}
            {exposure && (
                <PublicExposureConfirmation
                    checked={allow}
                    label={`I understand that files ${copying ? "copied" : "moved"} here may become public.`}
                    onChange={setAllow}
                />
            )}
            <div className="dialog-actions">
                <button
                    className="secondary-button"
                    onClick={onClose}
                    disabled={busy}
                >
                    Cancel
                </button>
                {listingFailed && !loading ? (
                    <button
                        type="button"
                        className="primary-button"
                        onClick={() => {
                            selectDestination(
                                destinationMissing ? trail.slice(0, 1) : trail,
                            );
                            if (!destinationMissing)
                                destinationCrumb.current?.focus();
                        }}
                    >
                        {destinationMissing && path !== "/"
                            ? "Choose another folder"
                            : "Try again"}
                    </button>
                ) : (
                    <button
                        className="primary-button"
                        disabled={
                            busy ||
                            loading ||
                            unavailable ||
                            folderPending ||
                            (exposure && !allow)
                        }
                        onClick={() => void move()}
                    >
                        {busy ? (
                            <Spinner />
                        ) : copying ? (
                            <Copy size={16} />
                        ) : (
                            <Move size={16} />
                        )}{" "}
                        {copying ? "Copy Here" : "Move Here"}
                    </button>
                )}
            </div>
        </Modal>
    );
}

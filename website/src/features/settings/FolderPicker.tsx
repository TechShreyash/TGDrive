import { useEffect, useState } from "react";
import { ChevronRight, Folder } from "lucide-react";
import { api, errorMessage } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import InlineNewFolder, {
    createdFolderCrumb,
} from "../../shared/InlineNewFolder";
import { itemPath, type DriveItem } from "../../shared/types";

export default function FolderPicker({
    title = "Choose bot import folder",
    description = "Open a folder, then choose Use this folder. All bot imports will go there.",
    breadcrumbLabel = "Bot import folder breadcrumb",
    rootLabel = "My Files",
    saveLabel = "Use this folder",
    busy,
    error,
    onSave,
    onClose,
}: {
    title?: string;
    description?: string;
    breadcrumbLabel?: string;
    rootLabel?: string;
    saveLabel?: string;
    busy: boolean;
    error: string;
    onSave: (path: string, label: string) => Promise<void> | void;
    onClose: () => void;
}) {
    const [trail, setTrail] = useState([{ path: "/", name: rootLabel }]);
    const [folders, setFolders] = useState<DriveItem[]>([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState("");
    const [retry, setRetry] = useState(0);
    const path = trail[trail.length - 1]?.path ?? "/";
    const label =
        path === "/"
            ? rootLabel
            : trail
                  .slice(1)
                  .map((crumb) => crumb.name)
                  .join(" / ");
    useEffect(() => {
        const controller = new AbortController();
        setLoading(true);
        setLoadError("");
        setFolders([]);
        void api
            .folders(path, controller.signal)
            .then((result) => {
                if (!controller.signal.aborted)
                    setFolders(
                        result.sort((a, b) => a.name.localeCompare(b.name)),
                    );
            })
            .catch((cause) => {
                if (!controller.signal.aborted)
                    setLoadError(errorMessage(cause));
            })
            .finally(() => {
                if (!controller.signal.aborted) setLoading(false);
            });
        return () => controller.abort();
    }, [path, retry]);
    return (
        <Modal title={title} onClose={onClose}>
            <p className="muted">{description}</p>
            <nav className="move-breadcrumbs" aria-label={breadcrumbLabel}>
                {trail.map((crumb, index) => (
                    <button
                        type="button"
                        key={crumb.path}
                        className="text-button"
                        disabled={busy}
                        onClick={() => setTrail(trail.slice(0, index + 1))}
                    >
                        {index > 0 && (
                            <ChevronRight size={13} aria-hidden="true" />
                        )}
                        {crumb.name}
                    </button>
                ))}
            </nav>
            <div className="folder-picker" aria-busy={loading}>
                {loading ? (
                    <p role="status">
                        <Spinner /> Loading folders…
                    </p>
                ) : loadError ? (
                    <>
                        <ErrorNotice message={loadError} />
                        <button
                            type="button"
                            className="text-button"
                            onClick={() => setRetry(retry + 1)}
                        >
                            Try again
                        </button>
                    </>
                ) : folders.length ? (
                    folders.map((folder) => (
                        <button
                            type="button"
                            key={folder.id}
                            disabled={busy}
                            onClick={() =>
                                setTrail([
                                    ...trail,
                                    {
                                        path: itemPath(folder),
                                        name: folder.name,
                                    },
                                ])
                            }
                        >
                            <Folder size={19} aria-hidden="true" />
                            <span>{folder.name}</span>
                            <ChevronRight size={16} aria-hidden="true" />
                        </button>
                    ))
                ) : (
                    <p className="muted">
                        No subfolders here. You can use this folder.
                    </p>
                )}
            </div>
            {!loadError && (
                <InlineNewFolder
                    parentPath={path}
                    disabled={busy || loading}
                    onCreated={(created) =>
                        setTrail((current) => [
                            ...current,
                            createdFolderCrumb(created),
                        ])
                    }
                />
            )}
            <ErrorNotice message={error} />
            <div className="dialog-actions">
                <button
                    type="button"
                    className="secondary-button"
                    disabled={busy}
                    onClick={onClose}
                >
                    Cancel
                </button>
                <button
                    type="button"
                    className="primary-button"
                    disabled={busy || loading || Boolean(loadError)}
                    onClick={() => void onSave(path, label)}
                >
                    {busy ? "Saving…" : saveLabel}
                </button>
            </div>
        </Modal>
    );
}

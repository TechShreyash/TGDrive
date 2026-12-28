import { useEffect, useState } from "react";
import { Archive, FolderArchive } from "lucide-react";
import { PasswordInput } from "@mantine/core";
import { api, ApiError, errorMessage } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { itemPath, type DriveItem } from "../../shared/types";
import { transfers } from "../transfers/transfers";
import {
    archiveApi,
    defaultArchiveName,
    extractionFolderName,
} from "./archiveApi";
import "./ArchiveDialog.css";

export type ArchiveDialogState =
    | { type: "archive"; items: DriveItem[] }
    | { type: "extract"; item: DriveItem };

export default function ArchiveDialog({
    dialog,
    destination,
    onClose,
    onNotice,
}: {
    dialog: ArchiveDialogState;
    destination: string;
    onClose: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const extracting = dialog.type === "extract";
    const items = extracting ? [dialog.item] : dialog.items;
    const firstItem = items[0];
    const parent = firstItem?.path || "/";
    const target = items.every((item) => (item.path || "/") === parent)
        ? parent
        : destination;
    const knownTrail = target === parent ? firstItem?.parent_names : undefined;
    const [resolved, setResolved] = useState<{ path: string; label: string }>();
    useEffect(() => {
        if (target === "/" || knownTrail?.length) return;
        const controller = new AbortController();
        void api
            .nodes(
                { parent_id: target, type: "folder", limit: 1 },
                controller.signal,
            )
            .then(({ folder }) => {
                if (!controller.signal.aborted && folder?.breadcrumbs)
                    setResolved({
                        path: target,
                        label: [
                            "My Files",
                            ...folder.breadcrumbs
                                .slice(1)
                                .map((crumb) => crumb.name),
                        ].join(" / "),
                    });
            })
            .catch(() => {});
        return () => controller.abort();
    }, [target, knownTrail]);
    const targetLabel =
        target === "/"
            ? "My Files"
            : knownTrail?.length
              ? ["My Files", ...knownTrail].join(" / ")
              : resolved?.path === target
                ? resolved.label
                : "Current folder";
    const [name, setName] = useState(() =>
        extracting
            ? extractionFolderName(dialog.item.name)
            : defaultArchiveName(dialog.items),
    );
    const [newFolder, setNewFolder] = useState(true);
    const [password, setPassword] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [exposure, setExposure] = useState(false);
    const [allow, setAllow] = useState(false);
    const close = () => {
        if (!busy) onClose();
    };
    const submit = async () => {
        if (busy) return;
        setBusy(true);
        setError("");
        try {
            const result = extracting
                ? await archiveApi.extract(
                      itemPath(dialog.item),
                      target,
                      newFolder ? name.trim() : null,
                      allow,
                      password || undefined,
                  )
                : await archiveApi.create(
                      dialog.items.map(itemPath),
                      target,
                      name.trim(),
                      allow,
                      password || undefined,
                  );
            transfers.addJob(
                result.id,
                result.job.name || name.trim(),
                result.job.destination || target,
                dialog.type,
            );
            onNotice(
                extracting
                    ? "Extraction queued. Track progress in Transfers. You can close this tab."
                    : "ZIP creation queued. Track progress in Transfers, then download the ZIP from your drive. You can close this tab.",
            );
            onClose();
        } catch (cause) {
            if (
                cause instanceof ApiError &&
                cause.code.includes("PUBLIC_EXPOSURE")
            ) {
                setExposure(true);
                setError(
                    "This folder has a public link. Confirm below to make the output accessible through that link.",
                );
            } else setError(errorMessage(cause));
        } finally {
            setBusy(false);
        }
    };
    return (
        <Modal
            title={extracting ? "Extract archive" : "Create ZIP"}
            initialFocus="#archive-name"
            icon={extracting ? <FolderArchive /> : <Archive />}
            tone="orange"
            description={
                extracting
                    ? "Extract the archive’s files and folders into your drive. The original is kept."
                    : "Save one ZIP in your drive to download these items together. Original files and folders are kept."
            }
            onClose={close}
        >
            <form
                onSubmit={(event) => {
                    event.preventDefault();
                    void submit();
                }}
            >
                <div className="archive-summary">
                    <p className="archive-source">
                        {items.length === 1 && firstItem
                            ? firstItem.name
                            : items.length + " selected files and folders"}
                    </p>
                    <p className="archive-location">
                        {extracting ? "Extract in: " : "Save in: "}
                        <strong>{targetLabel}</strong>
                    </p>
                </div>
                {extracting && (
                    <fieldset className="archive-destination-options">
                        <legend>Destination</legend>
                        <label className="check-field">
                            <input
                                type="radio"
                                name="archive-destination"
                                value="new"
                                checked={newFolder}
                                disabled={busy}
                                onChange={() => setNewFolder(true)}
                            />
                            <span>New folder</span>
                        </label>
                        <label className="check-field">
                            <input
                                type="radio"
                                name="archive-destination"
                                value="current"
                                checked={!newFolder}
                                disabled={busy}
                                onChange={() => setNewFolder(false)}
                            />
                            <span>This folder</span>
                        </label>
                    </fieldset>
                )}
                {(!extracting || newFolder) && (
                    <>
                        <label htmlFor="archive-name">
                            {extracting ? "New folder name" : "ZIP name"}
                        </label>
                        <input
                            id="archive-name"
                            value={name}
                            maxLength={255}
                            required
                            disabled={busy}
                            aria-describedby="archive-hint"
                            onChange={(event) => setName(event.target.value)}
                        />
                    </>
                )}
                {(!extracting ||
                    dialog.item.name.toLowerCase().endsWith(".zip")) && (
                    <PasswordInput
                        label="ZIP password (optional)"
                        description={
                            extracting
                                ? undefined
                                : "Encrypts file contents. Filenames stay visible."
                        }
                        value={password}
                        maxLength={255}
                        autoComplete={extracting ? "off" : "new-password"}
                        disabled={busy}
                        onChange={(event) =>
                            setPassword(event.currentTarget.value)
                        }
                    />
                )}
                <p id="archive-hint" className="muted">
                    Matching names get a numbered copy. Follow progress in
                    Transfers.
                </p>
                {extracting && (
                    <p className="muted">
                        Empty folders are kept. Empty files and links are
                        skipped. Split archives can’t be extracted.
                    </p>
                )}
                <ErrorNotice message={error} />
                {exposure && (
                    <label className="check-field">
                        <input
                            type="checkbox"
                            checked={allow}
                            disabled={busy}
                            onChange={(event) => setAllow(event.target.checked)}
                        />
                        <span>
                            I understand that files created here may become
                            public.
                        </span>
                    </label>
                )}
                <div className="dialog-actions">
                    <button
                        className="secondary-button"
                        type="button"
                        onClick={close}
                        disabled={busy}
                    >
                        Cancel
                    </button>
                    <button
                        className="primary-button"
                        disabled={
                            busy ||
                            ((!extracting || newFolder) && !name.trim()) ||
                            (exposure && !allow)
                        }
                    >
                        {busy ? (
                            <Spinner />
                        ) : extracting ? (
                            <FolderArchive size={16} aria-hidden="true" />
                        ) : (
                            <Archive size={16} aria-hidden="true" />
                        )}
                        {extracting ? "Extract archive" : "Create ZIP"}
                    </button>
                </div>
            </form>
        </Modal>
    );
}

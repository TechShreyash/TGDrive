import { useRef, useState } from "react";
import { ArchiveRestore, Trash2 } from "lucide-react";
import { errorMessage } from "../../shared/api";
import type { DriveItem } from "../../shared/types";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { PUBLIC_EXPOSURE_RESTORE_MESSAGE } from "./PublicExposureNotice";

export function RestoreConfirmDialog({
    items,
    onClose,
    onChanged,
    onRestore,
}: {
    items: DriveItem[];
    onClose: () => void;
    onChanged: () => void;
    onRestore: (items: DriveItem[]) => Promise<void>;
}) {
    const [busy, setBusy] = useState(false);
    const running = useRef(false);
    const [error, setError] = useState("");
    const close = () => {
        if (!busy) onClose();
    };
    const run = async () => {
        if (running.current) return;
        running.current = true;
        setBusy(true);
        setError("");
        try {
            await onRestore(items);
            onChanged();
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            running.current = false;
            setBusy(false);
        }
    };
    return (
        <Modal
            title="Restore to a Shared Folder?"
            icon={<ArchiveRestore />}
            tone="orange"
            onClose={close}
        >
            <p>{PUBLIC_EXPOSURE_RESTORE_MESSAGE}</p>
            <ErrorNotice message={error} />
            <div className="dialog-actions">
                <button
                    className="secondary-button"
                    onClick={close}
                    disabled={busy}
                >
                    Cancel
                </button>
                <button
                    className="primary-button"
                    disabled={busy}
                    onClick={() => void run()}
                >
                    {busy ? <Spinner /> : null} Restore and Allow Public Access
                </button>
            </div>
        </Modal>
    );
}

export function DeleteConfirmDialog({
    items,
    onClose,
    onDelete,
}: {
    items: DriveItem[];
    onClose: () => void;
    onDelete: (items: DriveItem[]) => void;
}) {
    return (
        <Modal
            title="Delete Permanently?"
            icon={<Trash2 />}
            tone="red"
            description={
                <>
                    This will remove{" "}
                    {items.length === 1
                        ? "“" + items[0].name + "”"
                        : items.length + " selected items"}{" "}
                    and all files inside from TGDrive’s database. The original
                    files will remain in Telegram.
                </>
            }
            onClose={onClose}
        >
            <p className="muted">
                Items disappear from Trash once deletion starts and are removed
                in the background. You cannot restore them after deletion.
                Failed items reappear in Trash so you can retry.
            </p>
            <div className="dialog-actions">
                <button className="secondary-button" onClick={onClose}>
                    Keep in Trash
                </button>
                <button
                    className="danger-button"
                    onClick={() => onDelete(items)}
                >
                    Delete Permanently
                </button>
            </div>
        </Modal>
    );
}

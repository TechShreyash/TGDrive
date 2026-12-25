import { ArchiveRestore, Trash2 } from "lucide-react";
import type { DriveItem } from "../../shared/types";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { PUBLIC_EXPOSURE_RESTORE_MESSAGE } from "./PublicExposureNotice";
import { useDialogAction } from "./useDialogAction";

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
    const { busy, error, close, run } = useDialogAction(onClose);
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
                    onClick={() =>
                        void run(async () => {
                            await onRestore(items);
                            onChanged();
                        })
                    }
                >
                    {busy ? <Spinner /> : null} Restore and Allow Public Access
                </button>
            </div>
        </Modal>
    );
}

export function TrashConfirmDialog({
    items,
    links,
    onClose,
    onChanged,
    onTrash,
}: {
    items: DriveItem[];
    links: number;
    onClose: () => void;
    onChanged: () => void;
    onTrash: (items: DriveItem[]) => Promise<void>;
}) {
    const { busy, error, close, run } = useDialogAction(onClose);
    const only = items.length === 1 ? items[0] : undefined;
    const subject = only
        ? "“" +
          only.name +
          "”" +
          (only.type === "folder" ? " and its contents have " : " has ")
        : "The " + items.length + " selected items and their contents have ";
    return (
        <Modal
            title="Move to Trash and Revoke Links?"
            icon={<Trash2 />}
            tone="red"
            onClose={close}
        >
            <p>
                {subject}
                {links === 1 ? "1 active link. " : links + " active links. "}
                {links === 1
                    ? "Moving to Trash revokes it, and restoring does not bring it back."
                    : "Moving to Trash revokes them, and restoring does not bring them back."}
            </p>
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
                    className="danger-button"
                    disabled={busy}
                    onClick={() =>
                        void run(async () => {
                            await onTrash(items);
                            onChanged();
                        })
                    }
                >
                    {busy ? <Spinner /> : null} Move to Trash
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
                    {items.length === 1 && items[0]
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

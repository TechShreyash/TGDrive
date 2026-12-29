import { useState } from "react";
import { Alert } from "@mantine/core";
import { AlertCircle, Pin } from "lucide-react";
import { api } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { formatTimestamp, type PinConflict } from "../../shared/types";
import { useDialogAction } from "../files/useDialogAction";

/** Say what is pinned, so that the owner can tell which server is right. */
export function describeConflict(conflict: PinConflict): string {
    const where =
        conflict.channel === "main" ? "Main channel" : "Backup channel";
    if (!conflict.readable)
        return `${where}: a backup that this ENCRYPTION_KEY can't open.`;
    const files = conflict.files ?? 0;
    const drive = conflict.same_drive ? "this drive" : "another drive";
    return (
        `${where}: a backup of ${drive} from ` +
        `${formatTimestamp(conflict.created_at ?? null)} with ` +
        `${files.toLocaleString()} ${files === 1 ? "file" : "files"}.`
    );
}

export default function PinConflicts({
    conflicts,
    disabled,
    onDecided,
}: {
    conflicts: PinConflict[];
    disabled: boolean;
    onDecided: () => Promise<unknown>;
}) {
    const [open, setOpen] = useState(false);
    const { busy, error, close, run } = useDialogAction(() => setOpen(false));
    if (!conflicts.length) return null;
    const list = (
        <ul>
            {conflicts.map((conflict) => (
                <li key={conflict.channel}>{describeConflict(conflict)}</li>
            ))}
        </ul>
    );
    return (
        <Alert
            color="red"
            variant="light"
            title="Another installation made the pinned backup"
            icon={<AlertCircle size={18} aria-hidden="true" />}
        >
            {list}
            <p>
                A restore would find that backup, not the one of this server.
                Does another TGDrive use this channel? Stop the one that you no
                longer need.
            </p>
            <button
                type="button"
                className="secondary-button"
                disabled={disabled}
                onClick={() => setOpen(true)}
            >
                Pin My Own Backup
            </button>
            {open && (
                <Modal
                    title="Pin My Own Backup?"
                    icon={<Pin />}
                    tone="orange"
                    onClose={close}
                >
                    <p>
                        TGDrive makes a new backup of this server and pins it.
                    </p>
                    {list}
                    <p>
                        After this, a restore finds the new backup instead.
                        Nothing is deleted in Telegram. Files that exist only on
                        the other server are not in this drive.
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
                            className="primary-button"
                            disabled={busy}
                            onClick={() =>
                                void run(async () => {
                                    await api.useThisDrive(
                                        conflicts.map((row) => row.message_id),
                                    );
                                    await onDecided();
                                    setOpen(false);
                                })
                            }
                        >
                            {busy ? <Spinner /> : null} Pin a New Backup
                        </button>
                    </div>
                </Modal>
            )}
        </Alert>
    );
}

import { useRef, useState } from "react";
import { FolderPlus, Pencil } from "lucide-react";
import { api, errorMessage } from "../../shared/api";
import { itemPath, type DriveItem } from "../../shared/types";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";

export default function ItemNameDialog({
    type,
    item,
    destination,
    destinationName,
    onClose,
    onChanged,
    onNotice,
}: {
    type: "folder" | "rename";
    item?: DriveItem;
    destination: string;
    destinationName: string;
    onClose: () => void;
    onChanged: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const isRename = type === "rename" && item !== undefined;
    const originalName = isRename ? item.name : "";
    const extensionStart = originalName.lastIndexOf(".");
    const extension =
        isRename &&
        item.type === "file" &&
        extensionStart > 0 &&
        extensionStart < originalName.length - 1
            ? originalName.slice(extensionStart)
            : "";
    const [name, setName] = useState(
        extension ? originalName.slice(0, -extension.length) : originalName,
    );
    const renameFocused = useRef(false);
    const [busy, setBusy] = useState(false);
    const running = useRef(false);
    const [error, setError] = useState("");

    const close = () => {
        if (!busy) onClose();
    };

    const run = async (task: () => Promise<void>) => {
        if (running.current) return;
        running.current = true;
        setBusy(true);
        setError("");
        try {
            await task();
        } catch (cause) {
            setError(errorMessage(cause));
        } finally {
            running.current = false;
            setBusy(false);
        }
    };

    return (
        <Modal
            title={isRename ? "Rename" : "New Folder"}
            icon={isRename ? <Pencil /> : <FolderPlus />}
            tone={isRename ? "green" : "amber"}
            description={
                isRename
                    ? item.name
                    : "Create a folder in " + destinationName + "."
            }
            onClose={close}
        >
            <form
                onSubmit={(event) => {
                    event.preventDefault();
                    void run(async () => {
                        if (isRename) {
                            await api.rename(itemPath(item), name + extension);
                            onNotice("Name updated.");
                        } else {
                            await api.folder(destination, name);
                            onNotice("Folder created.");
                        }
                        onChanged();
                    });
                }}
            >
                <label htmlFor="item-name">
                    {isRename ? "Name" : "Folder Name"}
                </label>
                <div className="item-name-field">
                    <input
                        id="item-name"
                        required
                        maxLength={255 - extension.length}
                        value={name}
                        onFocus={(event) => {
                            if (!isRename || renameFocused.current) return;
                            renameFocused.current = true;
                            event.currentTarget.select();
                        }}
                        aria-describedby={
                            extension ? "item-name-hint" : undefined
                        }
                        onChange={(event) => setName(event.target.value)}
                    />
                    {extension && (
                        <span className="rename-extension" aria-hidden="true">
                            {extension}
                        </span>
                    )}
                </div>
                {extension && (
                    <p id="item-name-hint" className="muted">
                        The {extension} extension will stay the same.
                    </p>
                )}
                <ErrorNotice message={error} />
                <div className="dialog-actions">
                    <button
                        className="secondary-button"
                        type="button"
                        disabled={busy}
                        onClick={onClose}
                    >
                        Cancel
                    </button>
                    <button className="primary-button" disabled={busy}>
                        {busy ? <Spinner /> : null}
                        {isRename ? "Save Name" : "Create Folder"}
                    </button>
                </div>
            </form>
        </Modal>
    );
}

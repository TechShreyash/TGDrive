import { useEffect, useRef } from "react";
import { FolderPlus, FolderUp, Globe, Magnet, Upload } from "lucide-react";

export interface NewItemMenuProps {
    open: boolean;
    onClose: () => void;
    onPickFiles: () => void;
    onPickFolder: () => void;
    onNewFolder: () => void;
    onUploadUrl: () => void;
    onImportTorrent: () => void;
}

export default function NewItemMenu({
    open,
    onClose,
    onPickFiles,
    onPickFolder,
    onNewFolder,
    onUploadUrl,
    onImportTorrent,
}: NewItemMenuProps) {
    const menuRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        if (!open) return;
        const menu = menuRef.current;
        const buttons = () =>
            Array.from(
                menu?.querySelectorAll<HTMLButtonElement>(
                    "button:not(:disabled)",
                ) || [],
            );
        buttons()[0]?.focus();
        const keydown = (event: KeyboardEvent) => {
            if (event.key === "Escape") {
                event.preventDefault();
                event.stopPropagation();
                onClose();
                return;
            }
            if (!menu?.contains(event.target as Node)) return;
            if (event.key === "Tab") {
                onClose();
                return;
            }
            const actions = buttons();
            const current = actions.indexOf(
                document.activeElement as HTMLButtonElement,
            );
            let next = current;
            if (event.key === "ArrowDown")
                next = (current + 1) % actions.length;
            else if (event.key === "ArrowUp")
                next = (current + actions.length - 1) % actions.length;
            else if (event.key === "Home") next = 0;
            else if (event.key === "End") next = actions.length - 1;
            else return;
            event.preventDefault();
            actions[next]?.focus();
        };
        document.addEventListener("keydown", keydown, true);
        return () => document.removeEventListener("keydown", keydown, true);
    }, [open, onClose]);

    if (!open) return null;

    return (
        <>
            <button
                className="menu-dismiss"
                aria-label="Close New Item Menu"
                tabIndex={-1}
                onClick={onClose}
            />
            <div
                id="new-menu"
                ref={menuRef}
                className="new-menu"
                role="group"
                aria-label="New Item Actions"
            >
                <button id="file-upload-action" onClick={onPickFiles}>
                    <Upload size={18} /> Upload Files
                </button>
                <button id="folder-upload-action" onClick={onPickFolder}>
                    <FolderUp size={18} /> Upload Folder
                </button>
                <button
                    onClick={() => {
                        onClose();
                        onNewFolder();
                    }}
                >
                    <FolderPlus size={18} /> New Folder
                </button>
                <button
                    onClick={() => {
                        onClose();
                        onUploadUrl();
                    }}
                >
                    <Globe size={18} /> Upload from URL
                </button>
                <button
                    onClick={() => {
                        onClose();
                        onImportTorrent();
                    }}
                >
                    <Magnet size={18} /> Import torrent
                </button>
            </div>
        </>
    );
}

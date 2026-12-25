import { useEffect, useRef, useState } from "react";
import { FolderPlus } from "lucide-react";
import { api, errorMessage, type CreatedFolder } from "./api";
import { itemPath } from "./types";
import { ErrorNotice, Spinner } from "./components";
import "./InlineNewFolder.css";

export function createdFolderCrumb(created: CreatedFolder): {
    path: string;
    name: string;
} {
    return {
        path: itemPath({ ...created, type: "folder" }),
        name: created.name,
    };
}

export function handleInlineNewFolderKeyDown(
    event: {
        key: string;
        preventDefault: () => void;
        stopPropagation: () => void;
    },
    onCancel: () => void,
    disabled = false,
): boolean {
    if (event.key !== "Escape") return false;
    // Prevent native <dialog> cancel so Escape only closes the inline form.
    event.preventDefault();
    event.stopPropagation();
    if (!disabled) onCancel();
    return true;
}

export async function createInlineFolder(
    parentPath: string,
    name: string,
    create: (path: string, name: string) => Promise<CreatedFolder> = api.folder,
): Promise<CreatedFolder> {
    if (!name.trim()) throw new Error("Folder name cannot be empty.");
    return create(parentPath, name);
}

export default function InlineNewFolder({
    parentPath,
    disabled = false,
    onCreated,
    onPendingChange,
}: {
    parentPath: string;
    disabled?: boolean;
    onCreated: (folder: CreatedFolder) => void;
    /** Reports a typed name that has not been created yet. */
    onPendingChange?: (pending: boolean) => void;
}) {
    const [open, setOpen] = useState(false);
    const [name, setName] = useState("");
    const [creating, setCreating] = useState(false);
    const [error, setError] = useState("");
    const trigger = useRef<HTMLButtonElement>(null);
    const input = useRef<HTMLInputElement>(null);
    const restoreFocus = useRef(false);
    const activeParent = useRef(parentPath);

    useEffect(() => {
        activeParent.current = parentPath;
        setOpen(false);
        setName("");
        setError("");
        setCreating(false);
        return () => {
            activeParent.current = "";
        };
    }, [parentPath]);

    useEffect(() => {
        if (open) {
            input.current?.focus();
        } else if (restoreFocus.current) {
            restoreFocus.current = false;
            trigger.current?.focus();
        }
    }, [open]);

    const pending = open && name.trim() !== "";
    useEffect(() => {
        if (!pending) return;
        onPendingChange?.(true);
        return () => onPendingChange?.(false);
    }, [pending, onPendingChange]);

    const cancel = () => {
        if (creating) return;
        restoreFocus.current = true;
        setOpen(false);
        setName("");
        setError("");
    };

    const submit = async () => {
        const target = parentPath;
        setCreating(true);
        setError("");
        try {
            const created = await createInlineFolder(target, name);
            if (activeParent.current !== target) return;
            setOpen(false);
            setName("");
            onCreated(created);
        } catch (cause) {
            if (activeParent.current === target) setError(errorMessage(cause));
        } finally {
            if (activeParent.current === target) setCreating(false);
        }
    };

    if (!open) {
        return (
            <div className="inline-new-folder">
                <button
                    ref={trigger}
                    type="button"
                    className="text-button inline-new-folder-trigger"
                    disabled={disabled}
                    onClick={() => {
                        setError("");
                        setOpen(true);
                    }}
                >
                    <FolderPlus size={16} aria-hidden="true" />
                    <span>New Folder</span>
                </button>
            </div>
        );
    }

    return (
        <div className="inline-new-folder">
            <form
                className="inline-new-folder-form"
                onSubmit={(event) => {
                    event.preventDefault();
                    void submit();
                }}
                onKeyDown={(event) =>
                    handleInlineNewFolderKeyDown(event, cancel, creating)
                }
            >
                <div className="inline-new-folder-row">
                    <input
                        ref={input}
                        type="text"
                        aria-label="New folder name"
                        placeholder="Folder name"
                        required
                        maxLength={255}
                        value={name}
                        disabled={creating}
                        onChange={(event) => setName(event.target.value)}
                    />
                    <button
                        type="submit"
                        className="primary-button"
                        disabled={creating}
                    >
                        {creating ? <Spinner /> : null}
                        Create
                    </button>
                    <button
                        type="button"
                        className="secondary-button"
                        disabled={creating}
                        onClick={cancel}
                    >
                        Cancel
                    </button>
                </div>
                <ErrorNotice message={error} />
            </form>
        </div>
    );
}

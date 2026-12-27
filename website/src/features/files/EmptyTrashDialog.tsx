import { useEffect, useState } from "react";
import { Trash2 } from "lucide-react";
import { api, ApiError, errorMessage } from "../../shared/api";
import type { DriveItem } from "../../shared/types";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";

const ATTEMPTS = 3;

/** Every item in Trash, whatever the page behind the dialog is filtered to. */
export async function loadTrash(signal: AbortSignal): Promise<DriveItem[]> {
    for (let attempt = 1; ; attempt++) {
        try {
            const items: DriveItem[] = [];
            let cursor: string | undefined;
            do {
                const page = await api.markedPage(
                    "trash",
                    { q: "", sort: "name", order: "asc", cursor, limit: 500 },
                    signal,
                );
                items.push(...page.items);
                cursor = page.next_cursor ?? undefined;
            } while (cursor);
            return items;
        } catch (cause) {
            // Trash changed between two pages: count it again from the start.
            const changed =
                cause instanceof ApiError &&
                cause.code === "MARKED_CURSOR_STALE";
            if (!changed || attempt === ATTEMPTS) throw cause;
        }
    }
}

export default function EmptyTrashDialog({
    onClose,
    onDelete,
}: {
    onClose: () => void;
    /** Receives exactly the items that were counted. */
    onDelete: (items: DriveItem[]) => void;
}) {
    const [items, setItems] = useState<DriveItem[] | null>(null);
    const [error, setError] = useState("");
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        const controller = new AbortController();
        setError("");
        loadTrash(controller.signal).then(setItems, (cause: unknown) => {
            if (!controller.signal.aborted) setError(errorMessage(cause));
        });
        return () => controller.abort();
    }, [attempt]);
    const count = items
        ? items.length.toLocaleString() +
          (items.length === 1 ? " Item" : " Items")
        : "";
    return (
        <Modal
            title="Empty Trash?"
            icon={<Trash2 />}
            tone="red"
            initialFocus=".empty-trash-cancel"
            onClose={onClose}
        >
            {items?.length ? (
                <>
                    <p>
                        This permanently deletes{" "}
                        <strong>
                            {items.length === 1
                                ? "the only item"
                                : `all ${items.length.toLocaleString()} items`}
                        </strong>{" "}
                        in Trash, with everything inside deleted folders, from
                        TGDrive’s database. The original files will remain in
                        Telegram.
                    </p>
                    <p className="muted">
                        You cannot restore them. Items you trash from now on are
                        not included.
                    </p>
                </>
            ) : items ? (
                <p role="status">Trash is already empty.</p>
            ) : (
                !error && (
                    <p role="status">
                        <Spinner /> Counting the items in Trash…
                    </p>
                )
            )}
            <ErrorNotice message={error} />
            <div className="dialog-actions">
                <button
                    type="button"
                    className="secondary-button empty-trash-cancel"
                    onClick={onClose}
                >
                    {items?.length === 0 ? "Close" : "Keep in Trash"}
                </button>
                {error ? (
                    <button
                        type="button"
                        className="primary-button"
                        onClick={() => setAttempt((value) => value + 1)}
                    >
                        Try Again
                    </button>
                ) : (
                    items?.length !== 0 && (
                        <button
                            type="button"
                            className="danger-button"
                            disabled={!items}
                            onClick={() => items && onDelete(items)}
                        >
                            {items
                                ? "Delete " + count + " Permanently"
                                : "Delete Permanently"}
                        </button>
                    )
                )}
            </div>
        </Modal>
    );
}

import { useCallback, useEffect, useState } from "react";
import { Copy } from "lucide-react";
import { api, errorMessage, request } from "../../shared/api";
import { copyText } from "../../shared/clipboard";
import { ErrorNotice, FileIcon, Modal, Spinner } from "../../shared/components";
import {
    formatTimestamp,
    itemPath,
    type DriveItem,
    type Share,
} from "../../shared/types";
import { downloadUrl } from "../shares/SharesView";
import {
    activeDownloadLink,
    expiryTime,
    laterExpiries,
    passwordLinkCovers,
    suggestedExpiry,
    timeLeft,
} from "./downloadLinks";
import LinkExpiryField, {
    expiryFields,
    type LinkExpiry,
} from "./LinkExpiryField";
import { useDialogAction } from "./useDialogAction";

export default function DownloadLinkDialog({
    item,
    onClose,
    onChanged,
    onNotice,
}: {
    item: DriveItem;
    onClose: () => void;
    onChanged: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const { busy, error, close, run } = useDialogAction(onClose);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState("");
    const [link, setLink] = useState<Share>();
    const [url, setUrl] = useState("");
    const [passwordCovers, setPasswordCovers] = useState(false);
    // With no active link there is only one thing to do: make a new one.
    const [task, setTask] = useState<"copy" | "extend" | "create">("create");
    const [expiry, setExpiry] = useState<LinkExpiry>({
        choice: "1",
        custom: "",
    });

    const load = useCallback(
        async (signal?: AbortSignal) => {
            setLoading(true);
            setLoadError("");
            try {
                const { shares } = await api.shares(signal);
                if (signal?.aborted) return;
                const active = activeDownloadLink(shares, item);
                setLink(active);
                setTask(active ? "copy" : "create");
                setPasswordCovers(passwordLinkCovers(shares, item));
            } catch (cause) {
                if (signal?.aborted) return;
                setLoadError(errorMessage(cause));
            }
            setLoading(false);
        },
        [item],
    );
    useEffect(() => {
        const controller = new AbortController();
        void load(controller.signal);
        return () => controller.abort();
        // oxlint-disable-next-line react-hooks/exhaustive-deps -- load once per file; a refreshed row must not reset the dialog
    }, [item.id]);

    const copy = (getAddress: () => string | Promise<string>) =>
        run(async () => {
            if (!(await copyText(getAddress())))
                throw new Error(
                    "Could not copy automatically. Select and copy the download link above.",
                );
            onNotice("Download link copied.");
        });

    const copyActive = async (active: Share) => {
        const { auth } = await api.shareLink(active.path, active.id);
        const address = downloadUrl(auth, item.id);
        setUrl(address);
        return address;
    };

    const create = async () => {
        const { expires_in_days, expires_at } = expiryFields(expiry);
        const created = await api.createDownloadLink(
            itemPath(item),
            expires_in_days,
            expires_at,
        );
        const address = downloadUrl(
            new URL(created.url).searchParams.get("auth") || "",
            item.id,
        );
        setUrl(address);
        setLink({
            id: created.id,
            kind: "download",
            path: itemPath(item),
            copyable: true,
            created_at: new Date().toISOString(),
            expires_at: created.expires_at,
        });
        setTask("copy");
        onChanged();
        return address;
    };

    const extend = async (active: Share) => {
        const { expires_in_days, expires_at } = expiryFields(expiry);
        const later =
            expires_at ??
            (expires_in_days === null
                ? null
                : new Date(
                      Date.now() + expires_in_days * 86_400_000,
                  ).toISOString());
        if (expiryTime(later) <= expiryTime(active.expires_at))
            throw new Error("Choose a time after the current expiry.");
        await request(
            "/api/v1/shares",
            { share_id: active.id, expires_at: later },
            { method: "PATCH" },
        );
        setLink({ ...active, expires_at: later });
        setTask("copy");
        onNotice("Download link extended.");
        onChanged();
    };

    const choose = (
        next: "extend" | "create",
        choice: LinkExpiry["choice"],
    ) => {
        setExpiry({ choice, custom: "" });
        setTask(next);
    };
    return (
        <Modal title="Copy Download Link" onClose={close}>
            <div className="share-target">
                <FileIcon name={item.name} folder={false} />
                <div>
                    <strong>{item.name}</strong>
                    <p>
                        Anyone with this link can download the file without
                        logging in.
                    </p>
                </div>
            </div>
            {passwordCovers && (
                <p className="download-link-password">
                    A password-protected Share Link also covers this file. The
                    Download Link does not ask for that password.
                </p>
            )}
            {loading ? (
                <p className="muted" role="status">
                    <Spinner /> Checking for an active link…
                </p>
            ) : loadError ? (
                <>
                    <ErrorNotice message={loadError} />
                    <div className="dialog-actions">
                        <button className="secondary-button" onClick={close}>
                            Cancel
                        </button>
                        <button
                            className="primary-button"
                            onClick={() => void load()}
                        >
                            Try Again
                        </button>
                    </div>
                </>
            ) : link && task === "copy" ? (
                <>
                    <p className="download-link-expiry">
                        <strong>
                            {link.expires_at
                                ? timeLeft(link.expires_at)
                                : "No expiry"}
                        </strong>
                        <span className="muted">
                            {link.expires_at
                                ? "Expires " + formatTimestamp(link.expires_at)
                                : "This link works until you revoke it."}
                        </span>
                    </p>
                    {url && (
                        <label>
                            Download link
                            <input
                                readOnly
                                value={url}
                                onFocus={(event) => event.target.select()}
                            />
                        </label>
                    )}
                    <p className="muted">
                        Rename or revoke this link in Shared Links.
                    </p>
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <button
                            className="secondary-button"
                            disabled={busy}
                            onClick={() => choose("create", "1")}
                        >
                            New Link
                        </button>
                        {link.expires_at && (
                            <button
                                className="secondary-button"
                                disabled={busy}
                                onClick={() =>
                                    choose(
                                        "extend",
                                        suggestedExpiry(link.expires_at!),
                                    )
                                }
                            >
                                Extend
                            </button>
                        )}
                        <button
                            className="primary-button"
                            autoFocus
                            disabled={busy}
                            onClick={() =>
                                void copy(() => url || copyActive(link))
                            }
                        >
                            {busy ? <Spinner /> : <Copy size={16} />} Copy Link
                        </button>
                    </div>
                </>
            ) : (
                <form
                    onSubmit={(event) => {
                        event.preventDefault();
                        if (link && task === "extend")
                            void run(() => extend(link));
                        else void copy(create);
                    }}
                >
                    {link && (
                        <p className="muted">
                            {task === "extend"
                                ? "The address stays the same."
                                : "The current link keeps working."}
                        </p>
                    )}
                    <LinkExpiryField
                        value={expiry}
                        onChange={setExpiry}
                        available={
                            task === "extend" && link?.expires_at
                                ? laterExpiries(link.expires_at)
                                : undefined
                        }
                        legend={
                            task === "extend"
                                ? "New expiry, from now"
                                : "Link expiry"
                        }
                        autoFocus={!!link}
                    />
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <button
                            className="secondary-button"
                            type="button"
                            disabled={busy}
                            onClick={() => (link ? setTask("copy") : close())}
                        >
                            {link ? "Back" : "Cancel"}
                        </button>
                        <button className="primary-button" disabled={busy}>
                            {busy ? <Spinner /> : null}
                            {task === "extend"
                                ? "Extend Link"
                                : "Create and Copy Link"}
                        </button>
                    </div>
                </form>
            )}
        </Modal>
    );
}

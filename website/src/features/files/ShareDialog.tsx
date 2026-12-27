import { useState } from "react";
import { PasswordInput } from "@mantine/core";
import { Code, Copy, Link } from "lucide-react";
import { api } from "../../shared/api";
import {
    dateTimeInputToISO,
    formatTimestamp,
    itemPath,
    type DriveItem,
} from "../../shared/types";
import { ErrorNotice, FileIcon, Modal, Spinner } from "../../shared/components";
import { useTimezone } from "../../shared/useTimezone";
import { embedUrl } from "../shares/embedLinks";
import { shareUrl } from "../shares/shareLinks";
import { useDialogAction } from "./useDialogAction";

export default function ShareDialog({
    item,
    onClose,
    onShared,
    onNotice,
}: {
    item: DriveItem;
    onClose: () => void;
    /** Reports a new link while the dialog stays open to show it. */
    onShared: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const [expires, setExpires] = useState("7");
    const [shareLabel, setShareLabel] = useState("");
    const [sharePassword, setSharePassword] = useState("");
    const [customExpiry, setCustomExpiry] = useState("");
    const [link, setLink] = useState("");
    const [expiry, setExpiry] = useState<string | null>(null);
    const { busy, error, close, run } = useDialogAction(onClose);
    const { timezone, ready: timezoneReady } = useTimezone();
    const isSharedFolder = item.type === "folder";

    const copyLink = (url: string, embed = false) =>
        void run(async () => {
            if (!navigator.clipboard)
                throw new Error(
                    embed
                        ? "Clipboard access is unavailable. Select and copy the embed link above."
                        : "Clipboard access is unavailable. Select and copy the link above.",
                );
            await navigator.clipboard.writeText(url);
            onNotice(embed ? "Embed Link copied." : "Share Link copied.");
        });

    return (
        <Modal title={link ? "Share link ready" : "Share link"} onClose={close}>
            <div className="share-target">
                <FileIcon name={item.name} folder={isSharedFolder} />
                <div>
                    <strong>{item.name}</strong>
                    <p>
                        {isSharedFolder
                            ? "Recipients can view and download current and future files in this folder."
                            : "Recipients can view and download this file."}
                    </p>
                </div>
            </div>
            {!link ? (
                <form
                    onSubmit={(event) => {
                        event.preventDefault();
                        void run(async () => {
                            const result = await api.share(
                                itemPath(item),
                                expires === "never" || expires === "custom"
                                    ? null
                                    : Number(expires),
                                shareLabel,
                                expires === "custom"
                                    ? dateTimeInputToISO(customExpiry)
                                    : undefined,
                                sharePassword || undefined,
                            );
                            onShared();
                            setLink(
                                shareUrl(
                                    result.auth,
                                    item.id,
                                    item.type === "folder",
                                ),
                            );
                            setExpiry(result.expires_at);
                            setSharePassword("");
                        });
                    }}
                >
                    <label htmlFor="share-label">Link label (optional)</label>
                    <input
                        id="share-label"
                        maxLength={80}
                        value={shareLabel}
                        placeholder="For example, Alex or project review"
                        onChange={(event) => setShareLabel(event.target.value)}
                    />
                    <PasswordInput
                        label="Share password (optional)"
                        value={sharePassword}
                        maxLength={255}
                        autoComplete="new-password"
                        onChange={(event) =>
                            setSharePassword(event.currentTarget.value)
                        }
                    />
                    <fieldset className="share-expiry-options">
                        <legend>Link expiry</legend>
                        <div>
                            {(
                                [
                                    ["1", "1 day"],
                                    ["7", "7 days"],
                                    ["30", "30 days"],
                                    ["never", "Never"],
                                    ["custom", "Custom"],
                                ] as const
                            ).map(([value, label]) => (
                                <button
                                    type="button"
                                    key={value}
                                    aria-pressed={expires === value}
                                    onClick={() => setExpires(value)}
                                >
                                    {label}
                                </button>
                            ))}
                        </div>
                    </fieldset>
                    {expires === "custom" && (
                        <>
                            <label htmlFor="share-custom-expiry">
                                Expiry date and time ({timezone})
                            </label>
                            <input
                                id="share-custom-expiry"
                                type="datetime-local"
                                required
                                value={customExpiry}
                                disabled={!timezoneReady}
                                aria-describedby={
                                    timezoneReady
                                        ? undefined
                                        : "share-expiry-wait"
                                }
                                onChange={(event) =>
                                    setCustomExpiry(event.target.value)
                                }
                            />
                            {!timezoneReady && (
                                <p id="share-expiry-wait" className="muted">
                                    Waiting for the drive’s timezone…
                                </p>
                            )}
                        </>
                    )}
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <button
                            className="secondary-button"
                            type="button"
                            disabled={busy}
                            onClick={close}
                        >
                            Cancel
                        </button>
                        <button
                            className="primary-button"
                            disabled={
                                busy || (expires === "custom" && !timezoneReady)
                            }
                        >
                            {busy ? <Spinner /> : <Link size={16} />} Create
                            Share Link
                        </button>
                    </div>
                </form>
            ) : (
                <>
                    <div className="share-result">
                        <label htmlFor="share-link">Share Link</label>
                        <div className="share-result-control">
                            <input
                                id="share-link"
                                value={link}
                                readOnly
                                autoFocus
                                onFocus={(event) => event.target.select()}
                            />
                            <button
                                className="primary-button"
                                onClick={() => copyLink(link)}
                            >
                                <Copy size={16} aria-hidden="true" /> Copy Link
                            </button>
                        </div>
                    </div>
                    {isSharedFolder && (
                        <div className="share-result">
                            <label htmlFor="embed-link">Embed Link</label>
                            <div className="share-result-control">
                                <input
                                    id="embed-link"
                                    value={embedUrl(link)}
                                    readOnly
                                    onFocus={(event) => event.target.select()}
                                />
                                <button
                                    className="secondary-button"
                                    onClick={() =>
                                        copyLink(embedUrl(link), true)
                                    }
                                >
                                    <Code size={16} aria-hidden="true" /> Copy
                                    Embed Link
                                </button>
                            </div>
                            <p className="muted">
                                Use this link as an iframe source. It shares the
                                same access and expiry as the share link.
                            </p>
                        </div>
                    )}
                    {!isSharedFolder && (
                        <p className="muted share-result-hint">
                            This link also works as an iframe source.
                        </p>
                    )}
                    <p className="muted share-result-expiry">
                        {expiry
                            ? "Expires " + formatTimestamp(expiry) + "."
                            : "This link does not expire."}{" "}
                        Revoke access from Shared Links.
                    </p>
                    <ErrorNotice message={error} />
                    <div className="dialog-actions">
                        <button
                            className="secondary-button"
                            disabled={busy}
                            onClick={close}
                        >
                            Done
                        </button>
                    </div>
                </>
            )}
        </Modal>
    );
}

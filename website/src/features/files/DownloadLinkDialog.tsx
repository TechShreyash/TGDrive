import { useRef, useState } from "react";
import { HardDriveDownload, Link } from "lucide-react";
import { errorMessage, request } from "../../shared/api";
import { formatTimestamp, itemPath, type DriveItem } from "../../shared/types";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { performanceApi } from "../performance/performanceApi";

export default function DownloadLinkDialog({
    type,
    item,
    onClose,
    onChanged,
    onNotice,
}: {
    type: "download-link" | "prepare";
    item: DriveItem;
    onClose: () => void;
    onChanged: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const [busy, setBusy] = useState(false);
    const running = useRef(false);
    const [error, setError] = useState("");
    const [link, setLink] = useState("");
    const [expiry, setExpiry] = useState<string | null>(null);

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

    const isPrepare = type === "prepare";

    return (
        <Modal
            title={isPrepare ? "Preload file" : "Copy Download Link"}
            icon={isPrepare ? <HardDriveDownload /> : <Link />}
            tone="blue"
            description={item.name}
            onClose={close}
        >
            <p>
                {isPrepare
                    ? "Cache the whole file on the server for faster later streaming and downloads. This uses the shared cache budget and runs behind active streams and downloads. Cached bytes may be removed when space is needed."
                    : "Anyone with this link can download the file without logging in. An active link is reused, or a new one-day link is created. Revoke it in Shared Links."}
            </p>
            {isPrepare && (
                <>
                    <p>
                        Opening or streaming fetches requested chunks with
                        adaptive, bounded read-ahead. Automatic preloading can
                        warm additional upcoming playback chunks. Downloads
                        fetch their requested ranges. Use this action to preload
                        the entire file in advance. Your device still needs an
                        internet connection to access the server copy.
                    </p>
                    <p>
                        View progress and manage cached files in{" "}
                        <a className="inline-link" href="/?view=preloads">
                            Preloads
                        </a>
                        .
                    </p>
                </>
            )}
            {link && (
                <label>
                    Download link
                    <input
                        readOnly
                        value={link}
                        onFocus={(e) => e.currentTarget.select()}
                    />
                </label>
            )}
            {link && (
                <p className="muted">
                    {expiry
                        ? "Expires " + formatTimestamp(expiry)
                        : "No expiry. Revoke access in Shared Links."}
                </p>
            )}
            <ErrorNotice message={error} />
            <div className="dialog-actions">
                <button
                    className="secondary-button"
                    onClick={close}
                    disabled={busy}
                >
                    Close
                </button>
                <button
                    className="primary-button"
                    disabled={busy}
                    onClick={() =>
                        void run(async () => {
                            if (isPrepare) {
                                const job = await performanceApi.prepare(
                                    itemPath(item),
                                );
                                onNotice(
                                    job.state === "ready"
                                        ? "File is already fully cached on the server. View it in Preloads."
                                        : job.state === "preparing"
                                          ? "File is preloading on the server. View progress in Preloads."
                                          : "Preload queued. View progress in Preloads.",
                                );
                                onClose();
                            } else {
                                let downloadLink = link;
                                if (!downloadLink) {
                                    const result = await request<{
                                        url: string;
                                        expires_at: string | null;
                                    }>("/api/v1/download-links", {
                                        path: itemPath(item),
                                    });
                                    downloadLink = result.url;
                                    setLink(downloadLink);
                                    setExpiry(result.expires_at);
                                    onChanged();
                                }
                                try {
                                    await navigator.clipboard.writeText(
                                        downloadLink,
                                    );
                                } catch {
                                    throw new Error(
                                        "Could not copy automatically. Select and copy the download link above.",
                                    );
                                }
                                onNotice("Download link copied.");
                            }
                        })
                    }
                >
                    {busy ? <Spinner /> : null}
                    {isPrepare
                        ? "Preload file"
                        : link
                          ? "Copy Link"
                          : "Create or Copy Link"}
                </button>
            </div>
        </Modal>
    );
}

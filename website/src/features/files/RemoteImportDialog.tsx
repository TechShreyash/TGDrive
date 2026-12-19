import { useRef, useState } from "react";
import { Globe, Link, Magnet } from "lucide-react";
import { errorMessage } from "../../shared/api";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import { transfers } from "../transfers/transfers";

export default function RemoteImportDialog({
    type,
    destination,
    destinationName,
    onClose,
    onNotice,
}: {
    type: "url" | "torrent";
    destination: string;
    destinationName: string;
    onClose: () => void;
    onNotice: (message: string, error?: boolean) => void;
}) {
    const isTorrent = type === "torrent";
    const [url, setUrl] = useState("");
    const [compat, setCompat] = useState(false);
    const [requestId, setRequestId] = useState(() =>
        crypto.randomUUID().replaceAll("-", "_"),
    );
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
            title={isTorrent ? "Import torrent" : "Upload from URL"}
            icon={isTorrent ? <Magnet /> : <Globe />}
            tone={isTorrent ? "violet" : "blue"}
            description={
                isTorrent
                    ? "Paste a magnet link or a public .torrent URL. You can choose files after TGDrive reads the torrent."
                    : "Import a direct HTTP or HTTPS file link. The server downloads it and uploads the original bytes to Telegram."
            }
            onClose={close}
        >
            <form
                noValidate
                onSubmit={(event) => {
                    event.preventDefault();
                    void run(async () => {
                        if (isTorrent) {
                            transfers.startTorrent(url, destination, requestId);
                            onNotice(
                                "Starting torrent import. Follow progress in Transfers.",
                            );
                        } else {
                            transfers.startRemote(
                                url,
                                destination,
                                compat,
                                requestId,
                            );
                            onNotice(
                                "Starting URL import. Follow progress in Transfers.",
                            );
                        }
                        onClose();
                    });
                }}
            >
                <p className="import-destination">
                    Save to <strong>{destinationName}</strong>
                </p>
                <label htmlFor="remote-url">
                    {isTorrent
                        ? "Magnet link or torrent URL"
                        : "Direct File URL"}
                </label>
                <div className="input-with-icon">
                    {isTorrent ? (
                        <Magnet size={18} aria-hidden="true" />
                    ) : (
                        <Link size={18} aria-hidden="true" />
                    )}
                    <input
                        id="remote-url"
                        type={isTorrent ? "text" : "url"}
                        required
                        autoComplete="off"
                        spellCheck={false}
                        aria-describedby={
                            isTorrent ? "torrent-import-hint" : undefined
                        }
                        placeholder={
                            isTorrent
                                ? "magnet:?xt=urn:btih:…"
                                : "https://example.com/file.zip"
                        }
                        value={url}
                        onChange={(event) => {
                            setUrl(event.target.value);
                            setRequestId(
                                crypto.randomUUID().replaceAll("-", "_"),
                            );
                        }}
                    />
                </div>
                {isTorrent ? (
                    <p id="torrent-import-hint" className="muted">
                        You can close this tab after the import starts. TGDrive
                        must stay running.
                    </p>
                ) : (
                    <label className="check-field option-row">
                        <input
                            type="checkbox"
                            className="switch"
                            checked={compat}
                            onChange={(event) =>
                                setCompat(event.target.checked)
                            }
                        />
                        <span>
                            Compatibility Mode
                            <small>
                                Use one connection. Unsupported sources fall
                                back automatically.
                            </small>
                        </span>
                    </label>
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
                        Start Import
                    </button>
                </div>
            </form>
        </Modal>
    );
}

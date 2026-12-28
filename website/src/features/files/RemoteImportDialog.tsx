import { useState, type KeyboardEvent } from "react";
import { Globe, Link, Magnet } from "lucide-react";
import { ErrorNotice, Modal, Spinner } from "../../shared/components";
import {
    importSubmissions,
    readImportLinks,
    type RefusedLink,
} from "../transfers/importLinks";
import { transfers } from "../transfers/transfers";
import { ImportLinksField } from "./ImportLinksField";
import { useDialogAction } from "./useDialogAction";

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
    const kind = isTorrent ? "torrent" : "remote";
    const [text, setText] = useState("");
    const [filename, setFilename] = useState("");
    const [compat, setCompat] = useState(false);
    const [refused, setRefused] = useState<RefusedLink[]>([]);
    const { busy, error, close, run } = useDialogAction(onClose);
    const links = readImportLinks(text);
    const several = links.length > 1;
    const options = { kind, destination, singleThreaded: compat } as const;

    const startOne = (url: string) => {
        const name = isTorrent ? "" : filename.trim();
        transfers.startRemote(
            url,
            destination,
            compat,
            importSubmissions.take(url, options, name),
            kind,
            name || undefined,
        );
        onNotice(
            `Starting ${isTorrent ? "torrent" : "URL"} import. Follow progress in Transfers.`,
        );
        onClose();
    };

    const startSeveral = async () => {
        const left = await importSubmissions.start(links, options, (...args) =>
            transfers.startLinks(...args),
        );
        const started = links.length - left.length;
        if (started)
            onNotice(
                `Starting ${started} import${started === 1 ? "" : "s"}. Follow progress in Transfers.`,
            );
        if (!left.length) return onClose();
        setRefused(left);
        setText(left.map(({ url }) => url).join("\n"));
    };

    const submit = () =>
        run(() => {
            setRefused([]);
            return several
                ? startSeveral()
                : Promise.resolve().then(() => startOne(links[0] ?? ""));
        });

    /** One link starts with Enter. In a list, Enter adds the next line. */
    const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
        if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
        if (event.shiftKey || (several && !event.ctrlKey && !event.metaKey))
            return;
        event.preventDefault();
        void submit();
    };

    return (
        <Modal
            title={isTorrent ? "Import torrent" : "Upload from URL"}
            icon={isTorrent ? <Magnet /> : <Globe />}
            tone={isTorrent ? "violet" : "blue"}
            description={
                isTorrent
                    ? "Paste magnet links or public .torrent URLs. You can choose files after TGDrive reads the torrent."
                    : "Import direct HTTP or HTTPS file links. The server downloads each file and uploads the original bytes to Telegram."
            }
            onClose={close}
        >
            <form
                noValidate
                onSubmit={(event) => {
                    event.preventDefault();
                    void submit();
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
                <ImportLinksField
                    icon={isTorrent ? Magnet : Link}
                    placeholder={
                        isTorrent
                            ? "magnet:?xt=urn:btih:…"
                            : "https://example.com/file.zip"
                    }
                    hintId={
                        isTorrent ? "torrent-import-hint" : "url-import-hint"
                    }
                    text={text}
                    count={links.length}
                    refused={refused}
                    disabled={busy}
                    onChange={(value) => {
                        setText(value);
                        setRefused([]);
                    }}
                    onKeyDown={onKeyDown}
                />
                {isTorrent ? (
                    <p className="muted">
                        You can close this tab after the import starts. TGDrive
                        must stay running.
                    </p>
                ) : (
                    <>
                        <label htmlFor="remote-filename">
                            File name (optional)
                        </label>
                        <input
                            id="remote-filename"
                            type="text"
                            autoComplete="off"
                            spellCheck={false}
                            maxLength={200}
                            disabled={several || busy}
                            placeholder={
                                several
                                    ? "Only for a single link"
                                    : "Keep the original name"
                            }
                            value={several ? "" : filename}
                            onChange={(event) =>
                                setFilename(event.target.value)
                            }
                        />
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
                    </>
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
                        {several
                            ? `Start ${links.length} Imports`
                            : "Start Import"}
                    </button>
                </div>
            </form>
        </Modal>
    );
}

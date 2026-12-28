import { useEffect, useRef, useState } from "react";
import { ArrowLeft, Download } from "lucide-react";
import { ApiError } from "../../../shared/api";
import { ErrorNotice, Spinner } from "../../../shared/components";
import { cannotDisplay, previewFailure } from "../previewFailure";
import {
    entryUrl,
    readEntry,
    type EntryContent,
    type EntryView,
} from "./archiveEntry";

/** One file out of an archive, shown in place of the list. */
export default function ArchiveEntryView({
    path,
    auth,
    label,
    entry,
    view,
    onBack,
    onAccessLost,
    onReceiving,
}: {
    path: string;
    auth: string;
    /** What the archive is called: ZIP, TAR, 7z or RAR. */
    label: string;
    /** The full name inside the archive. */
    entry: string;
    view: EntryView;
    onBack: () => void;
    /** The preview dialog explains that the archive itself is out of reach. */
    onAccessLost: (error: unknown) => void;
    onReceiving?: (receiving: boolean) => void;
}) {
    const [content, setContent] = useState<EntryContent | null>(null);
    const [image, setImage] = useState("");
    const [error, setError] = useState<unknown>(null);
    const [attempt, setAttempt] = useState(0);
    const heading = useRef<HTMLHeadingElement>(null);
    const name = entry.slice(entry.lastIndexOf("/") + 1);
    useEffect(() => heading.current?.focus({ preventScroll: true }), []);
    useEffect(() => {
        const controller = new AbortController();
        let url = "";
        setContent(null);
        setImage("");
        setError(null);
        readEntry({ path, entry, auth, view }, controller.signal)
            .then((result) => {
                if (controller.signal.aborted) return;
                if (result.view === "image") {
                    url = URL.createObjectURL(result.image);
                    setImage(url);
                }
                setContent(result);
            })
            .catch((failure: unknown) => {
                if (controller.signal.aborted) return;
                const { kind } = previewFailure(failure, auth);
                if (kind === "password" || kind === "unavailable")
                    onAccessLost(failure);
                else setError(failure);
            });
        return () => {
            controller.abort();
            if (url) URL.revokeObjectURL(url);
        };
    }, [path, entry, auth, view, attempt, onAccessLost]);
    const receiving = !content && !error;
    useEffect(() => {
        onReceiving?.(receiving);
        return () => onReceiving?.(false);
    }, [onReceiving, receiving]);
    const failure = error === null ? null : previewFailure(error, auth);
    return (
        <section className="archive-preview" aria-label={"File in " + label}>
            <div className="archive-entry-bar">
                <button className="secondary-button" onClick={onBack}>
                    <ArrowLeft size={16} aria-hidden="true" /> Back to {label}
                </button>
                <a
                    className="secondary-button"
                    href={entryUrl(path, entry, auth)}
                    download
                >
                    <Download size={16} aria-hidden="true" /> Download file
                </a>
            </div>
            <h3 ref={heading} tabIndex={-1}>
                {name}
            </h3>
            {receiving && (
                <div className="archive-entry-loading" role="status">
                    <Spinner /> Opening file…
                </div>
            )}
            {failure && (
                <>
                    <ErrorNotice
                        message={
                            // The reason is about the archive, so anyone may see it.
                            failure.kind === "unsupported" &&
                            error instanceof ApiError
                                ? error.message
                                : failure.message
                        }
                    />
                    {failure.kind === "retry" && (
                        <button
                            className="secondary-button"
                            onClick={() => setAttempt((value) => value + 1)}
                        >
                            Try again
                        </button>
                    )}
                </>
            )}
            {content?.view === "text" && !content.text && (
                <p className="muted">This file is empty.</p>
            )}
            {content?.view === "text" && content.text && (
                <>
                    {content.cut && (
                        <p className="muted">
                            Showing the first 256 KB. Download the file to see
                            all of it.
                        </p>
                    )}
                    <pre
                        role="region"
                        tabIndex={0}
                        aria-label={"Contents of " + name}
                    >
                        {content.text}
                    </pre>
                </>
            )}
            {image && !failure && (
                <img
                    src={image}
                    alt={name}
                    onError={() =>
                        setError(
                            cannotDisplay(
                                "This browser cannot show this picture. Download the file to open it on your device.",
                            ),
                        )
                    }
                />
            )}
        </section>
    );
}

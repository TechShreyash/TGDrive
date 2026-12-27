import {
    fileRequestStatusUrl,
    readFileRequestStatus,
    watchFileRequestStatus,
    type FileRequestStatus,
} from "./fileRequestStatus";
import AdvancedVideo from "./video/AdvancedVideo";
import type { ReaderProgressMode } from "./ReaderProgress";
import { browserPlayerUrl, videoPosterUrl } from "./video/videoPoster";
import { videoStoryboardUrl } from "./video/videoStoryboard";
import "./Preview.css";
import "./Reader.css";
import {
    readBoundedResponse,
    PreviewLimitError,
    readSharedMediaError,
} from "./previewIO";
import { useCallback, useEffect, useRef, useState } from "react";
import {
    ArrowLeft,
    ChevronDown,
    ChevronUp,
    Download,
    Maximize,
    Minimize,
    PanelTopClose,
    PanelTopOpen,
    RefreshCw,
    X,
} from "lucide-react";
import {
    api,
    request,
    errorMessage,
    sessionExpiryHandler,
} from "../../shared/api";
import {
    itemPath,
    fileUrl,
    formatBytes,
    formatDate,
    mediaRequestId,
    type DriveItem,
    type PreviewDescriptor,
} from "../../shared/types";
import { ErrorNotice, FileIcon, Spinner } from "../../shared/components";
import SharedUnlock from "../shares/SharedUnlock";
import { publicMediaFailure, publicShareFailure } from "../shares/shareOutcome";
import { thumbnailUrl } from "../files/thumbnails";
import ErrorBoundary from "../../shared/ErrorBoundary";
import { lazyViewer } from "./lazyViewer";
import PreviewFeedback from "./PreviewFeedback";

const PdfPreview = lazyViewer(
    "Loading PDF viewer…",
    () => import("./pdf/PdfPreview"),
);
const ArchivePreview = lazyViewer(
    "Loading ZIP contents…",
    () => import("./archives/ArchivePreview"),
);
const MarkdownPreview = lazyViewer(
    "Loading Markdown viewer…",
    () => import("./MarkdownPreview"),
);
/** A smaller original arrives about as soon as its thumbnail would. */
const PLACEHOLDER_MIN_BYTES = 1024 ** 2;
/** The stored thumbnail as a CSS image, shown until a picture arrives. */
export function imagePlaceholder(
    item: DriveItem,
    auth: string,
): string | undefined {
    if ((item.size ?? 0) <= PLACEHOLDER_MIN_BYTES) return undefined;
    return `url(${JSON.stringify(thumbnailUrl(item, auth))})`;
}
/** Most files arrive sooner, and then nobody needs their status. */
const STATUS_DELAY_MS = 1000;

export function nativePreviewKind(
    name: string,
): "image" | "video" | "audio" | null {
    const extension = name.split(".").at(-1)?.toLowerCase() || "";
    if (
        [
            "png",
            "jpg",
            "jpeg",
            "gif",
            "webp",
            "avif",
            "bmp",
            "ico",
            "svg",
        ].includes(extension)
    )
        return "image";
    if (
        [
            "mp4",
            "mkv",
            "webm",
            "mov",
            "ogv",
            "m4v",
            "avi",
            "mpeg",
            "mpg",
            "3gp",
            "m2ts",
            "flv",
            "wmv",
            "asf",
            "vob",
        ].includes(extension)
    )
        return "video";
    if (
        ["mp3", "wav", "ogg", "flac", "m4a", "aac", "opus", "weba"].includes(
            extension,
        )
    )
        return "audio";
    return null;
}
export function displayText(text: string, language?: string): string {
    if (language?.toLowerCase() === "json") {
        try {
            const formatted = JSON.stringify(JSON.parse(text), null, 2);
            return formatted.length <= 524288 ? formatted : text;
        } catch {
            /* Keep incomplete/invalid JSON readable. */
        }
    }
    return text;
}
/* An optional diagnostic should only replace the viewer for an access failure. */
function isShareAccessFailure(error: unknown) {
    return publicMediaFailure(error).kind !== "retry";
}

/** Bound even an unexpectedly large proxy response; never interpret file text as markup. */
export async function loadPreview(
    path: string,
    auth: string,
    signal: AbortSignal,
): Promise<PreviewDescriptor> {
    const expireSession = sessionExpiryHandler();
    const params = new URLSearchParams({ path });
    if (auth) params.set("auth", auth);
    const response = await fetch("/api/v1/preview?" + params, {
        credentials: "same-origin",
        signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
        headers: { Accept: "application/json" },
    });
    if (!auth) expireSession(response.status);
    if (auth && !response.ok)
        throw await readSharedMediaError(response, signal);
    let content: string;
    try {
        content = new TextDecoder().decode(
            await readBoundedResponse(response, 2 * 1024 * 1024, signal),
        );
    } catch (error) {
        if (error instanceof PreviewLimitError)
            throw new Error(
                "This preview is too large to display. Download the original instead.",
            );
        throw error;
    }
    let data: PreviewDescriptor & { detail?: string };
    try {
        data = JSON.parse(content);
    } catch {
        throw new Error(
            "The server returned an unreadable preview. Try Again.",
        );
    }
    if (!response.ok) {
        throw new Error(
            typeof data?.detail === "string"
                ? data.detail
                : "This preview could not be loaded. Try Again.",
        );
    }
    if (
        !data ||
        typeof data !== "object" ||
        !["text", "pdf", "video", "archive", "unsupported"].includes(
            data.kind,
        ) ||
        (data.size !== undefined &&
            (!Number.isSafeInteger(data.size) || data.size < 0)) ||
        (data.reason !== undefined &&
            (typeof data.reason !== "string" || data.reason.length > 2000)) ||
        (data.language !== undefined && typeof data.language !== "string") ||
        (data.truncated !== undefined && typeof data.truncated !== "boolean") ||
        (data.url !== undefined && typeof data.url !== "string") ||
        (data.kind === "text" &&
            (typeof data.text !== "string" || data.text.length > 262144))
    )
        throw new Error(
            "The server returned an invalid preview. Download the original instead.",
        );
    return data;
}
function safePdfUrl(value?: string): string | undefined {
    if (!value) return;
    try {
        const url = new URL(value, window.location.origin);
        if (
            url.origin === window.location.origin &&
            url.pathname === "/file" &&
            url.searchParams.get("preview") === "1"
        )
            return url.pathname + url.search;
    } catch {
        /* An invalid descriptor cannot become an iframe navigation. */
    }
}
export function previewRetryDelay(status: FileRequestStatus, retries: number) {
    if (
        retries >= 2 ||
        status.code !== "TELEGRAM_QUEUE_FULL" ||
        status.phase !== "retry_wait"
    )
        return null;
    const seconds = status.retry_after ?? 1;
    if (!Number.isFinite(seconds) || seconds < 0 || seconds > 2147483)
        return null;
    return Math.max(1000, Math.ceil(seconds * 1000));
}
export default function Preview({
    item,
    auth,
    progressMode,
    inFrame = false,
    onClose,
}: {
    item: DriveItem;
    auth: string;
    progressMode?: ReaderProgressMode;
    inFrame?: boolean;
    onClose?: () => void;
}) {
    const nativeKind = nativePreviewKind(item.name);
    const path = itemPath(item);
    const viewer = useRef<HTMLDialogElement>(null);
    const fullscreenSurface = useRef<HTMLDivElement>(null);
    const [fullscreen, setFullscreen] = useState(false);
    const [toolbarCollapsed, setToolbarCollapsed] = useState(false);
    const [fullscreenError, setFullscreenError] = useState("");
    useEffect(() => {
        const surface = fullscreenSurface.current;
        let wasFullscreen = false;
        const update = () => {
            const fullscreenElement = document.fullscreenElement;
            const active = fullscreenElement === surface;
            const containsFullscreen = Boolean(
                fullscreenElement && surface?.contains(fullscreenElement),
            );
            const exited = wasFullscreen && !containsFullscreen;
            wasFullscreen = containsFullscreen;
            setFullscreen(active);
            setToolbarCollapsed(false);
            if (active || exited)
                requestAnimationFrame(() =>
                    surface
                        ?.querySelector<HTMLButtonElement>(
                            active
                                ? ".preview-toolbar-toggle"
                                : ".preview-fullscreen",
                        )
                        ?.focus({ preventScroll: true }),
                );
        };
        document.addEventListener("fullscreenchange", update);
        return () => {
            document.removeEventListener("fullscreenchange", update);
            if (
                document.fullscreenElement &&
                surface?.contains(document.fullscreenElement)
            )
                void document.exitFullscreen().catch(() => {});
        };
    }, []);
    async function toggleFullscreen() {
        setFullscreenError("");
        try {
            const surface = fullscreenSurface.current;
            const target =
                kind === "video"
                    ? surface?.querySelector<HTMLElement>("movi-player")
                    : surface;
            if (
                document.fullscreenElement &&
                surface?.contains(document.fullscreenElement)
            )
                await document.exitFullscreen();
            else if (kind === "video" && !target)
                setFullscreenError(
                    "The video player is still loading. Try fullscreen again in a moment.",
                );
            else if (document.fullscreenEnabled && target?.requestFullscreen) {
                await target.requestFullscreen();
                if (kind === "video") target.focus({ preventScroll: true });
            } else
                setFullscreenError(
                    "Fullscreen is not available in this browser.",
                );
        } catch {
            setFullscreenError(
                "Fullscreen could not open. Try again or use your browser's fullscreen control.",
            );
        }
    }
    const [fileStatus, setFileStatus] = useState<FileRequestStatus | null>(
        null,
    );
    const [toolbarTarget, setToolbarTarget] = useState<HTMLDivElement | null>(
        null,
    );
    useEffect(() => {
        const node = viewer.current!;
        const trigger = document.activeElement as HTMLElement | null;
        const previousOverflow = document.body.style.overflow;
        const position = { x: window.scrollX, y: window.scrollY };
        document.body.style.overflow = "hidden";
        node.showModal();
        node.querySelector<HTMLElement>(
            ".preview-close, .preview-download, .file-details-download",
        )?.focus();
        return () => {
            node.querySelectorAll<HTMLMediaElement>("video,audio").forEach(
                (media) => {
                    media.pause();
                    media.removeAttribute("src");
                    media.load();
                },
            );
            node.close();
            document.body.style.overflow = previousOverflow;
            requestAnimationFrame(() => {
                if (document.querySelector(".file-preview[open]")) return;
                const row = document.querySelector<HTMLElement>(
                    '[data-item-id="' +
                        CSS.escape(item.id) +
                        '"] .item-name-button',
                );
                const target =
                    trigger?.isConnected && trigger.getClientRects().length
                        ? trigger
                        : row || document.getElementById("main-content");
                target?.focus({ preventScroll: true });
                window.scrollTo(position.x, position.y);
            });
        };
    }, [item.id]);
    const [failed, setFailed] = useState(false);
    const [preview, setPreview] = useState<{
        path: string;
        value: PreviewDescriptor;
    } | null>(null);
    const descriptor = preview?.path === path ? preview.value : null;
    const kind = nativeKind || (descriptor?.kind === "video" ? "video" : null);
    const supportsProgress = kind === "video" || descriptor?.kind === "pdf";
    const [resolvedProgressMode, setResolvedProgressMode] =
        useState<ReaderProgressMode | null>(null);
    useEffect(() => {
        if (!supportsProgress || progressMode !== undefined) return;
        const controller = new AbortController();
        setResolvedProgressMode(null);
        // Share tokens never prove owner identity; check the cookie session separately.
        void api
            .session(controller.signal)
            .then((session) => {
                if (
                    typeof session.authenticated !== "boolean" ||
                    (session.demo_read_only !== undefined &&
                        typeof session.demo_read_only !== "boolean") ||
                    (session.demo_admin !== undefined &&
                        typeof session.demo_admin !== "boolean")
                )
                    throw new Error("Resume identity could not be verified.");
                if (!controller.signal.aborted)
                    setResolvedProgressMode(
                        session.authenticated && !session.demo_read_only
                            ? "server"
                            : session.authenticated && session.demo_read_only
                              ? "demo"
                              : "share",
                    );
            })
            .catch(() => {
                if (!controller.signal.aborted)
                    setResolvedProgressMode("unavailable");
            });
        return () => controller.abort();
    }, [supportsProgress, progressMode, auth]);
    const [loadError, setLoadError] = useState<unknown>(null);
    const [loading, setLoading] = useState(!nativeKind);
    const [attempt, setAttempt] = useState(0);
    const checkingUnlock = useRef(false);
    const shareFailure =
        auth && loadError ? publicMediaFailure(loadError) : null;
    const linkUnavailable = shareFailure?.kind === "unavailable";
    const accessBlocked = linkUnavailable || shareFailure?.kind === "password";
    const shareAttempt = auth ? attempt : 0;
    const [quality, setQuality] = useState("original");
    const sourceKey = JSON.stringify([path, auth, quality, attempt]);
    const [receivedKey, setReceivedKey] = useState("");
    // Whether the viewer still waits for bytes of this file.
    const receiving = receivedKey !== sourceKey;
    const setReceiving = useCallback(
        (next: boolean) => {
            if (!next) checkingUnlock.current = false;
            setReceivedKey(next ? "" : sourceKey);
        },
        [sourceKey],
    );
    // The player's own readiness state is authoritative for video. A server
    // transfer queue can stay busy while cached video is already playing.
    const watchStatus =
        receiving &&
        !failed &&
        !loadError &&
        (kind === "image" ||
            kind === "audio" ||
            descriptor?.kind === "pdf" ||
            descriptor?.kind === "archive");
    useEffect(() => {
        setFileStatus(null);
        if (!watchStatus) return;
        return watchFileRequestStatus(
            fileRequestStatusUrl(path, mediaRequestId(path, auth), auth),
            (status, error) => {
                if (status) {
                    checkingUnlock.current = false;
                    setFileStatus(status);
                } else if (auth && isShareAccessFailure(error)) {
                    setLoadError(error);
                }
            },
            undefined,
            STATUS_DELAY_MS,
        );
    }, [path, auth, watchStatus, shareAttempt]);
    const [wrap, setWrap] = useState(true);
    const [variants, setVariants] = useState<{ id: string; label: string }[]>(
        [],
    );
    const [mediaFailure, setMediaFailure] = useState<
        "checking" | "retrying" | "busy" | null
    >(null);
    const mediaRetries = useRef(0);
    useEffect(() => {
        mediaRetries.current = 0;
        setMediaFailure(null);
    }, [path, auth, quality]);
    useEffect(() => {
        if (!failed || (kind !== "image" && kind !== "audio")) return;
        const controller = new AbortController();
        let timer: ReturnType<typeof setTimeout> | undefined;
        void readFileRequestStatus(
            fileRequestStatusUrl(path, mediaRequestId(path, auth), auth),
            controller.signal,
            10000,
        )
            .then((status) => {
                if (controller.signal.aborted) return;
                setFileStatus(status);
                if (status.code !== "TELEGRAM_QUEUE_FULL") {
                    setMediaFailure(null);
                    return;
                }
                const delay = previewRetryDelay(status, mediaRetries.current);
                setMediaFailure(delay === null ? "busy" : "retrying");
                if (delay === null) return;
                mediaRetries.current++;
                timer = setTimeout(() => {
                    setFailed(false);
                    setMediaFailure(null);
                    setAttempt((value) => value + 1);
                }, delay);
            })
            .catch((error) => {
                if (controller.signal.aborted) return;
                if (auth && isShareAccessFailure(error)) setLoadError(error);
                setMediaFailure(null);
            });
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
    }, [failed, path, auth, kind, attempt]);
    function mediaFailed() {
        setMediaFailure("checking");
        setFailed(true);
    }
    function retryPreview() {
        viewer.current
            ?.querySelector<HTMLElement>(".preview-close, .preview-download")
            ?.focus({ preventScroll: true });
        mediaRetries.current = 0;
        setMediaFailure(null);
        setFailed(false);
        setAttempt((value) => value + 1);
    }
    const retryAction = (
        <button className="secondary-button" onClick={retryPreview}>
            <RefreshCw size={16} /> Try Preview Again
        </button>
    );
    const mediaRetryPending =
        mediaFailure === "checking" || mediaFailure === "retrying";
    const playback = useRef<{ time: number; playing: boolean } | null>(null);
    const placeholder = receiving ? imagePlaceholder(item, auth) : undefined;
    const src =
        fileUrl(path, auth) +
        "&preview=1" +
        (kind !== "image" || quality === "original"
            ? ""
            : "&quality=" + encodeURIComponent(quality));
    const confirmVideoShareAccess = useCallback(() => {
        checkingUnlock.current = false;
    }, []);
    const checkVideoShareAccess = useCallback(
        async (signal: AbortSignal) => {
            if (!auth) return;
            try {
                await request(
                    "/api/v1/embed?" + new URLSearchParams({ path, auth }),
                    undefined,
                    {
                        cache: "no-store",
                        signal,
                        timeoutMs: 10000,
                        notifySessionExpiry: false,
                    },
                );
                if (!signal.aborted) confirmVideoShareAccess();
            } catch (error) {
                if (
                    !signal.aborted &&
                    publicShareFailure(error).kind !== "retry"
                )
                    setLoadError(error);
            }
        },
        [path, auth, confirmVideoShareAccess],
    );
    useEffect(() => {
        setVariants([]);
        setQuality("original");
        if (kind !== "image") return;
        const controller = new AbortController();
        const params = new URLSearchParams({ path });
        if (auth) params.set("auth", auth);
        void fetch("/api/v1/media?" + params, {
            credentials: "same-origin",
            signal: AbortSignal.any([
                controller.signal,
                AbortSignal.timeout(15000),
            ]),
        })
            .then(async (response) => {
                if (!response.ok) {
                    if (auth) {
                        const error = await readSharedMediaError(
                            response,
                            controller.signal,
                        );
                        if (
                            !controller.signal.aborted &&
                            isShareAccessFailure(error)
                        )
                            setLoadError(error);
                    }
                    return;
                }
                if (!controller.signal.aborted) checkingUnlock.current = false;
                const data = await response.json();
                if (!controller.signal.aborted && Array.isArray(data.variants))
                    setVariants(
                        data.variants
                            .filter(
                                (value: { id?: string; label?: string }) =>
                                    typeof value.id === "string" &&
                                    typeof value.label === "string",
                            )
                            .slice(0, 20),
                    );
            })
            .catch(() => {
                /* Original image display is independent of optional preview variants. */
            });
        return () => controller.abort();
    }, [path, auth, kind, shareAttempt]);
    useEffect(() => {
        setFailed(false);
        setLoadError(null);
        if (nativeKind) {
            setLoading(false);
            return;
        }
        const controller = new AbortController();
        setLoading(true);
        setPreview(null);
        void loadPreview(path, auth, controller.signal)
            .then((value) => {
                if (!controller.signal.aborted) {
                    checkingUnlock.current = false;
                    setPreview({ path, value });
                }
            })
            .catch((error) => {
                if (!controller.signal.aborted) setLoadError(error);
            })
            .finally(() => {
                if (!controller.signal.aborted) setLoading(false);
            });
        return () => controller.abort();
    }, [path, auth, nativeKind, attempt]);
    const pdf =
        descriptor?.kind === "pdf" ? safePdfUrl(descriptor.url) : undefined;
    const details =
        !kind && !loadError && (loading || descriptor?.kind === "unsupported");
    const suffix = item.name.includes(".")
        ? item.name.slice(item.name.lastIndexOf(".") + 1)
        : "";
    const format = /^[a-z0-9]{1,12}$/i.test(suffix) ? suffix.toUpperCase() : "";
    const fileType = format ? format + " file" : "File";
    const queue = fileStatus?.queue;
    const waiting =
        fileStatus?.phase === "waiting_for_telegram" ||
        (queue != null && queue.position > 0);
    const waitMessage = waiting
        ? "Waiting for Telegram capacity"
        : fileStatus?.phase === "checking_file"
          ? "Checking file…"
          : fileStatus?.phase === "receiving"
            ? "Receiving file…"
            : null;
    const toolbarLabel = toolbarCollapsed ? "Show Toolbar" : "Hide Toolbar";
    const toolbarToggle = (
        <button
            className={
                "preview-toolbar-toggle icon-button" +
                (pdf ? " preview-toolbar-toggle-pdf" : "")
            }
            type="button"
            aria-label={toolbarLabel}
            title={pdf && toolbarCollapsed ? undefined : toolbarLabel}
            aria-controls="preview-header"
            aria-expanded={!toolbarCollapsed}
            onClick={() => {
                setToolbarCollapsed(!toolbarCollapsed);
                requestAnimationFrame(() =>
                    fullscreenSurface.current
                        ?.querySelector<HTMLButtonElement>(
                            ".preview-toolbar-toggle",
                        )
                        ?.focus({ preventScroll: true }),
                );
            }}
        >
            {pdf ? (
                toolbarCollapsed ? (
                    <>
                        <PanelTopOpen size={16} aria-hidden="true" />
                        <span>Show toolbar</span>
                    </>
                ) : (
                    <PanelTopClose size={17} aria-hidden="true" />
                )
            ) : toolbarCollapsed ? (
                <ChevronDown size={19} aria-hidden="true" />
            ) : (
                <ChevronUp size={19} aria-hidden="true" />
            )}
        </button>
    );
    return (
        <dialog
            ref={viewer}
            className={
                "file-preview" +
                (details ? " file-details" : "") +
                (kind === "video" ? " file-preview-video" : "") +
                (!onClose ? " preview-embedded" : "")
            }
            aria-labelledby="preview-title"
            aria-describedby={details ? "file-details-reason" : undefined}
            onClick={(event) => {
                if (!details || event.target !== event.currentTarget) return;
                const bounds = event.currentTarget.getBoundingClientRect();
                if (
                    event.clientX < bounds.left ||
                    event.clientX > bounds.right ||
                    event.clientY < bounds.top ||
                    event.clientY > bounds.bottom
                )
                    onClose?.();
            }}
            onCancel={(event) => {
                if (event.target !== event.currentTarget) return;
                event.preventDefault();
                if (
                    document.fullscreenElement &&
                    fullscreenSurface.current?.contains(
                        document.fullscreenElement,
                    )
                ) {
                    void document.exitFullscreen().catch(() => {});
                    return;
                }
                onClose?.();
            }}
        >
            <div className="preview-fullscreen-surface" ref={fullscreenSurface}>
                {fullscreen && toolbarCollapsed && toolbarToggle}
                <header
                    id="preview-header"
                    hidden={fullscreen && toolbarCollapsed}
                    className={
                        "preview-header" +
                        (pdf ? " preview-header-pdf preview-header-reader" : "")
                    }
                >
                    {onClose && (
                        <button
                            className="preview-close icon-button"
                            type="button"
                            aria-label="Close Preview"
                            onClick={onClose}
                        >
                            {details ? (
                                <X size={21} />
                            ) : (
                                <ArrowLeft size={22} />
                            )}
                        </button>
                    )}
                    {!details && (
                        <>
                            <FileIcon name={item.name} />
                            <div className="preview-heading">
                                <h2 id="preview-title" title={item.name}>
                                    {item.name}
                                </h2>
                                <span className="preview-file-meta">
                                    {format ? format + " · " : ""}
                                    {formatBytes(item.size)}
                                    <span className="preview-file-date">
                                        {" · " + formatDate(item.upload_date)}
                                    </span>
                                </span>
                            </div>
                            {pdf && (
                                <div
                                    className="preview-toolbar-slot"
                                    ref={setToolbarTarget}
                                />
                            )}
                            {!accessBlocked && (
                                <>
                                    <button
                                        className="icon-button preview-fullscreen"
                                        aria-label={
                                            fullscreen
                                                ? "Exit Fullscreen"
                                                : "Enter Fullscreen"
                                        }
                                        title={
                                            fullscreen
                                                ? "Exit Fullscreen"
                                                : "Enter Fullscreen"
                                        }
                                        onClick={() => void toggleFullscreen()}
                                    >
                                        {fullscreen ? (
                                            <Minimize size={19} />
                                        ) : (
                                            <Maximize size={19} />
                                        )}
                                    </button>
                                    <a
                                        className="preview-download"
                                        href={fileUrl(path, auth, true)}
                                        download={
                                            inFrame ? undefined : item.name
                                        }
                                        aria-label="Download Original"
                                        title="Download Original"
                                    >
                                        <Download size={19} />
                                        <span>Download</span>
                                    </a>
                                </>
                            )}
                        </>
                    )}
                    {fullscreen && !toolbarCollapsed && toolbarToggle}
                </header>
                {fullscreenError && (
                    <p className="preview-limit" role="alert">
                        {fullscreenError}
                    </p>
                )}
                {kind !== "video" && !failed && waitMessage && (
                    <p className="preview-limit" role="status">
                        {waitMessage}
                        {waiting && queue?.estimated_wait_seconds != null
                            ? " · About " +
                              Math.ceil(queue.estimated_wait_seconds) +
                              " seconds"
                            : ""}
                    </p>
                )}
                {details ? (
                    <section className="file-details-body">
                        <div className="file-details-identity">
                            <div className="file-details-icon">
                                <FileIcon name={item.name} />
                            </div>
                            <div className="file-details-copy">
                                <h2 id="preview-title">{item.name}</h2>
                                {loading ? (
                                    <p
                                        id="file-details-reason"
                                        className="file-details-checking"
                                        role="status"
                                    >
                                        <Spinner /> Checking preview…
                                    </p>
                                ) : (
                                    <p id="file-details-reason">
                                        {descriptor?.reason ||
                                            "Download this file to open it on your device."}
                                    </p>
                                )}
                            </div>
                        </div>
                        <a
                            className="primary-button file-details-download"
                            href={fileUrl(path, auth, true)}
                            download={inFrame ? undefined : item.name}
                            aria-label="Download Original"
                        >
                            <Download size={19} /> Download File
                        </a>
                        <dl className="file-details-metadata">
                            <div>
                                <dt>Type</dt>
                                <dd>{fileType}</dd>
                            </div>
                            <div>
                                <dt>Size</dt>
                                <dd>
                                    {formatBytes(descriptor?.size ?? item.size)}
                                </dd>
                            </div>
                            <div>
                                <dt>Added</dt>
                                <dd>{formatDate(item.upload_date)}</dd>
                            </div>
                        </dl>
                    </section>
                ) : (
                    <>
                        {kind === "image" && variants.length > 0 && (
                            <label
                                className="preview-quality"
                                hidden={fullscreen && toolbarCollapsed}
                            >
                                Preview Quality
                                <select
                                    value={quality}
                                    onChange={(event) => {
                                        setFailed(false);
                                        setQuality(event.target.value);
                                    }}
                                >
                                    <option value="original">Original</option>
                                    {variants.map((value) => (
                                        <option key={value.id} value={value.id}>
                                            {value.label}
                                        </option>
                                    ))}
                                </select>
                            </label>
                        )}
                        <div
                            className={
                                "preview-surface preview-surface-" +
                                (pdf
                                    ? "pdf"
                                    : descriptor?.kind === "archive" ||
                                        descriptor?.kind === "text"
                                      ? descriptor.kind
                                      : kind || "other")
                            }
                        >
                            <ErrorBoundary
                                resetKey={path + auth + attempt}
                                fallback={() => (
                                    <PreviewFeedback
                                        title="Preview could not be shown"
                                        action={retryAction}
                                    >
                                        <p role="alert">
                                            Something in this file stopped the
                                            preview. The file itself is not
                                            affected. Download the original to
                                            open it on your device.
                                        </p>
                                    </PreviewFeedback>
                                )}
                            >
                                {shareFailure?.kind === "password" ? (
                                    <SharedUnlock
                                        auth={auth}
                                        embed={inFrame}
                                        inline
                                        needsTopLevel={
                                            inFrame && checkingUnlock.current
                                        }
                                        onUnlocked={() => {
                                            checkingUnlock.current = true;
                                            retryPreview();
                                        }}
                                    />
                                ) : loadError ? (
                                    <PreviewFeedback
                                        title={
                                            linkUnavailable
                                                ? "Shared Item Unavailable"
                                                : "Preview could not load"
                                        }
                                        action={
                                            linkUnavailable ? null : retryAction
                                        }
                                    >
                                        <ErrorNotice
                                            message={
                                                shareFailure?.message ??
                                                errorMessage(loadError)
                                            }
                                        />
                                    </PreviewFeedback>
                                ) : failed ? (
                                    <PreviewFeedback
                                        title={
                                            <>
                                                {mediaRetryPending && (
                                                    <Spinner />
                                                )}
                                                {mediaFailure === "checking"
                                                    ? "Checking preview…"
                                                    : mediaFailure
                                                      ? "Telegram is busy"
                                                      : "Preview Unavailable"}
                                            </>
                                        }
                                        action={
                                            mediaRetryPending
                                                ? null
                                                : retryAction
                                        }
                                    >
                                        <p
                                            role={
                                                mediaFailure
                                                    ? "status"
                                                    : undefined
                                            }
                                        >
                                            {mediaFailure === "checking"
                                                ? "Checking whether Telegram is temporarily busy."
                                                : mediaFailure === "retrying"
                                                  ? "Waiting for Telegram capacity. This preview will retry automatically."
                                                  : mediaFailure === "busy"
                                                    ? "Telegram's waiting queue is full. Try again in a moment."
                                                    : "This file could not be played or displayed by your browser. Download the original to open it on your device."}
                                        </p>
                                    </PreviewFeedback>
                                ) : kind === "image" ? (
                                    <img
                                        key={attempt}
                                        src={src}
                                        alt={item.name}
                                        data-placeholder={
                                            placeholder ? true : undefined
                                        }
                                        style={{ backgroundImage: placeholder }}
                                        onLoad={() => setReceiving(false)}
                                        onError={mediaFailed}
                                    />
                                ) : kind === "video" ? (
                                    <AdvancedVideo
                                        key={item.id + ":" + attempt}
                                        fileId={item.id}
                                        progressMode={
                                            progressMode ?? resolvedProgressMode
                                        }
                                        src={src}
                                        downloadUrl={fileUrl(path, auth, true)}
                                        posterUrl={videoPosterUrl(path, auth)}
                                        storyboardUrl={videoStoryboardUrl(
                                            path,
                                            auth,
                                        )}
                                        size={item.size ?? 0}
                                        name={item.name}
                                        playback={playback}
                                        browserPlayerUrl={browserPlayerUrl(
                                            item.name,
                                            path,
                                            auth,
                                        )}
                                        onPlaybackFailure={
                                            auth
                                                ? checkVideoShareAccess
                                                : undefined
                                        }
                                        onPlaybackReady={
                                            auth
                                                ? confirmVideoShareAccess
                                                : undefined
                                        }
                                    />
                                ) : kind === "audio" ? (
                                    <div className="audio-card">
                                        <FileIcon name={item.name} />
                                        <div
                                            className="audio-card-heading"
                                            aria-hidden="true"
                                        >
                                            <strong>{item.name}</strong>
                                            <span>
                                                {formatBytes(item.size)} ·{" "}
                                                {formatDate(item.upload_date)}
                                            </span>
                                        </div>
                                        <audio
                                            key={attempt}
                                            src={src}
                                            controls
                                            preload="metadata"
                                            onLoadedMetadata={() =>
                                                setReceiving(false)
                                            }
                                            onWaiting={() => setReceiving(true)}
                                            onPlaying={() =>
                                                setReceiving(false)
                                            }
                                            onError={mediaFailed}
                                        />
                                    </div>
                                ) : descriptor?.kind === "text" &&
                                  descriptor.language === "markdown" ? (
                                    <MarkdownPreview
                                        key={path + auth}
                                        text={descriptor.text || ""}
                                        name={item.name}
                                        truncated={descriptor.truncated}
                                    />
                                ) : descriptor?.kind === "text" ? (
                                    <div className="text-preview">
                                        <div className="preview-document-toolbar">
                                            <span>
                                                {descriptor.language ||
                                                    "Plain Text"}{" "}
                                                · Read-only
                                            </span>
                                            <label>
                                                <input
                                                    type="checkbox"
                                                    checked={wrap}
                                                    onChange={(event) =>
                                                        setWrap(
                                                            event.target
                                                                .checked,
                                                        )
                                                    }
                                                />{" "}
                                                Wrap Lines
                                            </label>
                                        </div>
                                        {descriptor.truncated && (
                                            <p
                                                className="preview-limit"
                                                role="status"
                                            >
                                                Showing the first 256 KB.
                                                Download the original for the
                                                complete file.
                                            </p>
                                        )}
                                        <pre
                                            className={wrap ? "wrap-lines" : ""}
                                            role="region"
                                            tabIndex={0}
                                            aria-label={
                                                "Contents of " + item.name
                                            }
                                        >
                                            <code>
                                                {displayText(
                                                    descriptor.text || "",
                                                    descriptor.language,
                                                )}
                                            </code>
                                        </pre>
                                    </div>
                                ) : descriptor?.kind === "archive" ? (
                                    <ArchivePreview
                                        key={path + auth}
                                        path={path}
                                        auth={auth}
                                        onAccessFailure={setLoadError}
                                        onReceiving={setReceiving}
                                    />
                                ) : pdf ? (
                                    <PdfPreview
                                        fileId={item.id}
                                        progressMode={
                                            progressMode ?? resolvedProgressMode
                                        }
                                        url={pdf}
                                        name={item.name}
                                        size={
                                            descriptor?.size || item.size || 0
                                        }
                                        toolbarTarget={toolbarTarget}
                                        onReceiving={setReceiving}
                                    />
                                ) : (
                                    <div className="empty-state">
                                        <FileIcon name={item.name} />
                                        <h3>No Preview for This File</h3>
                                        <p>
                                            {descriptor?.reason ||
                                                "Download the original to open this format on your device."}
                                        </p>
                                    </div>
                                )}
                            </ErrorBoundary>
                        </div>
                    </>
                )}
            </div>
        </dialog>
    );
}

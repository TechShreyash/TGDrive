import AdvancedVideo from "./video/AdvancedVideo";
import type { VideoProgressMode } from "./video/videoWatchProgress";
import { videoPosterUrl } from "./video/videoPoster";
import "./Preview.css";
import "./Reader.css";
import {
    readBoundedResponse,
    PreviewLimitError,
    readSharedMediaError,
} from "./previewIO";
import {
    lazy,
    Suspense,
    useEffect,
    useRef,
    useState,
    type ReactNode,
} from "react";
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

function PreviewFeedback({
    title,
    action,
    children,
}: {
    title: ReactNode;
    action?: ReactNode;
    children: ReactNode;
}) {
    return (
        <div className="preview-feedback">
            <div className="preview-feedback-header">
                <h3>{title}</h3>
                {action}
            </div>
            {children}
        </div>
    );
}

function ViewerUnavailable() {
    return (
        <PreviewFeedback
            title="Viewer could not load"
            action={
                <button
                    className="secondary-button"
                    onClick={() => window.location.reload()}
                >
                    <RefreshCw size={16} /> Reload Viewer
                </button>
            }
        >
            <p>
                Check your connection and reload the viewer, or download the
                original.
            </p>
        </PreviewFeedback>
    );
}
const PdfPreview = lazy(() =>
    import("./pdf/PdfPreview").catch(() => ({ default: ViewerUnavailable })),
);

const ArchivePreview = lazy(() =>
    import("./archives/ArchivePreview").catch(() => ({
        default: ViewerUnavailable,
    })),
);

const MarkdownPreview = lazy(() =>
    import("./MarkdownPreview").catch(() => ({ default: ViewerUnavailable })),
);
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
type FileRequestStatus = {
    queue?: {
        position: number;
        estimated_wait_seconds: number | null;
    } | null;
    phase?:
        | "checking_file"
        | "waiting_for_telegram"
        | "receiving"
        | "retry_wait"
        | "error"
        | null;
    retry_after?: number | null;
    code?: string | null;
};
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
    videoProgressMode,
    inFrame = false,
    onClose,
}: {
    item: DriveItem;
    auth: string;
    videoProgressMode?: VideoProgressMode;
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
        useState<VideoProgressMode | null>(null);
    useEffect(() => {
        if (!supportsProgress || videoProgressMode !== undefined) return;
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
    }, [supportsProgress, videoProgressMode, auth]);
    const [loadError, setLoadError] = useState<unknown>(null);
    const [loading, setLoading] = useState(!nativeKind);
    const [attempt, setAttempt] = useState(0);
    const checkingUnlock = useRef(false);
    const shareFailure =
        auth && loadError ? publicMediaFailure(loadError) : null;
    const linkUnavailable = shareFailure?.kind === "unavailable";
    const accessBlocked = linkUnavailable || shareFailure?.kind === "password";
    const shareAttempt = auth ? attempt : 0;
    useEffect(() => {
        setFileStatus(null);
        // The player's own readiness state is authoritative for video. A server
        // transfer queue can stay busy while cached video is already playing.
        if (kind === "video" || (!nativeKind && !descriptor)) return;
        const controller = new AbortController();
        const params = new URLSearchParams({
            path,
            request_id: mediaRequestId(path, auth),
        });
        if (auth) params.set("auth", auth);
        let timer: ReturnType<typeof setTimeout>;
        const poll = async () => {
            try {
                const data = await request<FileRequestStatus>(
                    "/api/v1/file-status?" + params,
                    undefined,
                    { signal: controller.signal, notifySessionExpiry: !auth },
                );
                if (!controller.signal.aborted) {
                    checkingUnlock.current = false;
                    setFileStatus(data);
                }
            } catch (error) {
                if (
                    auth &&
                    !controller.signal.aborted &&
                    isShareAccessFailure(error)
                )
                    setLoadError(error);
                /* Previews remain usable if queue diagnostics are unavailable. */
            }
            if (!controller.signal.aborted) timer = setTimeout(poll, 2500);
        };
        void poll();
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
    }, [path, auth, kind, nativeKind, descriptor, shareAttempt]);

    const [wrap, setWrap] = useState(true);
    const [variants, setVariants] = useState<{ id: string; label: string }[]>(
        [],
    );
    const [quality, setQuality] = useState("original");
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
        const params = new URLSearchParams({
            path,
            request_id: mediaRequestId(path, auth),
        });
        if (auth) params.set("auth", auth);
        void request<FileRequestStatus>(
            "/api/v1/file-status?" + params,
            undefined,
            {
                signal: controller.signal,
                timeoutMs: 10000,
                notifySessionExpiry: !auth,
            },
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
    const src =
        fileUrl(path, auth) +
        "&preview=1" +
        (quality === "original"
            ? ""
            : "&quality=" + encodeURIComponent(quality));
    const videoAccessCheck = useRef<AbortController | null>(null);
    useEffect(
        () => () => {
            videoAccessCheck.current?.abort();
            videoAccessCheck.current = null;
        },
        [src, attempt],
    );
    function checkVideoShareAccess() {
        if (!auth || videoAccessCheck.current) return;
        const controller = new AbortController();
        videoAccessCheck.current = controller;
        void request(
            "/api/v1/embed?" + new URLSearchParams({ path, auth }),
            undefined,
            {
                signal: controller.signal,
                timeoutMs: 10000,
                notifySessionExpiry: false,
            },
        )
            .catch((error) => {
                if (
                    !controller.signal.aborted &&
                    publicShareFailure(error).kind !== "retry"
                )
                    setLoadError(error);
            })
            .finally(() => {
                if (videoAccessCheck.current === controller)
                    videoAccessCheck.current = null;
            });
    }
    useEffect(() => {
        setVariants([]);
        setQuality("original");
        if (kind !== "image" && kind !== "video") return;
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
                /* Original playback is independent of optional native variants. */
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
                        {kind !== "video" && variants.length > 0 && (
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
                            {loading ? (
                                <div className="preview-loading" role="status">
                                    <Spinner /> Loading preview…
                                </div>
                            ) : shareFailure?.kind === "password" ? (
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
                                            {mediaRetryPending && <Spinner />}
                                            {mediaFailure === "checking"
                                                ? "Checking preview…"
                                                : mediaFailure
                                                  ? "Telegram is busy"
                                                  : "Preview Unavailable"}
                                        </>
                                    }
                                    action={
                                        mediaRetryPending ? null : retryAction
                                    }
                                >
                                    <p
                                        role={
                                            mediaFailure ? "status" : undefined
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
                                    onError={mediaFailed}
                                />
                            ) : kind === "video" ? (
                                <AdvancedVideo
                                    key={item.id + ":" + attempt}
                                    fileId={item.id}
                                    progressMode={
                                        videoProgressMode ??
                                        resolvedProgressMode
                                    }
                                    src={src}
                                    posterUrl={videoPosterUrl(path, auth)}
                                    size={item.size ?? 0}
                                    name={item.name}
                                    playback={playback}
                                    onPlaybackFailure={
                                        auth ? checkVideoShareAccess : undefined
                                    }
                                    qualityControl={
                                        variants.length > 0
                                            ? {
                                                  variants,
                                                  selected: quality,
                                                  onChange: (value) => {
                                                      setFailed(false);
                                                      setQuality(value);
                                                  },
                                              }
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
                                        onError={mediaFailed}
                                    />
                                </div>
                            ) : descriptor?.kind === "text" &&
                              descriptor.language === "markdown" ? (
                                <Suspense
                                    fallback={
                                        <div
                                            className="preview-loading"
                                            role="status"
                                        >
                                            <Spinner /> Loading Markdown viewer…
                                        </div>
                                    }
                                >
                                    <MarkdownPreview
                                        key={path + auth}
                                        text={descriptor.text || ""}
                                        name={item.name}
                                        truncated={descriptor.truncated}
                                    />
                                </Suspense>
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
                                                        event.target.checked,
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
                                            Showing the first 256 KB. Download
                                            the original for the complete file.
                                        </p>
                                    )}
                                    <pre
                                        className={wrap ? "wrap-lines" : ""}
                                        role="region"
                                        tabIndex={0}
                                        aria-label={"Contents of " + item.name}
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
                                <Suspense
                                    fallback={
                                        <div
                                            className="preview-loading"
                                            role="status"
                                        >
                                            <Spinner /> Loading ZIP contents…
                                        </div>
                                    }
                                >
                                    <ArchivePreview
                                        key={path + auth}
                                        path={path}
                                        auth={auth}
                                        onAccessFailure={setLoadError}
                                    />
                                </Suspense>
                            ) : pdf ? (
                                <Suspense
                                    fallback={
                                        <div
                                            className="preview-loading"
                                            role="status"
                                        >
                                            <Spinner /> Loading PDF viewer…
                                        </div>
                                    }
                                >
                                    <PdfPreview
                                        fileId={item.id}
                                        progressMode={
                                            videoProgressMode ??
                                            resolvedProgressMode
                                        }
                                        url={pdf}
                                        name={item.name}
                                        size={
                                            descriptor?.size || item.size || 0
                                        }
                                        toolbarTarget={toolbarTarget}
                                    />
                                </Suspense>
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
                        </div>
                    </>
                )}
            </div>
        </dialog>
    );
}

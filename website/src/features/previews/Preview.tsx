import {
    fileRequestStatusUrl,
    readFileRequestStatus,
    watchFileRequestStatus,
    type FileRequestStatus,
} from "./fileRequestStatus";
import AudioArtwork from "./AudioArtwork";
import AudioPlayer from "./AudioPlayer";
import CodeText from "./CodeText";
import ImagePreview, { typesInto } from "./ImagePreview";
import AdvancedVideo from "./video/AdvancedVideo";
import type { ReaderProgressMode } from "./ReaderProgress";
import { opensInPlayer } from "./video/videoFormats";
import { browserPlayerUrl, videoPosterUrl } from "./video/videoPoster";
import { videoStoryboardUrl } from "./video/videoStoryboard";
import "./Preview.css";
import "./Reader.css";
import { readPreviewJson, readSharedMediaError } from "./previewIO";
import {
    cannotDisplay,
    mediaElementError,
    previewFailure,
} from "./previewFailure";
import {
    useCallback,
    useEffect,
    useLayoutEffect,
    useRef,
    useState,
    type ReactNode,
    type RefObject,
    type SyntheticEvent,
} from "react";
import {
    ArrowLeft,
    ChevronDown,
    ChevronLeft,
    ChevronRight,
    ChevronUp,
    Download,
    Maximize,
    Minimize,
    PanelTopClose,
    PanelTopOpen,
    RefreshCw,
    X,
} from "lucide-react";
import { api, request } from "../../shared/api";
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
    "Loading archive contents…",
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
/** Answers without a trace of the file's request before audio is loaded again. */
const UNREQUESTED_POLLS = 4;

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
    if (opensInPlayer(name)) return "video";
    if (
        ["mp3", "wav", "ogg", "flac", "m4a", "aac", "opus", "weba"].includes(
            extension,
        )
    )
        return "audio";
    return null;
}
/* An optional diagnostic should only replace the viewer for an access failure. */
function isShareAccessFailure(error: unknown) {
    const { kind } = publicMediaFailure(error);
    return kind === "password" || kind === "unavailable";
}

/** Bound even an unexpectedly large proxy response; never interpret file text as markup. */
export async function loadPreview(
    path: string,
    auth: string,
    signal: AbortSignal,
): Promise<PreviewDescriptor> {
    const params = new URLSearchParams({ path });
    if (auth) params.set("auth", auth);
    const data = (await readPreviewJson("/api/v1/preview?" + params, {
        auth,
        limit: 2 * 1024 * 1024,
        timeoutMs: 30000,
        signal,
    })) as PreviewDescriptor | null;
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
        throw cannotDisplay(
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
/** What the dialog around a file has to know about it. */
interface PreviewShape {
    details: boolean;
    kind: "image" | "video" | "audio" | "other";
}
type Direction = "previous" | "next";

/**
 * The viewer. The dialog stays while its reader goes from file to file, so
 * fullscreen and the hidden toolbar stay too. Each file gets a new content.
 */
export default function Preview({
    item,
    siblings,
    onNavigate,
    onExtract,
    auth,
    progressMode,
    inFrame = false,
    onClose,
}: {
    item: DriveItem;
    /** The files of the listing in its order, with this one among them. */
    siblings?: readonly DriveItem[];
    onNavigate?: (item: DriveItem) => void;
    /** Given to an owner who can extract an archive into the drive. */
    onExtract?: (item: DriveItem) => void;
    auth: string;
    progressMode?: ReaderProgressMode;
    inFrame?: boolean;
    onClose?: () => void;
}) {
    const viewer = useRef<HTMLDialogElement>(null);
    const fullscreenSurface = useRef<HTMLDivElement>(null);
    const [shape, setShape] = useState<PreviewShape>(() => {
        const kind = nativePreviewKind(item.name);
        return { details: !kind, kind: kind ?? "other" };
    });
    const { details, kind } = shape;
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
    const [openedId] = useState(item.id);
    const shown = useRef(item.id);
    shown.current = item.id;
    useEffect(() => {
        const node = viewer.current!;
        const trigger = document.activeElement as HTMLElement | null;
        const previousOverflow = document.body.style.overflow;
        const position = { x: window.scrollX, y: window.scrollY };
        const lastId = () => shown.current;
        document.body.style.overflow = "hidden";
        node.showModal();
        focusFirst(node, FIRST_CONTROLS);
        return () => {
            node.close();
            document.body.style.overflow = previousOverflow;
            requestAnimationFrame(() => {
                if (document.querySelector(".file-preview[open]")) return;
                const row = document.querySelector<HTMLElement>(
                    '[data-item-id="' +
                        CSS.escape(lastId()) +
                        '"] .item-name-button',
                );
                // Close where the reader is now, not where they started.
                const target =
                    openedId === lastId() &&
                    trigger?.isConnected &&
                    trigger.getClientRects().length
                        ? trigger
                        : row || document.getElementById("main-content");
                // Leave the focus alone if it is already on an item again.
                if (!document.activeElement?.closest("[data-item-id]"))
                    target?.focus({ preventScroll: true });
                window.scrollTo(position.x, position.y);
                if (openedId !== lastId())
                    row?.scrollIntoView({ block: "nearest" });
            });
        };
    }, [openedId]);
    const index = siblings?.findIndex(({ id }) => id === item.id) ?? -1;
    const previous = index > 0 ? siblings?.[index - 1] : undefined;
    const next = index >= 0 ? siblings?.[index + 1] : undefined;
    const arrival = useRef<Direction>(null);
    const go = useRef<(direction: Direction) => void>(() => {});
    go.current = (direction) => {
        const target = direction === "next" ? next : previous;
        if (!target || !onNavigate) return;
        arrival.current = direction;
        setFullscreenError("");
        onNavigate(target);
    };
    useEffect(() => {
        // The dialog is modal, but a removed control leaves the focus outside.
        const keys = (event: KeyboardEvent) => {
            if (
                (event.key !== "ArrowLeft" && event.key !== "ArrowRight") ||
                event.defaultPrevented ||
                event.repeat ||
                event.ctrlKey ||
                event.metaKey ||
                event.altKey ||
                event.shiftKey ||
                typesInto(event.target) ||
                !arrowsLeaveFile(viewer.current, event.target)
            )
                return;
            event.preventDefault();
            go.current(event.key === "ArrowRight" ? "next" : "previous");
        };
        document.addEventListener("keydown", keys);
        return () => document.removeEventListener("keydown", keys);
    }, []);
    const siblingButton = (direction: Direction, target?: DriveItem) => (
        <button
            type="button"
            className={"icon-button preview-" + direction}
            aria-label={direction === "next" ? "Next file" : "Previous file"}
            title={
                target
                    ? (direction === "next" ? "Next: " : "Previous: ") +
                      target.name
                    : undefined
            }
            aria-disabled={!target}
            onClick={() => go.current(direction)}
        >
            {direction === "next" ? (
                <ChevronRight size={20} aria-hidden="true" />
            ) : (
                <ChevronLeft size={20} aria-hidden="true" />
            )}
        </button>
    );
    const navigation = onNavigate && (previous || next) && (
        <div className="preview-siblings" role="group" aria-label="Files">
            {siblingButton("previous", previous)}
            {siblingButton("next", next)}
        </div>
    );
    return (
        <dialog
            ref={viewer}
            className={
                "file-preview" +
                (details ? " file-details" : "") +
                (kind === "video" || kind === "image"
                    ? " file-preview-" + kind
                    : "") +
                (navigation ? " file-preview-siblings" : "") +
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
                <p className="sr-only" aria-live="polite">
                    {item.id !== openedId &&
                        `${item.name}, ${index + 1} of ${siblings?.length}`}
                </p>
                <PreviewContent
                    key={item.id}
                    compact={details}
                    item={item}
                    auth={auth}
                    progressMode={progressMode}
                    inFrame={inFrame}
                    onExtract={onExtract}
                    onClose={onClose}
                    viewer={viewer}
                    navigation={navigation}
                    arrival={arrival}
                    onSwipe={(direction) => go.current(direction)}
                    onShape={setShape}
                    fullscreen={fullscreen}
                    fullscreenError={fullscreenError}
                    toggleFullscreen={() => void toggleFullscreen()}
                    toolbarCollapsed={toolbarCollapsed}
                    setToolbarCollapsed={setToolbarCollapsed}
                />
            </div>
        </dialog>
    );
}

const FIRST_CONTROLS =
    ".preview-close, .preview-download, .file-details-download";

/** Focus the first of these controls that is on screen. */
function focusFirst(node: HTMLElement | null, selector: string): boolean {
    const target = [
        ...(node?.querySelectorAll<HTMLElement>(selector) ?? []),
    ].find((control) => control.getClientRects().length);
    target?.focus({ preventScroll: true });
    return target !== undefined;
}

/**
 * Whether the left and right arrows go to another file. Players, pages and
 * scrolling text need them, so there the focus must be outside the content.
 */
function arrowsLeaveFile(
    dialog: HTMLElement | null,
    target: EventTarget | null,
): boolean {
    if (!dialog || dialog.matches(".file-preview-video")) return false;
    if (dialog.querySelector(".preview-header-pdf")) return false;
    return (
        dialog.matches(".file-preview-image") ||
        !(
            target instanceof Element &&
            target.closest(".preview-surface") !== null
        )
    );
}

function PreviewContent({
    item,
    compact,
    auth,
    progressMode,
    inFrame,
    onExtract,
    onClose,
    viewer,
    navigation,
    arrival,
    onSwipe,
    onShape,
    fullscreen,
    fullscreenError,
    toggleFullscreen,
    toolbarCollapsed,
    setToolbarCollapsed,
}: {
    item: DriveItem;
    /** Whether the dialog is the small one when this file arrives. */
    compact: boolean;
    auth: string;
    progressMode?: ReaderProgressMode;
    inFrame: boolean;
    onExtract?: (item: DriveItem) => void;
    onClose?: () => void;
    viewer: RefObject<HTMLDialogElement | null>;
    /** The buttons for the previous and the next file. */
    navigation: ReactNode;
    /** Which way the reader came here from another file, until it is used. */
    arrival: RefObject<Direction | null>;
    onSwipe: (direction: Direction) => void;
    onShape: (shape: PreviewShape) => void;
    fullscreen: boolean;
    fullscreenError: string;
    toggleFullscreen: () => void;
    toolbarCollapsed: boolean;
    setToolbarCollapsed: (collapsed: boolean) => void;
}) {
    const nativeKind = nativePreviewKind(item.name);
    const path = itemPath(item);
    const [fileStatus, setFileStatus] = useState<FileRequestStatus | null>(
        null,
    );
    const [toolbarTarget, setToolbarTarget] = useState<HTMLDivElement | null>(
        null,
    );
    const [startsCompact] = useState(compact);
    const [zoomTarget, setZoomTarget] = useState<HTMLDivElement | null>(null);
    useEffect(() => {
        // The controls of the last file are gone, and the focus with them.
        // On the same button Enter goes on, also where the arrow keys do not.
        const direction = arrival.current;
        arrival.current = null;
        if (!direction || focusFirst(viewer.current, ".preview-" + direction))
            return;
        focusFirst(
            viewer.current,
            ".preview-toolbar-toggle, " + FIRST_CONTROLS,
        );
    }, [arrival, viewer]);
    const [failed, setFailed] = useState(false);
    const [preview, setPreview] = useState<{
        path: string;
        value: PreviewDescriptor;
    } | null>(null);
    const descriptor = preview?.path === path ? preview.value : null;
    const kind = nativeKind || (descriptor?.kind === "video" ? "video" : null);
    const supportsProgress =
        kind === "video" || kind === "audio" || descriptor?.kind === "pdf";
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
    const failure = loadError ? previewFailure(loadError, auth) : null;
    const linkUnavailable = failure?.kind === "unavailable";
    const accessBlocked = linkUnavailable || failure?.kind === "password";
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
    const mediaNetworkFailed = useRef(false);
    const mediaRetries = useRef(0);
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
        let unrequested = 0;
        return watchFileRequestStatus(
            fileRequestStatusUrl(path, mediaRequestId(path, auth), auth),
            (status, error) => {
                if (status) {
                    checkingUnlock.current = false;
                    setFileStatus(status);
                    // A browser can leave an audio element without a request and
                    // without an error. Nothing else would ever end that wait.
                    // `started` says nothing here: it stays true for a file that
                    // this page opened before.
                    const audio = viewer.current?.querySelector("audio");
                    unrequested =
                        audio?.readyState === 0 && !status.phase
                            ? unrequested + 1
                            : 0;
                    if (unrequested < UNREQUESTED_POLLS) return;
                    unrequested = 0;
                    if (mediaRetries.current < 2) {
                        mediaRetries.current++;
                        setAttempt((value) => value + 1);
                    } else {
                        mediaNetworkFailed.current = true;
                        setFailed(true);
                    }
                } else if (auth && isShareAccessFailure(error)) {
                    setLoadError(error);
                }
            },
            undefined,
            STATUS_DELAY_MS,
        );
    }, [path, auth, watchStatus, shareAttempt, viewer]);
    const [wrap, setWrap] = useState(true);
    const [variants, setVariants] = useState<{ id: string; label: string }[]>(
        [],
    );
    const [mediaRetrying, setMediaRetrying] = useState(false);
    useEffect(() => {
        mediaRetries.current = 0;
        setMediaRetrying(false);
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
                const delay = previewRetryDelay(status, mediaRetries.current);
                if (delay === null) {
                    setLoadError(
                        mediaElementError(status, mediaNetworkFailed.current),
                    );
                    return;
                }
                setMediaRetrying(true);
                mediaRetries.current++;
                timer = setTimeout(() => {
                    setFailed(false);
                    setMediaRetrying(false);
                    setAttempt((value) => value + 1);
                }, delay);
            })
            .catch((error) => {
                if (!controller.signal.aborted) setLoadError(error);
            });
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
    }, [failed, path, auth, kind, attempt]);
    function mediaFailed(event: SyntheticEvent<HTMLElement>) {
        const { currentTarget: media } = event;
        mediaNetworkFailed.current =
            media instanceof HTMLMediaElement &&
            media.error?.code === MediaError.MEDIA_ERR_NETWORK;
        setFailed(true);
    }
    function retryPreview() {
        viewer.current
            ?.querySelector<HTMLElement>(".preview-close, .preview-download")
            ?.focus({ preventScroll: true });
        mediaRetries.current = 0;
        setMediaRetrying(false);
        setFailed(false);
        setAttempt((value) => value + 1);
    }
    const retryAction = (
        <button className="secondary-button" onClick={retryPreview}>
            <RefreshCw size={16} aria-hidden="true" /> Try again
        </button>
    );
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
        !kind &&
        !loadError &&
        // The small dialog has no place on a full screen.
        !fullscreen &&
        (loading ? startsCompact : descriptor?.kind === "unsupported");
    // Before the first paint, so that the dialog never changes its form twice.
    useLayoutEffect(
        () => onShape({ details, kind: kind ?? "other" }),
        [onShape, details, kind],
    );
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
                    focusFirst(viewer.current, ".preview-toolbar-toggle"),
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
        <>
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
                        {details ? <X size={21} /> : <ArrowLeft size={22} />}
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
                    </>
                )}
                {navigation}
                {!details && !accessBlocked && (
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
                            onClick={toggleFullscreen}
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
                            download={inFrame ? undefined : item.name}
                            aria-label="Download Original"
                            title="Download Original"
                        >
                            <Download size={19} />
                            <span>Download</span>
                        </a>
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
                        {item.modified_at &&
                            formatDate(item.modified_at) !==
                                formatDate(item.upload_date) && (
                                <div>
                                    <dt>Modified</dt>
                                    <dd>{formatDate(item.modified_at)}</dd>
                                </div>
                            )}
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
                                    setLoadError(null);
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
                                <PreviewFeedback title="Preview Unavailable">
                                    <p role="alert">
                                        Something in this file stopped the
                                        preview. The file itself is not
                                        affected. Download the original to open
                                        it on your device.
                                    </p>
                                </PreviewFeedback>
                            )}
                        >
                            {failure?.kind === "password" ? (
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
                            ) : failure ? (
                                <PreviewFeedback
                                    title={
                                        linkUnavailable
                                            ? "Shared Item Unavailable"
                                            : failure.kind === "retry"
                                              ? "Preview could not load"
                                              : "Preview Unavailable"
                                    }
                                    action={
                                        failure.kind === "retry"
                                            ? retryAction
                                            : null
                                    }
                                >
                                    <ErrorNotice message={failure.message} />
                                </PreviewFeedback>
                            ) : failed ? (
                                <PreviewFeedback
                                    title={
                                        <>
                                            <Spinner />{" "}
                                            {mediaRetrying
                                                ? "Telegram is busy"
                                                : "Checking preview…"}
                                        </>
                                    }
                                >
                                    <p role="status">
                                        {mediaRetrying
                                            ? "Waiting for Telegram capacity. This preview will retry automatically."
                                            : "Checking whether Telegram is temporarily busy."}
                                    </p>
                                </PreviewFeedback>
                            ) : kind === "image" ? (
                                <ImagePreview
                                    key={attempt}
                                    src={src}
                                    name={item.name}
                                    placeholder={placeholder}
                                    controls={zoomTarget}
                                    onLoad={() => setReceiving(false)}
                                    onError={mediaFailed}
                                    onSwipe={onSwipe}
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
                                        auth ? checkVideoShareAccess : undefined
                                    }
                                    onPlaybackReady={
                                        auth
                                            ? confirmVideoShareAccess
                                            : undefined
                                    }
                                />
                            ) : kind === "audio" ? (
                                <div className="audio-card">
                                    <AudioArtwork item={item} auth={auth} />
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
                                    <AudioPlayer
                                        key={attempt}
                                        fileId={item.id}
                                        progressMode={
                                            progressMode ?? resolvedProgressMode
                                        }
                                        src={src}
                                        onReceiving={setReceiving}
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
                                        <CodeText
                                            text={descriptor.text || ""}
                                            language={descriptor.language}
                                        />
                                    </pre>
                                </div>
                            ) : descriptor?.kind === "archive" ? (
                                <ArchivePreview
                                    key={path + auth}
                                    name={item.name}
                                    path={path}
                                    auth={auth}
                                    onExtract={
                                        onExtract && (() => onExtract(item))
                                    }
                                    onFailure={setLoadError}
                                    onReceiving={setReceiving}
                                />
                            ) : pdf ? (
                                <PdfPreview
                                    fileId={item.id}
                                    progressMode={
                                        progressMode ?? resolvedProgressMode
                                    }
                                    url={pdf}
                                    shared={!!auth}
                                    name={item.name}
                                    size={descriptor?.size || item.size || 0}
                                    toolbarTarget={toolbarTarget}
                                    onAccessFailure={setLoadError}
                                    onReceiving={setReceiving}
                                />
                            ) : loading ? (
                                <p className="preview-loading" role="status">
                                    <Spinner /> Checking preview…
                                </p>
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
                    {kind === "image" && (
                        <div
                            className="preview-image-bar"
                            hidden={fullscreen && toolbarCollapsed}
                            ref={setZoomTarget}
                        />
                    )}
                </>
            )}
        </>
    );
}

import {
    checkPdfSize,
    pdfFailureNotice,
    PdfRangeReader,
    PDF_RANGE_CHUNK_BYTES,
    PdfReadError,
    type PdfFailureNotice,
} from "./pdfRange";
import { largestImagePixels, lostPageImage } from "./pdfImages";
import {
    useCallback,
    useEffect,
    useId,
    useLayoutEffect,
    useMemo,
    useRef,
    useState,
    type FormEvent,
} from "react";
import {
    Check,
    ChevronDown,
    ChevronLeft,
    ChevronRight,
    ListTree,
    Minus,
    Plus,
    Search,
    ZoomIn,
} from "lucide-react";
import { createPortal } from "react-dom";
import {
    Popover,
    PopoverContent,
    PopoverTitle,
    PopoverTrigger,
} from "@ui-sdk/react/popover";
import {
    getDocument,
    PDFDataRangeTransport,
    GlobalWorkerOptions,
    TextLayer,
    PasswordResponses,
    version as pdfjsVersion,
    type PDFDocumentLoadingTask,
    type PDFDocumentProxy,
    type PDFPageProxy,
    type RenderTask,
} from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.mjs?worker&url";
import { ErrorNotice, Spinner } from "../../../shared/components";
import { ApiError, sessionExpiryHandler } from "../../../shared/api";
import { cannotDisplay } from "../previewFailure";
import PageJump from "../PageJump";
import { useMediaQuery } from "@mantine/hooks";
import {
    createReaderProgress,
    type PdfPosition,
    type ReaderProgress,
    type ReaderProgressMode,
} from "../ReaderProgress";
import { pdfResumePage } from "./pdfProgressHelpers";
import PdfFindBar from "./PdfFindBar";
import PdfOutlineList from "./PdfOutlineList";
import {
    findPlace,
    readOutline,
    type OutlineEntry,
    type PdfOutline,
} from "./pdfOutline";
import { markMatches, type DrawnText } from "./pdfPageText";
import type { TextRun } from "./pdfText";
import { followPinch, type Point } from "./pinchZoom";
import { usePdfSearch } from "./usePdfSearch";
import "./PdfPreview.css";

GlobalWorkerOptions.workerSrc = workerUrl;
const OVERSCAN_PAGE_TARGET = 5;
const MAX_PDF_PAGES = 10_000;
const MAX_PAGE_PIXELS = 2_000_000;
const MAX_TOTAL_PIXELS = 10_000_000;
const MAX_CANVAS_SIDE = 4096;
const MAX_TEXT_RUNS = 2500;
const MAX_TEXT_CHARACTERS = 100_000;
const MAX_TOTAL_TEXT_RUNS = 12_500;
const MAX_TOTAL_TEXT_CHARACTERS = 500_000;
// Fit Width caps at a readable page width instead of stretching to any monitor.
const PDF_READING_WIDTH = 960;
const PAGE_GAP = 24;
const PDF_RESOURCE_BASE = `/static/pdfjs/${pdfjsVersion}/`;
const MIN_ZOOM = 0.25;
const MAX_ZOOM = 5;
/** The room a match keeps from the edges, in pixels. */
const MATCH_MARGIN = 72;
const ZOOM_PRESETS = [0.5, 0.75, 1, 1.25, 1.5, 2];
// Below this width (or on touch) zoom and fit move into one options menu.
const COMPACT_PDF_QUERY = "(max-width: 1100px), (pointer: coarse)";

type PageSize = { width: number; height: number };
type PageFrame = PageSize & { top: number };
type Layout = { pages: PageFrame[]; width: number; height: number };
/** A place in the document that stays where it is when the layout changes. */
type Anchor = {
    index: number;
    /** Parts of the height and the width of the page. */
    fraction: number;
    across?: number;
    /** Where in the view the place is, in pixels. By default at its top. */
    view?: Point;
};

function pageSize(page: PDFPageProxy): PageSize {
    const { width, height } = page.getViewport({ scale: 1 });
    if (
        !Number.isFinite(width) ||
        !Number.isFinite(height) ||
        width <= 0 ||
        height <= 0
    )
        throw cannotDisplay("This page has invalid dimensions.");
    return { width, height };
}

/** Keep selectable text bounded too; file text is handed only to PDF.js textContent. */
function boundedText(
    source: ReadableStream,
    maxRuns: number,
    maxCharacters: number,
    kept: TextRun[],
): ReadableStream {
    const reader = source.getReader();
    let runs = 0;
    let characters = 0;
    let stopped = false;
    return new ReadableStream({
        async pull(controller) {
            try {
                const { value, done } = await reader.read();
                if (done) {
                    stopped = true;
                    controller.close();
                    return;
                }
                const items = [];
                for (const item of value.items) {
                    if (typeof item.str !== "string") continue;
                    if (runs >= maxRuns || characters >= maxCharacters) break;
                    const str = item.str.slice(0, maxCharacters - characters);
                    items.push({ ...item, str });
                    kept.push({ str, hasEOL: item.hasEOL });
                    runs += 1;
                    characters += str.length;
                }
                controller.enqueue({ ...value, items });
                if (runs >= maxRuns || characters >= maxCharacters) {
                    stopped = true;
                    controller.close();
                    await reader.cancel();
                }
            } catch (error) {
                if (!stopped) controller.error(error);
            }
        },
        async cancel(reason) {
            stopped = true;
            await reader.cancel(reason);
        },
    });
}

const DEFAULT_PAGE_SIZE: PageSize = { width: 612, height: 792 };

function pageAt(pages: PageFrame[], position: number): number {
    let low = 0;
    let high = pages.length - 1;
    while (low < high) {
        const middle = Math.floor((low + high + 1) / 2);
        const page = pages[middle];
        if (page && page.top <= position) low = middle;
        else high = middle - 1;
    }
    return low;
}

function readingPage(layout: Layout, top: number, height: number): number {
    // The final page can be fully visible before its top reaches the viewport.
    if (layout.pages.length > 1 && top > 0 && top + height >= layout.height - 1)
        return layout.pages.length - 1;
    return pageAt(layout.pages, top + PAGE_GAP);
}

function PdfPage({
    document,
    number,
    name,
    frame,
    pixelBudget,
    textRunBudget,
    textCharacterBudget,
    onMeasure,
    onReady,
    received,
    needle,
    match,
    visit,
    onVisit,
}: {
    document: PDFDocumentProxy;
    number: number;
    name: string;
    frame: PageFrame;
    pixelBudget: number;
    textRunBudget: number;
    textCharacterBudget: number;
    onMeasure: (number: number, size: PageSize) => void;
    onReady: () => void;
    received: number;
    /** What to mark on this page, and which match is the current one. */
    needle: string;
    match: number | null;
    visit: number;
    onVisit: (visit: number, mark: HTMLElement) => void;
}) {
    const canvas = useRef<HTMLCanvasElement>(null);
    const textContainer = useRef<HTMLDivElement>(null);
    const [busy, setBusy] = useState(true);
    const [error, setError] = useState("");
    const [textUnavailable, setTextUnavailable] = useState(false);
    const [imageLost, setImageLost] = useState(false);
    const [drawnText, setDrawnText] = useState<DrawnText | null>(null);
    useLayoutEffect(() => {
        if (!drawnText || !needle) return;
        const marks = markMatches(drawnText, needle, match);
        if (marks.current) onVisit(visit, marks.current);
        return marks.clear;
    }, [drawnText, needle, match, visit, onVisit]);
    useEffect(() => {
        let cancelled = false;
        let page: PDFPageProxy | undefined;
        let render: RenderTask | undefined;
        let textLayer: TextLayer | undefined;
        const target = canvas.current;
        const text = textContainer.current;
        setBusy(true);
        setError("");
        setTextUnavailable(false);
        setImageLost(false);
        setDrawnText(null);
        void (async () => {
            page = await document.getPage(number);
            if (cancelled || !target || !text) {
                page.cleanup();
                return;
            }
            const base = pageSize(page);
            onMeasure(number, base);
            const viewport = page.getViewport({
                scale: frame.width / base.width,
            });
            // Visible pages share ten million backing pixels (40 MB RGBA), with a
            // two-million-pixel per-page ceiling. More pages may fit at low zoom.
            // Large zoom levels retain CSS size while reducing backing resolution.
            const outputScale = Math.min(
                window.devicePixelRatio || 1,
                2,
                Math.sqrt(pixelBudget / (viewport.width * viewport.height)),
                MAX_CANVAS_SIDE / viewport.width,
                MAX_CANVAS_SIDE / viewport.height,
            );
            target.width = Math.min(
                pixelBudget,
                Math.max(1, Math.floor(viewport.width * outputScale)),
            );
            target.height = Math.min(
                Math.floor(pixelBudget / target.width),
                Math.max(1, Math.floor(viewport.height * outputScale)),
            );
            render = page.render({
                canvas: target,
                viewport,
                transform: [
                    target.width / viewport.width,
                    0,
                    0,
                    target.height / viewport.height,
                    0,
                    0,
                ],
            });
            await render.promise;
            if (cancelled) return;
            setBusy(false);
            onReady();
            text.style.setProperty(
                "--total-scale-factor",
                String(viewport.scale * viewport.userUnit),
            );
            const runs: TextRun[] = [];
            textLayer = new TextLayer({
                container: text,
                viewport,
                textContentSource: boundedText(
                    page.streamTextContent(),
                    textRunBudget,
                    textCharacterBudget,
                    runs,
                ),
            });
            try {
                await textLayer.render();
                if (!cancelled)
                    setDrawnText({ elements: textLayer.textDivs, runs });
            } catch {
                if (!cancelled) setTextUnavailable(true);
            }
            const lost = !cancelled && (await lostPageImage(page, target));
            if (!cancelled) setImageLost(lost);
        })().catch((error) => {
            if (!cancelled) {
                setError(
                    error instanceof ApiError
                        ? error.message
                        : "This page could not be shown.",
                );
                setBusy(false);
            }
        });
        return () => {
            cancelled = true;
            render?.cancel();
            textLayer?.cancel();
            text?.replaceChildren();
            if (target) {
                target.width = 0;
                target.height = 0;
            }
            // PDF.js defers cleanup if another render of this page is still active.
            void (render?.promise ?? Promise.resolve())
                .catch(() => {})
                .then(() => page?.cleanup());
        };
    }, [
        document,
        number,
        frame.width,
        pixelBudget,
        textRunBudget,
        textCharacterBudget,
        onMeasure,
        onReady,
    ]);
    return (
        <div
            className="pdf-page"
            data-page-number={number}
            role="group"
            aria-label={"Page " + number}
            aria-busy={busy}
            style={{
                top: frame.top,
                width: frame.width,
                height: frame.height,
            }}
        >
            {busy && (
                <div className="pdf-page-loading" role="status">
                    <Spinner /> Loading page {number}…
                    {received > 0 && (
                        <span>
                            {(received / 1024 / 1024).toFixed(1)} MiB received
                            for this PDF
                        </span>
                    )}
                </div>
            )}
            {error && (
                <div className="pdf-page-error">
                    <ErrorNotice message={error} />
                    <p>
                        Download the original to open this page on your device.
                    </p>
                </div>
            )}
            {imageLost && (
                <p className="pdf-page-notice" role="note">
                    The image on this page could not be shown. It may be too
                    large to preview. Download the original to see it.
                </p>
            )}
            {textUnavailable && (
                <span className="sr-only">
                    Text selection is unavailable on this page. Download the
                    original for other reading options.
                </span>
            )}
            <canvas
                ref={canvas}
                role="img"
                aria-label={name + ", page " + number}
                hidden={busy || !!error}
            />
            <div
                ref={textContainer}
                className="pdf-text-layer"
                role="group"
                aria-label={"Selectable text, page " + number}
                hidden={busy || !!error}
            />
        </div>
    );
}

export default function PdfPreview({
    fileId,
    progressMode,
    url,
    shared,
    name,
    size,
    toolbarTarget,
    onAccessFailure,
    onReceiving,
}: {
    fileId: string;
    progressMode: ReaderProgressMode | null;
    url: string;
    /** Whether a visitor reads this through a link. */
    shared: boolean;
    name: string;
    size: number;
    toolbarTarget: HTMLElement | null;
    /** A visitor's access ended. The preview dialog replaces this viewer. */
    onAccessFailure: (error: unknown) => void;
    /** Whether a part of the file is still on its way. */
    onReceiving?: (receiving: boolean) => void;
}) {
    const [toolsOpen, setToolsOpen] = useState(false);
    const compact = useMediaQuery(COMPACT_PDF_QUERY, false, {
        getInitialValueInEffect: false,
    });
    const toolsId = useId();
    const [document, setDocument] = useState<PDFDocumentProxy | null>(null);
    const documentRef = useRef(document);
    documentRef.current = document;
    const onReceivingRef = useRef(onReceiving);
    onReceivingRef.current = onReceiving;
    const onAccessFailureRef = useRef(onAccessFailure);
    onAccessFailureRef.current = onAccessFailure;
    const [sizes, setSizes] = useState<Map<number, PageSize>>(new Map());
    const [busy, setBusy] = useState(true);
    const [received, setReceived] = useState(0);
    const [firstPaint, setFirstPaint] = useState(false);
    const onReady = useCallback(() => setFirstPaint(true), []);
    const [error, setError] = useState<PdfFailureNotice | null>(null);
    // A read that ran out of retries. The document and its drawn pages stay.
    const [readProblem, setReadProblem] = useState("");
    const retryReads = useRef<(() => void) | null>(null);
    const [attempt, setAttempt] = useState(0);
    const [savedPage, setSavedPage] = useState<PdfPosition | null>(null);
    const [progressReady, setProgressReady] = useState(false);
    const [progressNotice, setProgressNotice] = useState("");
    const progressRead = useRef<AbortController | null>(null);
    const readerProgress = useRef<ReaderProgress<"pdf"> | null>(null);
    const scrollIntent = useRef<{ top: number; page: number } | null>(null);
    const previousProgressMode = useRef(progressMode);
    const navigated = useRef(false);
    const restored = useRef(false);
    const lastSaved = useRef("");
    const currentPage = useRef(1);
    const closeProgress = useRef<(() => void) | null>(null);
    // Capture scroll before ref detachment, including a pending animation frame.
    useLayoutEffect(() => () => closeProgress.current?.(), [fileId, url, size]);
    useEffect(() => {
        const controller = new AbortController();
        progressRead.current = controller;
        const previous = previousProgressMode.current;
        previousProgressMode.current = progressMode;
        if (
            progressMode === "server" &&
            (previous === "share" || previous === "demo")
        )
            navigated.current = false;
        restored.current = false;
        lastSaved.current = "";
        setSavedPage(null);
        setProgressReady(false);
        setProgressNotice("");
        const progress = createReaderProgress({
            fileId,
            kind: "pdf",
            mode: progressMode,
            onProblem: setProgressNotice,
        });
        readerProgress.current = progress;
        if (progressMode === "server" && navigated.current) {
            setProgressReady(true);
        } else if (progressMode === "server") {
            void progress
                .load(controller.signal)
                .then((saved) => {
                    if (controller.signal.aborted) return;
                    setSavedPage(saved);
                    setProgressReady(true);
                })
                .catch(() => {
                    if (controller.signal.aborted) return;
                    setProgressReady(true);
                    setProgressNotice(
                        "Saved PDF page is unavailable. Reading still works; navigate to choose a new saved page.",
                    );
                });
        } else if (progressMode === "share" || progressMode === "demo") {
            void progress
                .load(controller.signal)
                .then((saved) => {
                    if (controller.signal.aborted) return;
                    setSavedPage(saved);
                    setProgressReady(true);
                })
                .catch(() => {
                    if (!controller.signal.aborted) setProgressReady(true);
                });
        } else if (progressMode === "unavailable") {
            setProgressReady(true);
            setProgressNotice(
                "PDF resume access could not be checked. Reading still works; reopen the PDF to check again.",
            );
        }
        const closingSnapshot = () => {
            const count = documentRef.current?.numPages;
            const layout = layoutRef.current;
            if (
                !navigated.current ||
                !restored.current ||
                !count ||
                layout.pages.length !== count
            )
                return undefined;
            const page = scroll.current
                ? readingPage(
                      layout,
                      scroll.current.scrollTop,
                      scroll.current.clientHeight,
                  ) + 1
                : currentPage.current;
            currentPage.current = page;
            return { page_number: page, page_count: count };
        };
        const close = () => {
            if (readerProgress.current === progress)
                readerProgress.current = null;
            progress.close(closingSnapshot());
        };
        const pagehide = (event: PageTransitionEvent) => {
            progress.pagehide(event.persisted, closingSnapshot());
        };
        closeProgress.current = close;
        window.addEventListener("pagehide", pagehide);
        return () => {
            controller.abort();
            close();
            window.removeEventListener("pagehide", pagehide);
        };
    }, [fileId, progressMode, url, size]);
    const cancelPageRestore = () => {
        progressRead.current?.abort();
        setProgressReady(true);
    };
    const choosePosition = () => {
        scrollIntent.current = null;
        navigated.current = true;
        cancelPageRestore();
        readerProgress.current?.observeActivation(true);
        void readerProgress.current?.start();
    };
    const [zoom, setZoom] = useState<number | null>(null);
    const [passwordChallenge, setPasswordChallenge] = useState<{
        reason: "required" | "incorrect";
    } | null>(null);
    const passwordReason = passwordChallenge?.reason ?? null;
    const [password, setPassword] = useState("");
    const passwordInput = useRef<HTMLInputElement>(null);
    const openingError = useRef<HTMLDivElement>(null);
    const providePassword = useRef<((value: string) => void) | null>(null);
    const cancelOpening = useRef<(() => void) | null>(null);
    useEffect(() => {
        if (passwordChallenge) passwordInput.current?.focus();
    }, [passwordChallenge]);
    useEffect(() => {
        if (error) openingError.current?.focus();
    }, [error]);

    function unlock(event: FormEvent) {
        event.preventDefault();
        const provide = providePassword.current;
        if (!provide || !password) return;
        providePassword.current = null;
        setPasswordChallenge(null);
        setPassword("");
        provide(password);
    }
    const [fit, setFit] = useState<"width" | "page">("width");
    const [view, setView] = useState({ top: 0, width: 800, height: 700 });
    const viewRef = useRef(view);
    viewRef.current = view;
    const scroll = useRef<HTMLDivElement>(null);
    const layoutRef = useRef<Layout>({ pages: [], width: 0, height: 0 });
    const anchor = useRef<Anchor | null>(null);
    const animation = useRef(0);
    const pagesElement = useRef<HTMLDivElement>(null);
    const sizesRef = useRef(sizes);
    sizesRef.current = sizes;
    const zoomRef = useRef(zoom);
    zoomRef.current = zoom;
    const shownPages = useRef({ first: 0, last: 0 });
    const isShown = useCallback(
        (page: number) =>
            page >= shownPages.current.first && page <= shownPages.current.last,
        [],
    );
    const [outlineOpen, setOutlineOpen] = useState(false);
    const search = usePdfSearch(
        document,
        scroll,
        currentPage,
        isShown,
        toolsOpen || outlineOpen,
    );
    const syncView = useCallback(() => {
        const target = scroll.current;
        if (!target) return;
        setView((old) => {
            const next = {
                top: target.scrollTop,
                width: target.clientWidth,
                height: target.clientHeight,
            };
            return old.top === next.top &&
                old.width === next.width &&
                old.height === next.height
                ? old
                : next;
        });
    }, []);
    const rememberAnchor = useCallback(() => {
        const target = scroll.current;
        const pages = layoutRef.current.pages;
        if (!target || !pages.length || anchor.current) return;
        const index = pageAt(pages, target.scrollTop);
        const page = pages[index];
        if (!page) return;
        anchor.current = {
            index,
            fraction: (target.scrollTop - page.top) / page.height,
        };
    }, []);
    const measure = useCallback(
        (number: number, size: PageSize) => {
            setSizes((old) => {
                const previous = old.get(number);
                if (
                    previous?.width === size.width &&
                    previous?.height === size.height
                )
                    return old;
                rememberAnchor();
                return new Map(old).set(number, size);
            });
        },
        [rememberAnchor],
    );

    useEffect(() => {
        const controller = new AbortController();
        let task: PDFDocumentLoadingTask | undefined;
        let reader: PdfRangeReader | undefined;
        const expireSession = sessionExpiryHandler();
        const fail = (error: unknown) => {
            if (controller.signal.aborted) return;
            if (error instanceof PdfReadError && error.failure === "access") {
                if (shared) onAccessFailureRef.current(error);
                else expireSession(error.status);
            }
            setError(pdfFailureNotice(error));
            setReadProblem("");
            setBusy(false);
            setDocument(null);
            setPasswordChallenge(null);
            setPassword("");
            providePassword.current = null;
            controller.abort();
            reader?.close();
            void task
                ?.destroy()
                .then(() => TextLayer.cleanup())
                .catch(() => {});
        };
        setBusy(true);
        navigated.current = false;
        restored.current = false;
        setFirstPaint(false);
        setReceived(0);
        setError(null);
        setReadProblem("");
        setPasswordChallenge(null);
        setPassword("");
        providePassword.current = null;
        cancelOpening.current = () =>
            fail(new ApiError("PDF opening cancelled."));
        setDocument(null);
        setSizes(new Map());
        setZoom(null);
        setFit("width");
        anchor.current = null;
        if (scroll.current) scroll.current.scrollTop = 0;
        void (async () => {
            checkPdfSize(size);
            reader = new PdfRangeReader(url, size, {
                progress: (value) => {
                    if (!controller.signal.aborted) setReceived(value);
                },
                reading: (active) => {
                    if (!controller.signal.aborted)
                        onReceivingRef.current?.(active);
                },
                trouble: (problem) => {
                    if (!controller.signal.aborted)
                        setReadProblem(problem?.message ?? "");
                },
            });
            const ranges = reader;
            retryReads.current = () => ranges.retry();
            ranges.open();
            const transport = new (class extends PDFDataRangeTransport {
                requestDataRange(begin: number, end: number) {
                    void ranges
                        .read(begin, end)
                        .then((bytes) => {
                            if (!controller.signal.aborted)
                                this.onDataRange(begin, bytes);
                        })
                        .catch(fail);
                }
                abort() {
                    ranges.close();
                }
            })(size, null);
            task = getDocument({
                range: transport,
                rangeChunkSize: PDF_RANGE_CHUNK_BYTES,
                disableStream: true,
                disableAutoFetch: true,
                enableXfa: false,
                useWorkerFetch: true,
                useSystemFonts: false,
                cMapUrl: PDF_RESOURCE_BASE + "cmaps/",
                cMapPacked: true,
                standardFontDataUrl: PDF_RESOURCE_BASE + "standard_fonts/",
                wasmUrl: PDF_RESOURCE_BASE + "wasm/",
                iccUrl: PDF_RESOURCE_BASE + "iccs/",
                maxImageSize: largestImagePixels(),
                canvasMaxAreaInBytes: 16777216,
            });
            task.onPassword = (
                provide: (value: string) => void,
                reason: number,
            ) => {
                if (controller.signal.aborted) return;
                providePassword.current = provide;
                setPassword("");
                setPasswordChallenge({
                    reason:
                        reason === PasswordResponses.INCORRECT_PASSWORD
                            ? "incorrect"
                            : "required",
                });
            };
            const loaded = await task.promise;
            if (loaded.numPages > MAX_PDF_PAGES)
                throw cannotDisplay("PDF preview is limited to 10,000 pages.");
            const first = await loaded.getPage(1);
            if (controller.signal.aborted) return;
            setSizes(new Map([[1, pageSize(first)]]));
            setDocument(loaded);
            setBusy(false);
        })().catch(fail);
        return () => {
            controller.abort();
            providePassword.current = null;
            cancelOpening.current = null;
            retryReads.current = null;
            reader?.close();
            void task
                ?.destroy()
                .then(() => TextLayer.cleanup())
                .catch(() => {});
        };
    }, [url, shared, size, attempt]);

    useEffect(() => {
        const retry = () => retryReads.current?.();
        window.addEventListener("online", retry);
        return () => window.removeEventListener("online", retry);
    }, []);

    const firstSize = sizes.get(1) ?? DEFAULT_PAGE_SIZE;
    const fitWidth = Math.max(64, Math.min(view.width - 32, PDF_READING_WIDTH));
    const fitHeight = Math.max(64, view.height - 32);
    const layout = useMemo<Layout>(() => {
        if (!document) return { pages: [], width: view.width, height: 0 };
        const fallbackSize = sizes.get(1) ?? DEFAULT_PAGE_SIZE;
        let top = 16;
        let width = view.width;
        const pages = Array.from({ length: document.numPages }, (_, index) => {
            const base = sizes.get(index + 1) ?? fallbackSize;
            const pageScale =
                zoom ??
                (fit === "page"
                    ? Math.min(fitWidth / base.width, fitHeight / base.height)
                    : fitWidth / base.width);
            const frame = {
                top,
                width: base.width * pageScale,
                height: Math.max(1, base.height * pageScale),
            };
            top += frame.height + PAGE_GAP;
            width = Math.max(width, frame.width + 32);
            return frame;
        });
        return { pages, width, height: Math.max(0, top - PAGE_GAP + 16) };
    }, [document, sizes, fitWidth, fitHeight, fit, zoom, view.width]);
    layoutRef.current = layout;
    useLayoutEffect(() => {
        const target = scroll.current;
        const remembered = anchor.current;
        const rememberedPage = remembered
            ? layout.pages[remembered.index]
            : undefined;
        if (target && remembered && rememberedPage) {
            scrollIntent.current = null;
            const { fraction, across, view } = remembered;
            target.scrollTop = Math.max(
                0,
                rememberedPage.top +
                    fraction * rememberedPage.height -
                    (view?.y ?? 0),
            );
            if (across !== undefined)
                target.scrollLeft = Math.max(
                    0,
                    (layout.width - rememberedPage.width) / 2 +
                        across * rememberedPage.width -
                        (view?.x ?? 0),
                );
            anchor.current = null;
        }
        syncView();
    }, [layout, syncView]);

    useEffect(() => {
        const target = scroll.current;
        if (!target) return;
        const observer = new ResizeObserver(() => {
            if (target.clientWidth !== viewRef.current.width) rememberAnchor();
            syncView();
        });
        observer.observe(target);
        syncView();
        return () => {
            observer.disconnect();
            cancelAnimationFrame(animation.current);
        };
    }, [rememberAnchor, syncView]);

    const current = readingPage(layout, view.top, view.height);
    currentPage.current = current + 1;
    useLayoutEffect(() => {
        if (
            !document ||
            !progressReady ||
            restored.current ||
            !layout.pages.length ||
            view.width <= 0 ||
            view.height <= 0 ||
            view.width !== scroll.current?.clientWidth ||
            view.height !== scroll.current?.clientHeight
        )
            return;
        restored.current = true;
        if (navigated.current || !savedPage) return;
        const page = pdfResumePage(savedPage, document.numPages);
        if (page === null) {
            setProgressNotice(
                "The saved page belongs to a different PDF page count. Reading starts at page 1.",
            );
            return;
        }
        const resumePage = layout.pages[page - 1];
        if (!resumePage) return;
        scrollIntent.current = null;
        scroll.current?.scrollTo({ top: resumePage.top });
        syncView();
    }, [
        document,
        progressReady,
        savedPage,
        layout,
        syncView,
        view.width,
        view.height,
    ]);
    useEffect(() => {
        if (
            !document ||
            !firstPaint ||
            !progressReady ||
            !restored.current ||
            !navigated.current
        )
            return;
        const page = current + 1;
        const key = page + ":" + document.numPages;
        if (lastSaved.current === key) return;
        lastSaved.current = key;
        void readerProgress.current?.start();
        void readerProgress.current?.save({
            page_number: page,
            page_count: document.numPages,
        });
    }, [current, document, firstPaint, progressReady, progressMode, fileId]);
    const currentSize = sizes.get(current + 1) ?? firstSize;
    const scale =
        zoom ??
        (fit === "page"
            ? Math.min(
                  fitWidth / currentSize.width,
                  fitHeight / currentSize.height,
              )
            : fitWidth / currentSize.width);
    function fitView(mode: "width" | "page") {
        rememberAnchor();
        if (mode === "page") anchor.current = { index: current, fraction: 0 };
        if (scroll.current) scroll.current.scrollLeft = 0;
        setFit(mode);
        setZoom(null);
        closeMenu();
    }
    function closeMenu() {
        // The phone options sheet stays open for repeated changes; the desktop menu closes.
        if (compact) return;
        setToolsOpen(false);
    }
    let firstVisible = layout.pages.length ? pageAt(layout.pages, view.top) : 0;
    const firstVisiblePage = layout.pages[firstVisible];
    if (
        firstVisiblePage &&
        firstVisible < layout.pages.length - 1 &&
        firstVisiblePage.top + firstVisiblePage.height <= view.top
    )
        firstVisible += 1;
    let lastVisible = layout.pages.length
        ? pageAt(layout.pages, view.top + view.height)
        : 0;
    const lastVisiblePage = layout.pages[lastVisible];
    if (
        lastVisiblePage &&
        lastVisible > firstVisible &&
        lastVisiblePage.top >= view.top + view.height
    )
        lastVisible -= 1;
    const visibleCount = Math.max(1, lastVisible - firstVisible + 1);
    // Five is an overscan target, never a cap on pages that intersect the view.
    const targetCount = Math.max(
        firstPaint ? OVERSCAN_PAGE_TARGET : 1,
        visibleCount,
    );
    // Readers mostly move forward: keep one page behind, spend the rest ahead.
    const start = Math.max(
        0,
        Math.min(
            firstVisible - Math.min(1, targetCount - visibleCount),
            layout.pages.length - targetCount,
        ),
    );
    const activePages = layout.pages.slice(start, start + targetCount);
    const activeCount = Math.max(1, activePages.length);
    const pixelBudget = Math.min(
        MAX_PAGE_PIXELS,
        Math.floor(MAX_TOTAL_PIXELS / activeCount),
    );
    const textRunBudget = Math.min(
        MAX_TEXT_RUNS,
        Math.floor(MAX_TOTAL_TEXT_RUNS / activeCount),
    );
    const textCharacterBudget = Math.min(
        MAX_TEXT_CHARACTERS,
        Math.floor(MAX_TOTAL_TEXT_CHARACTERS / activeCount),
    );
    function setScale(next: number | null) {
        const normalized =
            next === null ? null : Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, next));
        if (normalized === zoom) return;
        rememberAnchor();
        setZoom(normalized);
    }
    function goToPage(page: number, fraction = 0) {
        const destination = layout.pages[page - 1];
        if (!destination || !scroll.current) return;
        choosePosition();
        // A new layout on its way must keep this page, not the one before it.
        if (anchor.current) anchor.current = { index: page - 1, fraction };
        scroll.current.scrollTo({
            top: destination.top + fraction * destination.height,
        });
        syncView();
    }
    const goToPageRef = useRef(goToPage);
    goToPageRef.current = goToPage;
    shownPages.current = { first: start + 1, last: start + activePages.length };

    const match = search.state.current;
    const matchPage = match?.page ?? 0;
    const matchVisit = match?.visit ?? 0;
    const matchOnScreen =
        matchPage - 1 >= firstVisible && matchPage - 1 <= lastVisible;
    /** The last match that was brought into view. */
    const visited = useRef(0);
    const matchOnScreenRef = useRef(matchOnScreen);
    matchOnScreenRef.current = matchOnScreen;
    useEffect(() => {
        // Its text may not be drawn yet; the page then moves on to the match.
        if (
            matchVisit &&
            matchVisit !== visited.current &&
            !matchOnScreenRef.current
        )
            goToPageRef.current(matchPage);
    }, [matchVisit, matchPage]);
    const showMatch = useCallback(
        (visit: number, mark: HTMLElement) => {
            const target = scroll.current;
            if (!target || visited.current === visit) return;
            visited.current = visit;
            const area = target.getBoundingClientRect();
            const place = mark.getBoundingClientRect();
            const up = place.top - area.top;
            const left = place.left - area.left;
            // Keep clear of the search field, which covers the top.
            if (up < MATCH_MARGIN) target.scrollTop += up - MATCH_MARGIN;
            else if (place.bottom > area.bottom - MATCH_MARGIN / 2)
                target.scrollTop += up - area.height * 0.4;
            if (left < 0 || place.right > area.right)
                target.scrollLeft += left - area.width * 0.3;
            syncView();
        },
        [syncView],
    );

    const hasDocument = document !== null;
    useEffect(() => {
        const area = scroll.current;
        const content = pagesElement.current;
        if (!area || !content || !hasDocument) return;
        let held: { index: number; scale: number } & Pick<
            Anchor,
            "fraction" | "across"
        >;
        return followPinch(area, content, {
            begin(center) {
                const box = content.getBoundingClientRect();
                const { pages, width } = layoutRef.current;
                const y = center.y - box.top;
                const index = pageAt(pages, y);
                const page = pages[index];
                if (!page) return null;
                const natural =
                    sizesRef.current.get(index + 1) ??
                    sizesRef.current.get(1) ??
                    DEFAULT_PAGE_SIZE;
                const scale = page.width / natural.width;
                held = {
                    index,
                    scale,
                    fraction: (y - page.top) / page.height,
                    across:
                        (center.x - box.left - (width - page.width) / 2) /
                        page.width,
                };
                return { least: MIN_ZOOM / scale, most: MAX_ZOOM / scale };
            },
            zoom(change, center) {
                const { scale, ...place } = held;
                const box = area.getBoundingClientRect();
                const next = Math.min(
                    MAX_ZOOM,
                    Math.max(MIN_ZOOM, scale * change),
                );
                if (next === zoomRef.current) return;
                anchor.current = {
                    ...place,
                    view: { x: center.x - box.left, y: center.y - box.top },
                };
                setZoom(next);
            },
        });
    }, [hasDocument]);

    const [outline, setOutline] = useState<PdfOutline | null>(null);
    const [outlineProblem, setOutlineProblem] = useState("");
    useEffect(() => {
        setOutline(null);
        setOutlineOpen(false);
        setOutlineProblem("");
        // The first page comes before a list that few readers open.
        if (!document || !firstPaint) return;
        let closed = false;
        document
            .getOutline()
            .then((items) => {
                const found = readOutline(items);
                if (!closed && found.entries.length) setOutline(found);
            })
            // A damaged outline is the same as none.
            .catch(() => {});
        return () => {
            closed = true;
        };
    }, [document, firstPaint]);
    async function openEntry({ destination }: OutlineEntry) {
        if (!document || !destination) return;
        setOutlineProblem("");
        const place = await findPlace(document, destination).catch(() => null);
        if (documentRef.current !== document) return;
        if (!place) {
            setOutlineProblem("This PDF does not say where this entry leads.");
            return;
        }
        setOutlineOpen(false);
        goToPageRef.current(place.page, place.top);
    }
    function noteScrollIntent() {
        const target = scroll.current;
        if (target && !scrollIntent.current)
            scrollIntent.current = {
                top: target.scrollTop,
                page: readingPage(
                    layout,
                    target.scrollTop,
                    target.clientHeight,
                ),
            };
    }
    const zoomText = document ? Math.round(scale * 100) + "%" : "—";
    const zoomLabel = (
        <span className="pdf-zoom" aria-hidden="true">
            {zoomText}
        </span>
    );
    const zoomOut = (
        <button
            className="icon-button"
            aria-label="Zoom Out"
            title="Zoom out"
            disabled={!document || scale <= MIN_ZOOM}
            onClick={() => setScale(scale - 0.25)}
        >
            <Minus size={18} aria-hidden="true" />
        </button>
    );
    const zoomIn = (
        <button
            className="icon-button"
            aria-label="Zoom in"
            title="Zoom in"
            disabled={!document || scale >= MAX_ZOOM}
            onClick={() => setScale(scale + 0.25)}
        >
            <Plus size={18} aria-hidden="true" />
        </button>
    );
    return (
        <div className="pdf-preview">
            {toolbarTarget &&
                createPortal(
                    <div className="pdf-controls">
                        <div
                            className="reader-navigation"
                            role="group"
                            aria-label="Page navigation"
                        >
                            <button
                                className="icon-button"
                                aria-label="Previous page"
                                title="Previous page"
                                disabled={!document || current === 0}
                                onClick={() => goToPage(current)}
                            >
                                <ChevronLeft size={20} />
                            </button>
                            <label
                                className="sr-only"
                                htmlFor={toolsId + "-page"}
                            >
                                Page
                            </label>
                            <PageJump
                                id={toolsId + "-page"}
                                current={current + 1}
                                total={document?.numPages ?? 0}
                                onJump={goToPage}
                            />
                            <span
                                className="reader-position"
                                aria-live="polite"
                            >
                                {document && (
                                    <>
                                        <span className="sr-only">
                                            {current + 1}
                                        </span>{" "}
                                        / {document.numPages}
                                    </>
                                )}
                            </span>
                            <button
                                className="icon-button"
                                aria-label="Next page"
                                title="Next page"
                                disabled={
                                    !document ||
                                    current >= document.numPages - 1
                                }
                                onClick={() => goToPage(current + 2)}
                            >
                                <ChevronRight size={20} />
                            </button>
                        </div>
                        <span
                            className="sr-only"
                            id={toolsId + "-zoom"}
                            role="status"
                            aria-label="PDF zoom"
                        >
                            {zoomText}
                        </span>
                        <div className="pdf-toolbar">
                            <div className="inline-actions">
                                <button
                                    type="button"
                                    className="icon-button"
                                    aria-label="Find in PDF"
                                    aria-pressed={search.open}
                                    title="Find in PDF (Ctrl+F)"
                                    disabled={!document}
                                    onClick={
                                        search.open ? search.close : search.show
                                    }
                                >
                                    <Search size={18} aria-hidden="true" />
                                </button>
                                {outline && (
                                    <Popover
                                        open={outlineOpen}
                                        onOpenChange={(open) => {
                                            setOutlineOpen(open);
                                            setOutlineProblem("");
                                        }}
                                    >
                                        <PopoverTrigger
                                            className="icon-button"
                                            aria-label="Outline"
                                            title="Outline"
                                        >
                                            <ListTree
                                                size={18}
                                                aria-hidden="true"
                                            />
                                        </PopoverTrigger>
                                        <PopoverContent
                                            className="pdf-view-options pdf-outline"
                                            align="end"
                                            sideOffset={8}
                                            collisionPadding={12}
                                            keepMounted
                                        >
                                            <PopoverTitle>Outline</PopoverTitle>
                                            <PdfOutlineList
                                                outline={outline}
                                                problem={outlineProblem}
                                                onOpen={(entry) =>
                                                    void openEntry(entry)
                                                }
                                            />
                                        </PopoverContent>
                                    </Popover>
                                )}
                            </div>
                        </div>
                        <Popover open={toolsOpen} onOpenChange={setToolsOpen}>
                            <div className="pdf-toolbar">
                                <div className="inline-actions">
                                    {!compact && zoomOut}
                                    <PopoverTrigger
                                        className={
                                            compact
                                                ? "icon-button pdf-options-toggle"
                                                : "pdf-zoom-toggle"
                                        }
                                        aria-label="PDF View Options"
                                        aria-describedby={toolsId + "-zoom"}
                                        title="Zoom and fit"
                                    >
                                        {compact ? (
                                            <ZoomIn
                                                size={20}
                                                aria-hidden="true"
                                            />
                                        ) : (
                                            <>
                                                {zoomLabel}
                                                <ChevronDown
                                                    size={14}
                                                    aria-hidden="true"
                                                />
                                            </>
                                        )}
                                    </PopoverTrigger>
                                    {!compact && zoomIn}
                                </div>
                            </div>
                            <PopoverContent
                                className="pdf-view-options"
                                data-compact={compact || undefined}
                                align="end"
                                sideOffset={8}
                                collisionPadding={12}
                                keepMounted
                            >
                                <PopoverTitle className="sr-only">
                                    PDF View Options
                                </PopoverTitle>
                                {compact && (
                                    <div className="inline-actions">
                                        {zoomOut}
                                        {zoomLabel}
                                        {zoomIn}
                                    </div>
                                )}
                                <div className="pdf-view-presets">
                                    {(
                                        [
                                            ["width", "Fit Width", "Fit width"],
                                            ["page", "Fit Page", "Fit page"],
                                        ] as const
                                    ).map(([mode, label, text]) => (
                                        <button
                                            key={mode}
                                            type="button"
                                            className="view-menu-item pdf-fit"
                                            aria-label={label}
                                            aria-pressed={
                                                zoom === null && fit === mode
                                            }
                                            disabled={!document}
                                            onClick={() => fitView(mode)}
                                        >
                                            <Check
                                                size={16}
                                                aria-hidden="true"
                                            />
                                            {text}
                                        </button>
                                    ))}
                                    <hr />
                                    {ZOOM_PRESETS.map((value) => (
                                        <button
                                            key={value}
                                            type="button"
                                            className="view-menu-item"
                                            aria-pressed={zoom === value}
                                            disabled={!document}
                                            onClick={() => {
                                                setScale(value);
                                                closeMenu();
                                            }}
                                        >
                                            <Check
                                                size={16}
                                                aria-hidden="true"
                                            />
                                            {value * 100}%
                                        </button>
                                    ))}
                                </div>
                            </PopoverContent>
                        </Popover>
                    </div>,
                    toolbarTarget,
                )}
            {progressNotice && (
                <p className="pdf-progress-notice" role="status">
                    {progressNotice}
                </p>
            )}
            {passwordReason && (
                <form
                    className="pdf-password"
                    onSubmit={unlock}
                    aria-labelledby={toolsId + "-password-title"}
                >
                    <h2 id={toolsId + "-password-title"}>
                        Password-Protected PDF
                    </h2>
                    <p>Enter the document password to open it.</p>
                    <label htmlFor={toolsId + "-password"}>PDF Password</label>
                    <input
                        ref={passwordInput}
                        id={toolsId + "-password"}
                        type="password"
                        value={password}
                        autoComplete="off"
                        required
                        onChange={(event) => setPassword(event.target.value)}
                        aria-describedby={
                            passwordReason === "incorrect"
                                ? toolsId + "-password-error"
                                : undefined
                        }
                        aria-invalid={passwordReason === "incorrect"}
                    />
                    {passwordReason === "incorrect" && (
                        <p
                            className="error-notice"
                            role="alert"
                            id={toolsId + "-password-error"}
                        >
                            Incorrect password. Try again.
                        </p>
                    )}
                    <div className="inline-actions">
                        <button
                            type="button"
                            className="secondary-button"
                            onClick={() => cancelOpening.current?.()}
                        >
                            Cancel
                        </button>
                        <button
                            type="submit"
                            className="primary-button"
                            disabled={!password}
                        >
                            Open PDF
                        </button>
                    </div>
                </form>
            )}
            {readProblem && (
                <div className="pdf-read-problem" role="alert">
                    <span>{readProblem}</span>
                    <button
                        type="button"
                        className="secondary-button"
                        onClick={() => {
                            retryReads.current?.();
                            scroll.current?.focus({ preventScroll: true });
                        }}
                    >
                        Try again
                    </button>
                </div>
            )}
            {busy && !passwordReason && !readProblem && (
                <div className="preview-loading" role="status">
                    <Spinner /> Loading PDF…
                    {received > 0 && (
                        <span>
                            {(received / 1024 / 1024).toFixed(1)} MiB received
                        </span>
                    )}
                </div>
            )}
            {error && (
                <div
                    className="preview-pdf-error"
                    ref={openingError}
                    tabIndex={-1}
                >
                    <ErrorNotice message={error.message} />
                    {error.canDownload && (
                        <p>
                            Download the original to open this PDF on your
                            device.
                        </p>
                    )}
                    {error.canRetry && (
                        <button
                            type="button"
                            className="secondary-button"
                            onClick={() => setAttempt((value) => value + 1)}
                        >
                            Try again
                        </button>
                    )}
                </div>
            )}
            {search.open && !busy && !error && (
                <div className="pdf-find-place">
                    <PdfFindBar
                        input={search.input}
                        initial={search.lastQuery.current}
                        state={search.state}
                        onSearch={search.find}
                        onMove={search.move}
                        onClose={search.close}
                    />
                </div>
            )}
            <div
                className="pdf-scroll"
                ref={scroll}
                tabIndex={0}
                role="region"
                aria-label={name + " PDF pages"}
                hidden={busy || !!error}
                onPointerDown={noteScrollIntent}
                onWheel={noteScrollIntent}
                onTouchStart={noteScrollIntent}
                onKeyDown={(event) => {
                    if (
                        [
                            "ArrowUp",
                            "ArrowDown",
                            "PageUp",
                            "PageDown",
                            "Home",
                            "End",
                            " ",
                        ].includes(event.key)
                    )
                        noteScrollIntent();
                }}
                onScroll={() => {
                    const intent = scrollIntent.current;
                    const target = scroll.current;
                    if (intent && target && target.scrollTop !== intent.top) {
                        cancelPageRestore();
                        if (
                            readingPage(
                                layout,
                                target.scrollTop,
                                target.clientHeight,
                            ) !== intent.page
                        )
                            choosePosition();
                    }
                    cancelAnimationFrame(animation.current);
                    animation.current = requestAnimationFrame(syncView);
                }}
            >
                <div
                    className="pdf-pages"
                    ref={pagesElement}
                    style={{ width: layout.width, height: layout.height }}
                >
                    {activePages.map((frame, index) => (
                        <PdfPage
                            key={start + index + 1}
                            document={document!}
                            number={start + index + 1}
                            name={name}
                            frame={frame}
                            pixelBudget={pixelBudget}
                            textRunBudget={textRunBudget}
                            textCharacterBudget={textCharacterBudget}
                            onMeasure={measure}
                            onReady={onReady}
                            received={received}
                            needle={search.state.needle}
                            match={
                                match && matchPage === start + index + 1
                                    ? match.index
                                    : null
                            }
                            visit={
                                matchPage === start + index + 1 ? matchVisit : 0
                            }
                            onVisit={showMatch}
                        />
                    ))}
                </div>
            </div>
        </div>
    );
}

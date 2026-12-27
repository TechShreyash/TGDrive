import { ApiError } from "../../../shared/api";
import { FILE_MISSING } from "../../shares/shareOutcome";
import { CANNOT_DISPLAY, cannotDisplay } from "../previewFailure";
import { readBoundedResponse } from "../previewIO";

// PDF.js ChunkedStream allocates new Uint8Array(length), even in range mode.
// Bound its source buffer as well as fetched data and visible-page rendering.
export const MAX_PDF_SOURCE_BYTES = 256 * 1024 ** 2;
// Bound buffers held by active requests, not all bytes read during an opening.
// PDF.js itself retains its source buffer; a cumulative cap prevents valid large
// documents from opening even when very few HTTP bytes have arrived.
export const PDF_RANGE_BUFFER_BUDGET_BYTES = 64 * 1024 ** 2;
// To open a document, PDF.js reads the description of every page. A scanned PDF
// keeps each one beside its picture, so larger pieces would fetch the pictures.
export const PDF_RANGE_CHUNK_BYTES = 64 * 1024;
/** The start and the end of a larger file, fetched before PDF.js asks. */
export const PDF_OPENING_BYTES = 256 * 1024;
// Every request repeats the access checks and one network round trip, so waiting
// pieces that lie side by side are fetched together.
export const PDF_JOINED_BYTES = 1024 ** 2;
const HTTP_RANGE_BYTES = 4 * 1024 ** 2;
/** Up to this size the whole file arrives in one request. */
export const PDF_WHOLE_FILE_BYTES = HTTP_RANGE_BYTES;
export const PDF_PARALLEL_READS = 4;
/** Waits before a failed read is repeated without asking the reader. */
export const PDF_RETRY_DELAYS_MS = [1_000, 3_000];
/** The server may ask for a longer wait than anyone would sit through. */
const MAX_RETRY_WAIT_MS = 30_000;
/** A request may be slow, but not silent, for this long. */
const STALL_MS = 60_000;
const PROGRESS_STEP_BYTES = 256 * 1024;

/**
 * - access: the file or the permission to read it is gone.
 * - changed: the file was replaced; its earlier pages do not match.
 * - unsupported: the server cannot send parts of a file.
 * - missing: Telegram no longer has the file. The owner can restore it.
 * - busy, connection: worth trying again.
 */
export type PdfReadFailure =
    "access" | "changed" | "unsupported" | "missing" | "busy" | "connection";

const FAILURE_MESSAGES: Record<PdfReadFailure, string> = {
    access: "This PDF is no longer available or access has expired. Close the preview and check the share link or sign in again.",
    changed:
        "This PDF changed while reading. Close and reopen the preview to read the new version.",
    unsupported:
        "PDF preview needs byte-range responses. Download the original; the server did not return the requested section.",
    missing: "This PDF is missing from Telegram.",
    busy: "The server is busy, so part of this PDF could not load.",
    connection: "The connection was lost, so part of this PDF could not load.",
};

export class PdfReadError extends ApiError {
    readonly retryAfterMs: number;
    constructor(
        readonly failure: PdfReadFailure,
        {
            retryAfterMs = 0,
            status = 0,
            code = "",
            message = FAILURE_MESSAGES[failure],
        }: {
            retryAfterMs?: number;
            status?: number;
            code?: string;
            message?: string;
        } = {},
    ) {
        super(message, status, code);
        this.name = "PdfReadError";
        this.retryAfterMs = retryAfterMs;
    }
}

export type PdfFailureNotice = {
    message: string;
    canRetry: boolean;
    canDownload: boolean;
};

/** Offer only the actions that can help after this failure. */
export function pdfFailureNotice(error: unknown): PdfFailureNotice {
    if (error instanceof PdfReadError)
        return {
            message: error.message,
            canRetry: !["access", "changed"].includes(error.failure),
            canDownload: error.failure !== "access",
        };
    // PDF.js words its own errors for developers.
    if (error instanceof Error && error.name === "InvalidPDFException")
        error = cannotDisplay("This PDF is damaged and cannot be shown here.");
    return error instanceof ApiError
        ? {
              message: error.message,
              canRetry: error.status !== CANNOT_DISPLAY,
              canDownload: true,
          }
        : {
              message:
                  "This PDF could not open. Check your connection and try again.",
              canRetry: true,
              canDownload: true,
          };
}

export function checkPdfSize(size: number): void {
    if (!Number.isSafeInteger(size) || size <= 0)
        throw cannotDisplay(
            "This PDF has an invalid size. Download the original instead.",
        );
    if (size > MAX_PDF_SOURCE_BYTES)
        throw cannotDisplay(
            "PDF preview supports files up to 256 MiB to protect browser memory. Download the original to read larger files.",
        );
}

type Read = {
    begin: number;
    end: number;
    resolve: (bytes: Uint8Array) => void;
    reject: (error: unknown) => void;
};
type OpeningPart = { begin: number; end: number; bytes: Promise<Uint8Array> };

/** TGDrive's own error, or null for a proxy page shown while it restarts. */
async function serverAnswer(
    response: Response,
    signal: AbortSignal,
): Promise<{ detail: string; code: string } | null> {
    try {
        const body = await readBoundedResponse(response, 4096, signal);
        const data: { detail?: unknown; code?: unknown } | null = JSON.parse(
            new TextDecoder().decode(body),
        );
        return typeof data?.detail === "string"
            ? {
                  detail: data.detail,
                  code: typeof data.code === "string" ? data.code : "",
              }
            : null;
    } catch {
        return null;
    }
}

/** Only explicit, verified byte ranges; never fall back to a full-file GET. */
export class PdfRangeReader {
    private controller = new AbortController();
    /** The newest read runs first: it belongs to the page on the screen. */
    private waiting: Read[] = [];
    /** Reads that ran out of retries. PDF.js keeps waiting for each of them. */
    private held: Read[] = [];
    private opening: OpeningPart[] = [];
    private active = 0;
    private reserved = 0;
    private etag: string | null | undefined;
    private received = 0;
    private reported = 0;

    constructor(
        private url: string,
        private size: number,
        private events: {
            progress?: (received: number) => void;
            /** Whether any read is running. */
            reading?: (active: boolean) => void;
            /** A read stopped after its retries, or null when all go on. */
            trouble?: (error: PdfReadError | null) => void;
        } = {},
    ) {
        checkPdfSize(size);
    }

    /**
     * Fetch what every PDF needs before PDF.js asks for it: the start of the
     * file, and its end, which holds the index. A small file arrives whole.
     */
    open(): void {
        if (this.size <= PDF_WHOLE_FILE_BYTES) this.fetchEarly(0, this.size);
        else {
            this.fetchEarly(0, PDF_OPENING_BYTES);
            // PDF.js asks for whole pieces, so begin at the start of one.
            const tail = this.size - PDF_OPENING_BYTES;
            this.fetchEarly(tail - (tail % PDF_RANGE_CHUNK_BYTES), this.size);
        }
    }

    read(begin: number, end: number): Promise<Uint8Array> {
        if (this.controller.signal.aborted)
            return Promise.reject(this.controller.signal.reason);
        if (
            !Number.isSafeInteger(begin) ||
            !Number.isSafeInteger(end) ||
            begin < 0 ||
            end <= begin ||
            end > this.size
        )
            return Promise.reject(
                new Error("The PDF requested an invalid byte range."),
            );
        const early = this.opening.find(
            (part) => part.begin <= begin && end <= part.end,
        );
        // A copy, because PDF.js moves what it receives to its worker.
        if (early)
            return early.bytes.then((bytes) =>
                bytes.slice(begin - early.begin, end - early.begin),
            );
        return new Promise((resolve, reject) => {
            this.waiting.push({ begin, end, resolve, reject });
            this.pump();
        });
    }

    /** Repeat the reads that ran out of retries, after those still waiting. */
    retry(): void {
        if (!this.held.length || this.controller.signal.aborted) return;
        this.waiting.unshift(...this.held.splice(0));
        this.events.trouble?.(null);
        this.pump();
    }

    close(): void {
        if (this.controller.signal.aborted) return;
        this.controller.abort();
        for (const read of [...this.waiting.splice(0), ...this.held.splice(0)])
            read.reject(this.controller.signal.reason);
    }

    private fetchEarly(begin: number, end: number): void {
        const bytes = this.read(begin, end);
        // PDF.js may never ask for this part, so nothing else handles a failure.
        bytes.catch(() => {});
        this.opening.push({ begin, end, bytes });
    }

    private pump(): void {
        while (
            !this.controller.signal.aborted &&
            this.active < PDF_PARALLEL_READS
        ) {
            const read = this.waiting.at(-1);
            if (!read) break;
            const length = read.end - read.begin;
            // One PDF.js metadata request may span most of a valid document. Run
            // that request alone rather than rejecting it or allocating peers too.
            if (
                this.active > 0 &&
                this.reserved + length > PDF_RANGE_BUFFER_BUDGET_BYTES
            )
                break;
            this.waiting.pop();
            const { begin, end, parts } = this.takeNeighbours(read);
            this.active += 1;
            if (this.active === 1) this.events.reading?.(true);
            this.reserved += end - begin;
            void this.receive(begin, end)
                .then(
                    (bytes) => {
                        for (const part of parts)
                            part.resolve(
                                parts.length === 1
                                    ? bytes
                                    : bytes.slice(
                                          part.begin - begin,
                                          part.end - begin,
                                      ),
                            );
                    },
                    (error: unknown) => {
                        if (
                            this.controller.signal.aborted ||
                            !(error instanceof PdfReadError) ||
                            !(isTemporary(error) || error.failure === "missing")
                        ) {
                            for (const part of parts) part.reject(error);
                            return;
                        }
                        this.held.push(...parts);
                        this.events.trouble?.(error);
                    },
                )
                .finally(() => {
                    this.active -= 1;
                    this.reserved -= end - begin;
                    this.pump();
                    if (!this.active) this.events.reading?.(false);
                });
        }
    }

    /** Take the waiting reads that continue this one, so one request gets them. */
    private takeNeighbours(read: Read) {
        const parts = [read];
        let { begin, end } = read;
        const limit = Math.min(
            PDF_JOINED_BYTES,
            PDF_RANGE_BUFFER_BUDGET_BYTES - this.reserved,
        );
        for (;;) {
            const index = this.waiting.findIndex(
                (next) =>
                    (next.begin === end || next.end === begin) &&
                    end - begin + next.end - next.begin <= limit,
            );
            const next = this.waiting[index];
            if (!next) return { begin, end, parts };
            this.waiting.splice(index, 1);
            begin = Math.min(begin, next.begin);
            end = Math.max(end, next.end);
            parts.push(next);
        }
    }

    /** Read one range, going on after a failure from the last received byte. */
    private async receive(begin: number, end: number): Promise<Uint8Array> {
        const bytes = new Uint8Array(end - begin);
        let filled = 0;
        let failures = 0;
        while (filled < bytes.length) {
            const start = begin + filled;
            const before = filled;
            try {
                await this.request(
                    start,
                    Math.min(end, start + HTTP_RANGE_BYTES),
                    (part) => {
                        bytes.set(part, filled);
                        filled += part.length;
                    },
                );
                failures = 0;
            } catch (error) {
                if (filled > before) failures = 0;
                const delay = PDF_RETRY_DELAYS_MS[failures];
                if (
                    this.controller.signal.aborted ||
                    !(error instanceof PdfReadError) ||
                    !isTemporary(error) ||
                    delay === undefined ||
                    error.retryAfterMs > MAX_RETRY_WAIT_MS
                )
                    throw error;
                failures += 1;
                await this.wait(Math.max(delay, error.retryAfterMs));
            }
        }
        return bytes;
    }

    private wait(delay: number): Promise<void> {
        const { signal } = this.controller;
        return new Promise((resolve, reject) => {
            const stop = () => {
                clearTimeout(timer);
                reject(signal.reason);
            };
            const timer = setTimeout(() => {
                signal.removeEventListener("abort", stop);
                resolve();
            }, delay);
            signal.addEventListener("abort", stop, { once: true });
        });
    }

    private async request(
        start: number,
        stop: number,
        onPart: (part: Uint8Array) => void,
    ): Promise<void> {
        const stalled = new AbortController();
        const stall = () => stalled.abort();
        let timer = setTimeout(stall, STALL_MS);
        const signal = AbortSignal.any([
            this.controller.signal,
            stalled.signal,
        ]);
        try {
            const response = await fetch(this.url, {
                credentials: "same-origin",
                cache: "no-store",
                headers: { Range: `bytes=${start}-${stop - 1}` },
                signal,
            });
            const failure = await this.checkResponse(
                response,
                start,
                stop,
                signal,
            );
            if (failure) {
                await response.body?.cancel();
                throw failure;
            }
            const reader = response.body?.getReader();
            let missing = stop - start;
            while (reader) {
                const { done, value } = await reader.read();
                if (done) break;
                clearTimeout(timer);
                timer = setTimeout(stall, STALL_MS);
                missing -= value.length;
                if (missing < 0) {
                    await reader.cancel();
                    throw new PdfReadError("unsupported");
                }
                onPart(value);
                this.received += value.length;
                if (this.received - this.reported >= PROGRESS_STEP_BYTES)
                    this.reportProgress();
            }
            this.reportProgress();
            if (missing > 0) throw new PdfReadError("connection");
        } catch (error) {
            this.controller.signal.throwIfAborted();
            // Browsers word a lost connection differently, and none helps.
            throw error instanceof PdfReadError
                ? error
                : new PdfReadError("connection");
        } finally {
            clearTimeout(timer);
        }
    }

    /** Why this response cannot be used, or null when it is the asked range. */
    private async checkResponse(
        response: Response,
        start: number,
        stop: number,
        signal: AbortSignal,
    ): Promise<PdfReadError | null> {
        const { status, headers } = response;
        if (status !== 206) {
            if ([401, 403, 404, 410].includes(status)) {
                const answer = await serverAnswer(response, signal);
                if (status === 404 && !answer)
                    return new PdfReadError("connection");
                const code = answer?.code;
                return code === FILE_MISSING
                    ? new PdfReadError("missing", {
                          status,
                          code,
                          message: answer?.detail,
                      })
                    : new PdfReadError("access", { status, code });
            }
            // Another file took this name, or it became shorter.
            if (status === 409 || status === 416)
                return new PdfReadError("changed");
            if (status !== 408 && status !== 429 && status < 500)
                return new PdfReadError("unsupported");
            const seconds = Number(headers.get("Retry-After"));
            return new PdfReadError("busy", {
                retryAfterMs: seconds > 0 ? seconds * 1000 : 0,
            });
        }
        const etag = headers.get("ETag");
        if (this.etag === undefined) this.etag = etag;
        if (
            etag !== this.etag ||
            headers.get("Content-Range") !==
                `bytes ${start}-${stop - 1}/${this.size}`
        )
            return new PdfReadError("changed");
        return null;
    }

    private reportProgress(): void {
        if (this.received === this.reported) return;
        this.reported = this.received;
        this.events.progress?.(this.received);
    }
}

function isTemporary(error: PdfReadError): boolean {
    return error.failure === "busy" || error.failure === "connection";
}

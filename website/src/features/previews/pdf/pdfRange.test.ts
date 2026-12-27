import { afterEach, describe, expect, it, vi } from "vitest";
import {
    checkPdfSize,
    PDF_JOINED_BYTES,
    PDF_OPENING_BYTES,
    PDF_PARALLEL_READS,
    PDF_RANGE_BUFFER_BUDGET_BYTES,
    PDF_RANGE_CHUNK_BYTES,
    PDF_RETRY_DELAYS_MS,
    PDF_WHOLE_FILE_BYTES,
    MAX_PDF_SOURCE_BYTES,
    pdfFailureNotice,
    PdfRangeReader,
    PdfReadError,
} from "./pdfRange";
afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

const KIB = 1024;
const MIB = 1024 ** 2;

function rangeOf(options: RequestInit) {
    const range = (options.headers as Record<string, string>).Range!;
    const [, begin, end] = /bytes=(\d+)-(\d+)/.exec(range)!;
    return [Number(begin), Number(end) + 1] as const;
}

/** Holds each request until the test answers it. */
function heldFetch(size: number) {
    const requests: {
        begin: number;
        end: number;
        answer: (response?: Response) => void;
        fail: (error: unknown) => void;
    }[] = [];
    const fetcher = vi.fn(
        (_url: string, options: RequestInit) =>
            new Promise<Response>((resolve, reject) => {
                const [begin, end] = rangeOf(options);
                options.signal?.addEventListener("abort", () =>
                    reject(options.signal!.reason),
                );
                requests.push({
                    begin,
                    end,
                    fail: reject,
                    answer: (
                        response = new Response(new Uint8Array(end - begin), {
                            status: 206,
                            headers: {
                                "Content-Range": `bytes ${begin}-${end - 1}/${size}`,
                            },
                        }),
                    ) => resolve(response),
                });
            }),
    );
    vi.stubGlobal("fetch", fetcher);
    return requests;
}

function ranged(size = 4096) {
    return vi.fn(async (_url: string, options: RequestInit) => {
        const range = (options.headers as Record<string, string>).Range!;
        const [, begin, end] = /bytes=(\d+)-(\d+)/.exec(range)!;
        return new Response(
            new Uint8Array(Number(end) - Number(begin) + 1).fill(7),
            {
                status: 206,
                headers: { "Content-Range": `bytes ${begin}-${end}/${size}` },
            },
        );
    });
}

describe("bounded PDF byte ranges", () => {
    it("uses authenticated no-store ranges without a whole-file fallback", async () => {
        const fetcher = ranged();
        vi.stubGlobal("fetch", fetcher);
        const reader = new PdfRangeReader("/file?auth=share", 4096);
        expect(await reader.read(17, 49)).toEqual(new Uint8Array(32).fill(7));
        expect(fetcher.mock.calls[0]).toMatchObject([
            "/file?auth=share",
            {
                credentials: "same-origin",
                cache: "no-store",
                headers: { Range: "bytes=17-48" },
            },
        ]);
        reader.close();
    });
    it("rejects a whole-file answer and cancels its body", async () => {
        const cancel = vi.fn();
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => new Response(new ReadableStream({ cancel }))),
        );
        const reader = new PdfRangeReader("/file", 4096);
        await expect(reader.read(0, 32)).rejects.toThrow("byte-range");
        expect(cancel).toHaveBeenCalledOnce();
        reader.close();
    });
    it.each([401, 403, 404, 410])(
        "reports the end of access with status %s, so the dialog can act on it",
        async (status) => {
            const fetcher = vi.fn(async () =>
                Response.json(
                    { detail: "Private", code: "SHARE_PASSWORD_REQUIRED" },
                    { status },
                ),
            );
            vi.stubGlobal("fetch", fetcher);
            const reader = new PdfRangeReader("/file", 4096);
            await expect(reader.read(0, 32)).rejects.toMatchObject({
                failure: "access",
                status,
                code: "SHARE_PASSWORD_REQUIRED",
                message: expect.stringContaining("access has expired"),
            });
            expect(fetcher).toHaveBeenCalledOnce();
            reader.close();
        },
    );
    it("keeps the document while the owner restores a missing file", async () => {
        const detail = "Restore it from a configured channel backup.";
        let missing = true;
        const fetcher = vi.fn(async (url: string, options: RequestInit) =>
            missing
                ? Response.json(
                      { detail, code: "TELEGRAM_FILE_MISSING" },
                      { status: 404 },
                  )
                : ranged()(url, options),
        );
        vi.stubGlobal("fetch", fetcher);
        const trouble = vi.fn();
        const reader = new PdfRangeReader("/file", 4096, { trouble });
        const read = reader.read(0, 32);
        await vi.waitFor(() =>
            expect(trouble).toHaveBeenLastCalledWith(
                expect.objectContaining({ message: detail }),
            ),
        );
        expect(fetcher).toHaveBeenCalledOnce();
        missing = false;
        reader.retry();
        expect((await read).byteLength).toBe(32);
        expect(trouble).toHaveBeenLastCalledWith(null);
        reader.close();
    });
    it("offers only actions that can help and never PDF.js wording", () => {
        const damaged = new Error("Invalid PDF structure.");
        damaged.name = "InvalidPDFException";
        expect(pdfFailureNotice(damaged)).toEqual({
            message: "This PDF is damaged and cannot be shown here.",
            canRetry: false,
            canDownload: true,
        });
        expect(
            pdfFailureNotice(new TypeError("Failed to fetch worker")),
        ).toMatchObject({
            message: expect.not.stringContaining("fetch"),
            canRetry: true,
        });
        expect(pdfFailureNotice(new PdfReadError("access"))).toMatchObject({
            canRetry: false,
            canDownload: false,
        });
        expect(pdfFailureNotice(new PdfReadError("changed"))).toMatchObject({
            message: expect.stringContaining("reopen the preview"),
            canRetry: false,
        });
    });
    it("rejects a changed source size", async () => {
        vi.stubGlobal("fetch", ranged(5000));
        const reader = new PdfRangeReader("/file", 4096);
        await expect(reader.read(0, 32)).rejects.toThrow(
            "changed while reading",
        );
        reader.close();
    });
    it("rejects an equal-sized replacement document using the range ETag", async () => {
        let identity = "first";
        vi.stubGlobal(
            "fetch",
            vi.fn(
                async () =>
                    new Response(new Uint8Array(32), {
                        status: 206,
                        headers: {
                            "Content-Range": "bytes 0-31/4096",
                            ETag: identity,
                        },
                    }),
            ),
        );
        const reader = new PdfRangeReader("/file", 4096);
        await reader.read(0, 32);
        identity = "replacement";
        await expect(reader.read(0, 32)).rejects.toThrow(
            "changed while reading",
        );
        reader.close();
    });
    it("splits large worker requests into at most 4 MiB HTTP ranges", async () => {
        const size = 9 * MIB;
        const fetcher = ranged(size);
        vi.stubGlobal("fetch", fetcher);
        const reader = new PdfRangeReader("/file", size);
        expect((await reader.read(0, size)).byteLength).toBe(size);
        expect(fetcher).toHaveBeenCalledTimes(3);
        reader.close();
    });
    it("caps simultaneous reads and rejects both active and queued work on close", async () => {
        const signals: AbortSignal[] = [];
        vi.stubGlobal(
            "fetch",
            vi.fn(
                (_url, options) =>
                    new Promise((_resolve, reject) => {
                        const signal = options.signal as AbortSignal;
                        signals.push(signal);
                        signal.addEventListener(
                            "abort",
                            () => reject(signal.reason),
                            {
                                once: true,
                            },
                        );
                    }),
            ),
        );
        const reader = new PdfRangeReader("/file", 4096);
        const pending = Array.from({ length: PDF_PARALLEL_READS + 1 }, (_, i) =>
            reader.read(i * 10, i * 10 + 10),
        );
        const results = Promise.allSettled(pending);
        expect(signals).toHaveLength(PDF_PARALLEL_READS);
        reader.close();
        expect(
            (await results).every((result) => result.status === "rejected"),
        ).toBe(true);
        expect(signals.every((signal) => signal.aborted)).toBe(true);
        await expect(reader.read(30, 40)).rejects.toThrow();
    });
    it("keeps reading after 64 MiB of cumulative traffic", async () => {
        const size = 2 * 1024 ** 2;
        const fetcher = ranged(size);
        vi.stubGlobal("fetch", fetcher);
        const reader = new PdfRangeReader("/file", size);
        for (let index = 0; index < 66; index++)
            expect((await reader.read(0, 1024 ** 2)).byteLength).toBe(
                1024 ** 2,
            );
        expect(fetcher).toHaveBeenCalledTimes(66);
        reader.close();
    });
    it.each([40 * 1024 ** 2, PDF_RANGE_BUFFER_BUDGET_BYTES + 1])(
        "queues peers while a %s-byte active buffer owns the budget",
        async (length) => {
            const signals: AbortSignal[] = [];
            vi.stubGlobal(
                "fetch",
                vi.fn(
                    (_url, options) =>
                        new Promise((_resolve, reject) => {
                            const signal = options.signal as AbortSignal;
                            signals.push(signal);
                            signal.addEventListener(
                                "abort",
                                () => reject(signal.reason),
                                {
                                    once: true,
                                },
                            );
                        }),
                ),
            );
            const reader = new PdfRangeReader("/file", MAX_PDF_SOURCE_BYTES);
            const pending = [
                reader.read(0, length),
                reader.read(0, 40 * 1024 ** 2),
            ];
            const results = Promise.allSettled(pending);
            expect(signals).toHaveLength(1);
            reader.close();
            expect(
                (await results).every((result) => result.status === "rejected"),
            ).toBe(true);
        },
    );
    it("releases active buffer claims after failures so queued requests proceed", async () => {
        const length = 40 * 1024 ** 2;
        const fetcher = vi.fn(async () => new Response(null, { status: 403 }));
        vi.stubGlobal("fetch", fetcher);
        const reader = new PdfRangeReader("/file", MAX_PDF_SOURCE_BYTES);
        const results = await Promise.allSettled([
            reader.read(0, length),
            reader.read(0, length),
        ]);
        expect(results.every((result) => result.status === "rejected")).toBe(
            true,
        );
        expect(fetcher).toHaveBeenCalledTimes(2);
        reader.close();
    });

    it("fetches a small file whole while PDF.js starts", async () => {
        const fetcher = ranged(200 * KIB);
        vi.stubGlobal("fetch", fetcher);
        const reader = new PdfRangeReader("/file", 200 * KIB);
        reader.open();
        const first = await reader.read(0, 100 * KIB);
        // PDF.js moves a received buffer away, so each read needs its own.
        structuredClone(first, { transfer: [first.buffer] });
        expect(await reader.read(50 * KIB, 200 * KIB)).toEqual(
            new Uint8Array(150 * KIB).fill(7),
        );
        expect(fetcher).toHaveBeenCalledOnce();
        reader.close();
    });

    it("fetches the start and the end of a larger file together", async () => {
        const size = PDF_WHOLE_FILE_BYTES + 100;
        const requests = heldFetch(size);
        const reader = new PdfRangeReader("/file", size);
        reader.open();
        const tail = PDF_WHOLE_FILE_BYTES - PDF_OPENING_BYTES;
        expect(tail % PDF_RANGE_CHUNK_BYTES).toBe(0);
        expect(requests.map(({ begin, end }) => [begin, end])).toEqual([
            [0, PDF_OPENING_BYTES],
            [tail, size],
        ]);
        const last = reader.read(PDF_WHOLE_FILE_BYTES, size);
        requests[1]!.answer();
        expect((await last).length).toBe(100);
        expect(requests).toHaveLength(2);
        reader.close();
    });

    it("reads the newest waiting part first and never drops the others", async () => {
        const size = 64 * MIB;
        const requests = heldFetch(size);
        const reader = new PdfRangeReader("/file", size);
        const reads = Array.from({ length: 600 }, (_, index) =>
            reader.read(index * 2 * KIB, (index * 2 + 1) * KIB),
        );
        requests[0]!.answer();
        await reads[0];
        await vi.waitFor(() =>
            expect(requests).toHaveLength(PDF_PARALLEL_READS + 1),
        );
        expect(requests.at(-1)!.begin).toBe(599 * 2 * KIB);
        for (let index = 1; index < 600; index++) {
            while (!requests[index])
                await new Promise((resolve) => setTimeout(resolve));
            requests[index]!.answer();
        }
        expect(await Promise.all(reads)).toHaveLength(600);
        reader.close();
    });

    it("fetches waiting pieces that lie side by side in one request", async () => {
        const size = 64 * MIB;
        const requests = heldFetch(size);
        const reader = new PdfRangeReader("/file", size);
        const chunk = PDF_RANGE_CHUNK_BYTES;
        // These keep every place busy while the pieces below wait.
        const first = Array.from({ length: PDF_PARALLEL_READS }, (_, index) =>
            reader.read(index * 2 * chunk, (index * 2 + 1) * chunk),
        );
        const start = 32 * MIB;
        const count = PDF_JOINED_BYTES / chunk + 2;
        const pieces = Array.from({ length: count }, (_, index) =>
            reader.read(start + index * chunk, start + (index + 1) * chunk),
        );
        const apart = reader.read(48 * MIB, 48 * MIB + chunk);
        for (const request of requests.slice()) request.answer();
        await Promise.all(first);
        await vi.waitFor(() =>
            expect(requests).toHaveLength(PDF_PARALLEL_READS + 3),
        );
        const joined = requests.slice(PDF_PARALLEL_READS);
        const end = start + count * chunk;
        expect(joined.map((request) => [request.begin, request.end])).toEqual([
            [48 * MIB, 48 * MIB + chunk],
            [end - PDF_JOINED_BYTES, end],
            [start, end - PDF_JOINED_BYTES],
        ]);
        for (const request of joined) {
            const bytes = new Uint8Array(request.end - request.begin);
            for (let at = 0; at < bytes.length; at += chunk)
                bytes[at] = (request.begin + at) / chunk - start / chunk + 1;
            request.answer(
                new Response(bytes, {
                    status: 206,
                    headers: {
                        "Content-Range": `bytes ${request.begin}-${request.end - 1}/${size}`,
                    },
                }),
            );
        }
        const received = await Promise.all(pieces);
        expect(received.map((bytes) => bytes.length)).toEqual(
            Array(count).fill(chunk),
        );
        expect(received.map((bytes) => bytes[0])).toEqual(
            Array.from({ length: count }, (_, index) => index + 1),
        );
        expect((await apart).length).toBe(chunk);
        reader.close();
    });

    it("repeats every joined piece after its request failed", async () => {
        vi.useFakeTimers();
        const size = 64 * MIB;
        const requests = heldFetch(size);
        const trouble = vi.fn();
        const reader = new PdfRangeReader("/file", size, { trouble });
        const busy = Array.from({ length: PDF_PARALLEL_READS }, (_, index) =>
            reader.read(index * 2 * KIB, (index * 2 + 1) * KIB),
        );
        const pieces = [
            reader.read(32 * MIB, 32 * MIB + KIB),
            reader.read(32 * MIB + KIB, 32 * MIB + 2 * KIB),
        ];
        for (const request of requests.slice()) request.answer();
        await Promise.all(busy);
        await vi.advanceTimersByTimeAsync(0);
        for (const delay of [...PDF_RETRY_DELAYS_MS, 0]) {
            requests.at(-1)!.answer(new Response("busy", { status: 503 }));
            await vi.advanceTimersByTimeAsync(delay);
        }
        expect(trouble).toHaveBeenLastCalledWith(
            expect.objectContaining({ failure: "busy" }),
        );
        reader.retry();
        expect(requests.at(-1)).toMatchObject({
            begin: 32 * MIB,
            end: 32 * MIB + 2 * KIB,
        });
        requests.at(-1)!.answer();
        expect((await Promise.all(pieces)).map((part) => part.length)).toEqual([
            KIB,
            KIB,
        ]);
        reader.close();
    });

    it("tells when reading starts and when nothing is left to read", async () => {
        const requests = heldFetch(4096);
        const reading = vi.fn();
        const reader = new PdfRangeReader("/file", 4096, { reading });
        const reads = [reader.read(0, 10), reader.read(10, 20)];
        expect(reading.mock.calls).toEqual([[true]]);
        requests[0]!.answer();
        await reads[0];
        expect(reading).toHaveBeenCalledOnce();
        requests[1]!.answer();
        await reads[1];
        await vi.waitFor(() =>
            expect(reading.mock.calls).toEqual([[true], [false]]),
        );
        reader.close();
    });

    it("goes on from the last received byte after a lost connection", async () => {
        vi.useFakeTimers();
        const ranges: (readonly [number, number])[] = [];
        vi.stubGlobal(
            "fetch",
            vi.fn(async (_url: string, options: RequestInit) => {
                const [begin, end] = rangeOf(options);
                ranges.push([begin, end]);
                const cut = ranges.length === 1;
                return new Response(
                    new ReadableStream({
                        start(controller) {
                            controller.enqueue(
                                new Uint8Array(cut ? 40 : end - begin).fill(
                                    ranges.length,
                                ),
                            );
                            if (!cut) controller.close();
                        },
                        pull(controller) {
                            controller.error(new TypeError("Failed to fetch"));
                        },
                    }),
                    {
                        status: 206,
                        headers: {
                            "Content-Range": `bytes ${begin}-${end - 1}/4096`,
                        },
                    },
                );
            }),
        );
        const reader = new PdfRangeReader("/file", 4096);
        const read = reader.read(0, 100);
        await vi.advanceTimersByTimeAsync(PDF_RETRY_DELAYS_MS[0]!);
        const bytes = await read;
        expect(ranges).toEqual([
            [0, 100],
            [40, 100],
        ]);
        expect([bytes[39], bytes[40], bytes[99]]).toEqual([1, 2, 2]);
        reader.close();
    });

    it.each([
        ["a busy server", () => new Response(null, { status: 503 }), "busy"],
        [
            "a proxy page while the server restarts",
            () => new Response("404 page not found", { status: 404 }),
            "connection",
        ],
        [
            "a lost connection",
            () => {
                throw new TypeError("Failed to fetch");
            },
            "connection",
        ],
        [
            "a short answer",
            () =>
                new Response(null, {
                    status: 206,
                    headers: { "Content-Range": "bytes 0-31/4096" },
                }),
            "connection",
        ],
    ])(
        "keeps a read waiting after %s, and repeats it on request",
        async (_name, answer, failure) => {
            vi.useFakeTimers();
            const good = ranged();
            let broken = true;
            const fetcher = vi.fn(async (url: string, options: RequestInit) =>
                broken ? answer() : good(url, options),
            );
            vi.stubGlobal("fetch", fetcher);
            const trouble = vi.fn<(error: PdfReadError | null) => void>();
            const reader = new PdfRangeReader("/file", 4096, { trouble });
            const settled = vi.fn();
            const read = reader.read(0, 32);
            void read.then(settled, settled);
            await vi.advanceTimersByTimeAsync(60_000);
            expect(fetcher).toHaveBeenCalledTimes(3);
            expect(settled).not.toHaveBeenCalled();
            expect(trouble).toHaveBeenCalledOnce();
            expect(trouble.mock.lastCall![0]).toMatchObject({ failure });
            expect(trouble.mock.lastCall![0]!.message).not.toMatch(
                /byte-range|Failed to fetch/,
            );

            broken = false;
            reader.retry();
            expect(trouble).toHaveBeenLastCalledWith(null);
            expect((await read).length).toBe(32);
            reader.close();
        },
    );

    it("waits as long as the server asks, but not for minutes", async () => {
        vi.useFakeTimers();
        let delay = "9";
        const fetcher = vi.fn(
            async () =>
                new Response(null, {
                    status: 429,
                    headers: { "Retry-After": delay },
                }),
        );
        vi.stubGlobal("fetch", fetcher);
        const trouble = vi.fn();
        const reader = new PdfRangeReader("/file", 4096, { trouble });
        reader.read(0, 32).catch(() => {});
        await vi.advanceTimersByTimeAsync(8_900);
        expect(fetcher).toHaveBeenCalledOnce();
        await vi.advanceTimersByTimeAsync(200);
        expect(fetcher).toHaveBeenCalledTimes(2);
        delay = "3600";
        await vi.advanceTimersByTimeAsync(9_000);
        expect(fetcher).toHaveBeenCalledTimes(3);
        expect(trouble).toHaveBeenCalledOnce();
        reader.close();
    });

    it("rejects held and delayed reads when the preview closes", async () => {
        vi.useFakeTimers();
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => new Response(null, { status: 503 })),
        );
        const reader = new PdfRangeReader("/file", 4096);
        const held = expect(reader.read(0, 32)).rejects.toThrow();
        await vi.advanceTimersByTimeAsync(60_000);
        const delayed = expect(reader.read(32, 64)).rejects.toThrow();
        await vi.advanceTimersByTimeAsync(10);
        reader.close();
        await Promise.all([held, delayed]);
        expect(vi.getTimerCount()).toBe(0);
    });

    it("gives up a silent request, not a slow one", async () => {
        vi.useFakeTimers();
        let send: ReadableStreamDefaultController<Uint8Array>;
        const signals: AbortSignal[] = [];
        vi.stubGlobal(
            "fetch",
            vi.fn(async (_url: string, options: RequestInit) => {
                const signal = options.signal!;
                signals.push(signal);
                return new Response(
                    new ReadableStream<Uint8Array>({
                        start(controller) {
                            send = controller;
                            signal.addEventListener("abort", () =>
                                controller.error(signal.reason),
                            );
                        },
                    }),
                    {
                        status: 206,
                        headers: { "Content-Range": "bytes 0-99/4096" },
                    },
                );
            }),
        );
        const reader = new PdfRangeReader("/file", 4096);
        reader.read(0, 100).catch(() => {});
        for (let index = 0; index < 4; index++) {
            await vi.advanceTimersByTimeAsync(50_000);
            send!.enqueue(new Uint8Array(10));
        }
        await vi.advanceTimersByTimeAsync(50_000);
        expect(signals[0]!.aborted).toBe(false);
        await vi.advanceTimersByTimeAsync(20_000);
        expect(signals[0]!.aborted).toBe(true);
        reader.close();
    });

    it("rejects invalid ranges and unbounded source sizes before fetch", async () => {
        const fetcher = vi.fn();
        vi.stubGlobal("fetch", fetcher);
        expect(() => checkPdfSize(MAX_PDF_SOURCE_BYTES + 1)).toThrow("256 MiB");
        expect(() => checkPdfSize(NaN)).toThrow("invalid size");
        const reader = new PdfRangeReader("/file", MAX_PDF_SOURCE_BYTES);
        await expect(reader.read(0, MAX_PDF_SOURCE_BYTES + 1)).rejects.toThrow(
            "invalid byte range",
        );
        await expect(reader.read(-1, 20)).rejects.toThrow("invalid byte range");
        expect(fetcher).not.toHaveBeenCalled();
        reader.close();
    });
});

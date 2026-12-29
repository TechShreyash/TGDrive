import * as rangeDelivery from "./movi-range-delivery.js";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
    mkdtempSync,
    readFileSync,
    realpathSync,
    rmSync,
    symlinkSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { normalizePath, parseAst } from "vite";
import { moviPlayerBuild } from "./movi-player-build.ts";
import { patchMoviSource, VERSION } from "./patch-movi-player.js";
import {
    installVideoOpening,
    openVideoEarly,
} from "../src/features/previews/video/videoOpening.ts";

vi.mock("./patch-movi-player.js", async (importOriginal) => {
    const actual =
        await importOriginal<typeof import("./patch-movi-player.js")>();
    return { ...actual, patchMoviSource: vi.fn(actual.patchMoviSource) };
});

vi.mock("node:fs", async (importOriginal) => {
    const actual = await importOriginal<typeof import("node:fs")>();
    return { ...actual, readFileSync: vi.fn(actual.readFileSync) };
});

const entry = normalizePath(
    realpathSync(
        fileURLToPath(import.meta.resolve("movi-player/element/slim")),
    ),
);
const installed = readFileSync(entry, "utf8");
const historical = patchMoviSource(installed, VERSION);
const production = moviPlayerBuild().transform(installed, entry);
if (production === null)
    throw new Error("Expected the reviewed Movi transform.");
const patched = production.code;
const temporaryDirectories: string[] = [];
afterEach(() => {
    vi.clearAllMocks();
    for (const path of temporaryDirectories.splice(0))
        rmSync(path, { recursive: true, force: true });
});

function httpSource(
    fetchRange: (
        url: string,
        request: RequestInit,
    ) => Response | Promise<Response>,
    network?: EventTarget & { navigator: { onLine: boolean } },
) {
    const sourceWithConstants = (marker: string) => {
        const start = patched.indexOf(marker);
        expect(start).toBeGreaterThan(-1);
        return patched.slice(start, patched.indexOf("\n}\n", start) + 2);
    };
    const makeSource = new Function(
        "g",
        "crossOriginIsolated",
        "fetch",
        "location",
        "self",
        "rangeDelivery",
        `${sourceWithConstants('const oA = "LRUCache"')}
         ${sourceWithConstants('const QA = "HttpSource"')}
         return HttpSource;`,
    );
    const logger = { info() {}, warn() {}, debug() {}, error() {} };
    const fetchWithRangeHeaders = async (url: string, request: RequestInit) => {
        const response = await fetchRange(url, request);
        if (response.status !== 206 || response.headers.has("Content-Range"))
            return response;
        const range = new Headers(request.headers).get("Range");
        const match = /^bytes=(\d+)-(\d+)$/.exec(range ?? "");
        if (!match) return response;
        const headers = new Headers(response.headers);
        headers.set(
            "Content-Range",
            "bytes " + match[1] + "-" + match[2] + "/*",
        );
        return new Response(response.body, { status: 206, headers });
    };
    return makeSource(
        logger,
        false,
        fetchWithRangeHeaders,
        new URL("https://drive.example"),
        network,
        rangeDelivery,
    );
}

describe("reviewed Movi build transform", () => {
    it("keeps the published recipe output byte-identical before the build-only overlay", () => {
        expect(historical).toBe(installed);
        expect(patched).not.toBe(historical);
        expect(production.map).toBeNull();
    });
    it("leaves out the libraries for segmented streams and nothing else", () => {
        expect(patched.length).toBeLessThan(0.55 * installed.length);
        expect(patched).not.toMatch(/shaka\.Player"|dashjs = /);
        const declared = (code: string) =>
            new Set(
                parseAst(code).body.flatMap((node) =>
                    node.type === "ClassDeclaration" ||
                    node.type === "FunctionDeclaration"
                        ? [node.id!.name]
                        : node.type === "VariableDeclaration"
                          ? node.declarations.flatMap((item) =>
                                item.id.type === "Identifier"
                                    ? [item.id.name]
                                    : [],
                            )
                          : [],
                ),
            );
        const kept = declared(patched);
        const dropped = [...declared(installed)].filter(
            (name) => !kept.has(name),
        );
        // All of them belong to dash.js; Shaka Player was one expression.
        expect(dropped.sort()).toEqual(
            "De Fe Ge Me Re ae ce de he ke ne re se we ye".split(" ").sort(),
        );
    });
    it("verifies and patches the slim entry in a single pass without reversing and re-applying patches", () => {
        vi.mocked(patchMoviSource).mockClear();
        const result = moviPlayerBuild().transform(installed, entry);
        expect(patchMoviSource).not.toHaveBeenCalled();
        expect(result).toEqual(production);
    });
    describe("with the first bytes requested while the player loads", () => {
        const MIB = 1024 * 1024;
        const url = "https://drive.example/file";
        const closing: AbortController[] = [];
        afterEach(() => {
            for (const preview of closing.splice(0)) preview.abort();
            vi.unstubAllGlobals();
            vi.useRealTimers();
        });
        function drive(
            size: number,
            answer: (range: string | null) => Response | Promise<Response>,
        ) {
            const requests: { asked: string; signal?: AbortSignal | null }[] =
                [];
            const ask = async (_url: string, request: RequestInit) => {
                const range = new Headers(request.headers).get("Range");
                requests.push({
                    asked: range ?? request.method ?? "GET",
                    signal: request.signal,
                });
                return request.method === "HEAD"
                    ? new Response(null, {
                          headers: { "Content-Length": String(size) },
                      })
                    : answer(range);
            };
            vi.stubGlobal("fetch", ask);
            const Source = httpSource(ask);
            installVideoOpening(Source);
            const preview = new AbortController();
            closing.push(preview);
            openVideoEarly(url, size, preview.signal);
            return { source: new Source(url, {}), requests, preview };
        }
        function bytes(size: number, range: string | null) {
            const [, from, to] = /^bytes=(\d+)-(\d+)$/.exec(range ?? "")!;
            const start = Number(from);
            const end = Math.min(Number(to), size - 1);
            return new Response(
                Uint8Array.from(
                    { length: end - start + 1 },
                    (_, index) => (start + index) % 251,
                ),
                {
                    status: 206,
                    headers: {
                        "Content-Range": `bytes ${start}-${end}/${size}`,
                        "Content-Disposition": 'inline; filename="a.mp4"',
                        "Content-Type": "video/mp4",
                    },
                },
            );
        }

        it.each([3 * MIB, 1000])(
            "opens a file of %i bytes without other questions",
            async (size) => {
                const { source, requests } = drive(size, (range) =>
                    bytes(size, range),
                );
                expect(await source.getSize()).toBe(size);
                expect(source.getContentDispositionFilename()).toBe("a.mp4");
                expect(source.getContentType()).toBe("video/mp4");
                const read = new Uint8Array(await source.read(0, 400));
                expect([read[0], read.at(-1)]).toEqual([0, 399 % 251]);
                await vi.waitFor(() =>
                    expect(source.isFullyCached()).toBe(true),
                );
                source.close();
                expect(requests.map((request) => request.asked)).toEqual(
                    size === 1000
                        ? ["bytes=0-999"]
                        : [`bytes=0-${MIB - 1}`, `bytes=${MIB}-${3 * MIB - 1}`],
                );
            },
        );

        it.each([
            () => new Response("busy", { status: 503 }),
            () => new Response("everything", { status: 200 }),
            () => Promise.reject(new TypeError("Failed to fetch")),
        ])("asks as before when the early request fails", async (failure) => {
            let early = true;
            const { source, requests } = drive(1000, (range) => {
                if (!early) return bytes(1000, range);
                early = false;
                return failure();
            });
            expect(await source.getSize()).toBe(1000);
            expect(new Uint8Array(await source.read(0, 1))).toEqual(
                Uint8Array.of(0),
            );
            source.close();
            expect(requests.map((request) => request.asked)).toEqual([
                "bytes=0-999",
                "HEAD",
                "bytes=0-999",
            ]);
        });

        it("does not wait long for an answer, and still uses it", async () => {
            vi.useFakeTimers();
            let deliver!: () => void;
            const { source, requests } = drive(
                1000,
                (range) =>
                    new Promise((resolve) => {
                        deliver = () => resolve(bytes(1000, range));
                    }),
            );
            const size = source.getSize();
            await vi.advanceTimersByTimeAsync(5_000);
            expect(await size).toBe(1000);
            const read = source.read(0, 2);
            await vi.advanceTimersByTimeAsync(100);
            deliver();
            await vi.advanceTimersByTimeAsync(100);
            expect(new Uint8Array(await read)).toEqual(Uint8Array.of(0, 1));
            source.close();
            expect(requests.map((request) => request.asked)).toEqual([
                "bytes=0-999",
                "HEAD",
            ]);
        });

        it("ends the request with its preview, or with the player's stream", async () => {
            const waiting = () => new Promise<Response>(() => {});
            const first = drive(1000, waiting);
            const second = drive(1000, waiting);
            expect(first.requests[0]!.signal!.aborted).toBe(true);
            second.preview.abort();
            expect(second.requests[0]!.signal!.aborted).toBe(true);

            const third = drive(1000, (range) => {
                const response = bytes(1000, range);
                return new Response(new ReadableStream(), {
                    status: 206,
                    headers: response.headers,
                });
            });
            await third.source.getSize();
            await third.source.startStream(0);
            await vi.waitFor(() => expect(third.source.reader).toBeTruthy());
            third.source.close();
            expect(third.requests[0]!.signal!.aborted).toBe(true);
            expect(third.requests).toHaveLength(1);
        });
    });
    it("delivers the seek range when the previous reader was held at its prefetch gate", async () => {
        const offset = 4 * 1024 * 1024;
        const targetCancelled = vi.fn();
        let deliver!: () => void;
        const fetchRange = (_url: string, request: RequestInit) => {
            const target =
                new Headers(request.headers).get("Range") ===
                `bytes=${offset}-${offset}`;
            return new Response(
                new ReadableStream({
                    start(controller) {
                        if (target)
                            deliver = () => {
                                controller.enqueue(Uint8Array.of(42));
                                controller.close();
                            };
                    },
                    cancel() {
                        if (target) targetCancelled();
                    },
                }),
                { status: 206 },
            );
        };
        const Source = httpSource(fetchRange);
        const source = new Source("/file", {});
        source.size = offset + 1;
        vi.useFakeTimers();
        try {
            source.setPrefetchThrottle(true);
            await source.startStream(0);
            await vi.advanceTimersByTimeAsync(0);
            expect(source.reader).toBeTruthy();
            source.setPrefetchThrottle(false);
            const seeking = source.startStream(offset);
            await vi.advanceTimersByTimeAsync(150);
            await seeking;
            expect(deliver).toBeTypeOf("function");
            expect(targetCancelled).not.toHaveBeenCalled();
            deliver();
            await vi.advanceTimersByTimeAsync(0);
            expect(new Uint8Array(await source.read(offset, 1))).toEqual(
                Uint8Array.of(42),
            );
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });
    it("resumes at the delivered offset across consecutive same-origin failures", async () => {
        let interrupt!: () => void;
        const ranges: (string | null)[] = [];
        const Source = httpSource(async (_url, request) => {
            expect(request.method ?? "GET").toBe("GET");
            ranges.push(new Headers(request.headers).get("Range"));
            if (ranges.length === 1) {
                return new Response(
                    new ReadableStream({
                        start(controller) {
                            controller.enqueue(Uint8Array.of(1, 2));
                            interrupt = () =>
                                controller.error(
                                    new TypeError("Failed to fetch"),
                                );
                        },
                    }),
                    { status: 206 },
                );
            }
            if (ranges.length < 5) throw new TypeError("Failed to fetch");
            return new Response(Uint8Array.of(3, 4), { status: 206 });
        });
        const source = new Source("/file", {});
        source.size = 4;
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            await vi.advanceTimersByTimeAsync(0);
            expect(source.atomicGetWritePos()).toBe(2);
            interrupt();
            await vi.advanceTimersByTimeAsync(30_000);
            expect(ranges).toEqual([
                "bytes=0-3",
                ...Array(4).fill("bytes=2-3"),
            ]);
            expect(new Uint8Array(await source.read(0, 4))).toEqual(
                Uint8Array.of(1, 2, 3, 4),
            );
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });
    it("bounds retries when 206 responses end without delivering bytes", async () => {
        const fetchRange = vi.fn(
            () => new Response(new Uint8Array(), { status: 206 }),
        );
        const Source = httpSource(fetchRange);
        const source = new Source("/file", {});
        source.size = 4;
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            await vi.advanceTimersByTimeAsync(120_000);
            expect(fetchRange).toHaveBeenCalledTimes(11);
            expect(source.fatalError?.message).toContain(
                "before delivering any data",
            );
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });
    it.each([
        [429, "8"],
        [503, "8"],
        [503, "Mon, 01 Jan 2024 00:00:08 GMT"],
    ])(
        "honors HTTP %s Retry-After %s through a pending media read",
        async (status, hint) => {
            const network = Object.assign(new EventTarget(), {
                navigator: { onLine: true },
            });
            const fetchRange = vi
                .fn()
                .mockImplementationOnce(
                    () =>
                        new Response(null, {
                            status,
                            headers: { "Retry-After": hint },
                        }),
                )
                .mockImplementationOnce(
                    () => new Response(Uint8Array.of(1, 2), { status: 206 }),
                );
            const Source = httpSource(fetchRange, network);
            const source = new Source("/file", {});
            source.size = 2;
            vi.useFakeTimers();
            try {
                vi.setSystemTime(new Date("2024-01-01T00:00:00Z"));
                await source.startStream(0);
                const pending = source.waitForData(0, 2);
                await vi.advanceTimersByTimeAsync(1000);
                network.dispatchEvent(new Event("online"));
                await vi.advanceTimersByTimeAsync(6999);
                expect(fetchRange).toHaveBeenCalledTimes(1);
                await vi.advanceTimersByTimeAsync(251);
                expect(fetchRange).toHaveBeenCalledTimes(2);
                expect(await pending).toBe(true);
            } finally {
                await source.stopStream();
                source.close();
                vi.useRealTimers();
            }
        },
    );

    it("cancels a server-directed wait when switching to a different range", async () => {
        const offset = 4 * 1024 * 1024;
        const ranges: (string | null)[] = [];
        const Source = httpSource((_url, request) => {
            ranges.push(new Headers(request.headers).get("Range"));
            return ranges.length === 1
                ? new Response(null, {
                      status: 503,
                      headers: { "Retry-After": "8" },
                  })
                : new Response(Uint8Array.of(42), { status: 206 });
        });
        const source = new Source("/file", {});
        source.size = offset + 1;
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            await vi.advanceTimersByTimeAsync(100);
            await source.startStream(offset);
            await vi.advanceTimersByTimeAsync(8000);
            expect(ranges).toHaveLength(2);
            expect(ranges[1]).toBe(`bytes=${offset}-${offset}`);
            expect(new Uint8Array(await source.read(offset, 1))).toEqual(
                Uint8Array.of(42),
            );
        } finally {
            await source.stopStream();
            source.close();
            vi.useRealTimers();
        }
    });
    it("counts Retry-After from the arrival of a prefetched response", async () => {
        const boundary = 4 * 1024 * 1024;
        let finishFirst!: () => void;
        const fetchRange = vi
            .fn()
            .mockImplementationOnce(
                () =>
                    new Response(
                        new ReadableStream({
                            start(controller) {
                                controller.enqueue(
                                    new Uint8Array(boundary / 2),
                                );
                                finishFirst = () => {
                                    controller.enqueue(
                                        new Uint8Array(boundary / 2),
                                    );
                                    controller.close();
                                };
                            },
                        }),
                        { status: 206 },
                    ),
            )
            .mockImplementationOnce(
                () =>
                    new Response(null, {
                        status: 503,
                        headers: { "Retry-After": "8" },
                    }),
            )
            .mockImplementationOnce(
                () => new Response(Uint8Array.of(42), { status: 206 }),
            );
        const Source = httpSource(fetchRange);
        const source = new Source("/file", {});
        source.size = boundary + 1;
        source.resizeBuffer(source.size);
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            await vi.advanceTimersByTimeAsync(5000);
            expect(fetchRange).toHaveBeenCalledTimes(2);
            finishFirst();
            await vi.advanceTimersByTimeAsync(2999);
            expect(fetchRange).toHaveBeenCalledTimes(2);
            await vi.advanceTimersByTimeAsync(1);
            expect(fetchRange).toHaveBeenCalledTimes(3);
            expect(source.atomicGetWritePos()).toBe(boundary + 1);
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });
    it.each(["headers", "body", "ignored range", "wrong offset"])(
        "recovers a distant probe when the one-off request stalls or fails at %s",
        async (failure) => {
            const offset = 4 * 1024 * 1024;
            const payload = Uint8Array.of(42, 23);
            const requests: (string | null)[] = [];
            const Source = httpSource((_url, request) => {
                requests.push(new Headers(request.headers).get("Range"));
                if (requests.length === 1)
                    return new Response(new ReadableStream(), { status: 206 });
                if (requests.length === 2) {
                    if (failure === "ignored range")
                        return new Response(Uint8Array.of(13, 37));
                    if (failure === "wrong offset")
                        return new Response(Uint8Array.of(13, 37), {
                            status: 206,
                            headers: {
                                "Content-Range": `bytes 0-1/${offset + 2}`,
                            },
                        });
                    const signal = request.signal!;
                    if (failure === "headers") {
                        return new Promise((_resolve, reject) =>
                            signal.addEventListener(
                                "abort",
                                () => reject(signal.reason),
                                { once: true },
                            ),
                        );
                    }
                    return new Response(
                        new ReadableStream({
                            start(controller) {
                                signal.addEventListener(
                                    "abort",
                                    () => controller.error(signal.reason),
                                    { once: true },
                                );
                            },
                        }),
                        {
                            status: 206,
                            headers: {
                                "Content-Range": `bytes ${offset}-${offset + 1}/${offset + 2}`,
                            },
                        },
                    );
                }
                return new Response(payload, { status: 206 });
            });
            const source = new Source("/file", {});
            source.size = offset + payload.length;
            vi.useFakeTimers();
            try {
                await source.startStream(0);
                await vi.advanceTimersByTimeAsync(0);
                source.setProbeMode(true);
                let received: Uint8Array | undefined;
                const pending = source
                    .read(offset, payload.length)
                    .then((bytes: ArrayBuffer) => {
                        received = new Uint8Array(bytes);
                    });
                void pending.catch(() => {});
                await vi.advanceTimersByTimeAsync(6500);
                expect(requests.slice(1)).toEqual(
                    Array(2).fill(`bytes=${offset}-${offset + 1}`),
                );
                expect(received).toEqual(payload);
            } finally {
                source.close();
                vi.useRealTimers();
            }
        },
    );

    it("honors a server retry delay before falling back from a seek probe", async () => {
        const offset = 4 * 1024 * 1024;
        const fetchRange = vi
            .fn()
            .mockImplementationOnce(
                () => new Response(new ReadableStream(), { status: 206 }),
            )
            .mockImplementationOnce(
                () =>
                    new Response(null, {
                        status: 503,
                        headers: { "Retry-After": "8" },
                    }),
            )
            .mockImplementationOnce(
                () => new Response(Uint8Array.of(42), { status: 206 }),
            );
        const Source = httpSource(fetchRange);
        const source = new Source("/file", {});
        source.size = offset + 1;
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            source.setProbeMode(true);
            const pending = source.read(offset, 1);
            void pending.catch(() => {});
            await vi.advanceTimersByTimeAsync(7999);
            expect(source.lastRangeHttpStatus).toBe(503);
            expect(fetchRange).toHaveBeenCalledTimes(2);
            await vi.advanceTimersByTimeAsync(251);
            expect(fetchRange).toHaveBeenCalledTimes(3);
            expect(new Uint8Array(await pending)).toEqual(Uint8Array.of(42));
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });

    it("rejects the wrong offset on both the seek probe and ordinary fallback", async () => {
        const offset = 4 * 1024 * 1024;
        const wrongRange = () =>
            new Response(Uint8Array.of(13, 37), {
                status: 206,
                headers: {
                    "Content-Range": `bytes ${offset - 2}-${offset - 1}/${offset + 2}`,
                },
            });
        const fetchRange = vi
            .fn()
            .mockImplementationOnce(
                () => new Response(new ReadableStream(), { status: 206 }),
            )
            .mockImplementationOnce(wrongRange)
            .mockImplementationOnce(wrongRange)
            .mockImplementationOnce(
                () =>
                    new Response(Uint8Array.of(42, 23), {
                        status: 206,
                        headers: {
                            "Content-Range": `bytes ${offset}-${offset + 1}/${offset + 2}`,
                        },
                    }),
            );
        const Source = httpSource(fetchRange);
        const source = new Source("/file", {});
        source.size = offset + 2;
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            source.setProbeMode(true);
            const pending = source.read(offset, 2);
            void pending.catch(() => {});
            await vi.advanceTimersByTimeAsync(2000);
            expect(new Uint8Array(await pending)).toEqual(
                Uint8Array.of(42, 23),
            );
            expect(fetchRange).toHaveBeenCalledTimes(4);
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });

    it("keeps a valid distant probe while its body is making progress", async () => {
        const offset = 4 * 1024 * 1024;
        let body!: ReadableStreamDefaultController<Uint8Array>;
        const fetchRange = vi
            .fn()
            .mockImplementationOnce(
                () => new Response(new ReadableStream(), { status: 206 }),
            )
            .mockImplementationOnce(
                () =>
                    new Response(
                        new ReadableStream<Uint8Array>({
                            start(controller) {
                                body = controller;
                            },
                        }),
                        {
                            status: 206,
                            headers: {
                                "Content-Range": `bytes ${offset}-${offset + 1}/${offset + 2}`,
                            },
                        },
                    ),
            );
        const Source = httpSource(fetchRange);
        const source = new Source("/file", {});
        source.size = offset + 2;
        vi.useFakeTimers();
        try {
            await source.startStream(0);
            await vi.advanceTimersByTimeAsync(0);
            source.setProbeMode(true);
            const pending = source.read(offset, 2);
            void pending.catch(() => {});
            await vi.advanceTimersByTimeAsync(5000);
            body.enqueue(Uint8Array.of(42));
            await vi.advanceTimersByTimeAsync(14000);
            expect(fetchRange).toHaveBeenCalledTimes(2);
            body.enqueue(Uint8Array.of(23));
            expect(new Uint8Array(await pending)).toEqual(
                Uint8Array.of(42, 23),
            );
        } finally {
            source.close();
            vi.useRealTimers();
        }
    });

    it.each(["waiting for headers", "waiting to retry"])(
        "releases a probe %s when a newer seek starts",
        async (phase) => {
            const offset = 4 * 1024 * 1024;
            const latest = 6 * 1024 * 1024;
            const fetchRange = vi
                .fn(
                    (_url: string, _request: RequestInit) =>
                        new Response(new ReadableStream(), { status: 206 }),
                )
                .mockImplementationOnce(
                    () => new Response(new ReadableStream(), { status: 206 }),
                )
                .mockImplementationOnce((_url, request) =>
                    phase === "waiting to retry"
                        ? new Response(null, {
                              status: 503,
                              headers: { "Retry-After": "8" },
                          })
                        : new Promise((_resolve, reject) => {
                              const signal = request.signal!;
                              signal.addEventListener(
                                  "abort",
                                  () => reject(signal.reason),
                                  { once: true },
                              );
                          }),
                )
                .mockImplementationOnce(
                    () =>
                        new Response(Uint8Array.of(42), {
                            status: 206,
                            headers: {
                                "Content-Range": `bytes ${latest}-${latest}/${latest + 1}`,
                            },
                        }),
                );
            const Source = httpSource(fetchRange);
            const source = new Source("/file", {});
            source.size = latest + 1;
            vi.useFakeTimers();
            try {
                await source.startStream(0);
                await vi.advanceTimersByTimeAsync(0);
                source.setProbeMode(true);
                source.hintSeek(offset);
                let aborted = false;
                void source.read(offset, 1).catch((error: Error) => {
                    aborted = error.name === "AbortError";
                });
                await vi.advanceTimersByTimeAsync(50);
                source.hintSeek(latest);
                await vi.advanceTimersByTimeAsync(0);
                expect(aborted).toBe(true);
                expect(fetchRange).toHaveBeenCalledTimes(2);
                expect(new Uint8Array(await source.read(latest, 1))).toEqual(
                    Uint8Array.of(42),
                );
            } finally {
                source.close();
                vi.useRealTimers();
            }
        },
    );

    it("does not mistake a metadata read cursor at EOF for a fully retained file", () => {
        const start = patched.indexOf("  getBufferedTime() {");
        const end = patched.indexOf("  isHttpSource()", start);
        const sourceStart = patched.indexOf("  getRetainedEnd() {");
        const sourceEnd = patched.indexOf("  getBufferedEnd() {", sourceStart);
        const Source = new Function(
            `return class { ${patched.slice(sourceStart, sourceEnd)} }`,
        )();
        const makeCore = new Function(
            "HttpSource",
            "FileSource",
            "SegmentStreamSource",
            `return class { ${patched.slice(start, end)} }`,
        );
        const Core = makeCore(Source, class {}, class {});
        const core = new Core();
        const source = new Source();
        Object.assign(source, {
            position: 1000,
            bufferEnd: 40,
            headFilled: 0,
            getPosition: () => source.position,
            getBufferedEnd: () => Math.max(source.position, source.bufferEnd),
            getBufferedStart: () => 0,
            isFullyCached: () => false,
        });
        Object.assign(core, {
            source,
            mediaInfo: { duration: 100 },
            fileSize: 1000,
            lastBufferedTime: 6,
            _bufferedLatchBytes: 40,
            getCurrentTime: () => 2,
        });

        expect(core.getBufferedTime()).toBe(6);
        source.position = 20;
        expect(core.getBufferedTime()).toBe(6);

        source.bufferEnd = 1000;
        source.position = 60;
        expect(core.getBufferedTime()).toBe(100);

        source.position = 20;
        source.bufferEnd = 40;
        expect(core.getBufferedTime()).toBe(4);
    });

    it("bounds decoded desktop WebCodecs pictures on memory-constrained clients", () => {
        const start = patched.indexOf("  videoQueueCapFrames(A2, I2, g2) {");
        const end = patched.indexOf("  hasPictureToCarryARewind(", start);
        const makeCore = new Function(
            "MoviPlayer",
            "navigator",
            `return class { ${patched.slice(start, end)} }`,
        );
        const cap = (
            deviceMemory: number | undefined,
            rate: number,
            frameRate = 24,
            mobile4k = false,
        ) => {
            const Core = makeCore(
                { _isMobileDevice: mobile4k, BOUND_RESUME_CUSHION_S: 0.2 },
                { deviceMemory },
            );
            const core = new Core();
            core.trackManager = {
                getActiveVideoTrack: () => ({
                    width: mobile4k ? 3840 : 1920,
                    height: mobile4k ? 2160 : 1080,
                    frameRate,
                }),
            };
            return core.videoQueueCapFrames(false, false, rate);
        };
        expect(cap(1, 1)).toBe(8);
        expect(cap(4, 2)).toBe(8);
        expect(cap(4, 1, 120)).toBe(26);
        expect(cap(8, 1)).toBe(100);
        expect(cap(undefined, 1)).toBe(100);
        expect(cap(4, 1, 24, true)).toBe(16);
    });

    it("keeps the paused playhead when a pending picture resync receives its bytes", async () => {
        const start = patched.indexOf("  async resyncVideoToAudio(");
        const end = patched.indexOf("  ensureBackgroundPump()", start);
        const makeCore = new Function(
            "g",
            "Je",
            "MoviPlayer",
            `return class { ${patched.slice(start, end)} }`,
        );
        const Core = makeCore({ debug() {}, error() {} }, "", {
            RESYNC_HOLD_MS: 2500,
        });
        const entered = Promise.withResolvers<void>();
        const bytesDelivered = Promise.withResolvers<void>();
        const seekClock = vi.fn();
        const present = vi.fn();
        const process = vi.fn();
        let state = "playing";
        const core = Object.assign(new Core(), {
            animationFrameId: null,
            seekSessionId: 0,
            seekTargetTime: -1,
            startTime: 0,
            stateManager: { is: (phase: string) => state === phase },
            audioRenderer: {
                getAudioClock: () => 2.971,
                getMaxScheduledMediaTime: () => 2.971,
            },
            videoRenderer: { clearQueue() {}, startPresentationLoop: present },
            clock: { seek: seekClock },
            demuxer: {
                seek: () => {
                    entered.resolve();
                    return bytesDelivered.promise;
                },
            },
            processLoop: process,
        });

        const recovery = core.resyncVideoToAudio("Picture fell behind");
        await entered.promise;
        state = "paused";
        bytesDelivered.resolve();
        await recovery;

        expect(seekClock).not.toHaveBeenCalled();
        expect(present).not.toHaveBeenCalled();
        expect(process).not.toHaveBeenCalled();
        expect(core.seekTargetTime).toBe(-1);
        expect(core._demuxerAheadOfClock).toBe(true);

        state = "playing";
        await core.resyncVideoToAudio("Picture fell behind");
        expect(seekClock).toHaveBeenCalledExactlyOnceWith(2.971);
        expect(present).toHaveBeenCalledOnce();
    });

    it.each(["complete", "fail"])(
        "protects the newer playback clock when a superseded demux seek ends with %s",
        async (outcome) => {
            const start = patched.indexOf("  async seek(A2, I2) {");
            const end = patched.indexOf("  abandonSupersededSeek(A2) {", start);
            const makeCore = new Function(
                "g",
                "Je",
                "HttpSource",
                `return class { ${patched.slice(start, end)} }`,
            );
            const Core = makeCore({ info() {}, warn() {} }, "", class {});
            let release!: () => void;
            const native = new Promise<void>((resolve, reject) => {
                release =
                    outcome === "complete"
                        ? resolve
                        : () => reject(new Error("old read failed"));
            });
            const entered = Promise.withResolvers<void>();
            const core = Object.assign(new Core(), {
                stateManager: {
                    getState: () => "playing",
                    canSeek: () => true,
                    setState: vi.fn(),
                },
                getSourceFailure: () => null,
                startTime: 0,
                seekSessionId: 0,
                animationFrameId: null,
                emit: vi.fn(),
                getDuration: () => 100,
                stopPauseBuffering() {},
                discardLoopPreroll() {},
                dropVideoReadAhead() {},
                videoDecoder: { flush() {} },
                audioDecoder: { flush() {} },
                audioRenderer: { reset() {} },
                clock: { pause() {}, seek: vi.fn() },
                demuxer: {
                    seek: () => {
                        entered.resolve();
                        return native;
                    },
                },
                audioDemuxer: { seek: vi.fn() },
                abandonSupersededSeek: vi.fn(),
            });
            const previous = core.seek(17);
            await entered.promise;
            core.seekSessionId++;
            core.seekingToKeyframe = true;
            release();
            await previous;
            expect(core.abandonSupersededSeek).toHaveBeenCalledWith(1);
            expect(core.clock.seek).not.toHaveBeenCalled();
            expect(core.audioDemuxer.seek).not.toHaveBeenCalled();
            expect(core.seekingToKeyframe).toBe(true);
        },
    );

    it.each([
        ["keeps playing after a seek while buffering ends", true],
        ["stays paused after a seek by a paused viewer", false],
    ])("%s", async (_name, resuming) => {
        const start = patched.indexOf("  async seek(A2, I2) {");
        const end = patched.indexOf("  abandonSupersededSeek(A2) {", start);
        const makeCore = new Function(
            "g",
            "Je",
            "HttpSource",
            `return class { ${patched.slice(start, end)} }`,
        );
        const Core = makeCore({ info() {}, warn() {} }, "", class {});
        const core = Object.assign(new Core(), {
            _resumeToPlayPending: resuming,
            wasPlayingBeforeSeek: false,
            stateManager: {
                getState: () => "paused",
                canSeek: () => true,
                setState() {},
            },
            getSourceFailure: () => null,
            demuxer: {},
            seekSessionId: 0,
            animationFrameId: null,
            emit() {},
            stopPauseBuffering() {},
            discardLoopPreroll() {},
            clock: { pause() {} },
            // End the attempt here; the remembered intention is already set.
            videoDecoder: { flush: () => void core.seekSessionId++ },
            abandonSupersededSeek: vi.fn(),
        });
        await core.seek(17);
        expect(core.abandonSupersededSeek).toHaveBeenCalledOnce();
        expect(core.wasPlayingBeforeSeek).toBe(resuming);
    });

    it("pins the ESM slim entry for build/dev and excludes dependency prebundling", () => {
        const plugin = moviPlayerBuild();
        expect(plugin.enforce).toBe("pre");
        expect(plugin.resolveId("movi-player/element/slim")).toBe(entry);
        expect(entry.endsWith("/element.slim.js")).toBe(true);
        expect(plugin.resolveId("movi-player/movi.wasm")).toBeNull();
        expect(plugin.config()).toEqual({
            optimizeDeps: { exclude: ["movi-player/element/slim"] },
        });
    });

    it.each([
        ["versioned dev", entry + "?v=reviewed"],
        ["timestamped dev", entry + "?t=123"],
        ["filesystem dev", "/@fs" + entry],
    ])(
        "applies the same recipe to %s without writing the package",
        (_name, id) => {
            const plugin = moviPlayerBuild();
            expect(plugin.transform(installed, id)).toEqual(production);
            expect(readFileSync(entry, "utf8")).toBe(installed);
        },
    );

    it("recognizes a real symlink to the installed entry", () => {
        const directory = mkdtempSync(join(tmpdir(), "tgdrive-movi-build-"));
        temporaryDirectories.push(directory);
        const alias = join(directory, "linked-package");
        symlinkSync(dirname(entry), alias, "dir");
        const plugin = moviPlayerBuild();
        expect(
            plugin.transform(
                installed,
                join(alias, "element.slim.js") + "?v=one",
            ),
        ).toEqual(production);
    });

    it("ignores unrelated modules, virtual modules and non-executable raw/url imports", () => {
        const plugin = moviPlayerBuild();
        for (const id of [
            entry + "?raw",
            entry + "?url",
            "\0" + entry,
            join(dirname(entry), "element.slim.cjs"),
            "/missing-package/element.slim.js",
            "/src/player.ts",
        ])
            expect(plugin.transform("unrelated source", id)).toBeNull();
    });

    it("rejects changed source before applying a patch", () => {
        const plugin = moviPlayerBuild();
        expect(() => plugin.transform(installed + " ", entry)).toThrow(
            /differs from the reviewed package/,
        );
        expect(() => plugin.transform(patched, entry)).toThrow(
            /differs from the reviewed package/,
        );
    });

    it("rejects changed package versions before serving or building", () => {
        vi.mocked(readFileSync).mockReturnValueOnce(
            JSON.stringify({ version: "0.4.2" }),
        );
        expect(() => moviPlayerBuild()).toThrow(/Review the Movi build patch/);
    });
});

describe("a pause while the sound output still starts", () => {
    const start = patched.indexOf(
        "  async play() {",
        patched.indexOf("Prebuffer complete"),
    );
    const methods = patched.slice(
        start,
        patched.indexOf("  demuxInFlight = false;", start),
    );
    const Player = new Function(
        "g",
        "Je",
        "HttpSource",
        `return class {\n${methods}\n};`,
    )({ info() {}, warn() {}, debug() {}, error() {} }, "test", class {});

    function pausedPlayer() {
        const opened: (() => void)[] = [];
        let state = "paused";
        const player = Object.assign(new Player(), {
            _playStartTime: 1,
            animationFrameId: null,
            startTime: 0,
            clock: { getTime: () => 2, start: vi.fn(), pause: vi.fn() },
            stateManager: {
                getState: () => state,
                setState: (next: string) => ((state = next), true),
                canPlay: () => state === "paused",
                canPause: () => state === "playing",
            },
            audioRenderer: {
                play: () => new Promise<void>((done) => opened.push(done)),
                pause: vi.fn(),
            },
        });
        for (const name of [
            "stopPauseBuffering",
            "startPauseBuffering",
            "requestWakeLock",
            "releaseWakeLock",
            "stopBackgroundTimer",
            "processLoop",
            "startAudioLoop",
        ])
            player[name] = vi.fn();
        return { player, opened, state: () => state };
    }

    it("keeps the video paused and turns the sound off again", async () => {
        const { player, opened, state } = pausedPlayer();
        const playing = player.play();
        player.pause();
        opened[0]!();
        await playing;
        expect(state()).toBe("paused");
        expect(player.clock.start).not.toHaveBeenCalled();
        expect(player.processLoop).not.toHaveBeenCalled();
        expect(player.audioRenderer.pause).toHaveBeenCalledOnce();
    });

    it("starts once when play follows the pause", async () => {
        const { player, opened, state } = pausedPlayer();
        const first = player.play();
        player.pause();
        const second = player.play();
        for (const open of opened) open();
        await Promise.all([first, second]);
        expect(state()).toBe("playing");
        expect(player.processLoop).toHaveBeenCalledOnce();
        expect(player.audioRenderer.pause).not.toHaveBeenCalled();
    });

    it("leaves the sound to a jump that took the start over", async () => {
        const { player, opened, state } = pausedPlayer();
        const playing = player.play();
        expect(player.starting).toBe(true);
        // What seek() does with a start that is under way.
        player.endStart();
        player.wasPlayingBeforeSeek = true;
        opened[0]!();
        await playing;
        expect(state()).toBe("paused");
        expect(player.clock.start).not.toHaveBeenCalled();
        expect(player.audioRenderer.pause).not.toHaveBeenCalled();
    });
});

describe("playback without decodable sound", () => {
    const start = patched.indexOf("  unplayableAudioTrack = null;");
    const methods = patched.slice(
        start,
        patched.indexOf("  async recoverBrokenAudio() {", start),
    );
    const Player = new Function(
        "g",
        "Je",
        `return class { disableAudio = false;\n${methods}\n};`,
    )({ warn() {} }, "test");

    it("turns the sound off, drops waiting packets and can turn it on again", () => {
        const pause = vi.fn();
        const player = Object.assign(new Player(), {
            audioDecoder: { pendingChunks: [1, 2] },
            audioRenderer: { pause },
        });
        expect(player.releaseSilencedAudio()).toBe(false);
        player.silenceUnplayableAudio({ id: 1, codec: "tta" });
        expect(player.disableAudio).toBe(true);
        expect(player.audioDecoder.pendingChunks).toEqual([]);
        expect(pause).toHaveBeenCalledOnce();
        expect(player.releaseSilencedAudio()).toBe(true);
        expect(player.disableAudio).toBe(false);
        expect(player.unplayableAudioTrack).toBeNull();
    });

    it("leaves correcting a late picture to TGDrive", () => {
        expect(patched).toContain("static TGDRIVE_OWNS_PICTURE_SYNC = true;");
        expect(patched).not.toContain(
            "this._videoLagResyncs < MoviPlayer.MAX_VIDEO_LAG_RESYNCS",
        );
    });
});

describe("pictures on the seek bar and chapter cards", () => {
    const method = (name: string) => {
        const start = patched.indexOf(`  async ${name}(`);
        expect(start).toBeGreaterThan(-1);
        return patched.slice(start, patched.indexOf("\n  }\n", start) + 4);
    };
    const player = (tile: object | null) =>
        Object.assign(
            new (new Function(
                `return class { ${method("getPreviewFrame")} };`,
            )())(),
            {
                previewsAllowed: () => true,
                previewKey: () => null,
                storyboardSource: {},
                ensureStoryboard: async () => ({ tileAt: () => tile }),
                cropStoryboardTile: async () => "stored picture",
            },
        );

    it("come from the stored sheet and never from the video", async () => {
        await expect(player({}).getPreviewFrame(12)).resolves.toBe(
            "stored picture",
        );
        await expect(player(null).getPreviewFrame(12)).resolves.toBeNull();
        for (const removed of [
            "_tgPreview",
            "cachePreviewBytes",
            "thumbnailBindings.readKeyframe(",
            "new ThumbnailRenderer()",
        ])
            expect(patched.includes(removed), removed).toBe(false);
    });

    it("leave one request path for the video's ranges", () => {
        const source = patched.slice(
            patched.indexOf('const QA = "HttpSource"'),
            patched.indexOf('const rA = "ThumbnailHttpSource"'),
        );
        expect(source.match(/this\.fetchRange\(/g)).toHaveLength(3);
        expect(method("fetchRange")).toContain("observeRangeResponse");
    });
});

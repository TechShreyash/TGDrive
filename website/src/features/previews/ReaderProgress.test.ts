import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../shared/api";
import {
    createReaderProgress,
    type BrowserStoragePort,
    type ProgressTransport,
} from "./ReaderProgress";
import { pdfResumePage } from "./pdf/pdfProgressHelpers";
import {
    formatVideoTime,
    loadServerVideoPositions,
    readLocalVideoPositions,
    savedVideoResumeTime,
    videoPositionChange,
    VIDEO_POSITION_CHANGED,
} from "./video/videoProgressHelpers";

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

function memoryStoragePort(
    initial: Record<string, string> = {},
    overrides: Partial<BrowserStoragePort> = {},
): { port: BrowserStoragePort; stored: Map<string, string>; events: Event[] } {
    const stored = new Map<string, string>(Object.entries(initial));
    const events: Event[] = [];
    let nextId = 0;
    let now = 1000;
    const port: BrowserStoragePort = {
        getItem: (key) => stored.get(key) ?? null,
        setItem: (key, value) => {
            stored.set(key, value);
        },
        removeItem: (key) => {
            stored.delete(key);
        },
        claimOwnership: async (_scopeKey, update) => {
            update([]);
        },
        dispatchEvent: (event) => {
            events.push(event);
        },
        nowSeconds: () => ++now,
        monotonicNowMs: () => Date.now(),
        randomId: () => `writer-${++nextId}`,
        onForeground: () => () => {},
        ...overrides,
    };
    return { port, stored, events };
}

function noopTransport(): ProgressTransport {
    return {
        read: async () => ({ progress: null }),
        readGeneration: async () => ({ generation: null }),
        beginSession: async () => ({
            session_id: "a".repeat(32),
            generation: "b".repeat(64),
            progress: null,
            save_interval_seconds: 5,
        }),
        save: async () => ({ progress: null }),
        summaries: async () => ({ progress: {} }),
    };
}

describe("ReaderProgress formatting and resume boundaries", () => {
    it.each<[number, string]>([
        [0, "0:00"],
        [37.9, "0:37"],
        [60, "1:00"],
        [3599.9, "59:59"],
        [3600, "1:00:00"],
        [3657, "1:00:57"],
        [4320, "1:12:00"],
        [4635, "1:17:15"],
        [36000, "10:00:00"],
        [86400, "24:00:00"],
    ])("formats %s seconds as %s", (seconds, label) => {
        expect(formatVideoTime(seconds)).toBe(label);
    });

    it.each([
        [0, 5, 0],
        [2, 5, 0],
        [2.01, 5, 2.01],
        [2.99, 5, 2.99],
        [3, 5, 0],
        [1, 2, 0],
        [180, 3600, 180],
        [3597.9, 3600, 3597.9],
        [3598, 3600, 0],
        [4000, 3600, 0],
        [Number.NaN, 10, 0],
        [5, Number.POSITIVE_INFINITY, 0],
    ])(
        "bounds saved video resume time %s of %s as %s",
        (time, duration, expected) => {
            expect(savedVideoResumeTime(time, duration)).toBe(expected);
        },
    );

    it("requires matching page count for PDF resume", () => {
        expect(
            pdfResumePage(
                { page_number: 4, page_count: 10, updated_at: 1 },
                10,
            ),
        ).toBe(4);
        expect(
            pdfResumePage({ page_number: 4, page_count: 10, updated_at: 1 }, 9),
        ).toBeNull();
        expect(pdfResumePage(null, 10)).toBeNull();
    });
});

describe("Messages about audio positions", () => {
    it("names the file as audio in the server and the browser store", async () => {
        const problems: string[] = [];
        const options = {
            fileId: "song",
            kind: "video",
            media: "audio",
            onProblem: (message: string) => problems.push(message),
        } as const;
        const server = createReaderProgress({
            ...options,
            mode: "server",
            transport: {
                ...noopTransport(),
                beginSession: async () => {
                    throw new ApiError("offline", 503);
                },
            },
            storage: memoryStoragePort().port,
        });
        await Promise.resolve();
        server.observeActivation();
        await server.start();
        await vi.waitFor(() => expect(problems).toHaveLength(1));
        expect(problems[0]).toMatch(/^Audio progress .* reopen this file /);
        const local = createReaderProgress({
            ...options,
            mode: "share",
            storage: memoryStoragePort(
                {},
                {
                    getItem: () => {
                        throw new Error("blocked");
                    },
                },
            ).port,
        });
        await local.load(new AbortController().signal);
        expect(problems[1]).toContain("Your audio position");
    });
});

describe("ReaderProgress local storage adapter and legacy bookmarks", () => {
    it("reads legacy v1 video bookmarks and masks them on zero without deleting v1", async () => {
        const { port, stored } = memoryStoragePort({
            "tgdrive.video.position.v1:file-1": "42.5",
        });
        const reader = createReaderProgress({
            fileId: "file-1",
            kind: "video",
            mode: "share",
            onProblem: vi.fn(),
            transport: noopTransport(),
            storage: port,
        });
        expect(await reader.load(new AbortController().signal)).toEqual({
            position_seconds: 42.5,
            duration_seconds: 0,
            updated_at: 0,
        });

        await reader.start();
        await reader.save({ position_seconds: 0, duration_seconds: 120 });
        expect(stored.get("tgdrive.video.position.v1:file-1")).toBe("42.5");
        expect(stored.get("tgdrive.video.position.v2:share:file-1")).toBe("0");

        const reopened = createReaderProgress({
            fileId: "file-1",
            kind: "video",
            mode: "share",
            onProblem: vi.fn(),
            transport: noopTransport(),
            storage: port,
        });
        expect(await reopened.load(new AbortController().signal)).toBeNull();
        reader.close();
        reopened.close();
    });

    it("keeps the last position of a viewer that closes while it waits for its turn", async () => {
        const waiting: (() => void)[] = [];
        let slow = false;
        const { port, stored } = memoryStoragePort(
            {},
            {
                claimOwnership: async (_scopeKey, update) => {
                    if (slow)
                        await new Promise<void>((done) => waiting.push(done));
                    update([]);
                },
            },
        );
        const open = () =>
            createReaderProgress({
                fileId: "file-1",
                kind: "video",
                mode: "share",
                onProblem: vi.fn(),
                transport: noopTransport(),
                storage: port,
            });
        const load = (reader: ReturnType<typeof open>) =>
            reader.load(new AbortController().signal);
        const first = open();
        await first.start();
        first.close({ position_seconds: 12, duration_seconds: 30 });

        slow = true;
        const second = open();
        expect(await load(second)).toMatchObject({ position_seconds: 12 });
        const started = second.start();
        await Promise.resolve();
        second.close({ position_seconds: 0, duration_seconds: 30 });
        expect(await load(open())).toBeNull();

        // Its turn comes after a third viewer took the file over.
        slow = false;
        const third = open();
        await third.start();
        third.close({ position_seconds: 20, duration_seconds: 30 });
        waiting.forEach((done) => done());
        await started;
        expect(await load(open())).toMatchObject({ position_seconds: 20 });
        expect(
            [...stored.keys()].filter((key) => key.includes("writer-2")),
        ).toEqual([]);
    });

    it("reads and persists local PDF bookmarks per scope and bounds history to 200", async () => {
        const initial: Record<string, string> = {};
        const seed: Record<string, unknown> = {};
        for (let index = 0; index < 200; index++) {
            seed["file-" + index] = {
                page_number: 2,
                page_count: 10,
                updated_at: index + 1,
            };
        }
        initial["tgdrive.pdf.positions.v1:share"] = JSON.stringify(seed);
        const { port, stored } = memoryStoragePort(initial);

        const shareReader = createReaderProgress({
            fileId: "new-pdf",
            kind: "pdf",
            mode: "share",
            onProblem: vi.fn(),
            transport: noopTransport(),
            storage: port,
        });
        await shareReader.start();
        await shareReader.save({ page_number: 5, page_count: 10 });

        const savedMap = JSON.parse(
            stored.get("tgdrive.pdf.positions.v1:share")!,
        ) as Record<string, unknown>;
        expect(Object.keys(savedMap)).toHaveLength(200);
        expect(savedMap["file-0"]).toBeUndefined();
        expect(savedMap["new-pdf"]).toMatchObject({
            page_number: 5,
            page_count: 10,
        });

        const demoReader = createReaderProgress({
            fileId: "new-pdf",
            kind: "pdf",
            mode: "demo",
            onProblem: vi.fn(),
            transport: noopTransport(),
            storage: port,
        });
        expect(await demoReader.load(new AbortController().signal)).toBeNull();
        shareReader.close();
        demoReader.close();
    });

    it("isolates browser-storage errors uniformly without throwing on load, save, pagehide, or close", async () => {
        const getItem = vi.fn(() => {
            throw new Error("Storage blocked");
        });
        const setItem = vi.fn(() => {
            throw new Error("Storage full");
        });
        const removeItem = vi.fn(() => {
            throw new Error("Storage blocked");
        });
        const claimOwnership = vi.fn(async () => {
            throw new Error("IDB blocked");
        });
        const { port } = memoryStoragePort(
            {},
            {
                getItem,
                setItem,
                removeItem,
                claimOwnership,
            },
        );
        const problem = vi.fn();
        const reader = createReaderProgress({
            fileId: "file-1",
            kind: "pdf",
            mode: "share",
            onProblem: problem,
            transport: noopTransport(),
            storage: port,
        });

        await expect(
            reader.load(new AbortController().signal),
        ).resolves.toBeNull();
        expect(problem).toHaveBeenCalledTimes(1);
        expect(problem).toHaveBeenCalledWith(
            expect.stringContaining("Browser storage is unavailable"),
        );
        expect(getItem).toHaveBeenCalledTimes(1);
        await expect(reader.start()).resolves.toBeUndefined();
        await expect(
            reader.save({ page_number: 3, page_count: 10 }),
        ).resolves.toBeUndefined();
        expect(() =>
            reader.pagehide(false, { page_number: 4, page_count: 10 }),
        ).not.toThrow();
        expect(() =>
            reader.close({ page_number: 4, page_count: 10 }),
        ).not.toThrow();
        expect(claimOwnership).not.toHaveBeenCalled();
        expect(setItem).not.toHaveBeenCalled();
    });

    it("does not restore or write final PDF slots when tgdrive.pdf.* storage is blocked", async () => {
        const stored = new Map<string, string>();
        const { port } = memoryStoragePort(
            {},
            {
                getItem: (key) => {
                    if (key.startsWith("tgdrive.pdf."))
                        throw new Error("Storage blocked");
                    return stored.get(key) ?? null;
                },
                setItem: (key, value) => {
                    if (key.startsWith("tgdrive.pdf."))
                        throw new Error("Storage blocked");
                    stored.set(key, value);
                },
                removeItem: (key) => {
                    stored.delete(key);
                },
            },
        );
        const problem = vi.fn();
        const reader = createReaderProgress({
            fileId: "file-1",
            kind: "pdf",
            mode: "share",
            onProblem: problem,
            transport: noopTransport(),
            storage: port,
        });
        expect(await reader.load(new AbortController().signal)).toBeNull();
        expect(problem).toHaveBeenCalledWith(
            expect.stringContaining("Browser storage is unavailable"),
        );
        await reader.start();
        await reader.save({ page_number: 4, page_count: 10 });
        reader.pagehide(false, { page_number: 4, page_count: 10 });
        expect(
            [...stored.keys()].filter((k) => k.includes(":file-1:")),
        ).toEqual([]);

        const reloaded = createReaderProgress({
            fileId: "file-1",
            kind: "pdf",
            mode: "share",
            onProblem: vi.fn(),
            transport: noopTransport(),
            storage: port,
        });
        expect(await reloaded.load(new AbortController().signal)).toBeNull();
        reloaded.close();
    });

    it("reads local video summaries only when measured duration matches current position", async () => {
        const { port, events } = memoryStoragePort();
        const reader = createReaderProgress({
            fileId: "known",
            kind: "video",
            mode: "share",
            onProblem: vi.fn(),
            transport: noopTransport(),
            storage: port,
        });
        await reader.start();
        await reader.save({ position_seconds: 30, duration_seconds: 120 });
        expect(events).toHaveLength(1);
        expect(videoPositionChange(events[0]!)).toMatchObject({
            fileId: "known",
            mode: "share",
            position: { position_seconds: 30, duration_seconds: 120 },
        });
        expect(readLocalVideoPositions(["known"], "share", port)).toEqual({
            known: expect.objectContaining({
                position_seconds: 30,
                duration_seconds: 120,
            }),
        });
        expect(readLocalVideoPositions(["known"], "demo", port)).toEqual({});
        reader.close();
    });

    it("rejects malformed video position events", () => {
        for (const detail of [
            null,
            { fileId: "../file", mode: "server", position: null },
            { fileId: "file", mode: "owner", position: null },
            {
                fileId: "file",
                mode: "server",
                position: {
                    position_seconds: 200,
                    duration_seconds: 120,
                    updated_at: 1,
                },
            },
        ]) {
            expect(
                videoPositionChange(
                    new CustomEvent(VIDEO_POSITION_CHANGED, { detail }),
                ),
            ).toBeNull();
        }
    });
});

describe("ReaderProgress server lifecycle, close/pagehide, and summaries", () => {
    const validSession = {
        session_id: "a".repeat(32),
        generation: "b".repeat(64),
        progress: null,
        save_interval_seconds: 5,
    };

    it("loads server progress via /api/v1/files/{id}/progress?kind= without reading local storage", async () => {
        const { port, stored } = memoryStoragePort({
            "tgdrive.video.position.v1:file": "37.5",
        });
        const read = vi.fn(async () => ({ progress: null }));
        const reader = createReaderProgress({
            fileId: "file",
            kind: "video",
            mode: "server",
            onProblem: vi.fn(),
            transport: { ...noopTransport(), read },
            storage: port,
        });
        expect(await reader.load(new AbortController().signal)).toBeNull();
        expect(read).toHaveBeenCalledWith(
            "file",
            "video",
            expect.any(AbortSignal),
        );
        expect(stored.size).toBe(1);
        reader.close();
    });

    it("rejects malformed server positions and catches batch summary violations", async () => {
        const { port } = memoryStoragePort();
        const reader = createReaderProgress({
            fileId: "file",
            kind: "pdf",
            mode: "server",
            onProblem: vi.fn(),
            transport: {
                ...noopTransport(),
                read: async () => ({
                    progress: { page_number: 0, page_count: 10, updated_at: 1 },
                }),
            },
            storage: port,
        });
        await expect(reader.load(new AbortController().signal)).rejects.toThrow(
            "could not be verified",
        );
        reader.close();

        const summaries = vi.fn(async () => ({
            progress: {
                file: {
                    position_seconds: 30,
                    duration_seconds: 120,
                    updated_at: 100,
                },
            },
        }));
        const rows = await loadServerVideoPositions(
            ["file", "file", "missing"],
            new AbortController().signal,
            { ...noopTransport(), summaries },
        );
        expect(rows.file!.position_seconds / rows.file!.duration_seconds).toBe(
            0.25,
        );
        expect(summaries).toHaveBeenCalledWith(
            "video",
            ["file", "missing"],
            expect.any(AbortSignal),
        );

        await expect(
            loadServerVideoPositions(
                Array.from({ length: 129 }, (_, index) => "file-" + index),
                new AbortController().signal,
                { ...noopTransport(), summaries },
            ),
        ).rejects.toThrow("128 files");
    });

    it("sends exactly one final PUT on pagehide/close without duplicate final saves or closed-writer recreation", async () => {
        vi.useFakeTimers();
        let monotonic = 0;
        const { port, events } = memoryStoragePort(
            {},
            { monotonicNowMs: () => monotonic },
        );
        const writes: Record<string, unknown>[] = [];
        let sessionCalls = 0;
        const transport: ProgressTransport = {
            ...noopTransport(),
            beginSession: async () => ({
                ...validSession,
                session_id: `${++sessionCalls}`.padEnd(32, "a"),
            }),
            save: async (_fileId, _kind, body) => {
                writes.push(body);
                return { progress: { ...body, updated_at: 1000 } };
            },
        };
        const reader = createReaderProgress({
            fileId: "file",
            kind: "video",
            mode: "server",
            onProblem: vi.fn(),
            transport,
            storage: port,
        });
        await vi.advanceTimersByTimeAsync(0);
        reader.observeActivation();
        await reader.start();
        await reader.save({ position_seconds: 10, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);
        expect(writes).toHaveLength(1);

        // pagehide passes the closing snapshot and closes the active writer.
        // Subsequent close() on unmount must NOT issue a second final PUT!
        reader.pagehide(false, { position_seconds: 25, duration_seconds: 100 });
        reader.close({ position_seconds: 25, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);

        expect(writes).toHaveLength(2);
        expect(writes[1]).toMatchObject({
            position_seconds: 25,
            sequence: 2,
            final: true,
        });
        expect(events).toHaveLength(2);
    });

    it("recovers cleanly after non-persistent pagehide by starting one replacement writer on next play without re-instantiating", async () => {
        vi.useFakeTimers();
        const writes: Record<string, unknown>[] = [];
        let sessionCalls = 0;
        const transport: ProgressTransport = {
            ...noopTransport(),
            beginSession: async () => ({
                ...validSession,
                session_id: `${++sessionCalls}`.padEnd(32, "a"),
                generation: `${sessionCalls}`.padEnd(64, "b"),
            }),
            save: async (_fileId, _kind, body) => {
                writes.push(body);
                return { progress: { ...body, updated_at: 1000 } };
            },
        };
        const { port } = memoryStoragePort();
        const reader = createReaderProgress({
            fileId: "file",
            kind: "video",
            mode: "server",
            onProblem: vi.fn(),
            transport,
            storage: port,
        });
        await vi.advanceTimersByTimeAsync(0);
        reader.observeActivation();
        await reader.start();
        await reader.save({ position_seconds: 10, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);

        reader.pagehide(true, { position_seconds: 15, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);
        expect(writes.filter((w) => w.final === true)).toHaveLength(1);

        // Next user play activates a fresh replacement writer on the same ReaderProgress instance.
        reader.observeActivation(true);
        await reader.start();
        await reader.save({ position_seconds: 20, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);
        reader.close({ position_seconds: 30, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);

        expect(sessionCalls).toBe(2);
        expect(writes.filter((w) => w.final === true)).toHaveLength(2);
        expect(writes.at(-1)).toMatchObject({
            position_seconds: 30,
            final: true,
        });
    });

    it("refreshes passive generation on foreground and isolates 409 conflicts", async () => {
        vi.useFakeTimers();
        let foregroundCallback: (() => void) | undefined;
        let currentGeneration = "a".repeat(64);
        const beginSession = vi.fn(async () => validSession);
        const save = vi.fn(async () => {
            throw new ApiError("Conflict", 409, "PDF_PROGRESS_SESSION_CHANGED");
        });
        const problem = vi.fn();
        const { port } = memoryStoragePort(
            {},
            {
                onForeground: (cb) => {
                    foregroundCallback = cb;
                    return () => {
                        foregroundCallback = undefined;
                    };
                },
            },
        );
        const reader = createReaderProgress({
            fileId: "file",
            kind: "pdf",
            mode: "server",
            onProblem: problem,
            transport: {
                ...noopTransport(),
                readGeneration: async () => ({ generation: currentGeneration }),
                beginSession,
                save,
            },
            storage: port,
        });
        await vi.advanceTimersByTimeAsync(0);
        currentGeneration = "c".repeat(64);
        foregroundCallback?.();
        await vi.advanceTimersByTimeAsync(0);

        reader.observeActivation();
        await reader.start();
        expect(beginSession).toHaveBeenCalledWith(
            "file",
            "pdf",
            "c".repeat(64),
        );

        await reader.save({ page_number: 2, page_count: 10 });
        await vi.advanceTimersByTimeAsync(0);
        expect(problem).toHaveBeenCalledWith(
            expect.stringContaining("Another reading session"),
        );

        await reader.save({ page_number: 3, page_count: 10 });
        reader.close({ page_number: 4, page_count: 10 });
        await vi.advanceTimersByTimeAsync(10000);
        expect(save).toHaveBeenCalledTimes(1);
    });

    it("paces 429 rate rejections and clears problem on next successful save", async () => {
        vi.useFakeTimers();
        let monotonic = 0;
        let attempts = 0;
        const problem = vi.fn();
        const { port } = memoryStoragePort(
            {},
            { monotonicNowMs: () => monotonic },
        );
        const reader = createReaderProgress({
            fileId: "file",
            kind: "video",
            mode: "server",
            onProblem: problem,
            transport: {
                ...noopTransport(),
                beginSession: async () => validSession,
                save: async (_id, _kind, body) => {
                    if (++attempts === 1)
                        throw new ApiError(
                            "Wait",
                            429,
                            "VIDEO_PROGRESS_RATE_LIMITED",
                            10,
                        );
                    return { progress: { ...body, updated_at: 1000 } };
                },
            },
            storage: port,
        });
        await vi.advanceTimersByTimeAsync(0);
        reader.observeActivation();
        await reader.start();
        await reader.save({ position_seconds: 1, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);
        expect(attempts).toBe(1);

        await reader.save({ position_seconds: 2, duration_seconds: 100 });
        monotonic += 9999;
        await vi.advanceTimersByTimeAsync(9999);
        expect(attempts).toBe(1);
        monotonic += 1;
        await vi.advanceTimersByTimeAsync(1);
        expect(attempts).toBe(2);
        expect(problem).toHaveBeenLastCalledWith("");
        reader.close();
    });

    it("clamps missing or zero Retry-After on 429 to at least 1s without NaN cooldown", async () => {
        vi.useFakeTimers();
        let monotonic = 0;
        let attempts = 0;
        const { port } = memoryStoragePort(
            {},
            { monotonicNowMs: () => monotonic },
        );
        const reader = createReaderProgress({
            fileId: "file",
            kind: "video",
            mode: "server",
            onProblem: vi.fn(),
            transport: {
                ...noopTransport(),
                beginSession: async () => validSession,
                save: async (_id, _kind, body) => {
                    if (++attempts === 1)
                        throw new ApiError(
                            "Wait",
                            429,
                            "VIDEO_PROGRESS_RATE_LIMITED",
                        );
                    return { progress: { ...body, updated_at: 1000 } };
                },
            },
            storage: port,
        });
        await vi.advanceTimersByTimeAsync(0);
        reader.observeActivation();
        await reader.start();
        await reader.save({ position_seconds: 1, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);
        expect(attempts).toBe(1);

        await reader.save({ position_seconds: 2, duration_seconds: 100 });
        await vi.advanceTimersByTimeAsync(0);
        expect(attempts).toBe(1);
        monotonic += 4999;
        await vi.advanceTimersByTimeAsync(4999);
        expect(attempts).toBe(1);
        monotonic += 1;
        await vi.advanceTimersByTimeAsync(1);
        expect(attempts).toBe(2);
        reader.close();
    });
});

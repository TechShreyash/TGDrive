import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryStorage } from "./transferTestHarness";
import {
    createMemoryDeviceLocks,
    createTransferApiFromHandler,
} from "./transferTestLocks";
import { TransferManager } from "./transfers";
import type { UploadChunkTransport } from "./uploadTransport";

type Failure = () => Response;
const lostConnection: Failure = () => {
    throw new TypeError("Failed to fetch");
};
const proxyPage = (status: number): Failure => {
    return () => new Response("<html>proxy</html>", { status });
};
const managers: TransferManager[] = [];

/** A complete server double that can disappear and come back. */
function server(chunkSize = 1024) {
    const state = { failure: undefined as Failure | undefined };
    const requests: string[] = [];
    const receipts = new Map<string, { size: number; offset: number }>();
    const snapshot = (id: string) => ({
        id,
        offset: receipts.get(id)!.offset,
        total_size: receipts.get(id)!.size,
        chunk_size: chunkSize,
        checksums: [],
    });
    const handle = async (url: string, options: RequestInit = {}) => {
        const method = options.method || "GET";
        requests.push(method + " " + url);
        if (state.failure) return state.failure();
        if (url === "/health/live") return Response.json({ status: "ok" });
        if (url === "/api/v1/jobs") return Response.json({ jobs: [] });
        if (url === "/api/v1/uploads") {
            const { name, total_size } = JSON.parse(String(options.body));
            receipts.set(name, { size: total_size, offset: 0 });
            return Response.json(snapshot(name), { status: 201 });
        }
        const id = url.split("/")[4] ?? "";
        const receipt = receipts.get(id)!;
        if (method === "PATCH") {
            receipt.offset += (options.body as Blob).size;
            return new Response(null, {
                status: 204,
                headers: { "Upload-Offset": String(receipt.offset) },
            });
        }
        if (method === "HEAD")
            return new Response(null, {
                headers: {
                    "Upload-Offset": String(receipt.offset),
                    "Upload-Length": String(receipt.size),
                },
            });
        if (url.endsWith("/complete"))
            return Response.json({
                id,
                job: { id, status: "queued", phase: "queued", current: 0 },
            });
        if (url.endsWith("/cancel"))
            return Response.json({ state: "cancelled" });
        return Response.json(snapshot(id));
    };
    const manager = new TransferManager({
        api: createTransferApiFromHandler(handle),
        locks: createMemoryDeviceLocks(),
        sendChunk: async (url, options) => handle(url, options),
    });
    managers.push(manager);
    return { manager, requests, state, receipts };
}
const files = (count: number) =>
    Array.from({ length: count }, (_, i) => new File(["data"], "file-" + i));
const states = (manager: TransferManager) =>
    new Set(manager.snapshot().map((item) => item.state));

beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("localStorage", createMemoryStorage());
    vi.stubGlobal("window", new EventTarget());
});
afterEach(async () => {
    for (const manager of managers.splice(0)) manager.setEnabled(false);
    await vi.advanceTimersByTimeAsync(0);
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("uploads during an outage", () => {
    it.each([
        ["a lost network", lostConnection],
        ["a restarting server", proxyPage(503)],
        ["Cloudflare without a server", proxyPage(521)],
        ["a proxy without a container", proxyPage(404)],
    ])("keeps every file queued through %s", async (_name, failure) => {
        const { manager, requests, state } = server();
        state.failure = failure;
        manager.add(files(200), "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(20_000);
        expect(states(manager)).toEqual(new Set(["queued"]));
        expect(manager.connectionNotice).toContain("continue automatically");
        // The first files found the outage. Afterwards only the light check runs.
        expect(
            requests.filter((request) => request === "POST /api/v1/uploads"),
        ).toHaveLength(3);
        expect(
            requests.filter((request) => request === "GET /health/live").length,
        ).toBeLessThan(5);

        state.failure = undefined;
        await vi.advanceTimersByTimeAsync(60_000);
        expect(manager.connectionNotice).toBe("");
        expect(manager.snapshot().every((item) => item.jobId)).toBe(true);
    });

    it("continues at once when the browser reports a connection", async () => {
        const { manager, state } = server();
        state.failure = lostConnection;
        manager.add(files(20), "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(25_000);
        state.failure = undefined;
        window.dispatchEvent(new Event("online"));
        await vi.advanceTimersByTimeAsync(0);
        expect(manager.snapshot().every((item) => item.jobId)).toBe(true);
    });

    it("shows the reason TGDrive gave", async () => {
        const { manager, state } = server();
        state.failure = () =>
            Response.json(
                { detail: "MongoDB is unavailable.", code: "DATABASE" },
                { status: 503 },
            );
        manager.add(files(5), "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(manager.connectionNotice).toContain("MongoDB is unavailable.");
    });

    it("does not wait after TGDrive itself refuses a file", async () => {
        const { manager, state } = server();
        state.failure = () =>
            Response.json({ detail: "Folder not found" }, { status: 404 });
        manager.add(files(1), "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(manager.snapshot()[0]).toMatchObject({
            state: "error",
            error: "Folder not found",
        });
    });

    it("lets a person retry without waiting for the next check", async () => {
        const { manager, requests, state } = server();
        state.failure = lostConnection;
        manager.add(files(1), "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(600_000);
        const item = manager.snapshot()[0]!;
        expect(item.state).toBe("queued");
        item.state = "error";
        state.failure = undefined;
        requests.length = 0;
        await manager.retry(item.key);
        await vi.advanceTimersByTimeAsync(0);
        expect(requests).not.toContain("GET /health/live");
        expect(item.jobId).toBe("file-0");
    });

    it("keeps files after the session ends and continues them after signing in", async () => {
        const { manager, state } = server();
        state.failure = () =>
            Response.json({ detail: "Sign in" }, { status: 401 });
        manager.add(files(2), "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        manager.setEnabled(false);
        await vi.advanceTimersByTimeAsync(10_000);
        expect(states(manager)).toEqual(new Set(["queued"]));
        state.failure = undefined;
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(manager.snapshot().every((item) => item.jobId)).toBe(true);
    });

    it("says that a file changed instead of blaming the connection", async () => {
        const { manager, state } = server();
        const [file] = files(1);
        vi.spyOn(file!, "slice").mockReturnValue({
            arrayBuffer: async () => {
                throw new DOMException("Changed", "NotReadableError");
            },
        } as unknown as Blob);
        state.failure = lostConnection;
        manager.add([file!], "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(manager.snapshot()[0]).toMatchObject({
            state: "error",
            file: undefined,
        });
        expect(manager.snapshot()[0]?.error).toContain("This file changed");
        expect(manager.connectionNotice).toBe("");
    });
});

describe("cancelling and retrying many files", () => {
    it("cancels files that were never sent in one update without server requests", async () => {
        const { manager, requests } = server();
        manager.add(files(500), "/", 10);
        const reads = vi.spyOn(localStorage, "getItem");
        const updates = vi.fn();
        manager.subscribe(updates);
        requests.length = 0;
        await manager.cancelAll();
        expect(states(manager)).toEqual(new Set(["cancelled"]));
        expect(updates).toHaveBeenCalledOnce();
        expect(requests).toEqual([]);
        // Linear in the number of files. One scan per file would be 250,000 reads.
        expect(reads.mock.calls.length).toBeLessThan(5000);
    });

    it("does not show a waiting cancellation as running again after a status check", async () => {
        const cancelled: (() => void)[] = [];
        const jobs = Array.from({ length: 6 }, (_, index) => ({
            id: "job-" + index,
            status: "running",
            phase: "uploading",
            current: 1,
            total: 4,
        }));
        const manager = new TransferManager({
            api: createTransferApiFromHandler(async (url) => {
                if (url === "/api/v1/jobs") return Response.json({ jobs });
                await new Promise<void>((resolve) => cancelled.push(resolve));
                return Response.json({
                    results: jobs.map((job) => ({
                        id: job.id,
                        status: 200,
                        job: { ...job, status: "cancelled" },
                    })),
                });
            }),
            locks: createMemoryDeviceLocks(),
        });
        managers.push(manager);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        const cancelling = manager.cancelAll();
        await vi.advanceTimersByTimeAsync(1500);
        expect(states(manager)).toEqual(new Set(["cancelling"]));
        for (let round = 0; round < 3; round++) {
            for (const finish of cancelled.splice(0)) finish();
            await vi.advanceTimersByTimeAsync(0);
        }
        await cancelling;
        expect(states(manager)).toEqual(new Set(["cancelled"]));
    });

    it("cancels many server transfers with few requests and reports each result", async () => {
        const requests: string[][] = [];
        const jobs = Array.from({ length: 250 }, (_, index) => ({
            id: "job-" + index,
            status: "running",
            phase: "uploading",
            current: 1,
            total: 4,
        }));
        const manager = new TransferManager({
            api: createTransferApiFromHandler(async (url, options) => {
                if (url === "/api/v1/jobs") return Response.json({ jobs });
                expect(url).toBe("/api/v1/jobs/cancel");
                const { ids } = JSON.parse(String(options?.body)) as {
                    ids: string[];
                };
                requests.push(ids);
                return Response.json({
                    results: ids.map((id) =>
                        id === "job-7"
                            ? {
                                  id,
                                  status: 409,
                                  code: "CANCELLATION_REFUSED",
                                  error: "Refused",
                              }
                            : {
                                  id,
                                  status: 200,
                                  job: { ...jobs[0], id, status: "cancelled" },
                              },
                    ),
                });
            }),
            locks: createMemoryDeviceLocks(),
        });
        managers.push(manager);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        const updates = vi.fn();
        manager.subscribe(updates);
        const cancelling = expect(manager.cancelAll()).rejects.toThrow(
            "Some cancellations are not confirmed",
        );
        await vi.advanceTimersByTimeAsync(1000);
        await cancelling;
        expect(requests.map((ids) => ids.length)).toEqual([100, 100, 50]);
        expect(new Set(requests.flat()).size).toBe(250);
        // Rows of one reply are saved and shown together, not one by one.
        expect(updates.mock.calls.length).toBeLessThan(10);
        const refused = manager
            .snapshot()
            .filter((item) => item.state !== "cancelled");
        expect(refused).toMatchObject([
            { jobId: "job-7", state: "cancelling", error: "Refused" },
        ]);
    });

    it("keeps an upload that the server had already saved when it was cancelled", async () => {
        const { manager, state, receipts } = server();
        const api = vi.fn();
        manager.add(files(2), "/", 10);
        manager.setEnabled(true);
        manager.setAdmissionPaused(true);
        const [first, second] = manager.snapshot();
        Object.assign(first!, { uploadId: "file-0", file: undefined });
        Object.assign(second!, { uploadId: "file-1", file: undefined });
        for (const id of ["file-0", "file-1"])
            receipts.set(id, { size: 4, offset: 4 });
        state.failure = () => {
            api();
            return Response.json({
                results: [
                    {
                        id: "file-0",
                        status: 200,
                        job: {
                            id: "file-0",
                            status: "completed",
                            phase: "completed",
                            current: 4,
                            total: 4,
                        },
                    },
                    { id: "file-1", status: 200, job: null },
                ],
            });
        };
        const cancelling = manager.cancelAll();
        await vi.advanceTimersByTimeAsync(100);
        await cancelling;
        expect(api).toHaveBeenCalledOnce();
        expect(manager.snapshot()).toMatchObject([
            { state: "completed", jobId: "file-0" },
            { state: "cancelled" },
        ]);
    });

    it("does not call a transfer cancelled because a proxy answered 404", async () => {
        const { manager, state } = server();
        manager.addJob("job", "file", "/");
        state.failure = proxyPage(404);
        const key = manager.snapshot()[0]!.key;
        await expect(manager.cancel(key)).rejects.toThrow();
        expect(manager.snapshot()[0]?.state).toBe("cancelling");
        state.failure = () =>
            Response.json({ detail: "Transfer not found" }, { status: 404 });
        await manager.cancel(key);
        expect(manager.snapshot()[0]?.state).toBe("cancelled");
    });

    it("retries every failed file even when one is refused", async () => {
        const retried: string[] = [];
        const folder = {
            id: "folder",
            name: "Folder",
            root_path: "/folder",
            created_at: 1,
        };
        const jobs = Array.from({ length: 6 }, (_, index) => ({
            id: "job-" + index,
            status: "error",
            phase: "failed",
            current: 0,
            total: 4,
            folder_upload: folder,
        }));
        const manager = new TransferManager({
            api: createTransferApiFromHandler(async (url) => {
                if (url === "/api/v1/jobs") return Response.json({ jobs });
                const id = url.split("/")[4]!;
                retried.push(id);
                return id === "job-2"
                    ? Response.json({ detail: "Refused" }, { status: 409 })
                    : Response.json({ ...jobs[0], id, status: "queued" });
            }),
            locks: createMemoryDeviceLocks(),
        });
        managers.push(manager);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        await expect(manager.retryBatch("folder")).rejects.toThrow(
            "1 of 6 files could not be retried",
        );
        expect(retried.sort()).toEqual(jobs.map((job) => job.id));
    });
});

describe("sending a large file", () => {
    interface Chunk {
        offset: number;
        size: number;
        signal: AbortSignal;
        sent: () => void;
        reply: (response: Response) => void;
        fail: (error: unknown) => void;
    }
    async function largeUpload() {
        const chunks: Chunk[] = [];
        const send: UploadChunkTransport = (_url, options, progress) =>
            new Promise<Response>((resolve, reject) => {
                const offset = Number(
                    new Headers(options.headers).get("Upload-Offset"),
                );
                options.signal.addEventListener("abort", () =>
                    reject(new DOMException("Aborted", "AbortError")),
                );
                chunks.push({
                    offset,
                    size: options.body.size,
                    signal: options.signal,
                    sent: () => progress(options.body.size),
                    reply: resolve,
                    fail: reject,
                });
            });
        const manager = new TransferManager({
            api: createTransferApiFromHandler(async (url) => {
                if (url === "/api/v1/jobs") return Response.json({ jobs: [] });
                if (url.endsWith("/complete"))
                    return Response.json({ id: "receipt" });
                return Response.json({
                    id: "receipt",
                    offset: 0,
                    total_size: 10,
                    chunk_size: 4,
                    checksums: [],
                });
            }),
            locks: createMemoryDeviceLocks(),
            sendChunk: send,
        });
        managers.push(manager);
        manager.add([new File(["0123456789"], "large.bin")], "/", 10);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        const saved = (offset: number) =>
            new Response(null, {
                status: 204,
                headers: { "Upload-Offset": String(offset) },
            });
        const flush = () => vi.advanceTimersByTimeAsync(0);
        return { manager, chunks, saved, flush };
    }

    it("sends the next chunk while the previous one is being saved, never more", async () => {
        const { manager, chunks, saved, flush } = await largeUpload();
        expect(chunks.map((chunk) => chunk.offset)).toEqual([0]);
        chunks[0]!.sent();
        await flush();
        expect(chunks.map((chunk) => chunk.offset)).toEqual([0, 4]);
        chunks[1]!.sent();
        await flush();
        expect(chunks).toHaveLength(2);
        expect(manager.snapshot()[0]).toMatchObject({
            current: 0,
            sentCurrent: 8,
        });
        chunks[0]!.reply(saved(4));
        await flush();
        // Confirmed progress must not pull the shown bytes back.
        expect(manager.snapshot()[0]).toMatchObject({
            current: 4,
            sentCurrent: 8,
        });
        expect(chunks.map((chunk) => chunk.offset)).toEqual([0, 4, 8]);
        chunks[1]!.reply(saved(8));
        chunks[2]!.reply(saved(10));
        await flush();
        expect(manager.snapshot()[0]?.jobId).toBe("receipt");
    });

    it("sends a chunk again when it overtook the previous one", async () => {
        const { manager, chunks, saved, flush } = await largeUpload();
        chunks[0]!.sent();
        await flush();
        chunks[1]!.reply(
            Response.json(
                { detail: "Changed", code: "UPLOAD_OFFSET_CHANGED" },
                { status: 409 },
            ),
        );
        await flush();
        expect(chunks).toHaveLength(2);
        chunks[0]!.reply(saved(4));
        await flush();
        expect(chunks.map((chunk) => chunk.offset)).toEqual([0, 4, 4]);
        // This connection reorders requests, so the rest goes one by one.
        chunks[2]!.sent();
        await flush();
        expect(chunks).toHaveLength(3);
        chunks[2]!.reply(saved(8));
        await flush();
        chunks[3]!.reply(saved(10));
        await flush();
        expect(manager.snapshot()[0]?.jobId).toBe("receipt");
    });

    it("stops the early chunk when the previous one fails", async () => {
        const { manager, chunks, flush } = await largeUpload();
        chunks[0]!.sent();
        await flush();
        chunks[0]!.fail(new TypeError("Interrupted"));
        await flush();
        expect(chunks[1]!.signal.aborted).toBe(true);
        expect(manager.snapshot()[0]).toMatchObject({
            state: "queued",
            current: 0,
        });
    });
});

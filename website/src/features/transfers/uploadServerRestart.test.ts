import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    createMemoryDeviceLocks,
    createTransferApiFromHandler,
} from "./transferTestLocks";
import { mergeHistory } from "./transferHistory";
import { TransferManager } from "./transfers";
import type { FolderUploadMetadata, Job } from "../../shared/types";
import type { UploadChunkTransport } from "./uploadTransport";

const CHUNK = 4;
const managers: TransferManager[] = [];
type Creation = {
    parent_id: string;
    folder_upload?: FolderUploadMetadata;
    client_request_id: string;
    replaces_upload_id?: string;
    modified_at?: string;
};

/** A server that stops, and then continues its receipts or has lost them. */
class RestartingServer {
    created: Creation[] = [];
    sent: string[] = [];
    jobs = new Map<string, Job>();
    beforeJobReply = async () => {};
    loseCompletion = false;
    holdChunks = false;
    down = false;
    starting = false;
    private accepted = false;
    private receipts = new Map<string, { offset: number; ended: boolean }>();
    private held: ((response: Response) => void)[] = [];

    get latest() {
        return "receipt-" + this.created.length;
    }

    /** The process ends. The disk had confirmed `offset` bytes. */
    crash(offset: number, accepted = false) {
        this.down = true;
        this.accepted = accepted;
        for (const receipt of this.receipts.values()) receipt.offset = offset;
        for (const answer of this.held.splice(0)) answer(this.unavailable());
    }

    private unavailable() {
        if (this.starting)
            return Response.json(
                { detail: "TGDrive is starting.", code: "STARTING" },
                { status: 503, headers: { "Retry-After": "3" } },
            );
        return new Response("<html>proxy</html>", { status: 502 });
    }

    restart(saved = false) {
        this.endReceipts(saved);
        this.answerChunks();
    }

    endReceipts(saved = false) {
        for (const [id, receipt] of this.receipts) {
            if (receipt.ended) continue;
            receipt.ended = true;
            this.jobs.set(id, {
                id,
                kind: "upload",
                name: "sample.bin",
                destination: "/",
                current: saved ? 8 : receipt.offset,
                total: 8,
                updated_at: 5,
                ...(saved
                    ? { status: "completed", phase: "completed" }
                    : {
                          status: "error",
                          phase: "interrupted",
                          error: "TGDrive stopped before this transfer finished. Start a new upload.",
                          interrupted_upload_recovery: "start_again" as const,
                      }),
            });
        }
    }

    answerChunks() {
        for (const answer of this.held.splice(0)) answer(this.interrupted());
    }

    private interrupted() {
        return Response.json(
            {
                detail: "TGDrive stopped before this transfer finished. Start a new upload.",
                code: "UPLOAD_INTERRUPTED",
            },
            { status: 410 },
        );
    }

    readonly api = createTransferApiFromHandler(async (url, options = {}) => {
        const method = options.method || "GET";
        if (url === "/healthz") {
            if (this.starting) return Response.json({ status: "starting" });
            if (!this.down) return Response.json({ status: "ok" });
        }
        if (this.down) return this.unavailable();
        if (url === "/api/v1/jobs")
            return Response.json({ jobs: [...this.jobs.values()] });
        if (url.startsWith("/api/v1/jobs/")) {
            await this.beforeJobReply();
            const job = this.jobs.get(url.split("/").at(-1)!);
            return job
                ? Response.json(job)
                : Response.json(
                      { status: "error", detail: "Transfer not found" },
                      { status: 404 },
                  );
        }
        if (url === "/api/v1/uploads") {
            this.created.push(JSON.parse(String(options.body)));
            this.receipts.set(this.latest, { offset: 0, ended: false });
            return Response.json(this.snapshot(this.latest), { status: 201 });
        }
        const [id = "", action] = url
            .slice("/api/v1/uploads/".length)
            .split("/");
        const receipt = this.receipts.get(id)!;
        if (action === "cancel")
            return Response.json({ state: receipt.ended ? "failed" : "gone" });
        if (receipt.ended)
            return method === "HEAD"
                ? new Response(null, {
                      status: 410,
                      headers: { "Upload-Error": "UPLOAD_INTERRUPTED" },
                  })
                : this.interrupted();
        if (action === "complete") {
            if (this.loseCompletion) {
                this.restart(true);
                throw new TypeError("Connection lost");
            }
            const job = {
                id,
                kind: "upload",
                status: "queued",
                phase: "queued",
                current: 0,
                total: 8,
            };
            this.jobs.set(id, job);
            return Response.json({ id, job });
        }
        if (method === "HEAD")
            return new Response(null, {
                headers: {
                    "Upload-Offset": String(receipt.offset),
                    "Upload-Length": "8",
                },
            });
        return Response.json(this.snapshot(id));
    });

    readonly sendChunk: UploadChunkTransport = async (url, options) => {
        const id = url.split("/").at(-1)!;
        const receipt = this.receipts.get(id)!;
        const offset = Number(
            new Headers(options.headers).get("Upload-Offset"),
        );
        this.sent.push(id + "@" + offset);
        if (this.down) return this.unavailable();
        if (offset !== receipt.offset && !this.holdChunks)
            return Response.json(
                { detail: "Moved", code: "UPLOAD_OFFSET_CHANGED" },
                { status: 409 },
            );
        if (this.holdChunks && offset)
            return new Promise((resolve, reject) => {
                this.held.push(resolve);
                options.signal.addEventListener("abort", () =>
                    reject(new DOMException("Upload paused", "AbortError")),
                );
            });
        if (receipt.ended) return this.interrupted();
        receipt.offset = offset + options.body.size;
        return new Response(null, {
            status: 204,
            headers: { "Upload-Offset": String(receipt.offset) },
        });
    };

    private snapshot(id: string) {
        const { offset } = this.receipts.get(id)!;
        return {
            id,
            state: this.accepted ? "queued" : "receiving",
            offset,
            total_size: 8,
            chunk_size: CHUNK,
            checksums: Array.from({ length: offset / CHUNK }, (_, index) => ({
                offset: index * CHUNK,
                size: CHUNK,
                sha256: "0102",
            })),
        };
    }
}

function open(server: RestartingServer) {
    const manager = new TransferManager({
        api: server.api,
        sendChunk: server.sendChunk,
        locks,
    });
    managers.push(manager);
    return manager;
}

/** The first chunk is saved and the second one waits for its reply. */
async function interruptedUpload(file = new File(["abcdefgh"], "sample.bin")) {
    const server = new RestartingServer();
    server.holdChunks = true;
    const manager = open(server);
    manager.add([file], "/target", 10);
    manager.setEnabled(true);
    await settle();
    expect(row(manager)).toMatchObject({ state: "receiving", current: CHUNK });
    return { server, manager, file };
}

const row = (manager: TransferManager) => manager.snapshot()[0]!;
const settle = () => vi.advanceTimersByTimeAsync(0);
let locks = createMemoryDeviceLocks();

beforeEach(() => {
    vi.useFakeTimers();
    locks = createMemoryDeviceLocks();
    const values = new Map<string, string>();
    vi.stubGlobal("localStorage", {
        get length() {
            return values.size;
        },
        key: (index: number) => [...values.keys()][index] ?? null,
        removeItem: (key: string) => values.delete(key),
        getItem: (key: string) => values.get(key) ?? null,
        setItem: (key: string, value: string) => values.set(key, value),
    });
    vi.stubGlobal("window", new EventTarget());
    vi.spyOn(crypto.subtle, "digest").mockResolvedValue(
        new Uint8Array([1, 2]).buffer,
    );
});

afterEach(async () => {
    for (const manager of managers.splice(0)) manager.setEnabled(false);
    await vi.advanceTimersByTimeAsync(0);
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe("the date of a file", () => {
    it.each([
        [Date.UTC(2020, 2, 13, 12), "2020-03-13T12:00:00.000Z"],
        [Number.MAX_SAFE_INTEGER, undefined],
    ])("goes to the server with the upload: %s", async (lastModified, sent) => {
        const file = new File(["abcdefgh"], "sample.bin", { lastModified });
        const { server } = await interruptedUpload(file);
        expect(server.created[0]?.modified_at).toBe(sent);
    });
});

describe("a server restart that keeps the received bytes", () => {
    const states = (manager: TransferManager) => {
        const seen = new Set<string>();
        manager.subscribe(() => seen.add(row(manager).state));
        return seen;
    };

    it.each([
        ["the acknowledged position", CHUNK],
        ["an earlier position", 0],
    ])("continues the same upload from %s", async (_name, offset) => {
        const { server, manager, file } = await interruptedUpload();
        const seen = states(manager);
        server.holdChunks = false;
        server.sent.length = 0;
        server.crash(offset);
        await vi.advanceTimersByTimeAsync(20_000);
        expect(row(manager)).toMatchObject({ state: "queued", file });
        expect(manager.connectionNotice).toContain("continue automatically");

        // A large drive on a small server can take many minutes to open.
        server.starting = true;
        await vi.advanceTimersByTimeAsync(1_800_000);
        expect(row(manager)).toMatchObject({ state: "queued", file });
        server.starting = server.down = false;
        await vi.advanceTimersByTimeAsync(30_000);

        expect(row(manager)).toMatchObject({ jobId: "receipt-1" });
        expect(server.created).toHaveLength(1);
        expect(server.sent).toEqual(
            offset ? ["receipt-1@4"] : ["receipt-1@0", "receipt-1@4"],
        );
        expect(seen.has("error")).toBe(false);
        expect(manager.connectionNotice).toBe("");
    });

    it("reads the position again when the restart went unnoticed", async () => {
        const { server, manager } = await interruptedUpload();
        const seen = states(manager);
        server.holdChunks = false;
        server.crash(0);
        server.down = false;
        server.sent.length = 0;
        await vi.advanceTimersByTimeAsync(10_000);
        expect(row(manager)).toMatchObject({ jobId: "receipt-1" });
        expect(server.sent).toEqual(["receipt-1@0", "receipt-1@4"]);
        expect(server.created).toHaveLength(1);
        expect(seen.has("error")).toBe(false);
    });

    it("finds the job of a file that was accepted without an answer", async () => {
        const { server, manager } = await interruptedUpload();
        const seen = states(manager);
        server.sent.length = 0;
        // The saved receipt of a small file never moved from its start.
        server.crash(0, true);
        server.down = false;
        await vi.advanceTimersByTimeAsync(10_000);
        expect(row(manager)).toMatchObject({
            jobId: "receipt-1",
            state: "uploading",
        });
        expect(server.sent).toEqual([]);
        expect(seen.has("error")).toBe(false);
    });
});

describe("a server restart that lost the received bytes", () => {
    it.each(["PATCH", "HEAD"])(
        "sends the whole file again after a %s reports it",
        async (method) => {
            const { server, manager, file } = await interruptedUpload();
            const key = row(manager).key;
            if (method === "HEAD") {
                // Signing in again continues the upload with a HEAD request.
                manager.setEnabled(false);
                await settle();
                server.restart();
                manager.setEnabled(true);
            } else server.restart();
            await settle();
            expect(row(manager)).toMatchObject({
                state: "receiving",
                uploadId: "receipt-2",
                phase: "Server restarted. Sending again…",
                file,
            });
            expect(server.sent.slice(-2)).toEqual([
                "receipt-2@0",
                "receipt-2@4",
            ]);
            expect(server.created.map((entry) => entry.parent_id)).toEqual([
                "/target",
                "/target",
            ]);
            expect(server.created[0]?.client_request_id).toBe(key);
            expect(server.created[1]?.client_request_id).not.toBe(key);
            // The server shows the ended upload as sent again on other devices.
            expect(
                server.created.map((entry) => entry.replaces_upload_id),
            ).toEqual([undefined, "receipt-1"]);

            // The job list still has the interrupted job.
            manager.refreshJobs();
            await vi.advanceTimersByTimeAsync(5000);
            expect(manager.snapshot()).toHaveLength(1);
            expect(row(manager)).toMatchObject({ key, state: "receiving" });
            const ended = server.jobs.get("receipt-1")!;
            expect(manager.isSuperseded(ended)).toBe(true);
            const { interrupted_upload_recovery: _, ...job } = ended;
            const replaced: Job = {
                ...job,
                status: "cancelled",
                phase: "replaced",
                replaced_by: "receipt-2",
                updated_at: 6,
            };
            expect(manager.isSuperseded(replaced)).toBe(true);
            server.jobs.set("receipt-1", replaced);
            manager.refreshJobs();
            await vi.advanceTimersByTimeAsync(5000);
            expect(manager.snapshot()).toHaveLength(1);
        },
    );

    it("keeps the folder upload of a file that is sent again", async () => {
        const folder = {
            id: "folder-upload",
            name: "Photos",
            root_path: "/folder-id",
            created_at: 1,
        };
        const server = new RestartingServer();
        server.holdChunks = true;
        const manager = open(server);
        manager.addEntries(
            [
                {
                    file: new File(["abcdefgh"], "sample.bin"),
                    destination: "/folder-id",
                    relativePath: "Photos/sample.bin",
                },
            ],
            10,
            true,
            { name: "Photos", folderUpload: folder },
        );
        manager.setEnabled(true);
        await settle();
        server.restart();
        await settle();
        expect(server.created).toHaveLength(2);
        expect(server.created[1]).toMatchObject({
            parent_id: "/folder-id",
            folder_upload: folder,
        });
        expect(row(manager)).toMatchObject({
            batchId: "folder-upload",
            relativePath: "Photos/sample.bin",
        });
    });

    it("keeps the file when the job list reports the restart first", async () => {
        const { server, manager, file } = await interruptedUpload();
        server.endReceipts();
        manager.refreshJobs();
        await settle();
        expect(row(manager)).toMatchObject({
            state: "receiving",
            uploadId: "receipt-1",
            file,
        });
        expect(row(manager).jobId).toBeUndefined();
        server.answerChunks();
        await settle();
        expect(row(manager).uploadId).toBe("receipt-2");
    });

    it("stops after three restarts, and Retry sends the kept file", async () => {
        const { server, manager, file } = await interruptedUpload();
        for (let restart = 1; restart <= 3; restart++) {
            server.restart();
            await settle();
            expect(row(manager)).toMatchObject({
                state: "receiving",
                uploadId: "receipt-" + (restart + 1),
            });
        }
        server.restart();
        await vi.advanceTimersByTimeAsync(120_000);
        expect(server.created).toHaveLength(4);
        expect(manager.snapshot()).toHaveLength(1);
        expect(row(manager)).toMatchObject({
            state: "error",
            phase: "Failed · interrupted by restart",
            file,
        });
        expect(row(manager).uploadId).toBeUndefined();

        server.holdChunks = false;
        await manager.retry(row(manager).key);
        await settle();
        expect(server.created).toHaveLength(5);
        expect(row(manager)).toMatchObject({
            jobId: "receipt-5",
            state: "uploading",
        });
        expect(row(manager).file).toBeUndefined();
    });

    it("does not send a file again that was saved before the restart", async () => {
        const server = new RestartingServer();
        server.loseCompletion = true;
        const manager = open(server);
        const changed = vi.fn();
        window.addEventListener("tgdrive:files-changed", changed);
        manager.add([new File(["abcdefgh"], "sample.bin")], "/", 10);
        // Hide the saved job from the list, so the receipt's own check finds it.
        const saved = server.jobs;
        vi.spyOn(server.api, "jobs").mockResolvedValue({ jobs: [] });
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(5000);
        expect(saved.get("receipt-1")?.status).toBe("completed");
        expect(server.created).toHaveLength(1);
        expect(row(manager)).toMatchObject({
            state: "completed",
            jobId: "receipt-1",
        });
        expect(row(manager).file).toBeUndefined();
        expect(changed).toHaveBeenCalledOnce();
    });

    it("does not send a file again that was cancelled meanwhile", async () => {
        const { server, manager } = await interruptedUpload();
        let answer!: () => void;
        server.beforeJobReply = () =>
            new Promise((resolve) => {
                answer = resolve;
            });
        server.restart();
        await settle();
        const cancelled = manager.cancel(row(manager).key);
        await settle();
        answer();
        await cancelled;
        await vi.advanceTimersByTimeAsync(120_000);
        expect(server.created).toHaveLength(1);
        expect(row(manager).state).toBe("cancelled");
        expect(row(manager).file).toBeUndefined();
        const shown = mergeHistory(
            [...server.jobs.values()],
            manager.snapshot(),
            "all",
        );
        expect(shown.map((item) => item.state)).toEqual(["cancelled"]);
    });

    it("asks for the file again when it changed on this device", async () => {
        const { server, manager, file } = await interruptedUpload();
        vi.spyOn(file, "slice").mockReturnValue({
            arrayBuffer: async () => {
                throw new DOMException("Changed", "NotReadableError");
            },
        } as unknown as Blob);
        server.restart();
        await vi.advanceTimersByTimeAsync(120_000);
        expect(server.created).toHaveLength(1);
        expect(row(manager)).toMatchObject({
            state: "error",
            phase: "Upload paused",
        });
        expect(row(manager).error).toContain("This file changed");
        expect(row(manager).file).toBeUndefined();
        expect(row(manager).uploadId).toBeUndefined();
    });

    it("shows the failure after a reload, which loses the file", async () => {
        const { server, manager } = await interruptedUpload();
        manager.setEnabled(false);
        locks.closeTabs();
        await settle();
        server.restart();
        const reloaded = open(server);
        reloaded.setEnabled(true);
        await vi.advanceTimersByTimeAsync(120_000);
        expect(server.created).toHaveLength(1);
        expect(reloaded.snapshot()).toHaveLength(1);
        expect(row(reloaded)).toMatchObject({
            jobId: "receipt-1",
            state: "error",
            phase: "Failed · interrupted by restart",
            interruptedUploadRecovery: "start_again",
        });
    });

    it("continues although another tab saved the interrupted job first", async () => {
        const { server, manager } = await interruptedUpload();
        // This browser cannot tell the other tab who has the file.
        locks.watchTab = undefined;
        const key = row(manager).key;
        manager.setEnabled(false);
        await settle();
        server.restart();
        const other = open(server);
        other.setEnabled(true);
        await settle();
        // Without the file, the failed job is all the other tab can show.
        expect(row(other)).toMatchObject({
            key,
            state: "error",
            interruptedUploadRecovery: "start_again",
        });
        manager.setEnabled(true);
        await settle();
        expect(row(manager)).toMatchObject({
            state: "receiving",
            uploadId: "receipt-2",
        });
        expect(row(manager).jobId).toBeUndefined();
    });

    it("shows this tab's upload in history while it still has the file", async () => {
        const { server, manager } = await interruptedUpload();
        server.restart();
        const [shown] = mergeHistory(
            [...server.jobs.values()],
            [{ ...row(manager), uploadId: "receipt-1" }],
            "all",
        );
        expect(shown?.state).toBe("receiving");
    });
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fromJob, retainTransferBatches, type Transfer } from "./transfers";
import { transferTaskId } from "./transferTasks";
import {
    createMemoryStorage,
    createTransferTestHarness,
    folderBatch,
} from "./transferTestHarness";

const harness = createTransferTestHarness();
const managerForTest = () => harness.manager();

beforeEach(() => {
    harness.reset();
    vi.stubGlobal("localStorage", createMemoryStorage());
    vi.stubGlobal("window", new EventTarget());
});
afterEach(() => vi.unstubAllGlobals());

describe("whole-batch recovery and bounded admission", () => {
    it("gives every ordinary file a stable task identity before and after reload", () => {
        const manager = managerForTest();
        manager.add(
            [new File(["one"], "first.bin"), new File(["two"], "second.bin")],
            "/",
            10,
        );
        const original = manager.snapshot();
        expect(original.map((item) => item.batchName)).toEqual([
            "first.bin",
            "second.bin",
        ]);
        expect(new Set(original.map(transferTaskId)).size).toBe(2);
        const restored = managerForTest().snapshot();
        expect(restored.map(transferTaskId)).toEqual(
            original.map(transferTaskId),
        );
        expect(restored.every((item) => !item.folderUpload)).toBe(true);
    });

    it("persists explicit folder task metadata and reads the same identity from server jobs", () => {
        const folderUpload = {
            id: "folder-upload-identity",
            name: "Folder",
            root_path: "/root",
            created_at: 1000,
        };
        const manager = managerForTest();
        manager.addEntries(
            [
                { file: new File(["one"], "first.bin"), destination: "/root" },
                { file: new File(["two"], "second.bin"), destination: "/root" },
            ],
            10,
            true,
            { name: "Folder", folderUpload },
        );
        const restored = managerForTest().snapshot();
        expect(
            restored.every((item) => item.folderUpload?.id === folderUpload.id),
        ).toBe(true);
        expect(new Set(restored.map(transferTaskId))).toEqual(
            new Set([folderUpload.id]),
        );
        const job = fromJob({
            id: "server-member",
            status: "queued",
            phase: "queued",
            current: 0,
            total: 3,
            folder_upload: folderUpload,
        });
        expect(job).toMatchObject({
            folderUpload,
            batchId: folderUpload.id,
            batchName: folderUpload.name,
            batchCreatedAt: 1_000_000,
        });
        expect(
            fromJob({
                id: "standalone-member",
                status: "queued",
                phase: "queued",
                current: 0,
                total: 3,
            }),
        ).not.toHaveProperty("folderUpload");
    });

    it("labels bot-mode receipts as coming from the Telegram bot", () => {
        expect(
            fromJob({
                id: "bot-import",
                status: "running",
                phase: "downloading",
                kind: "telegram",
                current: 4,
                total: 10,
            }),
        ).toMatchObject({
            phase: "Receiving from Telegram bot",
            kind: "telegram",
        });
    });

    it("retains completed siblings in an unfinished batch beyond the old hundred-row limit", () => {
        const manager = managerForTest();
        manager.addEntries(
            Array.from({ length: 150 }, (_, i) => ({
                file: new File(["x"], "file-" + i),
                relativePath: "Folder/file-" + i,
                destination: "/",
            })),
            10,
            true,
            folderBatch("Folder"),
        );
        const original = manager.snapshot();
        for (const item of original.slice(0, -1)) {
            item.state = "completed";
            item.finishedAt = Date.now();
        }
        manager.clearFinished();
        expect(manager.snapshot()).toHaveLength(150);
        const reloaded = managerForTest().snapshot();
        expect(reloaded).toHaveLength(150);
        expect(
            reloaded.filter((item) => item.state === "completed"),
        ).toHaveLength(149);
        expect(reloaded[149]?.state).toBe("awaiting_file");
        expect(new Set(reloaded.map((item) => item.batchId)).size).toBe(1);
    });

    it("keeps history as whole batches and retains errors", () => {
        const rows = Array.from({ length: 31 }, (_, batch) =>
            Array.from(
                { length: 2 },
                (_, index) =>
                    ({
                        key: batch + "-" + index,
                        batchId: "batch-" + batch,
                        folderUpload: {
                            id: "batch-" + batch,
                            name: "Folder",
                            root_path: "/folder",
                            created_at: 1,
                        },
                        relativePath: "Folder/file-" + index,
                        name: "file",
                        destination: "/",
                        size: 1,
                        lastModified: 1,
                        state: "completed",
                        phase: "Done",
                        current: 1,
                        total: 1,
                        finishedAt: batch + 1,
                    }) as Transfer,
            ),
        ).flat();
        const first = rows[0];
        if (!first) throw new Error("Expected row");
        const failed: Transfer = {
            ...first,
            key: "failed",
            batchId: "failed",
            folderUpload: undefined,
            state: "error",
        };
        const kept = retainTransferBatches([...rows, failed]);
        expect(kept).toHaveLength(61);
        expect(kept.some((item) => item.batchId === "batch-0")).toBe(false);
        expect(kept.some((item) => item.key === "failed")).toBe(true);
        for (let batch = 1; batch < 31; batch++)
            expect(
                kept.filter((item) => item.batchId === "batch-" + batch),
            ).toHaveLength(2);
    });

    it("queues any number of files without a fixed queue cap", () => {
        const manager = managerForTest();
        manager.addEntries(
            Array.from({ length: 2500 }, (_, i) => ({
                file: new File(["x"], "" + i),
                relativePath: "Folder/" + i,
                destination: "/",
            })),
            10,
            true,
            folderBatch("Folder"),
        );
        expect(manager.canQueue(1)).toBe(true);
        expect(manager.add([new File(["x"], "extra")], "/", 10)).toEqual([]);
        expect(manager.snapshot()).toHaveLength(2501);
    });

    it("matches folder resume by exact rooted path without flattening duplicate basenames", async () => {
        const file = (path: string, data = "same") => {
            const file = new File([data], path.split("/").at(-1)!);
            Object.defineProperty(file, "webkitRelativePath", { value: path });
            return file;
        };
        const manager = managerForTest();
        manager.addEntries(
            [
                {
                    file: file("Root/a/notes.txt"),
                    relativePath: "Root/a/notes.txt",
                    destination: "/r/a",
                },
                {
                    file: file("Root/b/notes.txt"),
                    relativePath: "Root/b/notes.txt",
                    destination: "/r/b",
                },
            ],
            10,
            true,
            folderBatch("Root", "/r"),
        );
        const reloaded = managerForTest();
        const id = reloaded.snapshot()[0]?.batchId;
        if (!id) throw new Error("Expected batchId");
        const result = await reloaded.resumeBatchFiles(id, [
            file("Root/b/notes.txt"),
        ]);
        expect(result).toMatchObject({ matched: 1, remaining: 1 });
        expect(reloaded.snapshot()[0]?.state).toBe("awaiting_file");
        expect(reloaded.snapshot()[1]?.state).toBe("queued");
        expect(reloaded.snapshot()[1]?.destination).toBe("/r/b");
        expect(
            new Set(reloaded.snapshot().map((item) => item.batchId)).size,
        ).toBe(1);
    });

    it("resumes only the selected ordinary task when file signatures are identical", async () => {
        const manager = managerForTest();
        const source = new File(["same"], "same.txt", { lastModified: 42 });
        manager.add([source, source], "/", 10);
        const reloaded = managerForTest();
        const batchId = reloaded.snapshot()[0]?.batchId;
        if (!batchId) throw new Error("Expected batchId");
        const result = await reloaded.resumeBatchFiles(batchId, [source]);
        expect(result.matched).toBe(1);
        expect(result.remaining).toBe(0);
        expect(result.errors).toEqual([]);
        expect(reloaded.snapshot()[0]?.state).toBe("queued");
        expect(reloaded.snapshot()[1]?.state).toBe("awaiting_file");
    });

    it("skips recognized folder members that no longer need their originals", async () => {
        const file = (name: string) => {
            const source = new File(["same"], name);
            Object.defineProperty(source, "webkitRelativePath", {
                value: "Root/" + name,
            });
            return source;
        };
        const states = [
            "awaiting_file",
            "queued",
            "receiving",
            "verifying",
            "uploading",
            "completed",
            "cancelled",
            "error",
        ] as const;
        const files = states.map((state, index) => file(state + index));
        const manager = managerForTest();
        const folder = folderBatch("Root");
        manager.addEntries(
            files.map((source) => ({
                file: source,
                relativePath: source.webkitRelativePath,
                destination: "/Root",
            })),
            10,
            true,
            folder,
        );
        const members = manager.snapshot();
        members.forEach((item, index) => {
            const state = states[index];
            if (state) item.state = state;
            if (index === 0) item.file = undefined;
            if ([4, 5, 7].includes(index)) {
                item.jobId = "job-" + index;
                item.file = undefined;
            }
        });
        const firstFile = files[0];
        if (!firstFile) throw new Error("Expected first file");
        manager.addEntries(
            [
                {
                    file: firstFile,
                    relativePath: "Root/" + firstFile.name,
                    destination: "/other",
                },
            ],
            10,
            true,
            folderBatch("Root", "/other"),
        );
        const other = manager.snapshot().at(-1)!;
        other.state = "awaiting_file";
        other.file = undefined;
        const untouched = manager
            .snapshot()
            .slice(1)
            .map((item) => ({ ...item }));

        expect(
            await manager.resumeBatchFiles(folder.folderUpload.id, files),
        ).toEqual({
            matched: 1,
            remaining: 0,
            skipped: 7,
            unmatched: 0,
            errors: [],
        });
        expect(manager.snapshot()[0]).toMatchObject({
            state: "queued",
            file: files[0],
        });
        expect(manager.snapshot().slice(1)).toEqual(untouched);
        expect(
            await manager.resumeBatchFiles(folder.folderUpload.id, files),
        ).toEqual({
            matched: 0,
            remaining: 0,
            skipped: 8,
            unmatched: 0,
            errors: [],
        });
        expect(manager.snapshot().slice(1)).toEqual(untouched);
    });

    it("still reports unrelated and changed-size originals as unmatched", async () => {
        const file = (path: string, data = "same") => {
            const source = new File([data], path.split("/").at(-1)!);
            Object.defineProperty(source, "webkitRelativePath", {
                value: path,
            });
            return source;
        };
        const manager = managerForTest();
        const folder = folderBatch("Root");
        const originals = [
            file("Root/pending"),
            file("Root/changed"),
            file("Root/completed"),
        ];
        manager.addEntries(
            originals.map((source) => ({
                file: source,
                relativePath: source.webkitRelativePath,
                destination: "/Root",
            })),
            10,
            true,
            folder,
        );
        const [member0, member1, member2] = manager.snapshot();
        if (!member0 || !member1 || !member2)
            throw new Error("Expected three members");
        member0.state = "awaiting_file";
        member0.file = undefined;
        member1.state = "awaiting_file";
        member1.file = undefined;
        member2.state = "completed";
        member2.jobId = "completed-job";
        member2.file = undefined;

        const original0 = originals[0];
        if (!original0) throw new Error("Expected original file");
        const result = await manager.resumeBatchFiles(folder.folderUpload.id, [
            original0,
            file("Root/changed", "different size"),
            file("Root/completed", "different size"),
            file("Other/pending"),
        ]);
        expect(result).toMatchObject({
            matched: 1,
            remaining: 1,
            skipped: 0,
            unmatched: 3,
        });
        expect(manager.snapshot().map((item) => item.state)).toEqual([
            "queued",
            "awaiting_file",
            "completed",
        ]);
    });
});

it("continues device receipts while four recovered Telegram jobs are busy", async () => {
    let receipts = 0;
    const jobs = Array.from({ length: 4 }, (_, i) => ({
        id: "recovered-" + i,
        name: "server",
        destination: "/",
        status: "running",
        phase: "uploading",
        current: 0,
        total: 4,
        kind: "remote",
    }));
    harness.fetch = vi.fn(async (input: string) => {
        if (input === "/api/v1/jobs") return Response.json({ jobs });
        if (input === "/api/v1/uploads") receipts += 1;
        throw new Error("synthetic stopped receipt");
    });
    const manager = managerForTest();
    try {
        manager.add([new File(["data"], "new")], "/", 10);
        manager.setEnabled(true);
        await vi.waitFor(() => expect(manager.snapshot()).toHaveLength(5));
        await vi.waitFor(() => expect(receipts).toBe(1));
    } finally {
        manager.setEnabled(false);
    }
});

describe("connection restart admission", () => {
    it("keeps job polling and cancellation available while pausing new browser receipts", async () => {
        let polls = 0;
        let receipts = 0;
        let complete = false;
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs") {
                    polls++;
                    return Response.json({ jobs: [] });
                }
                if (input === "/api/v1/uploads" && options.method === "POST") {
                    receipts++;
                    return Response.json({
                        id: "receipt",
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                    });
                }
                if (options.method === "HEAD")
                    return new Response(null, {
                        headers: { "Upload-Offset": "0", "Upload-Length": "4" },
                    });
                if (options.method === "PATCH")
                    return new Response(null, {
                        status: 204,
                        headers: { "Upload-Offset": "4" },
                    });
                if (input.endsWith("/complete")) {
                    complete = true;
                    return Response.json({ id: "job" });
                }
                return Response.json({
                    id: "receipt",
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                    checksums: [],
                });
            },
        );
        const manager = managerForTest();
        try {
            manager.setAdmissionPaused(true);
            manager.setEnabled(true);
            manager.add([new File(["test"], "waiting.txt")], "/", 10);
            await vi.waitFor(() => expect(polls).toBeGreaterThan(0));
            expect(receipts).toBe(0);
            manager.refreshJobs();
            await vi.waitFor(() => expect(polls).toBeGreaterThan(1));
            await manager.cancel(manager.snapshot()[0]?.key ?? "");
            expect(manager.snapshot()[0]?.state).toBe("cancelled");
            manager.add([new File(["test"], "next.txt")], "/", 10);
            expect(receipts).toBe(0);
            manager.setAdmissionPaused(false);
            await vi.waitFor(() => expect(complete).toBe(true));
            expect(receipts).toBe(1);
        } finally {
            manager.setEnabled(false);
        }
    });
});

it("cancels only uploads included in the confirmed selection", async () => {
    const manager = managerForTest();
    manager.add(
        [new File(["a"], "first.txt"), new File(["b"], "second.txt")],
        "/",
        100,
    );
    const confirmedKeys = manager.snapshot().map((item) => item.key);
    manager.add([new File(["new"], "added-later.txt")], "/", 100);
    // A file can finish while the confirmation is open; it must be kept.
    const first = manager.snapshot()[0];
    if (!first) throw new Error("Expected first item");
    first.state = "completed";
    await manager.cancelAll(confirmedKeys);
    expect(
        manager.snapshot().find((item) => item.name === "first.txt")?.state,
    ).toBe("completed");
    expect(
        manager.snapshot().find((item) => item.name === "second.txt")?.state,
    ).toBe("cancelled");
    expect(
        manager.snapshot().find((item) => item.name === "added-later.txt")
            ?.state,
    ).toBe("queued");
});

it("queues device files for automatic retry when staging is full", async () => {
    let receipts = 0;
    harness.fetch = vi.fn(async (input: string) => {
        if (input === "/api/v1/jobs") return Response.json({ jobs: [] });
        receipts++;
        return Response.json(
            { detail: "Temporary Storage budget is full" },
            { status: 507 },
        );
    });
    const manager = managerForTest();
    try {
        manager.add(
            [new File(["data"], "one"), new File(["more"], "two")],
            "/",
            10,
        );
        manager.setEnabled(true);
        await vi.waitFor(() => expect(receipts).toBe(2));
        await vi.waitFor(() =>
            expect(manager.snapshot()[0]?.state).toBe("queued"),
        );
        expect(manager.snapshot()[0]?.phase).toBe("Waiting for server space");
        expect(manager.snapshot()[0]?.file).toBeDefined();
        await new Promise((resolve) => setTimeout(resolve, 20));
        expect(receipts).toBe(2);
    } finally {
        manager.setEnabled(false);
    }
});

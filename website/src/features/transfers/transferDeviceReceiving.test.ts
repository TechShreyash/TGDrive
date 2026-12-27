import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SMALL_FILE_UPLOAD_CONCURRENCY } from "./deviceUploadConcurrency";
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

describe("independent browser receiving and Telegram backlog", () => {
    it("drains receipt handoffs after failures without stranding later files", async () => {
        const handoffs: string[] = [];
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    const body = JSON.parse(String(options.body));
                    return Response.json({
                        id: body.name,
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                    });
                }
                if (input.endsWith("/complete")) {
                    const id = input.split("/")[4] ?? "";
                    handoffs.push(id);
                    return id === "file-0" || id === "file-1"
                        ? Response.json(
                              { detail: "Receipt verification unavailable" },
                              { status: 503 },
                          )
                        : Response.json({ id });
                }
                throw new Error("Unexpected request: " + input);
            },
        );
        const manager = harness.manager(
            async () =>
                new Response(null, {
                    status: 204,
                    headers: { "Upload-Offset": "4" },
                }),
        );
        try {
            manager.addEntries(
                Array.from({ length: 6 }, (_, i) => ({
                    file: new File(["data"], "file-" + i),
                    destination: "/",
                })),
                10,
                false,
                folderBatch("Files", "/"),
            );
            manager.setEnabled(true);
            await vi.waitFor(() => expect(handoffs).toHaveLength(6));
            expect(
                manager
                    .snapshot()
                    .filter(
                        (item) =>
                            item.state === "queued" &&
                            item.stage === "retry_wait",
                    ),
            ).toHaveLength(2);
            expect(
                manager
                    .snapshot()
                    .slice(2)
                    .every((item) => item.jobId && !item.controller),
            ).toBe(true);
            expect(
                manager
                    .snapshot()
                    .slice(0, 2)
                    .every(
                        (item) => item.file && !item.jobId && !item.controller,
                    ),
            ).toBe(true);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("pauses a late-created receipt on logout and continues it after login without choosing the file again", async () => {
        let created!: (response: Response) => void;
        let creations = 0;
        let cancellations = 0;
        let checks = 0;
        const snapshot = {
            id: "receipt",
            offset: 0,
            total_size: 4,
            chunk_size: 4,
        };
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    creations += 1;
                    return new Promise<Response>((resolve) => {
                        created = resolve;
                    });
                }
                if (input.endsWith("/cancel")) {
                    cancellations += 1;
                    return Response.json({});
                }
                if (input.endsWith("/complete"))
                    return Response.json({ id: "receipt" });
                if (options.method === "HEAD") {
                    checks += 1;
                    return new Response(null, {
                        headers: { "Upload-Offset": "0", "Upload-Length": "4" },
                    });
                }
                return Response.json(snapshot);
            },
        );
        const send = vi.fn(
            async () =>
                new Response(null, {
                    status: 204,
                    headers: { "Upload-Offset": "4" },
                }),
        );
        const manager = harness.manager(send);
        const file = new File(["data"], "file");
        try {
            manager.setEnabled(true);
            manager.add([file], "/", 10);
            await vi.waitFor(() => expect(created).toBeDefined());
            manager.setEnabled(false);
            created(Response.json(snapshot));
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]).toMatchObject({
                    state: "queued",
                    uploadId: "receipt",
                    file,
                }),
            );
            expect(cancellations).toBe(0);
            expect(send).not.toHaveBeenCalled();
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.jobId).toBe("receipt"),
            );
            expect(creations).toBe(1);
            expect(checks).toBe(1);
            expect(send).toHaveBeenCalledOnce();
        } finally {
            manager.setEnabled(false);
        }
    });

    it("keeps a late-created receipt until its cancellation is confirmed", async () => {
        let created!: (response: Response) => void;
        let cancellations = 0;
        harness.fetch = vi.fn(async (input: string) => {
            if (input === "/api/v1/jobs") return Response.json({ jobs: [] });
            if (input === "/api/v1/uploads")
                return new Promise<Response>((resolve) => {
                    created = resolve;
                });
            if (input.endsWith("/cancel")) {
                cancellations += 1;
                return Response.json({});
            }
            throw new Error("Unexpected request: " + input);
        });
        const send = vi.fn();
        const manager = harness.manager(send);
        try {
            manager.setEnabled(true);
            manager.add([new File(["data"], "file")], "/", 10);
            await vi.waitFor(() => expect(created).toBeDefined());
            const cancelling = manager.cancel(manager.snapshot()[0]?.key ?? "");
            manager.clearFinished();
            expect(manager.snapshot()[0]?.state).toBe("cancelling");
            created(
                Response.json({
                    id: "late",
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                }),
            );
            await cancelling;
            await vi.waitFor(() => expect(cancellations).toBe(1));
            expect(send).not.toHaveBeenCalled();
            manager.clearFinished();
            expect(manager.snapshot()).toHaveLength(0);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("applies Retry-After to queued receipt handoffs without stopping active payloads", async () => {
        vi.useFakeTimers();
        const handoffs: string[] = [];
        const patched: string[] = [];
        const finishers: ((response: Response) => void)[] = [];
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    const body = JSON.parse(String(options.body));
                    return Response.json({
                        id: body.name,
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                    });
                }
                const id = input.split("/")[4] ?? "";
                if (input.endsWith("/complete")) {
                    handoffs.push(id);
                    if (handoffs.length === 1)
                        return Response.json(
                            { detail: "Admission busy" },
                            { status: 429, headers: { "Retry-After": "10" } },
                        );
                    return new Promise<Response>((resolve) =>
                        finishers.push(resolve),
                    );
                }
                if (options.method === "HEAD")
                    return new Response(null, {
                        headers: { "Upload-Offset": "0", "Upload-Length": "4" },
                    });
                return Response.json({
                    id,
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                });
            },
        );
        const manager = harness.manager(async (url) => {
            patched.push(url.split("/")[4] ?? "");
            return new Response(null, {
                status: 204,
                headers: { "Upload-Offset": "4" },
            });
        });
        try {
            manager.add(
                Array.from(
                    { length: 5 },
                    (_, i) => new File(["data"], "file-" + i),
                ),
                "/",
                10,
            );
            manager.setEnabled(true);
            await vi.advanceTimersByTimeAsync(0);
            // The second handoff was already on its way when the first was refused.
            expect(handoffs).toHaveLength(2);
            expect(patched.length).toBeGreaterThan(handoffs.length);
            await vi.advanceTimersByTimeAsync(9999);
            expect(handoffs).toHaveLength(2);
            await vi.advanceTimersByTimeAsync(1);
            expect(handoffs).toHaveLength(3);
        } finally {
            manager.setEnabled(false);
            for (const finish of finishers)
                finish(Response.json({ id: "accepted" }));
            await vi.advanceTimersByTimeAsync(0);
            vi.useRealTimers();
        }
    });

    it("keeps device bytes flowing through a bounded, slow receipt handoff", async () => {
        const patched: string[] = [];
        const finishers = new Map<string, (response: Response) => void>();
        let completing = 0;
        let maximumCompleting = 0;
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    const body = JSON.parse(String(options.body));
                    return Response.json({
                        id: body.name,
                        offset: 0,
                        total_size: body.total_size,
                        chunk_size: 4,
                        checksums: [],
                    });
                }
                const id = input.split("/")[4];
                if (input.endsWith("/cancel")) return Response.json({});
                if (input.endsWith("/complete")) {
                    completing += 1;
                    maximumCompleting = Math.max(maximumCompleting, completing);
                    return new Promise<Response>((resolve) => {
                        finishers.set(id ?? "", (response) => {
                            completing -= 1;
                            resolve(response);
                        });
                    });
                }
                throw new Error("Unexpected receipt check: " + input);
            },
        );
        const manager = harness.manager(async (url) => {
            patched.push(url.split("/")[4] ?? "");
            return new Response(null, {
                status: 204,
                headers: { "Upload-Offset": "4" },
            });
        });
        try {
            manager.addEntries(
                Array.from({ length: 7 }, (_, i) => ({
                    file: new File(["data"], "file-" + i),
                    destination: "/",
                })),
                10,
                false,
                folderBatch("Files", "/"),
            );
            manager.setEnabled(true);
            await vi.waitFor(() => expect(patched).toHaveLength(7));
            expect(finishers.size).toBe(2);
            expect(maximumCompleting).toBe(2);
            expect(manager.snapshot().every((item) => item.current === 4)).toBe(
                true,
            );
            // Received bytes alone cannot declare the tab safe to close.
            expect(
                manager.snapshot().every((item) => !item.jobId && item.file),
            ).toBe(true);
            const cancelled = manager.snapshot()[4];
            if (!cancelled) throw new Error("Expected cancelled item");
            await manager.cancel(cancelled.key);
            expect(cancelled.state).toBe("cancelled");
            // Release each admitted handoff; queued cancellations must never enter it.
            for (const id of [
                "file-0",
                "file-1",
                "file-2",
                "file-3",
                "file-5",
                "file-6",
            ]) {
                await vi.waitFor(() => expect(finishers.has(id)).toBe(true));
                finishers.get(id)!(Response.json({ id }));
            }
            await vi.waitFor(() =>
                expect(
                    manager.snapshot().filter((item) => item.jobId),
                ).toHaveLength(6),
            );
            expect(finishers.has("file-4")).toBe(false);
            expect(maximumCompleting).toBe(2);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("finishes the older folder batch before starting a newly added folder", async () => {
        const admitted: string[] = [];
        const patches = new Map<string, (response: Response) => void>();
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    const body = JSON.parse(String(options.body));
                    admitted.push(body.name);
                    return Response.json({
                        id: body.name,
                        offset: 0,
                        total_size: body.total_size,
                        chunk_size: 4,
                    });
                }
                if (input.endsWith("/complete"))
                    return Response.json({ id: input.split("/")[4] });
                throw new Error("Unexpected receipt check: " + input);
            },
        );
        const manager = harness.manager(
            (url, options) =>
                new Promise<Response>((resolve, reject) => {
                    patches.set(url.split("/")[4] ?? "", resolve);
                    options.signal.addEventListener("abort", () =>
                        reject(new DOMException("Upload paused", "AbortError")),
                    );
                }),
        );
        const entries = (prefix: string, count: number) =>
            Array.from({ length: count }, (_, i) => ({
                file: new File(["data"], prefix + i),
                destination: "/" + prefix,
                relativePath: prefix + "/" + i,
            }));
        const acknowledge = (id: string) =>
            patches.get(id)!(
                new Response(null, {
                    status: 204,
                    headers: { "Upload-Offset": "4" },
                }),
            );
        try {
            const oldBatch = folderBatch("Old", "/old");
            oldBatch.folderUpload.created_at = 1_000;
            const newBatch = folderBatch("New", "/new");
            newBatch.folderUpload.created_at = 2_000;
            manager.addEntries(entries("old", 5), 10, true, oldBatch);
            manager.setEnabled(true);
            await vi.waitFor(() => expect(patches.has("old0")).toBe(true));
            manager.addEntries(entries("new", 2), 10, true, newBatch);
            const order = [
                "old0",
                "old1",
                "old2",
                "old3",
                "old4",
                "new0",
                "new1",
            ];
            for (const id of order) {
                await vi.waitFor(() => expect(patches.has(id)).toBe(true));
                if (id.startsWith("old"))
                    expect(
                        admitted.filter((name) => name.startsWith("new")),
                    ).toEqual([]);
                if (id !== "new1") acknowledge(id);
            }
            expect(admitted).toEqual(order);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("breaks equal batch creation timestamps by batch ID", async () => {
        const completed: string[] = [];
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    const body = JSON.parse(String(options.body));
                    return Response.json({
                        id: body.name,
                        offset: 0,
                        total_size: body.total_size,
                        chunk_size: 4,
                        checksums: [],
                    });
                }
                if (input.endsWith("/complete")) {
                    const id = input.split("/")[4] ?? "";
                    completed.push(id);
                    return Response.json({ id });
                }
                throw new Error("Unexpected receipt check: " + input);
            },
        );
        const manager = harness.manager(
            async () =>
                new Response(null, {
                    status: 204,
                    headers: { "Upload-Offset": "4" },
                }),
        );
        const batch = (
            name: string,
            id: ReturnType<typeof crypto.randomUUID>,
            files: string[],
        ) => {
            const meta = folderBatch(name, "/" + name);
            meta.folderUpload.id = id;
            meta.folderUpload.created_at = 1_000;
            return {
                meta,
                entries: files.map((file) => ({
                    file: new File(["data"], file),
                    destination: "/" + name,
                    relativePath: name + "/" + file,
                })),
            };
        };
        const later = batch("Later", "00000000-0000-0000-0000-000000000002", [
            "later0",
        ]);
        const earlier = batch(
            "Earlier",
            "00000000-0000-0000-0000-000000000001",
            ["earlier0", "earlier1"],
        );
        try {
            manager.addEntries(later.entries, 10, true, later.meta);
            manager.addEntries(earlier.entries, 10, true, earlier.meta);
            manager.setEnabled(true);
            await vi.waitFor(() => expect(completed).toHaveLength(3));
            expect(completed).toEqual(["earlier0", "earlier1", "later0"]);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("notifies the listing once per poll when files become available before backup finishes", async () => {
        const changed = vi.fn();
        window.addEventListener("tgdrive:files-changed", changed);
        const jobs = Array.from({ length: 3 }, (_, index) => ({
            id: "visible-" + index,
            kind: "upload",
            status: "running",
            phase: "backup_pending",
            current: 4,
            total: 4,
        }));
        harness.fetch = vi.fn(async () => Response.json({ jobs }));
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            await vi.waitFor(() => expect(manager.snapshot()).toHaveLength(3));
            expect(changed).toHaveBeenCalledTimes(1);
            for (const job of jobs) job.status = "completed";
            manager.refreshJobs();
            await vi.waitFor(() =>
                expect(
                    manager
                        .snapshot()
                        .every((item) => item.state === "completed"),
                ).toBe(true),
            );
            expect(changed).toHaveBeenCalledTimes(1);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("admits smaller files while larger files wait for staging space", async () => {
        const complete: string[] = [];
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads") {
                    const body = JSON.parse(String(options.body));
                    if (body.name.startsWith("large"))
                        return Response.json(
                            { detail: "Not enough space" },
                            { status: 507 },
                        );
                    return Response.json({
                        id: body.name,
                        offset: 0,
                        total_size: body.total_size,
                        chunk_size: 4,
                        checksums: [],
                    });
                }
                const id = input.split("/")[4] ?? "";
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
                    complete.push(id ?? "");
                    return Response.json({ id });
                }
                return Response.json({
                    id,
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                    checksums: [],
                });
            },
        );
        const manager = managerForTest();
        try {
            manager.addEntries(
                [
                    ...Array.from({ length: 4 }, (_, i) => ({
                        file: new File(["large-data"], "large-" + i),
                        destination: "/",
                    })),
                    {
                        file: new File(["data"], "small"),
                        destination: "/",
                    },
                ],
                100,
                false,
                folderBatch("Files", "/"),
            );
            manager.setEnabled(true);
            await vi.waitFor(() => expect(complete).toEqual(["small"]));
            expect(
                manager
                    .snapshot()
                    .slice(0, 4)
                    .every((item) => item.state === "queued"),
            ).toBe(true);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("completes uploads even when progress polling is unavailable", async () => {
        let receipts = 0;
        const completed: string[] = [];
        harness.fetch = vi.fn(async (input: string) => {
            if (input === "/api/v1/jobs")
                return Response.json(
                    { detail: "Progress unavailable" },
                    { status: 503 },
                );
            if (input === "/api/v1/uploads")
                return Response.json({
                    id: "receipt-" + ++receipts,
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                    checksums: [],
                });
            const id = input.split("/")[4] ?? "";
            if (input.endsWith("/complete")) {
                completed.push(id);
                return Response.json({ id });
            }
            throw new Error("Unexpected receipt check: " + input);
        });
        const manager = harness.manager(
            async () =>
                new Response(null, {
                    status: 204,
                    headers: { "Upload-Offset": "4" },
                }),
        );
        try {
            manager.add(
                Array.from(
                    { length: 7 },
                    (_, i) => new File(["data"], "file-" + i),
                ),
                "/",
                10,
            );
            manager.setEnabled(true);
            await vi.waitFor(() => expect(completed).toHaveLength(7));
            expect(receipts).toBe(7);
            expect(
                manager
                    .snapshot()
                    .every((item) => Boolean(item.jobId) && !item.controller),
            ).toBe(true);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("receives all five files while earlier Telegram uploads remain busy", async () => {
        let receipts = 0;
        let complete = 0;
        let patching = 0;
        let maxPatching = 0;
        const jobs: {
            id: string;
            status: string;
            phase: string;
            current: number;
            total: number;
            kind: string;
        }[] = [];
        const offsets = new Map<string, number>();
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs") return Response.json({ jobs });
                if (input === "/api/v1/uploads" && options.method === "POST") {
                    const id = "upload-" + ++receipts;
                    offsets.set(id, 0);
                    return Response.json({
                        id,
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                    });
                }
                const id = input.split("/")[4] ?? "";
                if (options.method === "HEAD")
                    return new Response(null, {
                        headers: {
                            "Upload-Offset": String(offsets.get(id)),
                            "Upload-Length": "4",
                        },
                    });
                if (options.method === "PATCH") {
                    patching += 1;
                    maxPatching = Math.max(maxPatching, patching);
                    await Promise.resolve();
                    offsets.set(id, 4);
                    patching -= 1;
                    return new Response(null, {
                        status: 204,
                        headers: { "Upload-Offset": "4" },
                    });
                }
                if (input.endsWith("/complete")) {
                    jobs.push({
                        id,
                        status: "running",
                        phase: "uploading",
                        current: 0,
                        total: 4,
                        kind: "upload",
                    });
                    complete += 1;
                    return Response.json({ id });
                }
                return Response.json({
                    id,
                    offset: offsets.get(id),
                    total_size: 4,
                    chunk_size: 4,
                    checksums: [],
                });
            },
        );
        const manager = managerForTest();
        try {
            manager.add(
                Array.from({ length: 5 }, (_, i) => new File(["data"], "" + i)),
                "/",
                10,
            );
            manager.setEnabled(true);
            await vi.waitFor(() => expect(complete).toBe(5));
            expect(receipts).toBe(5);
            expect(jobs.every((job) => job.status === "running")).toBe(true);
            expect(maxPatching).toBe(SMALL_FILE_UPLOAD_CONCURRENCY);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("preserves known URL origin when the server changes its job kind to upload", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json({
                jobs: [
                    {
                        id: "remote",
                        status: "running",
                        phase: "uploading",
                        current: 1,
                        total: 4,
                        kind: "upload",
                    },
                ],
            }),
        );
        const manager = managerForTest();
        manager.addJob("remote", "URL file", "/", "remote");
        try {
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.serverStatus).toBe("running"),
            );
            expect(manager.snapshot()[0]?.kind).toBe("remote");
        } finally {
            manager.setEnabled(false);
        }
    });
});

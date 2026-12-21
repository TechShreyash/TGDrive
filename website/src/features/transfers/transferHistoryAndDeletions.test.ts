import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Job } from "../../shared/types";
import type { TransferManager } from "./transfers";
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

describe("manual transfer history clearing", () => {
    it("keeps reloaded browser-only errors and their completed folder members recoverable", async () => {
        harness.fetch = vi.fn(async () => Response.json({ cleared: 0 }));
        const first = managerForTest();
        const folder = folderBatch("Folder");
        first.addEntries(
            ["pending.bin", "done.bin"].map((name) => ({
                file: new File(["data"], name),
                destination: "/Folder",
                relativePath: "Folder/" + name,
            })),
            10,
            true,
            folder,
        );
        const [pendingItem, doneItem] = first.snapshot();
        if (!pendingItem || !doneItem) throw new Error("Expected two items");
        Object.assign(pendingItem, {
            state: "error",
            uploadId: "partial-receipt",
            current: 2,
        });
        Object.assign(doneItem, {
            state: "completed",
            jobId: "finished-member",
        });
        first.clearFinished();
        const restored = managerForTest();
        expect(restored.snapshot()[0]?.state).toBe("error");
        expect(restored.snapshot()[0]?.file).toBeUndefined();
        await restored.clearHistory();
        expect(harness.fetch).toHaveBeenCalledWith(
            "/api/v1/transfers/history",
            expect.objectContaining({
                body: JSON.stringify({
                    exclude_folders: [folder.folderUpload.id],
                }),
            }),
        );
        expect(managerForTest().snapshot()).toMatchObject([
            {
                name: "pending.bin",
                uploadId: "partial-receipt",
                current: 2,
                state: "error",
            },
            { name: "done.bin", jobId: "finished-member", state: "completed" },
        ]);
    });

    function seedHistory(manager: TransferManager) {
        manager.addEntries(
            ["completed", "cancelled", "error", "queued", "awaiting_file"].map(
                (name) => ({ file: new File(["x"], name), destination: "/" }),
            ),
            10,
            true,
        );
        const states = [
            "completed",
            "cancelled",
            "error",
            "queued",
            "awaiting_file",
        ] as const;
        manager.snapshot().forEach((item, index) => {
            const state = states[index];
            if (state) item.state = state;
            if (index < 3) item.jobId = "job-" + item.name;
        });
        const folderUpload = {
            id: "unfinished-folder-0001",
            name: "Folder",
            root_path: "/folder",
            created_at: 1000,
        };
        manager.addEntries(
            ["first", "second"].map((name) => ({
                file: new File(["x"], name),
                destination: "/folder",
                relativePath: "Folder/" + name,
            })),
            10,
            true,
            { name: "Folder", folderUpload },
        );
        manager.snapshot().find((item) => item.name === "first")!.state =
            "completed";
        return folderUpload;
    }

    it("clears saved history and local finished rows while keeping unfinished folders", async () => {
        harness.fetch = vi.fn(async () => Response.json({ cleared: 3 }));
        const manager = managerForTest();
        const folder = seedHistory(manager);
        await manager.clearHistory();
        expect(harness.fetch).toHaveBeenCalledWith(
            "/api/v1/transfers/history",
            expect.objectContaining({
                method: "DELETE",
                body: JSON.stringify({ exclude_folders: [folder.id] }),
            }),
        );
        expect(manager.snapshot().map((item) => item.name)).toEqual([
            "queued",
            "awaiting_file",
            "first",
            "second",
        ]);
        expect(
            managerForTest()
                .snapshot()
                .map((item) => item.name),
        ).toEqual(["queued", "awaiting_file", "first", "second"]);
    });

    it("keeps browser history when the server cannot confirm clearing", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json(
                { detail: "History could not be saved" },
                { status: 503 },
            ),
        );
        const manager = managerForTest();
        seedHistory(manager);
        const keys = manager.snapshot().map((item) => item.key);
        await expect(manager.clearHistory()).rejects.toThrow(
            "History could not be saved",
        );
        expect(manager.snapshot().map((item) => item.key)).toEqual(keys);
    });

    it("ignores terminal rows from a job poll started before clearing", async () => {
        let resolvePoll!: (response: Response) => void;
        const pending = new Promise<Response>((resolve) => {
            resolvePoll = resolve;
        });
        harness.fetch = vi.fn(async (url: string) =>
            url === "/api/v1/jobs" ? pending : Response.json({ cleared: 1 }),
        );
        const manager = managerForTest();
        const published = vi.fn();
        manager.subscribe(published);
        try {
            manager.setEnabled(true);
            await manager.clearHistory();
            published.mockClear();
            resolvePoll(
                Response.json({
                    jobs: [
                        {
                            id: "stale-finished",
                            name: "Old file",
                            kind: "upload",
                            status: "completed",
                            phase: "done",
                            current: 1,
                            total: 1,
                        },
                    ],
                }),
            );
            await vi.waitFor(() =>
                expect(harness.fetch).toHaveBeenCalledTimes(2),
            );
            await vi.waitFor(() => expect(published).toHaveBeenCalled());
            expect(manager.snapshot()).toEqual([]);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("settles local progress when another browser clears the completed job", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json({
                jobs: [
                    {
                        id: "cleared-elsewhere",
                        name: "Uploading",
                        kind: "upload",
                        status: "completed",
                        phase: "done",
                        current: 1,
                        total: 1,
                        history_cleared: true,
                    },
                ],
            }),
        );
        const manager = managerForTest();
        manager.addEntries(
            [{ file: new File(["x"], "Uploading"), destination: "/" }],
            10,
            true,
        );
        const upload = manager.snapshot()[0];
        if (!upload) throw new Error("Expected upload");
        Object.assign(upload, {
            jobId: "cleared-elsewhere",
            state: "uploading",
            file: undefined,
        });
        const changed = vi.fn();
        window.addEventListener("tgdrive:files-changed", changed);
        try {
            manager.setEnabled(true);
            await vi.waitFor(() => expect(changed).toHaveBeenCalledOnce());
            expect(manager.snapshot()).toEqual([]);
        } finally {
            manager.setEnabled(false);
        }
    });
});

describe("deletion progress", () => {
    const deletion = (status: string, id = "deletion"): Job => ({
        id,
        kind: "delete",
        name: "Old file",
        status,
        phase: status,
        current: 0,
        total: 1,
    });

    it("shows accepted work immediately and retains completion first seen after it finished", async () => {
        const changes = vi.fn();
        window.addEventListener("tgdrive:files-changed", changes);
        harness.fetch = vi.fn(async () =>
            Response.json({
                jobs: [
                    deletion("completed", "historic"),
                    deletion("completed"),
                ],
            }),
        );
        const manager = managerForTest();
        try {
            manager.trackDeletions([{ id: "deletion", name: "Old file" }]);
            expect(manager.deletionSnapshot().jobs[0]?.status).toBe("queued");
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.deletionSnapshot().completed).toBe(1),
            );
            expect(changes).not.toHaveBeenCalled();
            manager.dismissDeletionResult();
            expect(manager.deletionSnapshot().completed).toBe(0);
            manager.refreshJobs();
            await vi.waitFor(() =>
                expect(harness.fetch).toHaveBeenCalledTimes(2),
            );
            expect(manager.deletionSnapshot().completed).toBe(0);
        } finally {
            manager.setEnabled(false);
            window.removeEventListener("tgdrive:files-changed", changes);
        }
    });

    it("does not show success for historical completed jobs after a reload", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json({ jobs: [deletion("completed")] }),
        );
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.deletionSnapshot().jobs).toHaveLength(1),
            );
            expect(manager.deletionSnapshot().completed).toBe(0);
        } finally {
            manager.setEnabled(false);
        }
    });

    it.each([
        ["checking_backup", 1],
        ["deletion_retry_pending", 0],
    ])(
        "retries %s without replaying a stale failure",
        async (phase, refreshes) => {
            let polls = 0;
            const failed = { ...deletion("error"), phase };
            let resolveOld!: (response: Response) => void;
            const oldPoll = new Promise<Response>((resolve) => {
                resolveOld = resolve;
            });
            harness.fetch = vi.fn(async (url: string) => {
                if (url.endsWith("/retry"))
                    return Response.json(deletion("queued"));
                polls++;
                if (polls === 2) return oldPoll;
                return Response.json({
                    jobs: [polls === 1 ? failed : deletion("completed")],
                });
            });
            const manager = managerForTest();
            const statuses: string[] = [];
            const changed = vi.fn();
            window.addEventListener("tgdrive:files-changed", changed);
            manager.subscribe(() =>
                statuses.push(manager.deletionSnapshot().jobs[0]?.status ?? ""),
            );
            try {
                manager.trackDeletions([{ id: "deletion", name: "Old file" }]);
                manager.setEnabled(true);
                await vi.waitFor(() =>
                    expect(manager.deletionSnapshot().jobs[0]?.status).toBe(
                        "error",
                    ),
                );
                expect(changed).toHaveBeenCalledTimes(refreshes);
                manager.refreshJobs();
                await vi.waitFor(() => expect(polls).toBe(2));
                changed.mockClear();
                await manager.retryDeletion("deletion");
                expect(manager.deletionSnapshot().jobs[0]?.status).toBe(
                    "queued",
                );
                expect(changed).toHaveBeenCalledTimes(refreshes);
                statuses.length = 0;
                resolveOld(Response.json({ jobs: [failed] }));
                await vi.waitFor(() =>
                    expect(manager.deletionSnapshot().completed).toBe(1),
                );
                expect(polls).toBe(3);
                expect(statuses).not.toContain("error");
                expect(changed).toHaveBeenCalledTimes(refreshes);
            } finally {
                manager.setEnabled(false);
                window.removeEventListener("tgdrive:files-changed", changed);
            }
        },
    );

    it("keeps active deletion visible with a connection warning until polling recovers", async () => {
        const fetcher = vi
            .fn()
            .mockRejectedValueOnce(new Error("offline"))
            .mockResolvedValueOnce(
                Response.json({ jobs: [deletion("completed")] }),
            );
        harness.fetch = fetcher;
        const manager = managerForTest();
        try {
            manager.trackDeletions([{ id: "deletion" }]);
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.deletionSnapshot().error).toContain(
                    "Retrying automatically",
                ),
            );
            expect(manager.deletionSnapshot().jobs[0]?.status).toBe("queued");
            manager.refreshJobs();
            await vi.waitFor(() =>
                expect(manager.deletionSnapshot().completed).toBe(1),
            );
            expect(manager.deletionSnapshot().error).toBe("");
        } finally {
            manager.setEnabled(false);
        }
    });
});

describe("deletion operation tracking", () => {
    it("keeps active and failed deletions out of upload history, including restored browser history", async () => {
        localStorage.setItem(
            "tgdrive.uploads.v2",
            JSON.stringify([
                {
                    key: "old-delete",
                    initiatedHere: true,
                    name: "Old",
                    destination: "/",
                    size: 0,
                    kind: "delete",
                    jobId: "delete-old",
                    state: "uploading",
                },
            ]),
        );
        const jobs = [
            {
                id: "delete-1",
                kind: "delete",
                status: "running",
                phase: "deleting",
                current: 0,
                total: 10,
                name: "First",
            },
            {
                id: "delete-2",
                kind: "delete",
                status: "error",
                phase: "deleting",
                current: 0,
                total: 10,
                name: "Second",
                error: "Try Again",
            },
            {
                id: "upload-1",
                kind: "upload",
                status: "running",
                phase: "uploading",
                current: 3,
                total: 10,
                name: "Upload",
            },
        ];
        harness.fetch = vi.fn(async () => Response.json({ jobs }));
        const manager = managerForTest();
        expect(manager.snapshot()).toEqual([]);
        try {
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.deletionSnapshot().jobs).toHaveLength(2),
            );
            expect(manager.snapshot().map((item) => item.jobId)).toEqual([
                "upload-1",
            ]);
            expect(JSON.stringify(managerForTest().snapshot())).not.toContain(
                "delete-",
            );
        } finally {
            manager.setEnabled(false);
        }
    });

    it.each(["completed", "error", "failed", "interrupted", "cancelled"])(
        "refreshes files only if a tracked deletion becoming %s changes Trash visibility",
        async (terminalStatus) => {
            let status = "running";
            harness.fetch = vi.fn(async () =>
                Response.json({
                    jobs: [
                        {
                            id: "delete-1",
                            kind: "delete",
                            status,
                            phase: "deleting",
                            current: 0,
                            total: 10,
                            name: "First",
                        },
                    ],
                }),
            );
            const changed = vi.fn();
            window.addEventListener("tgdrive:files-changed", changed);
            const manager = managerForTest();
            try {
                manager.setEnabled(true);
                await vi.waitFor(() =>
                    expect(manager.deletionSnapshot().jobs).toHaveLength(1),
                );
                expect(changed).not.toHaveBeenCalled();
                status = terminalStatus;
                manager.refreshJobs();
                await vi.waitFor(() =>
                    expect(manager.deletionSnapshot().jobs[0]?.status).toBe(
                        terminalStatus,
                    ),
                );
                expect(changed).toHaveBeenCalledTimes(
                    terminalStatus === "completed" ? 0 : 1,
                );
                expect(manager.snapshot()).toEqual([]);
            } finally {
                manager.setEnabled(false);
                window.removeEventListener("tgdrive:files-changed", changed);
            }
        },
    );
});

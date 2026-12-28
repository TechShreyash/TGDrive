import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    fileUrl,
    formatByteProgress,
    formatBytes,
    itemPath,
    remainingBytesHint,
} from "../../shared/types";
import {
    canCancelTransfer,
    fromJob,
    retainTransferBatches,
    uploadBackupState,
    verifyReceivedChunks,
    type Transfer,
} from "./transfers";
import { canRetryTransfer, transferInterruptionHelp } from "./transferTasks";
import {
    createMemoryStorage,
    createTransferTestHarness,
    hash,
} from "./transferTestHarness";

const harness = createTransferTestHarness();
const managerForTest = () => harness.manager();

beforeEach(() => {
    harness.reset();
    vi.stubGlobal("localStorage", createMemoryStorage());
    vi.stubGlobal("window", new EventTarget());
});
afterEach(() => vi.unstubAllGlobals());

it.each(["completed", "cancelled", "error"] as const)(
    "retains bot cleanup after %s and disables unsafe actions",
    (state) => {
        const mapped = fromJob({
            id: "relay",
            kind: "telegram",
            status: state,
            phase: state === "completed" ? "completed" : "bot_intake_cleanup",
            bot_intake_cleanup_pending: state === "completed" || undefined,
            bot_intake_review_required: state === "error" || undefined,
            current: 1,
            total: 1,
            error: "Cleanup needs review",
        });
        const item: Transfer = {
            key: "relay",
            name: "file.bin",
            destination: "/",
            size: 1,
            lastModified: 0,
            current: 1,
            total: 1,
            state,
            phase: "",
            ...mapped,
        };
        expect(item.state).toBe(state);
        expect(canCancelTransfer(item)).toBe(false);
        expect(item.phase).toBe(
            {
                completed: "File saved · temporary copy cleanup pending",
                cancelled: "Cancelled · temporary copy cleanup pending",
                error: "Bot import needs review",
            }[state],
        );
        expect(retainTransferBatches([item])).toEqual([item]);
    },
);

it.each([
    [{ is_retryable: true, bot_intake_cleanup_pending: true }, true, undefined],
    [{ is_retryable: false }, false, undefined],
    [
        {
            is_retryable: false,
            retry_help: "Send the file again in Telegram.",
        },
        false,
        "Send the file again in Telegram.",
    ],
])(
    "follows the server's retry decision for bot imports",
    (job, retry, help) => {
        const item: Transfer = {
            key: "bot",
            name: "file.bin",
            destination: "/",
            size: 1,
            lastModified: 0,
            state: "error",
            phase: "",
            current: 0,
            total: 1,
            ...fromJob({
                id: "bot",
                kind: "telegram",
                status: "error",
                phase: "error",
                current: 0,
                total: 1,
                error: "Telegram timed out. Try again.",
                ...job,
            }),
            jobId: "bot",
        };
        expect(canRetryTransfer(item)).toBe(retry);
        expect(transferInterruptionHelp(item)).toBe(help);
    },
);

describe("resumable HTTP upload protocol", () => {
    it("publishes in-flight device bytes without persisting or resuming unconfirmed bytes", async () => {
        let report: ((bytes: number) => void) | undefined;
        let receipt: ((response: Response) => void) | undefined;
        const offsets: string[] = [];
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input.endsWith("/complete"))
                    return Response.json({ id: "job" });
                if (options.method === "HEAD")
                    return new Response(null, {
                        headers: { "Upload-Offset": "0", "Upload-Length": "8" },
                    });
                return Response.json({
                    id: "u",
                    offset: 0,
                    total_size: 8,
                    chunk_size: 8,
                    checksums: [],
                });
            },
        );
        const manager = harness.manager(async (_url, options, progress) => {
            offsets.push(new Headers(options.headers).get("Upload-Offset")!);
            report = progress;
            return new Promise<Response>((resolve) => {
                receipt = resolve;
            });
        });
        try {
            manager.setEnabled(true);
            manager.add([new File(["abcdefgh"], "source.txt")], "/", 10);
            await vi.waitFor(() => expect(report).toBeDefined());
            const writes = vi.spyOn(localStorage, "setItem");
            const scans = vi.spyOn(localStorage, "key");
            report!(3);
            expect(manager.snapshot()[0]).toMatchObject({
                current: 0,
                sentCurrent: 3,
                state: "receiving",
            });
            report!(6);
            expect(manager.snapshot()[0]?.sentCurrent).toBe(6);
            expect(writes).not.toHaveBeenCalled();
            expect(scans).not.toHaveBeenCalled();
            writes.mockRestore();
            scans.mockRestore();
            const saved = JSON.parse(
                localStorage.getItem(
                    "tgdrive.uploads.v2:" + manager.snapshot()[0]?.key,
                )!,
            );
            expect(saved.current).toBe(0);
            expect(saved.sentCurrent).toBeUndefined();
            receipt!(new Response(null, { status: 409 }));
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.state).toBe("error"),
            );
            expect(manager.snapshot()[0]?.sentCurrent).toBeUndefined();
            const key = manager.snapshot()[0]?.key ?? "";
            report = undefined;
            await manager.retry(key);
            await vi.waitFor(() => expect(report).toBeDefined());
            expect(offsets).toEqual(["0", "0"]);
            expect(manager.snapshot()[0]).toMatchObject({
                current: 0,
                sentCurrent: 0,
            });
            report!(8);
            expect(manager.snapshot()[0]?.phase).toContain(
                "Waiting for server confirmation",
            );
            receipt!(
                new Response(null, {
                    status: 204,
                    headers: { "Upload-Offset": "8" },
                }),
            );
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.jobId).toBe("job"),
            );
            expect(manager.snapshot()[0]?.sentCurrent).toBeUndefined();
        } finally {
            manager.setEnabled(false);
        }
    });

    it("sends each chunk at its acknowledged offset, then tracks the independent Telegram job", async () => {
        const calls: {
            url: string;
            method: string;
            offset: string | null;
            size: number;
        }[] = [];
        let offset = 0;
        let complete = false;
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                const method = options.method || "GET";
                const headers = new Headers(options.headers);
                calls.push({
                    url: input,
                    method,
                    offset: headers.get("Upload-Offset"),
                    size: options.body instanceof Blob ? options.body.size : 0,
                });
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (method === "POST" && input === "/api/v1/uploads")
                    return Response.json({
                        id: "upload",
                        offset: 0,
                        total_size: 8,
                        chunk_size: 4,
                    });
                if (method === "HEAD")
                    return new Response(null, {
                        headers: {
                            "Upload-Offset": String(offset),
                            "Upload-Length": "8",
                        },
                    });
                if (method === "PATCH") {
                    expect(Number(headers.get("Upload-Offset"))).toBe(offset);
                    offset += (options.body as Blob).size;
                    return new Response(null, {
                        status: 204,
                        headers: { "Upload-Offset": String(offset) },
                    });
                }
                if (input.endsWith("/complete")) {
                    complete = true;
                    return Response.json({ id: "job" });
                }
                return Response.json({
                    id: "upload",
                    offset,
                    total_size: 8,
                    chunk_size: 4,
                    checksums: [],
                });
            },
        );
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            manager.add([new File(["abcdefgh"], "source.txt")], "/", 1024);
            await vi.waitFor(() => expect(complete).toBe(true));
            expect(
                calls
                    .filter((call) => call.method === "PATCH")
                    .map((call) => [call.offset, call.size]),
            ).toEqual([
                ["0", 4],
                ["4", 4],
            ]);
            expect(manager.snapshot()[0]?.jobId).toBe("job");
            expect(manager.snapshot()[0]?.phase).toBe("Queued for Telegram");
            expect(calls.some((call) => call.method === "HEAD")).toBe(false);
            expect(
                calls.some(
                    (call) =>
                        call.method === "GET" &&
                        call.url === "/api/v1/uploads/upload",
                ),
            ).toBe(false);
        } finally {
            manager.setEnabled(false);
        }
    });

    it("does not complete a file when the server fails to acknowledge the chunk", async () => {
        let completed = false;
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (options.method === "POST" && input === "/api/v1/uploads")
                    return Response.json({
                        id: "u",
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                    });
                if (options.method === "HEAD")
                    return new Response(null, {
                        headers: { "Upload-Offset": "0", "Upload-Length": "4" },
                    });
                if (options.method === "PATCH")
                    return new Response(null, { status: 204 });
                if (input.endsWith("/complete")) completed = true;
                return Response.json({
                    id: "u",
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                    checksums: [],
                });
            },
        );
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            manager.add([new File(["abcd"], "a")], "/", 10);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.state).toBe("error"),
            );
            expect(completed).toBe(false);
        } finally {
            manager.setEnabled(false);
        }
    });
});

describe("opaque paths and Unicode filenames", () => {
    it("joins nested IDs without exposing filenames as paths", () =>
        expect(
            itemPath({
                id: "file",
                path: "/folder/",
                name: "資料 #1.txt",
                type: "file",
            }),
        ).toBe("/folder/file"));
    it("encodes share credentials and paths as query data", () => {
        const url = new URL(
            fileUrl("/folder/id", "signed+/token"),
            "http://test",
        );
        expect(url.searchParams.get("auth")).toBe("signed+/token");
        expect(url.searchParams.get("path")).toBe("/folder/id");
    });
    it("formats zero bytes honestly", () => expect(formatBytes(0)).toBe("0 B"));
});

describe("ambiguous completion and verification cancellation", () => {
    it("uses the server's folder destination and completed status at handoff", async () => {
        const selected = {
            id: "the-preparation",
            name: "Photos",
            root_path: "/original/photos",
            created_at: 456,
        };
        const acknowledged = {
            ...selected,
            root_path: "/moved/photos",
            created_at: 123,
        };
        const accepted = { ...acknowledged, root_path: "/accepted/photos" };
        const manager = managerForTest();
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({ jobs: [] });
                if (input === "/api/v1/uploads")
                    return Response.json({
                        id: "item",
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                        parent_id: "/moved/photos/child",
                        folder_upload: acknowledged,
                    });
                if (options.method === "PATCH") {
                    expect(manager.snapshot()[0]).toMatchObject({
                        destination: "/moved/photos/child",
                        folderUpload: acknowledged,
                    });
                    return new Response(null, {
                        status: 204,
                        headers: { "Upload-Offset": "4" },
                    });
                }
                if (input.endsWith("/complete"))
                    return Response.json({
                        id: "item",
                        job: {
                            id: "item",
                            status: "completed",
                            phase: "completed",
                            current: 4,
                            total: 4,
                            destination: "/accepted/photos/child",
                            folder_upload: accepted,
                        },
                    });
                throw new Error("Unexpected request " + input);
            },
        );
        try {
            manager.setEnabled(true);
            manager.addEntries(
                [
                    {
                        file: new File(["abcd"], "original.bin"),
                        destination: "/original/photos/child",
                        relativePath: "Photos/child/original.bin",
                    },
                ],
                1024,
                true,
                { name: selected.name, folderUpload: selected },
            );
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]).toMatchObject({
                    jobId: "item",
                    state: "completed",
                    destination: "/accepted/photos/child",
                    folderUpload: accepted,
                    batchCreatedAt: 123000,
                }),
            );
        } finally {
            manager.setEnabled(false);
        }
    });

    it("reattaches a server-accepted upload after its complete response is lost", async () => {
        let accepted = false;
        harness.fetch = vi.fn(
            async (input: string, options: RequestInit = {}) => {
                if (input === "/api/v1/jobs")
                    return Response.json({
                        jobs: accepted
                            ? [
                                  {
                                      id: "same-id",
                                      status: "running",
                                      phase: "uploading",
                                      current: 0,
                                      total: 4,
                                      name: "original.bin",
                                      destination: "/",
                                  },
                              ]
                            : [],
                    });
                if (options.method === "POST" && input === "/api/v1/uploads")
                    return Response.json({
                        id: "same-id",
                        offset: 0,
                        total_size: 4,
                        chunk_size: 4,
                    });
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
                    accepted = true;
                    throw new TypeError("network interrupted after acceptance");
                }
                return Response.json({
                    id: "same-id",
                    offset: 0,
                    total_size: 4,
                    chunk_size: 4,
                    checksums: [],
                });
            },
        );
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            manager.add([new File(["abcd"], "original.bin")], "/", 10);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]).toMatchObject({
                    state: "queued",
                    stage: "retry_wait",
                }),
            );
            manager.setEnabled(false);
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.jobId).toBe("same-id"),
            );
            expect(manager.snapshot()).toHaveLength(1);
            expect(manager.snapshot()[0]?.state).toBe("uploading");
        } finally {
            manager.setEnabled(false);
        }
    });

    it("stops original-file verification when cancellation is requested", async () => {
        const controller = new AbortController();
        controller.abort();
        await expect(
            verifyReceivedChunks(
                new File(["abcd"], "source"),
                [{ offset: 0, size: 4, sha256: await hash("abcd") }],
                4,
                () => {},
                controller.signal,
            ),
        ).rejects.toMatchObject({ name: "AbortError" });
    });
});

it("shows the server's actionable chunk error without persisting its details", async () => {
    harness.fetch = vi.fn(async (input: string, options: RequestInit = {}) => {
        if (input === "/api/v1/jobs") return Response.json({ jobs: [] });
        if (options.method === "POST" && input === "/api/v1/uploads")
            return Response.json({
                id: "quota",
                offset: 0,
                total_size: 4,
                chunk_size: 4,
            });
        if (options.method === "HEAD")
            return new Response(null, {
                headers: { "Upload-Offset": "0", "Upload-Length": "4" },
            });
        if (options.method === "PATCH")
            return Response.json(
                {
                    detail: "Temporary Storage is full. Free disk space before retrying.",
                },
                { status: 507 },
            );
        return Response.json({
            id: "quota",
            offset: 0,
            total_size: 4,
            chunk_size: 4,
            checksums: [],
        });
    });
    const manager = managerForTest();
    try {
        manager.setEnabled(true);
        manager.add([new File(["abcd"], "quota.bin")], "/", 10);
        await vi.waitFor(() =>
            expect(manager.snapshot()[0]?.phase).toBe(
                "Waiting for server space",
            ),
        );
        expect(manager.snapshot()[0]?.state).toBe("queued");
        expect(JSON.stringify(managerForTest().snapshot())).not.toContain(
            "Free disk space",
        );
    } finally {
        manager.setEnabled(false);
    }
});

it("opens the demo protection notice when a resumed upload chunk becomes read-only", async () => {
    const refused = vi.fn();
    window.addEventListener("tgdrive:demo-files-read-only", refused);
    harness.fetch = vi.fn(async (input: string, options: RequestInit = {}) => {
        if (input === "/api/v1/jobs") return Response.json({ jobs: [] });
        if (options.method === "HEAD")
            return new Response(null, {
                headers: { "Upload-Offset": "0", "Upload-Length": "4" },
            });
        if (options.method === "PATCH")
            return Response.json(
                {
                    code: "DEMO_FILES_READ_ONLY",
                    detail: "Demo Files is read-only.",
                },
                { status: 403 },
            );
        return Response.json({
            id: "protected-upload",
            offset: 0,
            total_size: 4,
            chunk_size: 4,
            checksums: [],
        });
    });
    const manager = managerForTest();
    try {
        manager.setEnabled(true);
        manager.add(
            [new File(["abcd"], "demo.bin")],
            "/tgdrive-demo-files",
            10,
        );
        await vi.waitFor(() =>
            expect(manager.snapshot()[0]?.state).toBe("error"),
        );
        expect(refused).toHaveBeenCalledOnce();
        expect(manager.snapshot()[0]?.error).toBe("Demo Files is read-only.");
    } finally {
        manager.setEnabled(false);
    }
});

describe("Telegram backup protection", () => {
    it("keeps checkpoint-pending files unfinished and refuses cancellation locally", async () => {
        const fetchMock = vi.fn(async () =>
            Response.json({
                jobs: [
                    {
                        id: "protected-job",
                        status: "running",
                        phase: "backup_pending",
                        name: "safe.txt",
                        current: 4,
                        total: 4,
                        kind: "upload",
                    },
                ],
            }),
        );
        harness.fetch = fetchMock;
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.stage).toBe("backup_pending"),
            );
            manager.setEnabled(false);
            fetchMock.mockClear();
            expect(manager.snapshot()[0]?.state).toBe("uploading");
            expect(manager.snapshot()[0]?.phase).toContain(
                "Securing your drive backup",
            );
            await manager.cancelAll();
            await manager.cancel(manager.snapshot()[0]?.key ?? "");
            expect(fetchMock).not.toHaveBeenCalled();
            expect(manager.snapshot()[0]?.state).toBe("uploading");
        } finally {
            manager.setEnabled(false);
        }
    });

    it("reconciles a committed upload if cancellation races the checkpoint phase", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json(
                { detail: "Already catalogued", code: "BACKUP_PENDING" },
                { status: 409 },
            ),
        );
        const manager = managerForTest();
        manager.addJob("raced-job", "safe.txt", "/");
        await manager.cancel(manager.snapshot()[0]?.key ?? "");
        expect(manager.snapshot()[0]?.stage).toBe("backup_pending");
        expect(manager.snapshot()[0]?.state).toBe("uploading");
        expect(manager.snapshot()[0]?.error).toBeUndefined();
    });

    it("marks a transfer the server no longer knows as cancelled", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json({ detail: "Transfer not found" }, { status: 404 }),
        );
        const manager = managerForTest();
        manager.addJob("stale-job", "old.mkv", "/");
        await manager.cancel(manager.snapshot()[0]?.key ?? "");
        expect(manager.snapshot()[0]?.state).toBe("cancelled");
        expect(manager.snapshot()[0]?.error).toBeUndefined();
    });

    it("labels a failed checkpoint as a backup retry, not an upload retry", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json({
                jobs: [
                    {
                        id: "retry-job",
                        status: "error",
                        phase: "backup_pending",
                        name: "safe.txt",
                        current: 4,
                        total: 4,
                    },
                ],
            }),
        );
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            await vi.waitFor(() =>
                expect(manager.snapshot()[0]?.state).toBe("error"),
            );
            expect(manager.snapshot()[0]?.phase).toContain(
                "Backup Needs Attention",
            );
        } finally {
            manager.setEnabled(false);
        }
    });
});

describe("overall backup readiness", () => {
    const row = (state: Transfer["state"], kind = "upload"): Transfer => ({
        key: state,
        name: "file",
        size: 4,
        lastModified: 1,
        destination: "/",
        phase: state,
        state,
        current: 0,
        total: 4,
        kind,
    });
    it("does not claim full protection while selected files are still queued or receiving", () => {
        expect(uploadBackupState([row("completed"), row("queued")])).toBe(
            "pending",
        );
        expect(uploadBackupState([row("receiving")])).toBe("pending");
        expect(uploadBackupState([row("uploading")])).toBe("pending");
    });
    it("requires failed uploads and missing originals to be resolved", () => {
        expect(uploadBackupState([row("error")])).toBe("attention");
        expect(uploadBackupState([row("awaiting_file")])).toBe("attention");
    });
    it("allows protection after completion or intentional cancellation", () => {
        expect(
            uploadBackupState([row("completed"), row("cancelled")]),
        ).toBeNull();
    });
    it("does not confuse pending deletion with an unsent upload", () => {
        expect(uploadBackupState([row("error", "delete")])).toBeNull();
    });
});

it("distinguishes bytes sent from multipart messages stored in the channel", () => {
    const job = {
        id: "parts",
        status: "running",
        phase: "uploading",
        current: 3200,
        total: 4500,
        telegram_parts: { stored: 0, total: 3 },
    };
    expect(fromJob(job).phase).toBe(
        "Uploading to Telegram · 0/3 Parts in Channel",
    );
    expect(
        fromJob({ ...job, telegram_parts: { stored: 1, total: 3 } }).phase,
    ).toContain("1/3");
    expect(fromJob({ ...job, status: "completed" }).phase).toBe(
        "Available in your drive",
    );
    expect(fromJob({ ...job, telegram_parts: undefined }).phase).toBe(
        "Uploading to Telegram",
    );
});

it("keeps near-complete byte counters precise without implying completion", () => {
    const gb = 1024 ** 3;
    expect(formatByteProgress(4.2 * gb, 4.25 * gb)).toBe("4.2 / 4.25 GB");
    expect(formatByteProgress(4.2499 * gb, 4.25 * gb)).toBe("4.25 / 4.25 GB");
    expect(remainingBytesHint(4.25 * gb - 1024, 4.25 * gb)).toBe(
        "1 KB remaining",
    );
    expect(remainingBytesHint(4.25 * gb, 4.25 * gb)).toBe("");
    expect(remainingBytesHint(gb, 4.25 * gb)).toBe("");
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    safeTransferMetadata,
    verifyReceivedChunks,
    type Transfer,
} from "./transfers";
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

describe("safe resume and browser persistence", () => {
    it("checks all uploaded chunks before allowing a same-sized reselected file", async () => {
        const file = new File(["original"], "name.txt");
        const chunks = [
            { offset: 0, size: 4, sha256: await hash("orig") },
            { offset: 4, size: 4, sha256: await hash("inal") },
        ];
        await expect(
            verifyReceivedChunks(file, chunks, 8),
        ).resolves.toBeUndefined();
        await expect(
            verifyReceivedChunks(new File(["changed!"], "name.txt"), chunks, 8),
        ).rejects.toThrow("differs");
    });

    it("rejects missing and non-contiguous resume checksums", async () => {
        const file = new File(["abcd"], "a");
        await expect(verifyReceivedChunks(file, [], 4)).rejects.toThrow(
            "incomplete",
        );
        await expect(
            verifyReceivedChunks(
                file,
                [{ offset: 1, size: 3, sha256: await hash("bcd") }],
                4,
            ),
        ).rejects.toThrow("incomplete");
    });

    it("persists tracking metadata without source files, abort controllers or arbitrary error strings", () => {
        const transfer = {
            key: "id",
            name: "file.txt",
            size: 4,
            lastModified: 1,
            destination: "/",
            state: "error",
            phase: "Paused",
            current: 0,
            total: 4,
            file: new File(["test"], "file.txt"),
            controller: new AbortController(),
            error: "https://private.example/?credential=secret",
            password: "secret",
            auth: "token",
            url: "https://secret/",
        } as Transfer;
        const saved = JSON.stringify(safeTransferMetadata([transfer]));
        expect(saved).not.toContain("secret");
        expect(saved).not.toContain("token");
        expect(saved).not.toContain("controller");
        expect(saved).not.toContain('file":');
    });

    it("recovers unfinished browser receipt as a source-reselection action", () => {
        localStorage.setItem(
            "tgdrive.uploads.v2",
            JSON.stringify([
                {
                    key: "key",
                    initiatedHere: true,
                    name: "file",
                    size: 4,
                    lastModified: 1,
                    destination: "/",
                    state: "receiving",
                    phase: "Receiving",
                    current: 2,
                    total: 4,
                    uploadId: "upload",
                },
            ]),
        );
        const manager = managerForTest();
        expect(manager.snapshot()[0]?.state).toBe("awaiting_file");
        expect(manager.snapshot()[0]?.initiatedHere).toBe(true);
    });

    it("keeps URL jobs server-owned across a browser reload", async () => {
        const manager = managerForTest();
        manager.addJob("url-server-job", "URL file", "/", "remote");
        const restored = managerForTest();
        expect(restored.snapshot()[0]).toMatchObject({
            jobId: "url-server-job",
            kind: "remote",
            state: "uploading",
            initiatedHere: true,
        });
        await expect(
            restored.resume(
                restored.snapshot()[0]?.key ?? "",
                new File(["data"], "URL file"),
            ),
        ).rejects.toThrow("resume on the server");
    });

    it("never requests a local original for a URL receipt missing its server job", async () => {
        localStorage.setItem(
            "tgdrive.uploads.v2",
            JSON.stringify([
                {
                    key: "missing",
                    initiatedHere: true,
                    name: "URL file",
                    size: 4,
                    lastModified: 0,
                    destination: "/",
                    kind: "remote",
                    state: "uploading",
                    phase: "Sending",
                    current: 1,
                    total: 4,
                },
            ]),
        );
        const restored = managerForTest();
        expect(restored.snapshot()[0]?.state).toBe("error");
        expect(restored.snapshot()[0]?.phase).not.toContain("original");
        await expect(restored.retry("missing")).rejects.toThrow(
            "no server job",
        );
    });

    it("does not turn globally discovered transfers into local popup receipts", async () => {
        harness.fetch = vi.fn(async () =>
            Response.json({
                jobs: [
                    {
                        id: "another-device",
                        kind: "upload",
                        status: "running",
                        phase: "uploading",
                        current: 1,
                        total: 4,
                    },
                ],
            }),
        );
        const manager = managerForTest();
        try {
            manager.setEnabled(true);
            await vi.waitFor(() => expect(manager.snapshot()).toHaveLength(1));
            expect(manager.snapshot()[0]?.initiatedHere).not.toBe(true);
            const restored = managerForTest();
            // The server is authoritative for discovered rows; stale browser copies
            // must not resurrect a job removed by a fixture/drive reset.
            expect(restored.snapshot()).toEqual([]);
            try {
                restored.setEnabled(true);
                await vi.waitFor(() =>
                    expect(restored.snapshot()).toHaveLength(1),
                );
                expect(restored.snapshot()[0]?.initiatedHere).not.toBe(true);
                expect(restored.snapshot()[0]?.jobId).toBe("another-device");
            } finally {
                restored.setEnabled(false);
            }
        } finally {
            manager.setEnabled(false);
        }
    });
});

it("warns when browser storage cannot retain recovery metadata while allowing uploads", () => {
    vi.stubGlobal("localStorage", {
        length: 0,
        getItem: () => null,
        setItem: () => {
            throw new DOMException("full", "QuotaExceededError");
        },
    });
    const manager = managerForTest();
    expect(manager.add([new File(["data"], "file")], "/", 10)).toEqual([]);
    expect(manager.snapshot()).toHaveLength(1);
    expect(manager.recoveryWarning).toContain("could not save");
});

describe("recovery records across reloads and open tabs", () => {
    it("restores valid receipts beside a malformed record and keeps a recovery warning", () => {
        const first = managerForTest();
        first.add([new File(["x"], "valid.txt")], "/", 10);
        localStorage.setItem("tgdrive.uploads.v2:broken", "{invalid");
        const restored = managerForTest();
        expect(restored.snapshot().map((row) => row.name)).toEqual([
            "valid.txt",
        ]);
        expect(restored.recoveryWarning).toContain(
            "Some transfer recovery information",
        );
        restored.add([new File(["x"], "new.txt")], "/", 10);
        expect(restored.recoveryWarning).toContain("Valid saved transfers");
        expect(
            managerForTest()
                .snapshot()
                .map((row) => row.name),
        ).toEqual(["valid.txt", "new.txt"]);
    });

    it("retains distinct dismissals even when two tabs write at the same time", async () => {
        const first = managerForTest();
        const second = managerForTest();
        first.addJob("first-finished", "first.txt", "/");
        second.addJob("second-finished", "second.txt", "/");
        const firstRow = first.snapshot()[0];
        const secondRow = second.snapshot()[0];
        if (!firstRow || !secondRow) throw new Error("Expected rows");
        firstRow.state = "completed";
        secondRow.state = "completed";
        const write = localStorage.setItem;
        let interleaved = false;
        const spy = vi
            .spyOn(localStorage, "setItem")
            .mockImplementation((key, value) => {
                if (
                    !interleaved &&
                    key === "tgdrive.dismissed-jobs.v1:first-finished"
                ) {
                    interleaved = true;
                    second.clearFinished();
                }
                write(key, value);
            });
        first.clearFinished();
        spy.mockRestore();
        expect(interleaved).toBe(true);
        expect(
            localStorage.getItem("tgdrive.dismissed-jobs.v1:first-finished"),
        ).not.toBeNull();
        expect(
            localStorage.getItem("tgdrive.dismissed-jobs.v1:second-finished"),
        ).not.toBeNull();
        localStorage.setItem("tgdrive.dismissed-jobs.v1", "{invalid");
        harness.fetch = vi.fn(async () =>
            Response.json({
                jobs: [
                    {
                        id: "first-finished",
                        status: "completed",
                        phase: "Complete",
                        current: 1,
                        total: 1,
                    },
                    {
                        id: "second-finished",
                        status: "completed",
                        phase: "Complete",
                        current: 1,
                        total: 1,
                    },
                ],
            }),
        );
        const restored = managerForTest();
        try {
            restored.setEnabled(true);
            await vi.waitFor(() =>
                expect(harness.fetch).toHaveBeenCalledOnce(),
            );
            expect(restored.snapshot()).toEqual([]);
        } finally {
            restored.setEnabled(false);
        }
    });

    it("keeps another tab's acknowledged receipt through idle and stale snapshot writes", async () => {
        harness.fetch = vi.fn(async () => Response.json({ jobs: [] }));
        const first = managerForTest();
        const emptyTab = managerForTest();
        first.add([new File(["abcdefgh"], "source.txt")], "/", 10);
        const item = first.snapshot()[0];
        if (!item) throw new Error("Expected item");
        Object.assign(item, {
            uploadId: "receipt-id",
            current: 4,
            state: "receiving",
        });
        first.addJob("publish-first", "server-first", "/");
        const staleTab = managerForTest();
        Object.assign(item, { current: 6 });
        first.addJob("publish-second", "server-second", "/");
        try {
            emptyTab.setEnabled(true);
            staleTab.setEnabled(true);
            await vi.waitFor(() =>
                expect(harness.fetch).toHaveBeenCalledTimes(2),
            );
            emptyTab.setEnabled(false);
            staleTab.setEnabled(false);
            // Other rows can be added without replacing the acknowledged receipt.
            emptyTab.add([new File(["x"], "second.txt")], "/", 10);
            staleTab.addJob("stale-publish", "server-third", "/");
            const restored = managerForTest().snapshot();
            expect(restored.find((row) => row.key === item.key)).toMatchObject({
                uploadId: "receipt-id",
                current: 6,
                state: "awaiting_file",
            });
            expect(restored.some((row) => row.name === "second.txt")).toBe(
                true,
            );
        } finally {
            emptyTab.setEnabled(false);
            staleTab.setEnabled(false);
        }
    });

    it("does not resurrect a cleared local receipt from a stale tab", () => {
        const first = managerForTest();
        first.add([new File(["x"], "cancelled.txt")], "/", 10);
        const firstRow = first.snapshot()[0];
        if (!firstRow) throw new Error("Expected first row");
        firstRow.state = "cancelled";
        first.setAdmissionPaused(true);
        const stale = managerForTest();
        first.clearFinished();
        const staleRow = stale.snapshot()[0];
        if (!staleRow) throw new Error("Expected stale row");
        staleRow.phase = "Late cancelled response";
        stale.add([new File(["x"], "next.txt")], "/", 10);
        expect(
            managerForTest()
                .snapshot()
                .map((row) => row.name),
        ).toEqual(["next.txt"]);
    });

    it("keeps current v2 array receipts recoverable while new records are stored separately", () => {
        const row = {
            key: "current-v2",
            initiatedHere: true,
            name: "source.txt",
            size: 8,
            lastModified: 1,
            destination: "/",
            state: "receiving",
            phase: "Receiving",
            current: 4,
            total: 8,
            uploadId: "current-receipt",
        };
        localStorage.setItem("tgdrive.uploads.v2", JSON.stringify([row]));
        const restored = managerForTest();
        restored.add([new File(["x"], "new.txt")], "/", 10);
        const stale = managerForTest();
        expect(
            managerForTest()
                .snapshot()
                .find((item) => item.key === row.key),
        ).toMatchObject({
            uploadId: row.uploadId,
            current: 4,
            state: "awaiting_file",
        });
        restored.snapshot().find((item) => item.key === row.key)!.state =
            "cancelled";
        restored.clearFinished();
        expect(
            managerForTest()
                .snapshot()
                .map((item) => item.name),
        ).toEqual(["new.txt"]);
        expect(localStorage.getItem("tgdrive.uploads.v2")).toBeNull();
        stale.snapshot().find((item) => item.key === row.key)!.phase =
            "Late response";
        stale.addJob("unrelated", "another.txt", "/");
        expect(
            managerForTest()
                .snapshot()
                .some((item) => item.key === row.key),
        ).toBe(false);
    });

    it("bounds persisted dismissal records without rewriting older IDs", () => {
        for (let index = 0; index <= 1000; index++)
            localStorage.setItem(
                "tgdrive.dismissed-jobs.v1:" + index,
                String(index + 1),
            );
        managerForTest().add([new File(["x"], "new.txt")], "/", 10);
        const keys = Array.from({ length: localStorage.length }, (_, index) =>
            localStorage.key(index)!,
        );
        expect(
            keys.filter((key) => key.startsWith("tgdrive.dismissed-jobs.v1:")),
        ).toHaveLength(1000);
        expect(localStorage.getItem("tgdrive.dismissed-jobs.v1:0")).toBeNull();
    });

    it("does not let a stale controller overwrite another tab's dismissals", () => {
        const first = managerForTest();
        first.addJob("completed-job", "finished.jpg", "/");
        const firstRow = first.snapshot()[0];
        if (!firstRow) throw new Error("Expected row");
        firstRow.state = "completed";
        first.addJob("active-job", "active.mov", "/");
        const second = managerForTest();
        expect(
            second.snapshot().some((item) => item.jobId === "completed-job"),
        ).toBe(true);
        first.clearFinished();
        expect(first.snapshot().map((item) => item.jobId)).toEqual([
            "active-job",
        ]);
        // The stale tab writes after the clear, as a normal progress poll would.
        second.addJob("another-job", "another.mov", "/");
        expect(
            second.snapshot().some((item) => item.jobId === "completed-job"),
        ).toBe(false);
        expect(
            localStorage.getItem("tgdrive.dismissed-jobs.v1:completed-job"),
        ).not.toBeNull();
        expect(
            managerForTest()
                .snapshot()
                .some((item) => item.jobId === "completed-job"),
        ).toBe(false);
    });

    it("suppresses stale saved completed rows during construction", () => {
        localStorage.setItem(
            "tgdrive.dismissed-jobs.v1",
            JSON.stringify(["finished-job"]),
        );
        localStorage.setItem(
            "tgdrive.uploads.v2",
            JSON.stringify([
                {
                    key: "saved",
                    name: "finished.jpg",
                    destination: "/",
                    size: 1,
                    state: "completed",
                    current: 1,
                    total: 1,
                    lastModified: 0,
                    jobId: "finished-job",
                    initiatedHere: true,
                },
            ]),
        );
        expect(managerForTest().snapshot()).toEqual([]);
    });
});

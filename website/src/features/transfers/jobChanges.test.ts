import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../shared/api";
import type { Job, JobChanges } from "../../shared/types";
import type { TransferApiPort } from "./transferPorts";
import { createMemoryStorage } from "./transferTestHarness";
import {
    createMemoryDeviceLocks,
    createTestTransferApi,
} from "./transferTestLocks";
import { TransferManager } from "./transfers";

const managers: TransferManager[] = [];
const IDLE_POLL_MS = 30000;

/** Answers in turn and records the cursor of every request. */
function polled(answers: (JobChanges | ApiError)[]) {
    const cursors: string[] = [];
    const jobs = async (_signal?: AbortSignal, since = "") => {
        cursors.push(since);
        const answer = answers.shift() ?? {
            jobs: [],
            revision: since,
            complete: false,
        };
        if (answer instanceof ApiError) throw answer;
        return answer;
    };
    return { jobs, cursors };
}
function managerForTest(
    jobs: TransferApiPort["jobs"],
    overrides: Partial<TransferApiPort> = {},
) {
    const manager = new TransferManager({
        api: createTestTransferApi({ jobs, ...overrides }),
        locks: createMemoryDeviceLocks(),
    });
    managers.push(manager);
    return manager;
}
const job = (id: string, status: string, values: Partial<Job> = {}): Job => ({
    id,
    name: id,
    status,
    phase: status === "running" ? "uploading" : status,
    current: 0,
    total: 4,
    updated_at: 1,
    ...values,
});
const states = (manager: TransferManager) =>
    Object.fromEntries(
        manager.snapshot().map((item) => [item.jobId, item.state]),
    );

beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("localStorage", createMemoryStorage());
    vi.stubGlobal("window", new EventTarget());
});
afterEach(() => {
    for (const manager of managers.splice(0)) manager.setEnabled(false);
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("job changes", () => {
    it("asks for the whole list once and then only for changes", async () => {
        const { jobs, cursors } = polled([
            {
                jobs: [
                    job("failed", "error"),
                    job("running", "running"),
                    job("deleting", "running", { kind: "delete" }),
                    job("deletion-failed", "error", { kind: "delete" }),
                ],
                revision: "a-4.1",
                complete: true,
            },
            {
                jobs: [
                    job("running", "completed", { updated_at: 2 }),
                    job("deleting", "completed", { kind: "delete" }),
                ],
                revision: "a-6.1",
                removed: [],
                complete: false,
            },
        ]);
        const manager = managerForTest(jobs);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(2000);
        expect(cursors).toEqual(["", "a-4.1"]);
        expect(states(manager)).toEqual({
            failed: "error",
            running: "completed",
        });
        // An unchanged deletion is still part of the progress notice.
        expect(
            manager.deletionSnapshot().jobs.map((row) => [row.id, row.status]),
        ).toEqual([
            ["deleting", "completed"],
            ["deletion-failed", "error"],
        ]);
        await vi.advanceTimersByTimeAsync(IDLE_POLL_MS);
        expect(cursors.at(-1)).toBe("a-6.1");
        expect(states(manager)).toEqual({
            failed: "error",
            running: "completed",
        });
    });

    it("takes the whole list of a restarted server and forgets removed jobs", async () => {
        const { jobs, cursors } = polled([
            {
                jobs: [
                    job("old-deletion", "error", { kind: "delete" }),
                    job("kept", "error", { kind: "delete" }),
                ],
                revision: "a-2.1",
                complete: true,
            },
            {
                jobs: [],
                removed: ["old-deletion"],
                revision: "a-3.1",
                complete: false,
            },
            {
                jobs: [job("after-restart", "error", { kind: "delete" })],
                removed: [],
                revision: "b-0.1",
                complete: true,
            },
        ]);
        const manager = managerForTest(jobs);
        const deletions = () =>
            manager.deletionSnapshot().jobs.map((row) => row.id);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(deletions()).toEqual(["old-deletion", "kept"]);
        await vi.advanceTimersByTimeAsync(IDLE_POLL_MS);
        expect(deletions()).toEqual(["kept"]);
        await vi.advanceTimersByTimeAsync(IDLE_POLL_MS);
        expect(deletions()).toEqual(["after-restart"]);
        await vi.advanceTimersByTimeAsync(IDLE_POLL_MS);
        expect(cursors).toEqual(["", "a-2.1", "a-3.1", "b-0.1"]);
    });

    it("starts again after signing out and keeps its place after a lost reply", async () => {
        const { jobs, cursors } = polled([
            { jobs: [], revision: "a-1.1", complete: true },
            new ApiError("Offline"),
            { jobs: [], revision: "a-2.1", complete: false },
        ]);
        const manager = managerForTest(jobs);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(2 * IDLE_POLL_MS);
        expect(cursors).toEqual(["", "a-1.1", "a-1.1"]);
        manager.setEnabled(false);
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(cursors.at(-1)).toBe("");
    });

    it("keeps a separate place for every tab", async () => {
        const first = polled([{ jobs: [], revision: "a-1.1", complete: true }]);
        const second = polled([
            { jobs: [], revision: "a-9.1", complete: true },
        ]);
        managerForTest(first.jobs).setEnabled(true);
        managerForTest(second.jobs).setEnabled(true);
        await vi.advanceTimersByTimeAsync(IDLE_POLL_MS);
        expect(first.cursors).toEqual(["", "a-1.1"]);
        expect(second.cursors).toEqual(["", "a-9.1"]);
    });

    it("applies a result that a pending cancellation held back", async () => {
        const { jobs } = polled([
            {
                jobs: [job("upload", "running")],
                revision: "a-1.1",
                complete: true,
            },
            {
                jobs: [
                    job("upload", "error", { updated_at: 2, error: "Stopped" }),
                ],
                revision: "a-2.1",
                complete: false,
            },
        ]);
        let refuse!: (error: ApiError) => void;
        const manager = managerForTest(jobs, {
            cancelJob: () =>
                new Promise((_resolve, reject) => {
                    refuse = reject;
                }),
        });
        manager.setEnabled(true);
        await vi.advanceTimersByTimeAsync(0);
        const cancelling = manager.cancel(manager.snapshot()[0]!.key);
        await vi.advanceTimersByTimeAsync(1500);
        expect(states(manager)).toEqual({ upload: "cancelling" });
        refuse(new ApiError("Refused", 409));
        await expect(cancelling).rejects.toThrow("Refused");
        // The server does not send this unchanged job a second time.
        await vi.advanceTimersByTimeAsync(5000);
        expect(manager.snapshot()[0]).toMatchObject({
            state: "error",
            error: "Stopped",
        });
    });
});

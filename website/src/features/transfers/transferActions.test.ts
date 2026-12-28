import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Job } from "../../shared/types";
import { createMemoryStorage } from "./transferTestHarness";
import { createTestTransferApi } from "./transferTestLocks";
import type { TransferApiPort } from "./transferPorts";
import { TransferManager } from "./transfers";

const job = (id: string, status: string): Job => ({
    id,
    kind: "upload",
    name: id,
    status,
    phase: status === "running" ? "uploading" : status,
    current: 0,
    total: 10,
    destination: "/",
    folder_upload: {
        id: "folder",
        name: "Photos",
        root_path: "/Photos",
        created_at: 1,
    },
});

function held() {
    let release!: () => void;
    const answer = new Promise<void>((resolve) => {
        release = resolve;
    });
    return { answer, release };
}

/** A manager that already shows these jobs, and never polls again by itself. */
async function managerWith(jobs: Job[], api: Partial<TransferApiPort>) {
    const manager = new TransferManager({
        api: createTestTransferApi({ jobs: async () => ({ jobs }), ...api }),
    });
    manager.setEnabled(true);
    await vi.waitFor(() =>
        expect(manager.snapshot()).toHaveLength(jobs.length),
    );
    return manager;
}
const keyOf = (manager: TransferManager, id: string) =>
    manager.snapshot().find((item) => item.jobId === id)!.key;

beforeEach(() => {
    vi.stubGlobal("localStorage", createMemoryStorage());
    vi.stubGlobal("window", new EventTarget());
});
afterEach(() => {
    vi.unstubAllGlobals();
});

it("sends one retry for repeated clicks and reports the pending state", async () => {
    const { answer, release } = held();
    const retryJob = vi.fn(async (id: string) => {
        await answer;
        return job(id, "running");
    });
    const manager = await managerWith([job("a", "error")], { retryJob });
    const key = keyOf(manager, "a");
    const seen: boolean[] = [];
    const stop = manager.subscribe(() =>
        seen.push(manager.isPending("retry", key)),
    );
    const first = manager.retry(key);
    expect(manager.isPending("retry", key)).toBe(true);
    void manager.retry(key);
    // The folder button covers the same file and joins its request.
    const batch = manager.retryBatch("folder");
    void manager.retryBatch("folder");
    expect(manager.isPending("retryBatch", "folder")).toBe(true);
    await vi.waitFor(() => expect(seen).toContain(true));
    release();
    await Promise.all([first, batch]);
    expect(retryJob).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(seen.at(-1)).toBe(false));
    expect(manager.isPending("retryBatch", "folder")).toBe(false);
    stop();
});

it("sends one cancellation however many buttons ask for it", async () => {
    const { answer, release } = held();
    const cancelJob = vi.fn(async (id: string) => {
        await answer;
        return { data: job(id, "cancelled") };
    });
    const cancelTransfers = vi.fn(async (ids: string[]) => {
        await answer;
        return {
            results: ids.map((id) => ({
                id,
                status: 200,
                job: job(id, "cancelled"),
            })),
        };
    });
    const manager = await managerWith(
        [job("a", "running"), job("b", "running"), job("c", "running")],
        { cancelJob, cancelTransfers },
    );
    const a = keyOf(manager, "a");
    const actions = [
        manager.cancel(a),
        manager.cancel(a),
        manager.cancelBatch("folder"),
        manager.cancelBatch("folder"),
        manager.cancelAll(),
        manager.cancelAll(),
        manager.cancel(keyOf(manager, "b")),
    ];
    expect(manager.isPending("cancel", a)).toBe(true);
    expect(manager.isPending("cancel", keyOf(manager, "b"))).toBe(true);
    expect(manager.isPending("cancelBatch", "folder")).toBe(true);
    expect(manager.isPending("cancelAll")).toBe(true);
    release();
    await Promise.all(actions);
    const sent = [
        ...cancelJob.mock.calls.map(([id]) => id),
        ...cancelTransfers.mock.calls.flatMap(([ids]) => ids),
    ];
    expect(sent.sort()).toEqual(["a", "b", "c"]);
    expect(manager.isPending("cancel", a)).toBe(false);
});

it("allows another try after a refused action", async () => {
    const retryJob = vi
        .fn(async (id: string) => job(id, "running"))
        .mockRejectedValueOnce(new Error("Could not reach the server."));
    const manager = await managerWith([job("a", "error")], { retryJob });
    const key = keyOf(manager, "a");
    await expect(manager.retry(key)).rejects.toThrow("Could not reach");
    expect(manager.isPending("retry", key)).toBe(false);
    await manager.retry(key);
    expect(retryJob).toHaveBeenCalledTimes(2);
});

it("sends only the new files of a second Cancel All", async () => {
    const { answer, release } = held();
    const sent: string[] = [];
    const manager = await managerWith(
        [job("a", "running"), job("b", "running")],
        {
            cancelTransfers: async (ids: string[]) => {
                sent.push(...ids);
                await answer;
                return {
                    results: ids.map((id) => ({
                        id,
                        status: 200,
                        job: job(id, "cancelled"),
                    })),
                };
            },
        },
    );
    const first = manager.cancelAll([keyOf(manager, "a")]);
    const second = manager.cancelAll(
        ["a", "b"].map((id) => keyOf(manager, id)),
    );
    release();
    await Promise.all([first, second]);
    expect(sent.sort()).toEqual(["a", "b"]);
    expect(manager.isPending("cancelAll")).toBe(false);
});

it("shows progress less often while thousands of files are listed", async () => {
    let report: ((bytes: number) => void) | undefined;
    const waiting = new Promise<never>(() => {});
    const manager = new TransferManager({
        api: createTestTransferApi({
            jobs: async () => ({
                jobs: Array.from({ length: 4000 }, (_, index) =>
                    job("job-" + index, "running"),
                ),
            }),
            createUpload: async () => ({
                id: "upload",
                offset: 0,
                total_size: 8,
                chunk_size: 8,
                checksums: [],
            }),
            uploadHead: async () => ({ offset: 0, length: 8 }),
        }),
        sendChunk: (_url, _options, progress) => {
            report = progress;
            return waiting;
        },
    });
    manager.setEnabled(true);
    await vi.waitFor(
        () => expect(manager.snapshot()).toHaveLength(4000),
        10_000,
    );
    manager.add([new File(["abcdefgh"], "sending.txt")], "/", 10);
    await vi.waitFor(() => expect(report).toBeDefined());
    vi.useFakeTimers();
    const listener = vi.fn();
    manager.subscribe(listener);
    report!(3);
    vi.advanceTimersByTime(300);
    report!(5);
    expect(listener).not.toHaveBeenCalled();
    vi.advanceTimersByTime(200);
    expect(listener).toHaveBeenCalledOnce();
    manager.setEnabled(false);
    vi.useRealTimers();
});

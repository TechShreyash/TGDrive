import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { UploadSnapshot } from "../../shared/types";
import { LargeRecoveryStorage, type RowDatabase } from "./largeRecoveryStorage";
import { RECOVERY_PREFIX, type RecoveryStoragePort } from "./transferPorts";
import {
    createMemoryDeviceLocks,
    createTestTransferApi,
    type MemoryDeviceLocks,
} from "./transferTestLocks";
import { TransferManager } from "./transfers";
import type { UploadChunkTransport } from "./uploadTransport";

class MemoryRows implements RowDatabase {
    rows = new Map<string, string>();
    writes = 0;
    broken = false;
    /** Holds the next write until the test lets it finish. */
    hold: Promise<void> = Promise.resolve();

    private check() {
        if (this.broken) throw new DOMException("Full", "QuotaExceededError");
    }
    async load(): Promise<[string, string][]> {
        this.check();
        return [...this.rows];
    }
    async read(key: string) {
        this.check();
        return this.rows.get(key);
    }
    async write(changes: Map<string, string | null>) {
        await this.hold;
        this.check();
        this.writes++;
        for (const [key, value] of changes)
            if (value === null) this.rows.delete(key);
            else this.rows.set(key, value);
    }
}

function localRows(limit = Infinity): RecoveryStoragePort {
    const values = new Map<string, string>();
    return {
        get length() {
            return values.size;
        },
        key: (index) => [...values.keys()][index] ?? null,
        getItem: (key) => values.get(key) ?? null,
        setItem: (key, value) => {
            if (!values.has(key) && values.size >= limit)
                throw new DOMException("Full", "QuotaExceededError");
            values.set(key, value);
        },
        removeItem: (key) => void values.delete(key),
    };
}

const row = (name: string) => RECOVERY_PREFIX + name;
let database: MemoryRows;
let local: RecoveryStoragePort;
let locks: MemoryDeviceLocks;
const managers: TransferManager[] = [];
const storage = (keys = 2, rows: RowDatabase = database) =>
    new LargeRecoveryStorage(local, rows, RECOVERY_PREFIX, keys);

beforeEach(() => {
    database = new MemoryRows();
    local = localRows();
    locks = createMemoryDeviceLocks();
    vi.stubGlobal("window", new EventTarget());
});
afterEach(() => {
    for (const item of managers.splice(0)) item.setEnabled(false);
    vi.unstubAllGlobals();
});

describe("saved rows beyond localStorage", () => {
    it("uses the database only for the rows that do not fit", async () => {
        const first = storage();
        for (const name of ["a", "b", "c", "d"]) first.setItem(row(name), name);
        first.setItem("tgdrive.dismissed-jobs.v1:job", "1");
        first.setItem(row("a"), "a2");
        first.removeItem(row("d"));
        expect(first.getItem(row("c"))).toBe("c");
        expect(first.getItem(row("d"))).toBeNull();
        await first.saved();
        expect([...database.rows]).toEqual([[row("c"), "c"]]);
        expect(database.writes).toBe(1);
        expect(local.length).toBe(3);

        const next = storage();
        const keys = () =>
            Array.from({ length: next.length }, (_, index) => next.key(index));
        expect(keys()).not.toContain(row("c"));
        await next.load(() => {});
        expect(keys()).toContain(row("c"));
        expect(next.key(next.length)).toBeNull();
        expect(next.getItem(row("c"))).toBe("c");
        expect(next.getItem(row("a"))).toBe("a2");
    });

    it("tells other tabs what changed and gives a new lock holder the last value", async () => {
        const first = storage(0);
        const second = storage(0);
        const heard: unknown[] = [];
        await second.load((changes) => heard.push(...changes));
        first.setItem(row("a"), "1");
        await vi.waitFor(() => expect(heard).toEqual([[row("a"), "1"]]));
        expect(second.getItem(row("a"))).toBe("1");
        // Without waiting for the message.
        database.rows.set(row("a"), "2");
        await second.refresh(row("a"));
        expect(second.getItem(row("a"))).toBe("2");
        database.rows.delete(row("a"));
        await second.refresh(row("a"));
        expect(second.getItem(row("a"))).toBeNull();
    });

    it("keeps its own change when an older value arrives late", async () => {
        const first = storage(0);
        let release!: () => void;
        database.rows.set(row("a"), "old");
        await first.load(() => {});
        const reading = first.refresh(row("a"));
        first.setItem(row("a"), "new");
        database.hold = new Promise((resolve) => {
            release = resolve;
        });
        await reading;
        expect(first.getItem(row("a"))).toBe("new");
        release();
        await first.saved();
        expect(database.rows.get(row("a"))).toBe("new");
    });

    it("reports rows that could not be saved and saves them with the next change", async () => {
        const first = storage(0);
        await first.load(() => {});
        database.broken = true;
        first.setItem(row("a"), "1");
        await first.saved();
        expect(() => first.setItem(row("b"), "1")).toThrow("Full");
        await first.saved();
        database.broken = false;
        expect(() => first.setItem(row("b"), "2")).toThrow("Full");
        await first.saved();
        first.setItem(row("c"), "3");
        await first.saved();
        expect([...database.rows].sort()).toEqual([
            [row("a"), "1"],
            [row("b"), "2"],
            [row("c"), "3"],
        ]);
    });

    it("fills localStorage when the browser has no working database", async () => {
        local = localRows(3);
        database.broken = true;
        const first = storage(1);
        for (const name of ["a", "b"]) first.setItem(row(name), name);
        await first.load(() => {});
        expect(local.getItem(row("b"))).toBe("b");
        first.setItem(row("c"), "c");
        expect(local.length).toBe(3);
        expect(() => first.setItem(row("d"), "d")).toThrow("Full");
        first.removeItem(row("b"));
        expect(first.getItem(row("b"))).toBeNull();
    });
});

describe("transfers beyond localStorage", () => {
    const receipt = (id: string): UploadSnapshot => ({
        id,
        offset: 0,
        total_size: 4,
        chunk_size: 4,
        checksums: [],
    });
    const holdChunk: UploadChunkTransport = (_url, options) =>
        new Promise((_resolve, reject) =>
            options.signal.addEventListener("abort", () =>
                reject(new DOMException("Paused", "AbortError")),
            ),
        );
    function manager(jobs: { id: string }[] = []) {
        let created = 0;
        const cancelUpload = vi.fn(async () => ({ state: "cancelled" }));
        const result = new TransferManager({
            sendChunk: holdChunk,
            storage: storage(1),
            locks,
            api: createTestTransferApi({
                jobs: async () => ({
                    jobs: jobs.map((job) => ({
                        ...job,
                        status: "running",
                        phase: "uploading",
                        current: 1,
                        total: 4,
                        updated_at: 1,
                    })),
                }),
                createUpload: async () => receipt("receipt-" + ++created),
                cancelUpload,
            }),
        });
        managers.push(result);
        return { result, cancelUpload };
    }
    const files = (count: number) =>
        Array.from(
            { length: count },
            (_, index) => new File(["data"], index + ".bin"),
        );

    it("restores every upload, also one that the job list shows already", async () => {
        const { result: before } = manager();
        before.add(files(5), "/", 10);
        before.setEnabled(true);
        await vi.waitFor(() =>
            expect(
                [...database.rows.values()].some((value) =>
                    value.includes("receipt-"),
                ),
            ).toBe(true),
        );
        before.setEnabled(false);
        locks.closeTabs();
        const stored = [...database.rows.values()].map((value) =>
            JSON.parse(value),
        );
        const uploadId = stored.find((value) => value.uploadId)!.uploadId;
        await new Promise((resolve) => setTimeout(resolve));

        const { result: after } = manager([{ id: uploadId }]);
        expect(after.snapshot()).toHaveLength(1);
        after.setEnabled(true);
        await vi.waitFor(() => expect(after.snapshot()).toHaveLength(5));
        expect(new Set(after.snapshot().map((item) => item.name)).size).toBe(5);
        after.refreshJobs();
        await vi.waitFor(() =>
            expect(
                after.snapshot().find((item) => item.uploadId === uploadId),
            ).toMatchObject({ jobId: uploadId, state: "uploading" }),
        );
        expect(after.snapshot()).toHaveLength(5);
        expect(after.recoveryWarning).toBe("");
    });

    it("cancels an upload that another tab sends", async () => {
        const { result: owner } = manager();
        owner.add(files(3), "/", 10);
        owner.setEnabled(true);
        await vi.waitFor(() =>
            expect(owner.snapshot().every((item) => item.uploadId)).toBe(true),
        );
        const { result: other, cancelUpload } = manager();
        other.setEnabled(true);
        await vi.waitFor(() =>
            expect(
                other.snapshot().filter((item) => item.sentElsewhere),
            ).toHaveLength(3),
        );
        const last = other.snapshot().at(-1)!;
        expect(database.rows.has(row(last.key))).toBe(true);
        await other.cancel(last.key);
        expect(cancelUpload).toHaveBeenCalledWith(last.uploadId);
        await vi.waitFor(() =>
            expect(
                owner.snapshot().find((item) => item.key === last.key),
            ).toMatchObject({ state: "cancelled", file: undefined }),
        );
        expect(
            owner.snapshot().filter((item) => item.state === "receiving"),
        ).toHaveLength(2);
    });
});

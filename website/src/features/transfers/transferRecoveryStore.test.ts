import { describe, expect, it } from "vitest";
import { TransferRecoveryStore } from "./transferRecoveryStore";
import { createMemoryStorage } from "./transferTestHarness";
import type { Transfer } from "./transfers";

function makeItem(overrides: Partial<Transfer> = {}): Transfer {
    return {
        key: "k1",
        name: "photo.jpg",
        size: 1024,
        lastModified: 1,
        destination: "/",
        state: "queued",
        phase: "Waiting",
        current: 0,
        total: 1024,
        initiatedHere: true,
        ...overrides,
    };
}

describe("TransferRecoveryStore", () => {
    it("persists and restores initiated transfers via RecoveryStoragePort", () => {
        const storage = createMemoryStorage();
        const store = new TransferRecoveryStore(storage);
        const items = [
            makeItem({
                key: "a",
                name: "a.bin",
                uploadId: "u1",
                scheduleGroupId: "selection-1",
            }),
        ];

        store.persist(items);

        const reloaded = new TransferRecoveryStore(storage);
        const restored = reloaded.restore();
        expect(restored).toHaveLength(1);
        expect(restored[0]).toMatchObject({
            key: "a",
            name: "a.bin",
            uploadId: "u1",
            scheduleGroupId: "selection-1",
            state: "awaiting_file",
            phase: "Choose the original file to resume",
        });
        expect(reloaded.warning).toBe("");
    });

    it("ignores non-initiated records and surfaces warning on malformed JSON", () => {
        const storage = createMemoryStorage();
        storage.setItem("tgdrive.uploads.v2:bad", "{not-valid-json");
        storage.setItem(
            "tgdrive.uploads.v2:remote",
            JSON.stringify(makeItem({ key: "remote", initiatedHere: false })),
        );

        const store = new TransferRecoveryStore(storage);
        const restored = store.restore();
        expect(restored).toEqual([]);
        expect(store.warning).toMatch(/could not be loaded/i);
    });

    it("reconciles cross-tab cancellation events via handleStorageEvent", () => {
        const storage = createMemoryStorage();
        const store = new TransferRecoveryStore(storage);
        const controller = new AbortController();
        const item = makeItem({
            key: "c1",
            state: "receiving",
            controller,
        });

        const result = store.handleStorageEvent(
            {
                key: "tgdrive.uploads.v2:c1",
                newValue: JSON.stringify(
                    makeItem({ key: "c1", state: "cancelled" }),
                ),
            } as StorageEvent,
            [item],
        );

        expect(result.changed).toBe(true);
        expect(controller.signal.aborted).toBe(true);
        expect(item.state).toBe("cancelled");
        expect(store.historyStorageDirty).toBe(true);
    });

    it("filters dismissed completed jobs while retaining unfinished ones", () => {
        const storage = createMemoryStorage();
        const store = new TransferRecoveryStore(storage);
        const done = makeItem({
            key: "d1",
            jobId: "j-done",
            batchId: "b-done",
            state: "completed",
        });
        const active = makeItem({
            key: "a1",
            jobId: "j-active",
            batchId: "b-active",
            state: "uploading",
        });

        store.dismiss("j-done");
        store.dismiss("j-active");

        const merged = store.mergeDismissed([done, active], false);
        expect(merged.map((row) => row.key)).toEqual(["a1"]);
    });
});

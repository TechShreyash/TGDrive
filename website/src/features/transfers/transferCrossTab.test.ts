import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { UploadSnapshot } from "../../shared/types";
import type { DeviceLockPort, TransferApiPort } from "./transferPorts";
import { TransferManager } from "./transfers";
import {
    createMemoryDeviceLocks,
    createTestTransferApi,
} from "./transferTestLocks";
import type { UploadChunkTransport } from "./uploadTransport";

const managers: TransferManager[] = [];
let sharedLocks: DeviceLockPort;

function manager(
    send: UploadChunkTransport | undefined,
    api: TransferApiPort,
    locks: DeviceLockPort = sharedLocks,
) {
    const result = new TransferManager({ sendChunk: send, api, locks });
    managers.push(result);
    return result;
}
function deferred<T>() {
    let resolve!: (value: T) => void;
    const promise = new Promise<T>((done) => {
        resolve = done;
    });
    return { promise, resolve };
}
const snapshot = (): UploadSnapshot => ({
    id: "receipt",
    offset: 0,
    total_size: 4,
    chunk_size: 4,
    checksums: [],
});
const received = () =>
    new Response(null, { status: 204, headers: { "Upload-Offset": "4" } });
const holdChunk: UploadChunkTransport = (_url, options) =>
    new Promise((_resolve, reject) => {
        options.signal.addEventListener(
            "abort",
            () => reject(new DOMException("Paused", "AbortError")),
            { once: true },
        );
    });

beforeEach(() => {
    sharedLocks = createMemoryDeviceLocks();
    vi.stubGlobal("window", new EventTarget());
    const values = new Map<string, string>();
    const changed = (key: string, newValue: string | null) => {
        window.dispatchEvent(
            Object.assign(new Event("storage"), { key, newValue }),
        );
    };
    vi.stubGlobal("localStorage", {
        get length() {
            return values.size;
        },
        key: (index: number) => [...values.keys()][index] ?? null,
        getItem: (key: string) => values.get(key) ?? null,
        setItem: (key: string, value: string) => {
            values.set(key, value);
            changed(key, value);
        },
        removeItem: (key: string) => {
            values.delete(key);
            changed(key, null);
        },
    });
});
afterEach(() => {
    for (const item of managers.splice(0)) item.setEnabled(false);
    vi.unstubAllGlobals();
});

function backend(created: ReturnType<typeof deferred<UploadSnapshot>>) {
    const createUpload = vi.fn(() => created.promise);
    const cancelUpload = vi.fn(async () => ({ state: "cancelled" }));
    const api = createTestTransferApi({
        jobs: async () => ({ jobs: [] }),
        createUpload,
        uploadHead: async () => ({ offset: 0, length: 4 }),
        upload: async () => snapshot(),
        completeUpload: async () => ({
            id: "receipt",
            job: {
                id: "receipt",
                status: "queued",
                phase: "queued",
                current: 0,
                total: 4,
            },
        }),
        cancelUpload,
    });
    return { api, createUpload, cancelUpload };
}

describe("device receipt ownership across tabs", () => {
    it("refreshes a stale resume after the owner stops without creating a second receipt", async () => {
        const created = deferred<UploadSnapshot>();
        const { api, createUpload } = backend(created);
        const sending = vi.fn(holdChunk);
        const owner = manager(sending, api);
        const file = new File(["data"], "source.bin");
        owner.add([file], "/", 10);
        const key = owner.snapshot()[0]?.key ?? "";
        const stale = manager(async () => received(), api);
        expect(stale.snapshot()[0]?.uploadId).toBeUndefined();
        owner.setEnabled(true);
        stale.setEnabled(true);
        await vi.waitFor(() => expect(createUpload).toHaveBeenCalledOnce());
        created.resolve(snapshot());
        await vi.waitFor(() => expect(sending).toHaveBeenCalledOnce());
        await stale.resume(key, file);
        expect(owner.snapshot()[0]).toMatchObject({
            state: "receiving",
            uploadId: "receipt",
            file,
        });
        expect(owner.snapshot()[0]?.controller?.signal.aborted).toBe(false);
        expect(stale.snapshot()[0]?.file).toBe(file);
        owner.setEnabled(false);
        await vi.waitFor(() =>
            expect(stale.snapshot()[0]?.jobId).toBe("receipt"),
        );
        expect(createUpload).toHaveBeenCalledOnce();
    });

    it("cancels the latest receipt from a stale tab and stops the active owner", async () => {
        const created = deferred<UploadSnapshot>();
        const { api, cancelUpload } = backend(created);
        const sending = vi.fn(holdChunk);
        const owner = manager(sending, api);
        owner.add([new File(["data"], "source.bin")], "/", 10);
        const key = owner.snapshot()[0]?.key ?? "";
        const stale = manager(undefined, api);
        owner.setEnabled(true);
        stale.setEnabled(true);
        created.resolve(snapshot());
        await vi.waitFor(() => expect(sending).toHaveBeenCalledOnce());
        await stale.cancel(key);
        expect(cancelUpload).toHaveBeenCalledWith("receipt");
        expect(stale.snapshot()[0]).toMatchObject({
            state: "cancelled",
            uploadId: "receipt",
        });
        expect(owner.snapshot()[0]).toMatchObject({
            state: "cancelled",
            uploadId: "receipt",
            file: undefined,
        });
    });

    it("rejects unsupported coordination before creating a device receipt", async () => {
        const createUpload = vi.fn(async () => snapshot());
        const api = createTestTransferApi({ createUpload });
        const unavailableLocks: DeviceLockPort = {
            available: () => false,
            run: async () => {
                throw new Error(
                    "Device uploads require a browser with Web Locks over HTTPS or localhost. Update your browser and reopen TGDrive securely.",
                );
            },
        };
        const current = manager(undefined, api, unavailableLocks);
        current.add([new File(["data"], "source.bin")], "/", 10);
        current.setEnabled(true);
        await vi.waitFor(() =>
            expect(current.snapshot()[0]?.state).toBe("error"),
        );
        expect(current.snapshot()[0]?.error).toContain("Web Locks");
        expect(current.snapshot()[0]?.file).toBeDefined();
        expect(createUpload).not.toHaveBeenCalled();
    });

    it("does not discard an in-memory source when its saved record becomes unreadable", async () => {
        const current = manager(undefined, createTestTransferApi());
        const file = new File(["data"], "source.bin");
        current.add([file], "/", 10);
        const item = current.snapshot()[0];
        if (!item) throw new Error("Expected item");
        Object.assign(item, { state: "error", uploadId: "receipt" });
        current.clearFinished();
        localStorage.setItem("tgdrive.uploads.v2:" + item.key, "{broken");
        await expect(current.resume(item.key, file)).rejects.toThrow(
            "unreadable",
        );
        expect(current.snapshot()[0]).toMatchObject({
            uploadId: "receipt",
            file,
        });
    });
});

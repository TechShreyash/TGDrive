import type { DeviceLockPort, TransferApiPort } from "./transferPorts";
import { TransferManager } from "./transfers";
import {
    createMemoryDeviceLocks,
    createTransferApiFromHandler,
    type MockHttpHandler,
} from "./transferTestLocks";
import type { UploadChunkTransport } from "./uploadTransport";

export interface TransferTestHarness {
    fetch: MockHttpHandler;
    locks: DeviceLockPort;
    readonly api: TransferApiPort;
    manager: (sendChunk?: UploadChunkTransport) => TransferManager;
    reset: () => void;
}

const defaultFetch: MockHttpHandler = async () => Response.json({ jobs: [] });

/** In-memory localStorage stub whose methods can be spied on or invoked unbound. */
export function createMemoryStorage() {
    const data = new Map<string, string>();
    return {
        get length() {
            return data.size;
        },
        key: (index: number) => [...data.keys()][index] ?? null,
        removeItem: (key: string) => data.delete(key),
        getItem: (key: string) => data.get(key) || null,
        setItem: (key: string, value: string) => data.set(key, value),
    };
}

/** Shared TransferManager test harness wired to mutable HTTP and lock doubles. */
export function createTransferTestHarness(): TransferTestHarness {
    const harness: TransferTestHarness = {
        fetch: defaultFetch,
        locks: createMemoryDeviceLocks(),
        api: createTransferApiFromHandler((url, options) =>
            harness.fetch(url, options),
        ),
        manager: (sendChunk) =>
            new TransferManager({
                sendChunk:
                    sendChunk ??
                    (async (url, options) => harness.fetch(url, options)),
                api: harness.api,
                locks: harness.locks,
            }),
        reset: () => {
            harness.fetch = defaultFetch;
            harness.locks = createMemoryDeviceLocks();
        },
    };
    return harness;
}

export function folderBatch(name: string, rootPath = "/" + name) {
    return {
        name,
        folderUpload: {
            id: crypto.randomUUID(),
            name,
            root_path: rootPath,
            created_at: Date.now() / 1000,
        },
    };
}

export function at<T>(items: readonly T[], index: number): T {
    const value = items[index];
    if (value === undefined) {
        throw new Error(
            `Expected item at index ${index} (length ${items.length})`,
        );
    }
    return value;
}

export async function hash(data: string) {
    return [
        ...new Uint8Array(
            await crypto.subtle.digest(
                "SHA-256",
                new TextEncoder().encode(data),
            ),
        ),
    ]
        .map((byte) => byte.toString(16).padStart(2, "0"))
        .join("");
}

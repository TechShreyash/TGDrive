import { createTransferApiClient } from "../../shared/api";
import type { DeviceLockPort, TransferApiPort } from "./transferPorts";

export interface MemoryDeviceLocks extends DeviceLockPort {
    /** Ends every tab that is open now, like closing its window. */
    closeTabs(): void;
}

/** Serializes mocked browser owners and aborts queued lock requests. */
export function createMemoryDeviceLocks(): MemoryDeviceLocks {
    const tabs = new Map<string, { closed: Promise<void>; close(): void }>();
    const tails = new Map<string, Promise<void>>();
    const request = <T>(
        name: string,
        options: LockOptions,
        work: () => Promise<T>,
    ): Promise<T> => {
        const previous = tails.get(name) || Promise.resolve();
        let release!: () => void;
        const held = new Promise<void>((resolve) => {
            release = resolve;
        });
        tails.set(
            name,
            previous.then(() => held),
        );
        return new Promise<T>((resolve, reject) => {
            let aborted = false;
            const abort = () => {
                aborted = true;
                release();
                reject(new DOMException("Upload paused", "AbortError"));
            };
            if (options.signal?.aborted) {
                abort();
                return;
            }
            options.signal?.addEventListener("abort", abort, { once: true });
            void previous.then(async () => {
                options.signal?.removeEventListener("abort", abort);
                if (aborted) return;
                try {
                    resolve(await work());
                } catch (error) {
                    reject(error);
                } finally {
                    release();
                }
            });
        });
    };
    return {
        available: () => true,
        run: (key, work, signal) =>
            request("tgdrive.device-upload:" + key, { signal }, work),
        holdTab: (id) => {
            let close!: () => void;
            const closed = new Promise<void>((resolve) => {
                close = resolve;
            });
            tabs.set(id, { closed, close });
        },
        watchTab: async (id) => tabs.get(id),
        closeTabs: () => {
            for (const tab of tabs.values()) tab.close();
            tabs.clear();
        },
    };
}

function unexpected(method: string) {
    return () => {
        throw new Error(`Unexpected TransferApiPort call: ${method}`);
    };
}

/** Explicit TransferApiPort double for unit tests without monkey-patching global fetch. */
export function createTestTransferApi(
    overrides: Partial<TransferApiPort> = {},
): TransferApiPort {
    return {
        jobs: overrides.jobs ?? (async () => ({ jobs: [] })),
        job: overrides.job ?? unexpected("job"),
        live: overrides.live ?? (async () => ({ status: "ok" })),
        clearTransferHistory:
            overrides.clearTransferHistory ?? (async () => ({ cleared: 0 })),
        cancelJob: overrides.cancelJob ?? unexpected("cancelJob"),
        cancelTransfers:
            overrides.cancelTransfers ?? unexpected("cancelTransfers"),
        retryJob: overrides.retryJob ?? unexpected("retryJob"),
        reviewBotIntake:
            overrides.reviewBotIntake ?? unexpected("reviewBotIntake"),
        createUpload: overrides.createUpload ?? unexpected("createUpload"),
        uploadHead: overrides.uploadHead ?? unexpected("uploadHead"),
        upload: overrides.upload ?? unexpected("upload"),
        cancelUpload: overrides.cancelUpload ?? unexpected("cancelUpload"),
        completeUpload:
            overrides.completeUpload ?? unexpected("completeUpload"),
        remote: overrides.remote ?? unexpected("remote"),
        importLinks: overrides.importLinks ?? unexpected("importLinks"),
        torrent: overrides.torrent ?? unexpected("torrent"),
        chooseTorrentFiles:
            overrides.chooseTorrentFiles ?? unexpected("chooseTorrentFiles"),
        remoteRequest: overrides.remoteRequest ?? unexpected("remoteRequest"),
        cancelRemoteRequest:
            overrides.cancelRemoteRequest ?? unexpected("cancelRemoteRequest"),
    };
}

export type MockHttpHandler = (
    url: string,
    options?: RequestInit,
) => Promise<Response> | Response;

/** Reuses the real TransferApiClient parsing/timeout/error logic against an injected handler. */
export function createTransferApiFromHandler(
    handler: MockHttpHandler,
): TransferApiPort {
    return createTransferApiClient(async (url, options) =>
        handler(url, options),
    );
}

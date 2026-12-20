import { vi } from "vitest";
import { ApiError } from "../../shared/api";
import type { Job, UploadSnapshot } from "../../shared/types";
import type { DeviceLockPort, TransferApiPort } from "./transferPorts";

/** Serializes mocked browser owners and aborts queued lock requests. */
export function createMemoryDeviceLocks(): DeviceLockPort {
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
    };
}

export function stubDeviceLocks() {
    const locks = createMemoryDeviceLocks();
    vi.stubGlobal("navigator", {
        locks: {
            request: (
                name: string,
                options: LockOptions,
                work: (lock: Lock) => unknown,
            ) =>
                locks.run(
                    name.replace(/^tgdrive\.device-upload:/, ""),
                    () => Promise.resolve(work({ name, mode: "exclusive" })),
                    options.signal,
                ),
        },
    });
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
        clearTransferHistory:
            overrides.clearTransferHistory ?? (async () => ({ cleared: 0 })),
        cancelJob: overrides.cancelJob ?? unexpected("cancelJob"),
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

/** Adapts an in-memory HTTP handler to TransferApiPort without patching global fetch. */
export function createTransferApiFromHandler(
    handler: MockHttpHandler,
): TransferApiPort {
    const callJson = async <T>(
        url: string,
        body?: unknown,
        options: RequestInit = {},
    ): Promise<T> => {
        const headers = new Headers(options.headers);
        headers.set("Accept", "application/json");
        if (body !== undefined) headers.set("Content-Type", "application/json");
        let response: Response;
        try {
            response = await handler(url, {
                credentials: "same-origin",
                ...options,
                headers,
                method: options.method ?? (body === undefined ? "GET" : "POST"),
                body: body === undefined ? options.body : JSON.stringify(body),
            });
        } catch (error) {
            if (error instanceof DOMException && error.name === "AbortError")
                throw error;
            if (error instanceof DOMException && error.name === "TimeoutError")
                throw new ApiError(
                    "TGDrive took too long to respond. Try again.",
                    408,
                    "REQUEST_TIMEOUT",
                );
            throw new ApiError(
                "Could not reach TGDrive. Check your connection and try again.",
            );
        }
        const text = await response.text();
        const data: Record<string, unknown> = text ? JSON.parse(text) : {};
        if (
            !response.ok ||
            (typeof data.status === "string" &&
                data.status !== "ok" &&
                data.status !== "cancelled" &&
                !("phase" in data))
        ) {
            const detail =
                typeof data.detail === "string"
                    ? data.detail
                    : typeof data.error === "string"
                      ? data.error
                      : typeof data.status === "string"
                        ? data.status
                        : "The request could not be completed.";
            throw new ApiError(
                detail,
                response.status,
                typeof data.code === "string" ? data.code : detail,
                Math.max(0, Number(response.headers.get("Retry-After")) || 0),
            );
        }
        return data as T;
    };
    return {
        jobs: (signal) =>
            callJson<{ jobs: Job[] }>("/api/v1/jobs", undefined, {
                cache: "no-store",
                signal,
            }),
        clearTransferHistory: (excludeFolders = []) =>
            callJson<{ cleared: number }>(
                "/api/v1/transfers/history",
                { exclude_folders: excludeFolders },
                { method: "DELETE" },
            ),
        cancelJob: async (id) => ({
            data: await callJson<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/cancel",
                {},
            ),
        }),
        retryJob: (id, password, newPassword) =>
            callJson<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/retry",
                password === undefined && newPassword === undefined
                    ? {}
                    : { password, new_password: newPassword },
            ),
        reviewBotIntake: (id) =>
            callJson<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/review-bot-intake",
                {},
            ),
        createUpload: (name, parent_id, total_size, folderUpload) =>
            callJson<UploadSnapshot>("/api/v1/uploads", {
                name,
                parent_id,
                total_size,
                ...(folderUpload ? { folder_upload: folderUpload } : {}),
            }),
        uploadHead: async (id, signal) => {
            let head: Response;
            try {
                head = await handler(
                    "/api/v1/uploads/" + encodeURIComponent(id),
                    {
                        method: "HEAD",
                        credentials: "same-origin",
                        signal: signal
                            ? AbortSignal.any([
                                  signal,
                                  AbortSignal.timeout(60000),
                              ])
                            : AbortSignal.timeout(60000),
                    },
                );
            } catch (error) {
                if (
                    error instanceof DOMException &&
                    error.name === "TimeoutError"
                )
                    throw new ApiError(
                        "TGDrive did not confirm the upload position in time. Try Again.",
                        408,
                        "REQUEST_TIMEOUT",
                    );
                if (error instanceof TypeError)
                    throw new ApiError(error.message);
                throw error;
            }
            if (!head.ok) {
                if (
                    head.status === 410 &&
                    head.headers.get("Upload-Error") === "UPLOAD_INTERRUPTED"
                )
                    throw new ApiError(
                        "TGDrive stopped before this transfer finished. Start a new upload.",
                        head.status,
                        "UPLOAD_INTERRUPTED",
                    );
                throw new ApiError(
                    head.status === 404 || head.status === 410
                        ? "This upload is no longer available. Start a new upload."
                        : "Could not check the upload position. Try Again.",
                    head.status,
                    "",
                    Math.max(0, Number(head.headers.get("Retry-After")) || 0),
                );
            }
            const offsetHeader = head.headers.get("Upload-Offset");
            const lengthHeader = head.headers.get("Upload-Length");
            return {
                offset:
                    offsetHeader === null || offsetHeader === ""
                        ? NaN
                        : Number(offsetHeader),
                length:
                    lengthHeader === null || lengthHeader === ""
                        ? NaN
                        : Number(lengthHeader),
            };
        },
        upload: (id) =>
            callJson<UploadSnapshot>(
                "/api/v1/uploads/" + encodeURIComponent(id),
            ),
        cancelUpload: (id) =>
            callJson(
                "/api/v1/uploads/" + encodeURIComponent(id) + "/cancel",
                {},
            ),
        completeUpload: (id) =>
            callJson<{ id: string; job: Job }>(
                "/api/v1/uploads/" + encodeURIComponent(id) + "/complete",
                {},
            ),
        remote: (url, path, singleThreaded, client_request_id) =>
            callJson<{ id: string; data?: Job }>("/api/v1/transfers/url", {
                url,
                path,
                singleThreaded,
                client_request_id,
            }),
        torrent: (url, path, client_request_id) =>
            callJson<{ id: string; data?: Job }>("/api/v1/transfers/torrent", {
                url,
                path,
                client_request_id,
                select_files: true,
            }),
        chooseTorrentFiles: (id, files) =>
            callJson<Job>(
                "/api/v1/jobs/" + encodeURIComponent(id) + "/torrent-files",
                { files },
            ),
        remoteRequest: (client_request_id) =>
            callJson<{ id: string; data: Job }>(
                "/api/v1/transfers/requests/lookup",
                { client_request_id },
            ),
        cancelRemoteRequest: (client_request_id) =>
            callJson<{ id: string; data: Job }>("/api/v1/transfers/cancel", {
                client_request_id,
            }),
    };
}

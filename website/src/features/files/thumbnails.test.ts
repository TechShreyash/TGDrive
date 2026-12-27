import { afterEach, describe, expect, it, vi } from "vitest";
import {
    fetchThumbnail,
    thumbnailCandidate,
    thumbnailUrl,
    viewportPriority,
    MAX_THUMBNAIL_BYTES,
    THUMBNAIL_CONCURRENCY,
    THUMBNAIL_MAX_RETRIES,
} from "./thumbnails";
const item = {
    id: "id",
    name: "Photo.JPG",
    type: "file" as const,
    path: "/folder",
    size: 1024,
};
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});
describe("bounded provider thumbnails", () => {
    it("requests only likely thumbnail formats, never the original endpoint", () => {
        expect(thumbnailCandidate(item)).toBe(true);
        expect(thumbnailCandidate({ ...item, name: "Manual.pdf" })).toBe(true);
        for (const extension of ["heic", "heif", "svg", "asf"]) {
            expect(
                thumbnailCandidate({ ...item, name: "Media." + extension }),
            ).toBe(true);
        }
        expect(thumbnailCandidate({ ...item, name: "Archive.zip" })).toBe(
            false,
        );
        for (const extension of [
            "doc",
            "docx",
            "odt",
            "ppt",
            "pptx",
            "odp",
            "xls",
            "xlsx",
            "ods",
            "epub",
            "cbz",
            "cbr",
        ]) {
            expect(
                thumbnailCandidate({ ...item, name: "Document." + extension }),
            ).toBe(false);
        }
        expect(thumbnailCandidate({ ...item, type: "folder" })).toBe(false);
        const url = new URL(
            thumbnailUrl(item, "private-token"),
            "https://drive.test",
        );
        expect(url.pathname).toBe("/api/v1/thumbnail");
        expect(url.searchParams.get("auth")).toBe("private-token");
        expect(url.searchParams.get("path")).toBe("/folder/id");
    });
    it("reuses only the owner's versioned thumbnails without asking again", async () => {
        const versioned = { ...item, thumbnail_version: "0123456789abcdef" };
        const owner = thumbnailUrl(versioned, "");
        expect(owner).toBe(
            "/api/v1/thumbnail?path=%2Ffolder%2Fid&version=0123456789abcdef",
        );
        // A share can be revoked at any time, so its viewers always ask.
        const shared = thumbnailUrl(versioned, "private-token");
        expect(shared).not.toContain("version");
        const misleading = thumbnailUrl(
            { ...item, path: "/&version=0123456789abcdef" },
            "",
        );
        const request = vi.fn(async (_url: string, _init: RequestInit) => {
            return new Response(new Uint8Array([1]), {
                headers: { "Content-Type": "image/png" },
            });
        });
        vi.stubGlobal("fetch", request);
        for (const url of [owner, shared, thumbnailUrl(item, ""), misleading]) {
            await fetchThumbnail(url, new AbortController().signal);
        }
        expect(request.mock.calls.map(([, init]) => init.cache)).toEqual([
            "default",
            "no-cache",
            "no-cache",
            "no-cache",
        ]);
    });
    it("loads a small data image under the existing CSP with permission revalidation", async () => {
        const request = vi.fn(
            async () =>
                new Response(new Uint8Array([1, 2, 3]), {
                    headers: { "Content-Type": "image/png" },
                }),
        );
        vi.stubGlobal("fetch", request);
        expect(
            await fetchThumbnail(
                "/api/v1/thumbnail?path=/a",
                new AbortController().signal,
            ),
        ).toBe("data:image/png;base64,AQID");
        expect(request).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({
                credentials: "same-origin",
                cache: "no-cache",
            }),
        );
    });
    it.each([204, 401, 403, 404])(
        "leaves an icon fallback for HTTP %s",
        async (status) => {
            vi.stubGlobal(
                "fetch",
                vi.fn(
                    async () =>
                        new Response(status === 204 ? null : "unavailable", {
                            status,
                        }),
                ),
            );
            expect(
                await fetchThumbnail(
                    "/api/v1/thumbnail",
                    new AbortController().signal,
                ),
            ).toBeNull();
        },
    );
    it("retries a temporarily busy cover once", async () => {
        const request = vi
            .fn()
            .mockResolvedValueOnce(
                new Response(null, {
                    status: 503,
                    headers: { "Retry-After": "0" },
                }),
            )
            .mockResolvedValueOnce(
                new Response(new Uint8Array([1]), {
                    headers: { "Content-Type": "image/png" },
                }),
            );
        vi.stubGlobal("fetch", request);
        await expect(
            fetchThumbnail("/thumbnail", new AbortController().signal),
        ).resolves.toBe("data:image/png;base64,AQ==");
        expect(request).toHaveBeenCalledTimes(2);
    });
    it("rejects declared/actual oversized images and non-image responses", async () => {
        for (const response of [
            new Response("small", {
                headers: {
                    "content-type": "image/png",
                    "content-length": String(MAX_THUMBNAIL_BYTES + 1),
                },
            }),
            new Response(new Uint8Array(MAX_THUMBNAIL_BYTES + 1), {
                headers: { "content-type": "image/png" },
            }),
            new Response("<svg></svg>", {
                headers: { "content-type": "image/svg+xml" },
            }),
        ]) {
            vi.stubGlobal(
                "fetch",
                vi.fn(async () => response),
            );
            expect(
                await fetchThumbnail(
                    "/api/v1/thumbnail",
                    new AbortController().signal,
                ),
            ).toBeNull();
        }
    });
    it("queues more than 36 visible thumbnails without dropping overflow", async () => {
        const total = 48;
        const releases: (() => void)[] = [];
        const request = vi.fn(
            () =>
                new Promise<Response>((resolve) =>
                    releases.push(() =>
                        resolve(
                            new Response(new Uint8Array([1]), {
                                headers: { "content-type": "image/png" },
                            }),
                        ),
                    ),
                ),
        );
        vi.stubGlobal("fetch", request);
        const pending = Array.from({ length: total }, (_, i) =>
            fetchThumbnail("/thumb/" + i, new AbortController().signal),
        );
        expect(request).toHaveBeenCalledTimes(THUMBNAIL_CONCURRENCY);
        while (releases.length) {
            const release = releases.shift()!;
            release();
            await Promise.resolve();
            await Promise.resolve();
            await Promise.resolve();
            await Promise.resolve();
        }
        const results = await Promise.all(pending);
        expect(request).toHaveBeenCalledTimes(total);
        expect(results).toHaveLength(total);
        expect(
            results.every((value) => value === "data:image/png;base64,AQ=="),
        ).toBe(true);
    });
    it("drains queued requests in viewport priority order", async () => {
        const releases: (() => void)[] = [];
        const started: string[] = [];
        const request = vi.fn((url: string) => {
            started.push(url);
            return new Promise<Response>((resolve) =>
                releases.push(() =>
                    resolve(
                        new Response(new Uint8Array([1]), {
                            headers: { "content-type": "image/png" },
                        }),
                    ),
                ),
            );
        });
        vi.stubGlobal("fetch", request);
        const active = Array.from({ length: THUMBNAIL_CONCURRENCY }, (_, i) =>
            fetchThumbnail("/active/" + i, new AbortController().signal),
        );
        const low = fetchThumbnail(
            "/below-fold",
            new AbortController().signal,
            () => viewportPriority({ top: 1050, bottom: 1200, left: 0 }, 900),
        );
        const mid = fetchThumbnail(
            "/second-row",
            new AbortController().signal,
            () => viewportPriority({ top: 300, bottom: 450, left: 100 }, 900),
        );
        const high = fetchThumbnail(
            "/top-left",
            new AbortController().signal,
            () => viewportPriority({ top: 80, bottom: 220, left: 20 }, 900),
        );
        const highRight = fetchThumbnail(
            "/top-right",
            new AbortController().signal,
            () => viewportPriority({ top: 80, bottom: 220, left: 260 }, 900),
        );
        while (releases.length) {
            releases.shift()!();
            await Promise.resolve();
            await Promise.resolve();
            await Promise.resolve();
            await Promise.resolve();
        }
        await Promise.all([...active, low, mid, high, highRight]);
        expect(started.slice(THUMBNAIL_CONCURRENCY)).toEqual([
            "/top-left",
            "/top-right",
            "/second-row",
            "/below-fold",
        ]);
    });
    it("retries transient network errors with bounded exponential backoff", async () => {
        vi.useFakeTimers();
        const request = vi
            .fn()
            .mockRejectedValueOnce(new TypeError("Failed to fetch"))
            .mockRejectedValueOnce(new TypeError("Failed to fetch"))
            .mockResolvedValueOnce(
                new Response(new Uint8Array([1]), {
                    headers: { "Content-Type": "image/png" },
                }),
            );
        vi.stubGlobal("fetch", request);
        const promise = fetchThumbnail(
            "/thumbnail",
            new AbortController().signal,
        );
        await vi.advanceTimersByTimeAsync(0);
        expect(request).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(499);
        expect(request).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(1);
        expect(request).toHaveBeenCalledTimes(2);
        await vi.advanceTimersByTimeAsync(999);
        expect(request).toHaveBeenCalledTimes(2);
        await vi.advanceTimersByTimeAsync(1);
        await expect(promise).resolves.toBe("data:image/png;base64,AQ==");
        expect(request).toHaveBeenCalledTimes(3);
    });
    it("stops retrying repeated 503 responses after the retry bound", async () => {
        vi.useFakeTimers();
        const request = vi.fn(async () => new Response(null, { status: 503 }));
        vi.stubGlobal("fetch", request);
        const promise = fetchThumbnail(
            "/thumbnail",
            new AbortController().signal,
        );
        await vi.runAllTimersAsync();
        await expect(promise).resolves.toBeNull();
        expect(request).toHaveBeenCalledTimes(THUMBNAIL_MAX_RETRIES + 1);
    });
    it("cancels a pending retry timer when the tile leaves the viewport", async () => {
        vi.useFakeTimers();
        const request = vi.fn(async () => new Response(null, { status: 503 }));
        vi.stubGlobal("fetch", request);
        const controller = new AbortController();
        const promise = fetchThumbnail("/thumbnail", controller.signal);
        await vi.advanceTimersByTimeAsync(0);
        expect(request).toHaveBeenCalledTimes(1);
        controller.abort();
        await expect(promise).rejects.toMatchObject({ name: "AbortError" });
        await vi.runAllTimersAsync();
        expect(request).toHaveBeenCalledTimes(1);
    });
    it("limits concurrency and cancels queued work before it sends anything", async () => {
        const releases: (() => void)[] = [];
        const request = vi.fn(
            () =>
                new Promise<Response>((resolve) =>
                    releases.push(() =>
                        resolve(
                            new Response(new Uint8Array([1]), {
                                headers: { "content-type": "image/png" },
                            }),
                        ),
                    ),
                ),
        );
        vi.stubGlobal("fetch", request);
        const active = Array.from({ length: THUMBNAIL_CONCURRENCY }, (_, i) =>
            fetchThumbnail("/active/" + i, new AbortController().signal),
        );
        const controller = new AbortController();
        const queued = fetchThumbnail("/queued", controller.signal);
        expect(request).toHaveBeenCalledTimes(THUMBNAIL_CONCURRENCY);
        controller.abort();
        await expect(queued).rejects.toMatchObject({ name: "AbortError" });
        releases.forEach((release) => release());
        await Promise.all(active);
        expect(request).toHaveBeenCalledTimes(THUMBNAIL_CONCURRENCY);
    });
});

import { afterEach, describe, expect, it, vi } from "vitest";
import {
    browserPlayerUrl,
    loadVideoPoster,
    videoPosterUrl,
} from "./videoPoster";

const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 0xff, 0xd9]);
afterEach(() => vi.unstubAllGlobals());

describe("optional stored video posters", () => {
    it("retains file and share access in the poster URL", () => {
        const url = new URL(
            videoPosterUrl("/folder/file id", "share-token"),
            "https://drive.test",
        );
        expect(url.pathname).toBe("/api/v1/poster");
        expect(url.searchParams.get("path")).toBe("/folder/file id");
        expect(url.searchParams.get("auth")).toBe("share-token");
        expect(videoPosterUrl("/id", "")).toBe("/api/v1/poster?path=%2Fid");
    });

    it("revalidates permission and returns a bounded JPEG for the player", async () => {
        const fetchPoster = vi.fn(
            async () =>
                new Response(jpeg, {
                    headers: { "Content-Type": "image/jpeg; charset=binary" },
                }),
        );
        vi.stubGlobal("fetch", fetchPoster);
        const poster = await loadVideoPoster(
            "/api/v1/poster?path=/id",
            new AbortController().signal,
        );
        expect(poster?.type).toBe("image/jpeg");
        expect(new Uint8Array(await poster!.arrayBuffer())).toEqual(jpeg);
        expect(fetchPoster).toHaveBeenCalledWith(
            "/api/v1/poster?path=/id",
            expect.objectContaining({
                credentials: "same-origin",
                cache: "no-cache",
                headers: { Accept: "image/jpeg" },
            }),
        );
    });

    it("still accepts a poster that needs longer than the player", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(
                (_url: string, { signal }: RequestInit) =>
                    new Promise((resolve, reject) => {
                        signal!.addEventListener("abort", () =>
                            reject(signal!.reason),
                        );
                        setTimeout(
                            () =>
                                resolve(
                                    new Response(jpeg, {
                                        headers: {
                                            "Content-Type": "image/jpeg",
                                        },
                                    }),
                                ),
                            450,
                        );
                    }),
            ),
        );
        await expect(
            loadVideoPoster("/api/v1/poster", new AbortController().signal),
        ).resolves.toBeInstanceOf(Blob);
    });

    it("offers the browser's own player only for formats it may play", () => {
        expect(browserPlayerUrl("Clip.MP4", "/a/id", "share token")).toBe(
            "/stream?path=%2Fa%2Fid&auth=share+token",
        );
        expect(browserPlayerUrl("clip.webm", "/id", "")).toBe(
            "/stream?path=%2Fid",
        );
        expect(browserPlayerUrl("clip.mkv", "/id", "")).toBeUndefined();
        expect(browserPlayerUrl("mp4", "/id", "")).toBeUndefined();
    });

    it.each([204, 401, 403, 404, 503])(
        "falls back for HTTP %s",
        async (status) => {
            vi.stubGlobal(
                "fetch",
                vi.fn(async () => new Response(null, { status })),
            );
            await expect(
                loadVideoPoster("/api/v1/poster", new AbortController().signal),
            ).resolves.toBeNull();
        },
    );

    it.each([
        { mime: "text/html", body: jpeg },
        { mime: "image/jpeg", body: new Uint8Array([1, 2, 3]) },
        { mime: "image/jpeg", body: jpeg.slice(0, -1) },
    ])("rejects an unusable $mime body", async ({ mime, body }) => {
        vi.stubGlobal(
            "fetch",
            vi.fn(
                async () =>
                    new Response(body, {
                        headers: { "Content-Type": mime },
                    }),
            ),
        );
        await expect(
            loadVideoPoster("/api/v1/poster", new AbortController().signal),
        ).resolves.toBeNull();
    });

    it.each([true, false])(
        "cancels an oversized image (declared: %s)",
        async (declared) => {
            const cancel = vi.fn();
            vi.stubGlobal(
                "fetch",
                vi.fn(
                    async () =>
                        new Response(
                            new ReadableStream({
                                start(controller) {
                                    if (!declared)
                                        controller.enqueue(
                                            new Uint8Array(1024 * 1024 + 1),
                                        );
                                },
                                cancel,
                            }),
                            {
                                headers: {
                                    "Content-Type": "image/jpeg",
                                    ...(declared
                                        ? {
                                              "Content-Length": String(
                                                  1024 * 1024 + 1,
                                              ),
                                          }
                                        : {}),
                                },
                            },
                        ),
                ),
            );
            await expect(
                loadVideoPoster("/api/v1/poster", new AbortController().signal),
            ).resolves.toBeNull();
            expect(cancel).toHaveBeenCalledOnce();
        },
    );

    it("releases a pending body when the preview closes", async () => {
        const cancel = vi.fn();
        vi.stubGlobal(
            "fetch",
            vi.fn(
                async () =>
                    new Response(new ReadableStream({ cancel }), {
                        headers: { "Content-Type": "image/jpeg" },
                    }),
            ),
        );
        const controller = new AbortController();
        const request = loadVideoPoster("/api/v1/poster", controller.signal);
        controller.abort();
        await expect(request).resolves.toBeNull();
        expect(cancel).toHaveBeenCalledOnce();
    });

    it("leaves playback available after a network error", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => {
                throw new TypeError("Offline");
            }),
        );
        await expect(
            loadVideoPoster("/api/v1/poster", new AbortController().signal),
        ).resolves.toBeNull();
    });
});

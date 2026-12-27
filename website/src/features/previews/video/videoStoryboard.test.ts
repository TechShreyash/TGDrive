import { afterEach, describe, expect, it, vi } from "vitest";
import {
    chapterPictureTime,
    loadStoryboard,
    storyboardBackground,
    videoStoryboardUrl,
} from "./videoStoryboard";

const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 0xff, 0xd9]);
const headers = {
    "Content-Type": "image/jpeg",
    "X-Storyboard-Cols": "10",
    "X-Storyboard-Rows": "2",
    "X-Storyboard-Count": "12",
    "X-Storyboard-Interval-Sec": "5.0",
    "X-Storyboard-Tile-W": "240",
    "X-Storyboard-Tile-H": "150",
};
const layout = {
    columns: 10,
    rows: 2,
    count: 12,
    interval: 5,
    width: 240,
    height: 150,
};
const load = (response: Response | Promise<Response>) => {
    vi.stubGlobal(
        "fetch",
        vi.fn(async () => response),
    );
    return loadStoryboard("/api/v1/storyboard", new AbortController().signal);
};

afterEach(() => vi.unstubAllGlobals());

describe("stored Storyboard", () => {
    it("keeps share credentials in the request", () => {
        expect(videoStoryboardUrl("/a/id", "share token")).toBe(
            "/api/v1/storyboard?path=%2Fa%2Fid&auth=share+token",
        );
        expect(videoStoryboardUrl("/id", "")).toBe(
            "/api/v1/storyboard?path=%2Fid",
        );
    });

    it("loads the sheet with its layout", async () => {
        const { sheet, ...rest } = (await load(
            new Response(jpeg, { headers }),
        ))!;
        expect(rest).toEqual(layout);
        expect(new Uint8Array(await sheet.arrayBuffer())).toEqual(jpeg);
    });

    it.each([204, 401, 403, 404, 503])(
        "has no pictures for HTTP %s",
        async (status) => {
            const body = status === 204 ? null : jpeg;
            await expect(
                load(new Response(body, { status, headers })),
            ).resolves.toBeNull();
        },
    );

    it.each([
        { "X-Storyboard-Cols": "0" },
        { "X-Storyboard-Count": "21" },
        { "X-Storyboard-Interval-Sec": "" },
        { "X-Storyboard-Tile-W": "wide" },
        { "Content-Type": "text/html" },
        { "Content-Length": String(1024 * 1024 + 1) },
    ])("ignores an unusable answer: %o", async (changed) => {
        await expect(
            load(
                new Response(jpeg, {
                    headers: { ...headers, ...changed } as HeadersInit,
                }),
            ),
        ).resolves.toBeNull();
    });

    it("has no pictures when the connection fails or the viewer closes", async () => {
        await expect(
            load(Promise.reject(new TypeError("Failed to fetch"))),
        ).resolves.toBeNull();
    });

    it("finds the picture for a moment", () => {
        const at = (time: number) =>
            storyboardBackground(layout, time).position;
        expect(storyboardBackground(layout, 0)).toEqual({
            size: "1000% 200%",
            position: "0% 0%",
        });
        expect(at(4.9)).toBe("0% 0%");
        expect(at(45)).toBe("100% 0%");
        expect(at(50)).toBe("0% 100%");
        // The end of a video belongs to the last picture, not an unused cell.
        expect(at(64)).toBe(at(55));
        expect(at(Number.NaN)).toBe("0% 0%");
        expect(
            storyboardBackground(
                { ...layout, columns: 3, rows: 1, count: 3 },
                14,
            ),
        ).toEqual({ size: "300% 100%", position: "100% 0%" });
    });

    it("takes a chapter's picture from inside the chapter", () => {
        // Tiles show the middle of their interval: 10 s holds the picture at 12.5 s.
        expect(chapterPictureTime(14, 60, 5)).toBe(16.5);
        expect(chapterPictureTime(14, 15, 5)).toBe(14.5);
        expect(chapterPictureTime(14, Number.NaN, 5)).toBe(16.5);
    });
});

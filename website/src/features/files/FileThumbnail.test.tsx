import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import FileThumbnail, { thumbnailFit } from "./FileThumbnail";
import { nativePreviewKind } from "../previews/Preview";
import { PLAYER_VIDEO_FORMATS } from "../previews/video/videoFormats";
import type { DriveItem } from "../../shared/types";

const item = {
    id: "video-file",
    path: "/",
    name: "film.mkv",
    type: "file",
    size: 1_000_000_000,
} as DriveItem;

describe("saved-position thumbnails", () => {
    it.each([false, true])(
        "shows a raw fraction and accessible time without an image, compact=%s",
        (compact) => {
            const html = renderToStaticMarkup(
                createElement(FileThumbnail, {
                    item,
                    auth: "",
                    compact,
                    progress: {
                        position_seconds: 90,
                        duration_seconds: 120,
                        updated_at: 100,
                    },
                }),
            );
            expect(html).toContain('class="file-playback-progress"');
            expect(html).toContain('style="width:75%"');
            expect(html).toContain(
                'aria-label="Saved playback position for film.mkv"',
            );
            expect(html).toContain('aria-valuetext="1:30 of 2:00"');
            expect(html).toContain('max="120" value="90"');
            expect(html).not.toContain("<img");
            expect(html).not.toContain("watched");
        },
    );

    it("does not derive a duration from file size or apply resume reset rules to the bar", () => {
        expect(
            renderToStaticMarkup(
                createElement(FileThumbnail, { item, auth: "" }),
            ),
        ).not.toContain("file-playback-progress");
        const html = renderToStaticMarkup(
            createElement(FileThumbnail, {
                item,
                auth: "",
                progress: {
                    position_seconds: 119,
                    duration_seconds: 120,
                    updated_at: 100,
                },
            }),
        );
        expect(html).toContain("file-playback-progress");
        expect(html).toContain('value="119"');
    });

    it.each([
        [0, 120],
        [130, 120],
        [1, 0],
        [Number.NaN, 120],
    ])("omits an empty or invalid position %s/%s", (time, duration) => {
        const html = renderToStaticMarkup(
            createElement(FileThumbnail, {
                item,
                auth: "",
                progress: {
                    position_seconds: time,
                    duration_seconds: duration,
                    updated_at: 100,
                },
            }),
        );
        expect(html).not.toContain("file-playback-progress");
        expect(html).not.toContain("<meter");
    });
});

describe("video formats of the player", () => {
    const shown = (name: string) =>
        renderToStaticMarkup(
            createElement(FileThumbnail, {
                item: { ...item, name },
                auth: "",
                progress: {
                    position_seconds: 90,
                    duration_seconds: 120,
                    updated_at: 100,
                },
            }),
        ).includes("file-playback-progress");

    it("show watch progress for every format that opens in the player", () => {
        for (const format of PLAYER_VIDEO_FORMATS) {
            expect(nativePreviewKind("film." + format)).toBe("video");
            expect([format, shown("film." + format)]).toEqual([format, true]);
            expect(shown("FILM." + format.toUpperCase())).toBe(true);
        }
    });

    it("leave every other file without progress", () => {
        for (const name of ["a.ts", "a.mp3", "a.png", "a.pdf", "mp4x", "a"]) {
            expect(nativePreviewKind(name)).not.toBe("video");
            expect(shown(name)).toBe(false);
        }
    });
});

describe("thumbnail framing", () => {
    it.each([
        ["guide.pdf", "cover-top"],
        ["GUIDE.PDF", "cover-top"],
        ["photo.jpg", "cover"],
        ["portrait.heic", "cover"],
        ["film.mkv", "cover"],
        ["logo.svg", "contain"],
        ["track.mp3", "contain"],
        ["album.flac", "contain"],
    ])("sets data-fit=%s -> %s", (name, expected) => {
        expect(thumbnailFit(name)).toBe(expected);
        const html = renderToStaticMarkup(
            createElement(FileThumbnail, {
                item: { ...item, name },
                auth: "",
            }),
        );
        expect(html).toContain(`data-fit="${expected}"`);
    });
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DriveItem, Share } from "../../shared/types";
import { downloadUrl } from "../shares/SharesView";
import {
    activeDownloadLink,
    laterExpiries,
    suggestedExpiry,
    passwordLinkCovers,
    timeLeft,
} from "./downloadLinks";

const NOW = Date.parse("2026-06-01T12:00:00Z");
const HOUR = 3_600_000;
const item: DriveItem = {
    id: "file",
    name: "report.pdf",
    path: "/above/folder",
    type: "file",
    upload_date: "2026-01-01T00:00:00Z",
};
const after = (hours: number) => new Date(NOW + hours * HOUR).toISOString();
const share = (changes: Partial<Share>): Share => ({
    id: "link",
    kind: "share",
    path: "/above/folder/file",
    copyable: true,
    created_at: "2026-01-01T00:00:00Z",
    expires_at: after(1),
    ...changes,
});

beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("active Download Link", () => {
    const download = (id: string, changes: Partial<Share> = {}) =>
        share({ id, kind: "download", ...changes });

    it("is the usable one that lasts longest", () => {
        const links = [
            download("soon"),
            download("longest", { expires_at: after(48) }),
            download("expired", { expires_at: after(-1) }),
            download("lost", { expires_at: after(99), copyable: false }),
            download("other file", { path: "/above/folder/other" }),
            share({ id: "share link", expires_at: null }),
        ];
        expect(activeDownloadLink(links, item)?.id).toBe("longest");
        links.push(download("never", { expires_at: null }));
        expect(activeDownloadLink(links, item)?.id).toBe("never");
        expect(activeDownloadLink([share({})], item)).toBeUndefined();
    });

    it("is copied as a download address on the site being browsed", () => {
        vi.stubGlobal("window", { location: { origin: "https://me.example" } });
        const url = new URL(downloadUrl("token+/=", "file"));
        expect(url.origin + url.pathname).toBe("https://me.example/file");
        expect(Object.fromEntries(url.searchParams)).toEqual({
            path: "/file",
            auth: "token+/=",
            download: "1",
        });
    });
});

it("notices a password on the file or any folder containing it", () => {
    const locked = (path: string, changes: Partial<Share> = {}) => [
        share({ path, password_required: true, ...changes }),
    ];
    for (const path of ["/above/folder/file", "/above/folder", "/above", "/"])
        expect(passwordLinkCovers(locked(path), item)).toBe(true);
    for (const path of ["/above/folder/file2", "/above/fold", "/other"])
        expect(passwordLinkCovers(locked(path), item)).toBe(false);
    expect(
        passwordLinkCovers(locked("/above", { expires_at: after(-1) }), item),
    ).toBe(false);
    expect(passwordLinkCovers([share({ path: "/above" })], item)).toBe(false);
});

it.each([
    [0.01, "1 minute left"],
    [0.5, "30 minutes left"],
    [1.9, "114 minutes left"],
    [23.99, "24 hours left"],
    [47.6, "2 days left"],
    [168, "7 days left"],
])("describes %s hours as %s", (hours, text) => {
    expect(timeLeft(after(hours))).toBe(text);
});

it("extends only to a later time", () => {
    expect(laterExpiries(after(5))).toEqual([
        "1",
        "7",
        "30",
        "never",
        "custom",
    ]);
    expect(laterExpiries(after(24 * 8))).toEqual(["30", "never", "custom"]);
    expect(laterExpiries(after(24 * 90))).toEqual(["never", "custom"]);
    // Never is a choice the owner makes, not one the dialog suggests.
    expect(suggestedExpiry(after(5))).toBe("1");
    expect(suggestedExpiry(after(24 * 90))).toBe("custom");
});

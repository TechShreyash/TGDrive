import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { downloadUrl } from "../shares/shareLinks";
import { laterExpiries, suggestedExpiry, timeLeft } from "./downloadLinks";

const NOW = Date.parse("2026-06-01T12:00:00Z");
const HOUR = 3_600_000;
const after = (hours: number) => new Date(NOW + hours * HOUR).toISOString();
beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

it("copies a download address on the site being browsed", () => {
    vi.stubGlobal("window", { location: { origin: "https://me.example" } });
    const url = new URL(downloadUrl("token+/=", "file"));
    expect(url.origin + url.pathname).toBe("https://me.example/file");
    expect(Object.fromEntries(url.searchParams)).toEqual({
        path: "/file",
        auth: "token+/=",
        download: "1",
    });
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

import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "../../shared/api";
import type { Share } from "../../shared/types";
import { makeItem } from "../files/listingTestHarness";
import { shareExpired, shareUrl } from "./shareLinks";
import { currentShareLocation } from "./SharesView";

afterEach(() => vi.unstubAllGlobals());

it.each([true, false])(
    "opens a %s folder share in its authorized viewer",
    (folder) => {
        vi.stubGlobal("window", {
            location: { origin: "https://drive.example" },
        });
        const url = new URL(
            shareUrl("token+with/symbols=", "nested-id", folder),
        );
        expect(url.pathname).toBe(folder ? "/" : "/embed");
        expect(url.searchParams.get("path")).toBe(
            folder ? "/share_nested-id" : "/nested-id",
        );
        expect(url.searchParams.get("auth")).toBe("token+with/symbols=");
    },
);

describe("shared link expiry", () => {
    const base = { path: "/file", created_at: "2026-01-01T00:00:00Z" };

    it("treats numeric expiry values as Unix seconds, like date formatting", () => {
        expect(
            shareExpired({ ...base, expires_at: Date.now() / 1000 + 86400 }),
        ).toBe(false);
        expect(
            shareExpired({ ...base, expires_at: Date.now() / 1000 - 86400 }),
        ).toBe(true);
    });

    it("preserves ISO expiry dates and links without an expiry", () => {
        expect(
            shareExpired({
                ...base,
                expires_at: new Date(Date.now() + 86400000).toISOString(),
            }),
        ).toBe(false);
        expect(
            shareExpired({ ...base, expires_at: "2020-01-01T00:00:00Z" }),
        ).toBe(true);
        expect(shareExpired({ ...base, expires_at: null })).toBe(false);
    });
});

describe("finding a shared item in its folder", () => {
    const share: Share = {
        id: "link",
        node_id: "file",
        folder_path: "/work",
        path: "/work/file",
        created_at: "2026-01-01T00:00:00Z",
        expires_at: null,
    };
    const signal = new AbortController().signal;
    afterEach(() => vi.restoreAllMocks());

    it("asks for the one item while it is still there", async () => {
        const nodes = vi.spyOn(api, "nodes").mockResolvedValue({
            items: [makeItem("file")],
            total: 1,
            offset: 0,
            next_cursor: null,
        });
        const shares = vi.spyOn(api, "shares");
        await expect(currentShareLocation(share, signal)).resolves.toBe(share);
        expect(nodes).toHaveBeenCalledWith(
            { parent_id: "/work", around: "file", limit: 1 },
            signal,
        );
        expect(shares).not.toHaveBeenCalled();
    });

    it("reads the shares again when the item has moved", async () => {
        const moved = { ...share, folder_path: "/archive" };
        vi.spyOn(api, "nodes").mockRejectedValue(
            new ApiError("Not found", 404),
        );
        vi.spyOn(api, "shares").mockResolvedValue({ shares: [moved] });
        await expect(currentShareLocation(share, signal)).resolves.toBe(moved);
    });
});

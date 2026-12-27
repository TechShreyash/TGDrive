import { describe, expect, it } from "vitest";
import { shareLabel } from "./useFileRowEnrichment";
import type { DriveItem } from "../../shared/types";

const item = (shared?: DriveItem["shared"]): DriveItem => ({
    id: "file-1",
    name: "report.pdf",
    path: "/docs/sub/",
    type: "file",
    size: 100,
    ...(shared ? { shared } : {}),
});

describe("share labels", () => {
    it("says whether the item or a folder above it is shared", () => {
        expect(shareLabel(item({ by: "link", expires_at: null }))).toBe(
            "Shared by Link",
        );
        expect(shareLabel(item({ by: "folder", expires_at: null }))).toBe(
            "Shared Through Parent Folder",
        );
        expect(shareLabel(item())).toBe("");
    });

    it("goes away when the last link has ended", () => {
        const ends = (milliseconds: number) =>
            shareLabel(
                item({
                    by: "link",
                    expires_at: new Date(
                        Date.now() + milliseconds,
                    ).toISOString(),
                }),
            );
        expect(ends(60_000)).toBe("Shared by Link");
        expect(ends(-1_000)).toBe("");
    });
});

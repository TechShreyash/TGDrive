import { describe, expect, it } from "vitest";
import { buildShareIndex, findShareLabel } from "./useFileRowEnrichment";
import type { DriveItem, Share } from "../../shared/types";

const share = (overrides: Partial<Share>): Share =>
    ({
        id: "share-1",
        token: "tok",
        node_id: "node-1",
        name: "docs",
        path: "/docs/",
        type: "folder",
        created_at: new Date(Date.now() - 60_000).toISOString(),
        ...overrides,
    }) as Share;

const item = (overrides: Partial<DriveItem>): DriveItem =>
    ({
        id: "file-1",
        name: "report.pdf",
        path: "/docs/sub/",
        type: "file",
        size: 100,
        ...overrides,
    }) as DriveItem;

describe("share index enrichment", () => {
    it("matches direct id, normalized path, and ancestor folder paths", () => {
        const index = buildShareIndex([share({})]);

        expect(
            findShareLabel(item({ id: "node-1", path: "/other/" }), index),
        ).toBe("Shared by Link");
        expect(
            findShareLabel(item({ id: "docs", name: "Docs", path: "/" }), {
                ids: new Set(),
                paths: index.paths,
            }),
        ).toBe("Shared by Link");
        expect(findShareLabel(item({}), index)).toBe(
            "Shared Through Parent Folder",
        );
        expect(findShareLabel(item({ path: "/private/" }), index)).toBe("");
    });

    it("excludes expired shares from the index", () => {
        const index = buildShareIndex([
            share({
                expires_at: new Date(Date.now() - 1_000).toISOString(),
            }),
        ]);
        expect(findShareLabel(item({}), index)).toBe("");
    });
});

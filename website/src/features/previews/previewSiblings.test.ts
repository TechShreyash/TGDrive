import { describe, expect, it } from "vitest";
import type { DriveItem } from "../../shared/types";
import { previewSiblings } from "./previewSiblings";

const row = (id: string, type: "file" | "folder" = "file") =>
    ({ id, type, name: id, path: "/" }) as DriveItem;
const ids = (rows: DriveItem[]) => rows.map(({ id }) => id);

describe("files next to an opened one", () => {
    it("keeps the listing's order and leaves folders out", () => {
        const rows = [row("f", "folder"), row("c"), row("a"), row("b")];
        expect(ids(previewSiblings(rows, "a"))).toEqual(["c", "a", "b"]);
    });

    it("ends where rows are not loaded", () => {
        const rows = [row("a"), undefined, row("b"), row("c"), undefined];
        expect(ids(previewSiblings(rows, "c"))).toEqual(["b", "c"]);
        expect(ids(previewSiblings(rows, "a"))).toEqual(["a"]);
    });

    it("knows no neighbours of a file outside the listing", () => {
        expect(previewSiblings([row("a")], "other")).toEqual([]);
    });
});

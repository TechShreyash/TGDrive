import { expect, it } from "vitest";
import { makeItem } from "./listingTestHarness";
import { matchingFolders } from "./MoveDialog";
import { withoutRemoved } from "./useFileSelection";

it("lets go of removed items and keeps the rest of a selection across pages", () => {
    const selected = new Set(["a", "b", "elsewhere"]);
    const records = new Map(
        ["a", "b"].map((id) => [id, makeItem(id)] as const),
    );
    expect([
        ...withoutRemoved(selected, records, (item) => item.id === "a"),
    ]).toEqual(["b", "elsewhere"]);
    // Nothing changed: the same set, so nothing renders again.
    expect(withoutRemoved(selected, records, () => false)).toBe(selected);
});

it("filters move destinations by any part of their name", () => {
    const folders = ["Invoices 2026", "Photos", "Résumés"].map((name) =>
        makeItem(name, name, "folder"),
    );
    const names = (text: string) =>
        matchingFolders(folders, text).map((folder) => folder.name);
    expect(names(" 2026 ")).toEqual(["Invoices 2026"]);
    expect(names("RÉS")).toEqual(["Résumés"]);
    // Typed as separate letter and accent, as macOS file names are stored.
    expect(names("re\u0301s")).toEqual(["Résumés"]);
    expect(names("")).toHaveLength(3);
    expect(names("music")).toEqual([]);
});

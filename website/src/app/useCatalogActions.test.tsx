import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { api, ApiError } from "../shared/api";
import { itemPath, type DriveItem } from "../shared/types";
import {
    useCatalogActions,
    type UseCatalogActionsOptions,
} from "./useCatalogActions";

const file = (id: string, change: Partial<DriveItem> = {}): DriveItem => ({
    id,
    name: id + ".txt",
    path: "/",
    type: "file",
    size: 1,
    ...change,
});

const listing = {
    dropItems: vi.fn<UseCatalogActionsOptions["listing"]["dropItems"]>(),
    updateItem: vi.fn(),
    deselect: vi.fn(),
    clearSelection: vi.fn(),
};
const notify = vi.fn<UseCatalogActionsOptions["notify"]>();
const refreshed = vi.fn();

function actions(change: Partial<UseCatalogActionsOptions> = {}) {
    let value!: ReturnType<typeof useCatalogActions>;
    function Reader() {
        value = useCatalogActions({
            view: "files",
            isMarked: false,
            markedSelectionKey: undefined,
            activeDialog: { current: null },
            listing,
            notify,
            reload: refreshed,
            reloadAfterChange: refreshed,
            invalidateMetadata: vi.fn(),
            reloadMetadata: refreshed,
            setDialog: vi.fn(),
            ...change,
        });
        return null;
    }
    renderToStaticMarkup(<Reader />);
    return value;
}

beforeEach(() => {
    vi.clearAllMocks();
});
afterEach(() => {
    vi.restoreAllMocks();
});

it("removes trashed rows from the folder as soon as they are accepted", async () => {
    vi.spyOn(api, "bulk").mockResolvedValue({ results: [] });
    await actions().action("trash", [file("a"), file("b")]);
    const [matches, options] = listing.dropItems.mock.calls[0]!;
    expect([file("a"), file("b"), file("c")].filter(matches)).toEqual([
        file("a"),
        file("b"),
    ]);
    // Only the trashed items leave the selection of the folder now open.
    expect(options).toEqual({ clearSelection: false, updateMarked: false });
    expect(refreshed).toHaveBeenCalled();
});

it("keeps the rows when Trash is refused", async () => {
    vi.spyOn(api, "bulk").mockRejectedValue(new ApiError("Paused", 409));
    await expect(actions().action("trash", [file("a")])).rejects.toThrow();
    expect(listing.dropItems).not.toHaveBeenCalled();
    expect(notify).toHaveBeenLastCalledWith("Paused", true);
});

it("offers Undo after Trash, which restores the same items", async () => {
    const bulk = vi.spyOn(api, "bulk").mockResolvedValue({ results: [] });
    const items = [file("a"), file("b", { path: "/work" })];
    await actions().action("trash", items);
    const undo = notify.mock.lastCall?.[2];
    expect(undo?.label).toBe("Undo");
    undo?.run();
    await vi.waitFor(() =>
        expect(notify).toHaveBeenLastCalledWith("Restored to your drive."),
    );
    expect(bulk).toHaveBeenLastCalledWith(
        items.map(itemPath),
        "restore",
        false,
    );
});

it("shows a star at once and takes it back when the server refuses", async () => {
    let refuse!: (error: Error) => void;
    vi.spyOn(api, "star").mockReturnValue(
        new Promise((_, reject) => {
            refuse = reject;
        }),
    );
    actions().onStar(file("a"));
    expect(listing.updateItem.mock.calls).toEqual([["a", { starred: true }]]);
    refuse(new ApiError("Unavailable", 503));
    await vi.waitFor(() =>
        expect(notify).toHaveBeenCalledWith("Unavailable", true),
    );
    expect(listing.updateItem).toHaveBeenLastCalledWith("a", {
        starred: undefined,
    });
    expect(refreshed).not.toHaveBeenCalled();
});

it("takes moved items out of the selection", () => {
    const items = [file("a")];
    actions().onDialogChanged({ type: "move", items });
    expect(listing.deselect).toHaveBeenCalledWith(items);
});

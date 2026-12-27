import { afterEach, expect, it, vi } from "vitest";
import { api, ApiError } from "../../shared/api";
import { loadTrash } from "./EmptyTrashDialog";
import { makeItem } from "./listingTestHarness";

const signal = new AbortController().signal;
const page = (names: string[], next_cursor: string | null = null) => ({
    items: names.map((name) => makeItem(name, name)),
    next_cursor,
    revision: 1,
});
const stale = new ApiError("Files changed.", 409, "MARKED_CURSOR_STALE");

afterEach(() => {
    vi.restoreAllMocks();
});

it("collects every page of Trash", async () => {
    const marked = vi
        .spyOn(api, "markedPage")
        .mockResolvedValueOnce(page(["a", "b"], "next"))
        .mockResolvedValueOnce(page(["c"]));
    const items = await loadTrash(signal);
    expect(items.map((item) => item.id)).toEqual(["a", "b", "c"]);
    expect(marked.mock.calls.map(([, query]) => query.cursor)).toEqual([
        undefined,
        "next",
    ]);
    // A search or type filter on the page must not hide items from the count.
    expect(marked.mock.calls[0]?.[1]).toMatchObject({ q: "", limit: 500 });
});

it("counts again when Trash changes meanwhile, without repeating items", async () => {
    vi.spyOn(api, "markedPage")
        .mockResolvedValueOnce(page(["a", "b"], "next"))
        .mockRejectedValueOnce(stale)
        .mockResolvedValueOnce(page(["b"]));
    const items = await loadTrash(signal);
    expect(items.map((item) => item.id)).toEqual(["b"]);
});

it("gives up instead of deleting a partial list", async () => {
    const marked = vi.spyOn(api, "markedPage").mockRejectedValue(stale);
    await expect(loadTrash(signal)).rejects.toBe(stale);
    expect(marked).toHaveBeenCalledTimes(3);
    marked.mockReset();
    marked
        .mockResolvedValueOnce(page(["a"], "next"))
        .mockRejectedValueOnce(new ApiError("Unavailable", 503));
    await expect(loadTrash(signal)).rejects.toThrow("Unavailable");
});

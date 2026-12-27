import { afterEach, expect, it, vi } from "vitest";
import { api, ApiError } from "../shared/api";
import { bulkDelete } from "./useCatalogActions";

const paths = Array.from({ length: 250 }, (_, index) => "/trash/" + index);
const accept = (part: string[]) => ({
    results: part.map((path) => ({ path, id: "job" + path })),
});

afterEach(() => {
    vi.restoreAllMocks();
});

it("deletes a long list in parts and reports every item", async () => {
    const bulk = vi
        .spyOn(api, "bulk")
        .mockImplementation(async (part) => accept(part));
    const { results } = await bulkDelete(paths);
    expect(bulk.mock.calls.map(([part]) => part.length)).toEqual([
        100, 100, 50,
    ]);
    expect(results?.map((result) => result.path)).toEqual(paths);
});

it("keeps accepted items when a later part fails", async () => {
    const bulk = vi
        .spyOn(api, "bulk")
        .mockImplementationOnce(async (part) => accept(part))
        .mockRejectedValueOnce(new ApiError("Unavailable", 503));
    const { results } = await bulkDelete(paths);
    expect(bulk).toHaveBeenCalledTimes(2);
    expect(results?.filter((result) => result.id)).toHaveLength(100);
    expect(
        results?.filter((result) => result.error === "Unavailable"),
    ).toHaveLength(150);
});

it("fails as a whole when nothing was accepted", async () => {
    vi.spyOn(api, "bulk").mockRejectedValue(new ApiError("Unavailable", 503));
    await expect(bulkDelete(paths)).rejects.toThrow("Unavailable");
});

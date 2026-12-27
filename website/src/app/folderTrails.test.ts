import { expect, it } from "vitest";
import { createFolderTrails, folderCrumbs, ROOT_CRUMB } from "./folderTrails";

const breadcrumbs = [
    { id: "root", name: "/", path: "/" },
    { id: "work", name: "Work", path: "/" },
    { id: "plans", name: "Plans", path: "/work" },
];

it("names a clicked folder and its path before the listing arrives", () => {
    const trails = createFolderTrails();
    const above = folderCrumbs(breadcrumbs, false);
    trails.opening("", { path: "/drafts", name: "Drafts" }, above);
    expect(trails.find("", "/drafts")).toEqual({
        name: "Drafts",
        crumbs: [
            ROOT_CRUMB,
            { path: "/work", name: "Work" },
            { path: "/plans", name: "Plans" },
            { path: "/drafts", name: "Drafts" },
        ],
    });
});

it("remembers every folder above a loaded one, for Back and breadcrumbs", () => {
    const trails = createFolderTrails();
    trails.loaded("", folderCrumbs(breadcrumbs, false), "Plans");
    expect(trails.find("", "/work")).toEqual({
        name: "Work",
        crumbs: [ROOT_CRUMB, { path: "/work", name: "Work" }],
    });
});

it("does not guess a path for a folder opened from search or Recent", () => {
    const trails = createFolderTrails();
    trails.opening("", { path: "/found", name: "Found" }, []);
    expect(trails.find("", "/found")).toEqual({ name: "Found", crumbs: [] });
});

it("keeps shares apart and forgets every name on sign-out", () => {
    const trails = createFolderTrails();
    trails.loaded("one", folderCrumbs(breadcrumbs, true), "Holiday");
    expect(trails.find("one", "/share_root")?.crumbs).toEqual([
        { path: "/share_root", name: "Shared Files" },
    ]);
    expect(trails.find("two", "/share_root")).toBeUndefined();
    trails.clear();
    expect(trails.find("one", "/share_root")).toBeUndefined();
});

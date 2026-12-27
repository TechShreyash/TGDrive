import { expect, it } from "vitest";
import { describeRejectedFiles, readDroppedFolder } from "./droppedFolder";
import { planFolderUpload } from "./FolderUpload";

type Tree = { [name: string]: Tree | string };

/** Lists entries in groups, as Chromium does. */
function directory(path: string, tree: Tree, group = 2) {
    const entries = Object.entries(tree).map(([name, child]) =>
        typeof child === "string"
            ? {
                  isDirectory: false,
                  fullPath: path + "/" + name,
                  file: (resolve: (file: File) => void) =>
                      resolve(new File([child], name)),
              }
            : directory(path + "/" + name, child, group),
    );
    return {
        isDirectory: true,
        fullPath: path,
        createReader: () => {
            let at = 0;
            return {
                readEntries: (resolve: (value: unknown[]) => void) => {
                    resolve(entries.slice(at, at + group));
                    at += group;
                },
            };
        },
    } as unknown as FileSystemDirectoryEntry;
}

it("reads a whole dropped folder with the paths a folder picker gives", async () => {
    const files = await readDroppedFolder(
        directory("/Holiday", {
            "a.jpg": "a",
            "b.jpg": "b",
            "c.jpg": "c",
            Beach: { "d.jpg": "d", Night: { "e.jpg": "e" } },
        }),
    );
    expect(files.map((file) => file.webkitRelativePath).sort()).toEqual([
        "Holiday/Beach/Night/e.jpg",
        "Holiday/Beach/d.jpg",
        "Holiday/a.jpg",
        "Holiday/b.jpg",
        "Holiday/c.jpg",
    ]);
    const plan = planFolderUpload(files, 100);
    expect(plan.rootName).toBe("Holiday");
    expect(plan.folders).toEqual([["Beach"], ["Beach", "Night"]]);
});

it("reports a folder that cannot be read", async () => {
    const broken = {
        createReader: () => ({
            readEntries: (_: unknown, reject: (error: Error) => void) =>
                reject(new Error("Denied")),
        }),
    } as unknown as FileSystemDirectoryEntry;
    await expect(readDroppedFolder(broken)).rejects.toThrow("Denied");
});

it("names three refused files and counts the rest", () => {
    const refused = Array.from({ length: 40 }, (_, i) => `f${i}: too large`);
    expect(describeRejectedFiles(refused.slice(0, 2))).toBe(
        "f0: too large; f1: too large",
    );
    expect(describeRejectedFiles(refused)).toBe(
        "40 files were not added. f0: too large; f1: too large; f2: too large; and 37 more.",
    );
});

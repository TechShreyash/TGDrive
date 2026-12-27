import type { Directory } from "../shared/types";

export interface Crumb {
    path: string;
    name: string;
}

/** A folder's name, and the path above it when that is known. */
export interface FolderTrail {
    name: string;
    crumbs: Crumb[];
}

export const ROOT_CRUMB: Crumb = { path: "/", name: "My Files" };
const REMEMBERED_FOLDERS = 500;

/** The path sent with a folder's listing, as links in this application. */
export function folderCrumbs(
    breadcrumbs: NonNullable<Directory["breadcrumbs"]>,
    isPublic: boolean,
): Crumb[] {
    if (isPublic)
        return breadcrumbs.map((crumb, index) => ({
            path: "/share_" + crumb.id,
            name: index ? crumb.name : "Shared Files",
        }));
    return [
        ROOT_CRUMB,
        ...breadcrumbs.slice(1).map((crumb) => ({
            path: "/" + crumb.id,
            name: crumb.name,
        })),
    ];
}

/**
 * Names of the folders seen so far. A folder being opened shows its name and
 * path at once; its own listing then confirms or corrects them.
 */
export function createFolderTrails() {
    const known = new Map<string, FolderTrail>();
    const set = (auth: string, path: string, trail: FolderTrail) => {
        const key = auth + "\n" + path;
        known.delete(key);
        known.set(key, trail);
        if (known.size > REMEMBERED_FOLDERS)
            known.delete(known.keys().next().value!);
    };
    return {
        find: (auth: string, path: string) => known.get(auth + "\n" + path),
        /** A folder is on screen: its path names every folder above it too. */
        loaded(auth: string, crumbs: Crumb[], name: string) {
            crumbs.forEach((crumb, index) =>
                set(auth, crumb.path, {
                    name: index === crumbs.length - 1 ? name : crumb.name,
                    crumbs: crumbs.slice(0, index + 1),
                }),
            );
        },
        /** A folder is about to open from a list; `above` is that list's path. */
        opening(auth: string, folder: Crumb, above: Crumb[]) {
            set(auth, folder.path, {
                name: folder.name,
                crumbs: above.length ? [...above, folder] : [],
            });
        },
        clear: () => known.clear(),
    };
}

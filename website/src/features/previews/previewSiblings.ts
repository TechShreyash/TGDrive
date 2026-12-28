import type { DriveItem } from "../../shared/types";

/**
 * The files around an opened one, in the order the listing shows them.
 * Rows of pages that are not loaded are holes, and the walk ends at a hole.
 */
export function previewSiblings(
    rows: readonly (DriveItem | undefined)[],
    id: string,
): DriveItem[] {
    const index = rows.findIndex((row) => row?.id === id);
    if (index < 0) return [];
    let first = index;
    let last = index;
    while (rows[first - 1]) first--;
    while (rows[last + 1]) last++;
    return rows
        .slice(first, last + 1)
        .filter((row): row is DriveItem => row?.type === "file");
}

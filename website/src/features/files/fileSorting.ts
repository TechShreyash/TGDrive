import type { DriveItem } from "../../shared/types";

export const SORT_OPTIONS = [
    { value: "name", label: "Name" },
    { value: "modified", label: "Date Added" },
    { value: "size", label: "File Size" },
] as const;

export type FileSort = (typeof SORT_OPTIONS)[number]["value"];
export type SortOrder = "asc" | "desc";
export type ApiSort = "name" | "size" | "date";

export const DEFAULT_FILE_SORT: FileSort = "modified";

export const defaultSortOrder = (sort: FileSort): SortOrder =>
    sort === "name" ? "asc" : "desc";

export const apiSort = (sort: FileSort): ApiSort =>
    sort === "modified" ? "date" : sort;

export function sortDriveItems(
    items: DriveItem[],
    sort: FileSort,
    order: SortOrder,
): DriveItem[] {
    const direction = order === "asc" ? 1 : -1;
    return items.slice().sort((a, b) => {
        if (a.type !== b.type) return a.type === "folder" ? -1 : 1;
        const name = a.name.localeCompare(b.name, undefined, {
            numeric: true,
            sensitivity: "base",
        });
        const value =
            sort === "size"
                ? (a.size || 0) - (b.size || 0)
                : sort === "modified"
                  ? (Date.parse(a.upload_date || "") || 0) -
                    (Date.parse(b.upload_date || "") || 0)
                  : name;
        return value * direction || name || a.id.localeCompare(b.id);
    });
}

import { fileKind } from "../../shared/components";
import type { DriveItem, NodeType } from "../../shared/types";

export type FileFilter = "all" | NodeType;

export const KNOWN_FILE_FILTERS: readonly FileFilter[] = [
    "all",
    "folder",
    "media",
    "docs",
    "audio",
    "other",
];

export function filterGroup(item: DriveItem): FileFilter {
    const kind = fileKind(item.name, item.type === "folder");
    if (kind === "folder") return "folder";
    if (kind === "image" || kind === "video") return "media";
    if (["pdf", "document", "book", "sheet", "slides"].includes(kind))
        return "docs";
    if (kind === "audio") return "audio";
    return "other";
}

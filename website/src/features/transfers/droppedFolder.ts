/** Reads a dropped folder. Every file gets the path that a folder picker gives. */
export async function readDroppedFolder(
    folder: FileSystemDirectoryEntry,
): Promise<File[]> {
    const files: File[] = [];
    const pending = [folder];
    for (let next = pending.pop(); next; next = pending.pop()) {
        const reader = next.createReader();
        for (;;) {
            // Chromium lists at most 100 entries at a time, then an empty list.
            const entries = await new Promise<FileSystemEntry[]>(
                (resolve, reject) => reader.readEntries(resolve, reject),
            );
            if (!entries.length) break;
            for (const entry of entries) {
                if (entry.isDirectory) {
                    pending.push(entry as FileSystemDirectoryEntry);
                    continue;
                }
                const file = await new Promise<File>((resolve, reject) =>
                    (entry as FileSystemFileEntry).file(resolve, reject),
                );
                Object.defineProperty(file, "webkitRelativePath", {
                    value: entry.fullPath.replace(/^\//, ""),
                });
                files.push(file);
            }
        }
    }
    return files;
}

/** One readable line, however many files a selection refuses. */
export function describeRejectedFiles(rejected: string[]): string {
    const shown = rejected.slice(0, 3).join("; ");
    return rejected.length > 3
        ? `${rejected.length} files were not added. ${shown}; and ${rejected.length - 3} more.`
        : shown;
}

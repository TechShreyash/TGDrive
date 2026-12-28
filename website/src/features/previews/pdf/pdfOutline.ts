import type { PDFDocumentProxy } from "pdfjs-dist";

export const MAX_OUTLINE_ENTRIES = 2000;

export interface OutlineEntry {
    id: number;
    title: string;
    /** Where the entry leads inside this PDF, or null for a plain heading. */
    destination: string | unknown[] | null;
    children: OutlineEntry[];
}
export type PdfOutline = { entries: OutlineEntry[]; shortened: boolean };
export type PdfPlace = {
    page: number;
    /** The distance from the top of the page, as a part of its height. */
    top: number;
};

type Item = { title?: unknown; dest?: unknown; items?: unknown };

/** Check the outline of an unknown document. Links to other places are left out. */
export function readOutline(items: unknown): PdfOutline {
    const entries: OutlineEntry[] = [];
    let id = 0;
    let shortened = false;
    // Level by level, so a cut outline still has all its main chapters.
    let level: { items: unknown; target: OutlineEntry[] }[] = [
        { items, target: entries },
    ];
    while (level.length && !shortened) {
        const next: typeof level = [];
        for (const { items: found, target } of level) {
            if (!Array.isArray(found)) continue;
            for (const item of found as Item[]) {
                const destination =
                    typeof item?.dest === "string" || Array.isArray(item?.dest)
                        ? item.dest
                        : null;
                const nested =
                    Array.isArray(item?.items) && item.items.length > 0;
                if (!destination && !nested) continue;
                if (id >= MAX_OUTLINE_ENTRIES) {
                    shortened = true;
                    break;
                }
                const title =
                    typeof item.title === "string"
                        ? item.title.replace(/\s+/g, " ").trim().slice(0, 300)
                        : "";
                const children: OutlineEntry[] = [];
                id += 1;
                target.push({
                    id,
                    title: title || "Untitled",
                    destination,
                    children,
                });
                if (nested) next.push({ items: item.items, target: children });
            }
        }
        level = next;
    }
    return { entries, shortened };
}

/** Find the page of an outline entry; null when the PDF does not have it. */
export async function findPlace(
    document: PDFDocumentProxy,
    destination: string | unknown[],
): Promise<PdfPlace | null> {
    const target: unknown[] | null =
        typeof destination === "string"
            ? await document.getDestination(destination)
            : destination;
    if (!Array.isArray(target)) return null;
    const [reference, mode, first, second] = target;
    const index =
        typeof reference === "number"
            ? reference
            : await document.getPageIndex(
                  reference as Parameters<PDFDocumentProxy["getPageIndex"]>[0],
              );
    if (!Number.isInteger(index) || index < 0 || index >= document.numPages)
        return null;
    const kind = (mode as { name?: unknown } | undefined)?.name;
    const y = kind === "XYZ" ? second : kind === "FitH" ? first : null;
    let top = 0;
    if (typeof y === "number" && Number.isFinite(y)) {
        const viewport = (await document.getPage(index + 1)).getViewport({
            scale: 1,
        });
        const [, distance] = viewport.convertToViewportPoint(0, y);
        top = Math.min(1, Math.max(0, distance / viewport.height)) || 0;
    }
    return { page: index + 1, top };
}

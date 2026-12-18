import type { PdfPosition } from "../progressSchema";

export function pdfResumePage(
    saved: PdfPosition | null,
    pageCount: number,
): number | null {
    return saved && saved.page_count === pageCount ? saved.page_number : null;
}

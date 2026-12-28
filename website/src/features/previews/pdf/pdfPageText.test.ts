// @vitest-environment node
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import {
    getDocument,
    GlobalWorkerOptions,
    type PDFDocumentProxy,
} from "pdfjs-dist";
import { findPlace, readOutline } from "./pdfOutline";
import { readPageText } from "./pdfPageText";
import { countMatches, foldText } from "./pdfText";

/** A small PDF with one line of text for each entry, and an outline. */
function makePdf(pages: string[][], outlined = true): Uint8Array {
    const firstPage = 6;
    const kids = pages.map((_, index) => `${firstPage + index * 2} 0 R`);
    const objects = [
        `<< /Type /Catalog /Pages 2 0 R ${outlined ? "/Outlines 4 0 R" : ""} >>`,
        `<< /Type /Pages /Count ${pages.length} /Kids [${kids.join(" ")}] >>`,
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Type /Outlines /First 5 0 R /Last 5 0 R /Count 1 >>",
        `<< /Title (Second chapter) /Parent 4 0 R /Dest [${kids[1] ?? kids[0]} /XYZ 0 100 null] >>`,
    ];
    pages.forEach((lines, index) => {
        const text = lines
            .map((line, row) => `1 0 0 1 20 ${180 - row * 20} Tm (${line}) Tj`)
            .join(" ");
        const content = `BT /F1 12 Tf ${text} ET`;
        objects.push(
            `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 200] /Contents ${firstPage + index * 2 + 1} 0 R /Resources << /Font << /F1 3 0 R >> >> >>`,
            `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
        );
    });
    let file = "%PDF-1.7\n";
    const offsets = objects.map((object, index) => {
        const offset = file.length;
        file += `${index + 1} 0 obj\n${object}\nendobj\n`;
        return offset;
    });
    const table = file.length;
    file += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
    for (const offset of offsets)
        file += String(offset).padStart(10, "0") + " 00000 n \n";
    file += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${table}\n%%EOF`;
    return new TextEncoder().encode(file);
}

describe("text and outline of a real PDF", () => {
    let document: PDFDocumentProxy;
    beforeAll(async () => {
        // PDF.js expects a browser; this Node.js lacks one of its functions.
        const bytes = Uint8Array.prototype as { toHex?: () => string };
        bytes.toHex ??= function (this: Uint8Array) {
            return Buffer.from(this).toString("hex");
        };
        GlobalWorkerOptions.workerSrc = import.meta
            .resolve("pdfjs-dist/build/pdf.worker.mjs");
        document = await getDocument({
            data: makePdf([
                ["Nothing here"],
                ["The quick brown", "Fox jumps over a fox"],
            ]),
            verbosity: 0,
        }).promise;
    });
    afterAll(() => document?.loadingTask.destroy());

    it("finds words, also across lines", async () => {
        const { signal } = new AbortController();
        const text = await readPageText(document, 2, signal, () => false);
        expect(countMatches(text, foldText("fox"))).toBe(2);
        expect(countMatches(text, foldText("BROWN fox"))).toBe(1);
    });

    it("releases a page after reading, unless it is on the screen", async () => {
        const page = await document.getPage(1);
        const cleanup = vi.spyOn(page, "cleanup");
        const { signal } = new AbortController();
        await readPageText(document, 1, signal, (number) => number === 1);
        expect(cleanup).not.toHaveBeenCalled();
        await readPageText(document, 1, signal, () => false);
        expect(cleanup).toHaveBeenCalledOnce();
    });

    it("stops when the search stops", async () => {
        const controller = new AbortController();
        const reading = readPageText(
            document,
            2,
            controller.signal,
            () => false,
        );
        controller.abort();
        await expect(reading).rejects.toThrow();
    });

    it("leads from the outline to a place on a page", async () => {
        const { entries } = readOutline(await document.getOutline());
        expect(entries).toMatchObject([{ title: "Second chapter" }]);
        expect(await findPlace(document, entries[0]!.destination!)).toEqual({
            page: 2,
            top: 0.5,
        });
        const plain = await getDocument({
            data: makePdf([["One page"]], false),
            verbosity: 0,
        }).promise;
        expect(readOutline(await plain.getOutline()).entries).toEqual([]);
        await plain.loadingTask.destroy();
    });
});

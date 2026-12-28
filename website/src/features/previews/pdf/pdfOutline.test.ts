import { describe, expect, it, vi } from "vitest";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { findPlace, MAX_OUTLINE_ENTRIES, readOutline } from "./pdfOutline";

describe("PDF outline", () => {
    it("keeps entries that lead into the document and their parents", () => {
        const { entries, shortened } = readOutline([
            {
                title: " Part\n one ",
                dest: null,
                items: [{ title: "", dest: "a", items: [] }],
            },
            { title: "A website", dest: null, url: "https://example.test" },
            { title: "Two", dest: [0, { name: "Fit" }] },
        ]);
        expect(shortened).toBe(false);
        expect(entries).toMatchObject([
            {
                title: "Part one",
                destination: null,
                children: [{ title: "Untitled", destination: "a" }],
            },
            { title: "Two", destination: [0, { name: "Fit" }], children: [] },
        ]);
    });

    it.each([null, undefined, "text", [null, 5, {}]])(
        "reads %j as no outline",
        (value) => expect(readOutline(value).entries).toEqual([]),
    );

    it("keeps the main chapters of a very long outline", () => {
        const chapters = Array.from({ length: 300 }, (_, index) => ({
            title: "Chapter " + index,
            dest: "c" + index,
            items: Array(300).fill({ title: "Section", dest: "s", items: [] }),
        }));
        const { entries, shortened } = readOutline(chapters);
        expect(shortened).toBe(true);
        expect(entries).toHaveLength(300);
        const nested = entries.flatMap((entry) => entry.children);
        expect(entries.length + nested.length).toBe(MAX_OUTLINE_ENTRIES);
    });

    it("finds the page and the height of a destination", async () => {
        const document = {
            numPages: 10,
            getDestination: vi.fn(async (name: string) =>
                name === "known" ? [{ num: 7 }, { name: "XYZ" }, 0, 600] : null,
            ),
            getPageIndex: vi.fn(async () => 4),
            getPage: async () => ({
                getViewport: () => ({
                    height: 800,
                    convertToViewportPoint: (x: number, y: number) => [
                        x,
                        800 - y,
                    ],
                }),
            }),
        } as unknown as PDFDocumentProxy;
        const place = (destination: string | unknown[]) =>
            findPlace(document, destination);
        expect(await place("known")).toEqual({ page: 5, top: 0.25 });
        expect(await place("unknown")).toBeNull();
        expect(await place([2, { name: "FitH" }, 400])).toEqual({
            page: 3,
            top: 0.5,
        });
        expect(await place([2, { name: "FitH" }, 9000])).toEqual({
            page: 3,
            top: 0,
        });
        expect(await place([2, { name: "Fit" }])).toEqual({ page: 3, top: 0 });
        expect(await place([10, { name: "Fit" }])).toBeNull();
    });
});

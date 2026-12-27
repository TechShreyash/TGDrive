import { afterEach, describe, expect, it, vi } from "vitest";
import {
    getDocument,
    OPS,
    type PDFPageProxy,
} from "pdfjs-dist/legacy/build/pdf.mjs";

vi.mock("pdfjs-dist", () => ({ OPS }));
const { hasDroppedImage, largestImagePixels, lostPageImage } =
    await import("./pdfImages");

afterEach(() => vi.unstubAllGlobals());

const stream = (entries: string, body: string) =>
    `<< ${entries} /Length ${body.length} >>\nstream\n${body}\nendstream`;

/** A one-page PDF with a grey image one pixel high. */
function pdf(content: string, imageWidth: number) {
    const objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /XObject << /Im0 5 0 R >> /Font << /F1 6 0 R >> >> >>",
        stream("", content),
        stream(
            `/Type /XObject /Subtype /Image /Width ${imageWidth} /Height 1 /ColorSpace /DeviceGray /BitsPerComponent 8`,
            " ".repeat(imageWidth),
        ),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ];
    let file = "%PDF-1.7\n";
    const offsets = objects.map((object, index) => {
        const offset = file.length;
        file += `${index + 1} 0 obj\n${object}\nendobj\n`;
        return `${String(offset).padStart(10, "0")} 00000 n \n`;
    });
    const table = file.length;
    file += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.join("")}`;
    file += `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${table}\n%%EOF`;
    return new TextEncoder().encode(file);
}

async function openPage(content: string, imageWidth: number) {
    const loaded = await getDocument({
        data: pdf(content, imageWidth),
        maxImageSize: 100,
        verbosity: 0,
    }).promise;
    return loaded.getPage(1);
}

const SCAN = "q 612 0 0 792 0 0 cm /Im0 Do Q";
const HIDDEN_TEXT = " BT /F1 12 Tf 3 Tr 10 10 Td (text) Tj ET";

describe("a page whose image PDF.js left out", () => {
    it.each([
        ["an image above the limit", SCAN, 200, true],
        ["such a scan with hidden text", SCAN + HIDDEN_TEXT, 200, true],
        ["an image within the limit", SCAN, 50, false],
        ["an empty page", "q 1 0 0 1 0 0 cm Q", 50, false],
    ])("recognizes %s", async (_name, content, width, dropped) => {
        const page = await openPage(content, width);
        expect(hasDroppedImage(await page.getOperatorList())).toBe(dropped);
    });

    function canvas(pixels: number[]) {
        const context = {
            drawImage: vi.fn(),
            getImageData: () => ({
                data: new Uint8ClampedArray(new Uint32Array(pixels).buffer),
            }),
        };
        return {
            width: 100,
            height: 100,
            ownerDocument: {
                createElement: () => ({ getContext: () => context }),
            },
        } as unknown as HTMLCanvasElement;
    }

    it("reads a page again only when nothing was drawn on it", async () => {
        const page = (await openPage(SCAN, 200)) as unknown as PDFPageProxy;
        const read = vi.spyOn(page, "getOperatorList");
        expect(await lostPageImage(page, canvas([1, 1, 2]))).toBe(false);
        expect(read).not.toHaveBeenCalled();
        expect(await lostPageImage(page, canvas([1, 1, 1]))).toBe(true);
    });

    it("allows a 600 dpi A4 scan except on touch devices", () => {
        const matchMedia = vi.fn(() => ({ matches: false }));
        vi.stubGlobal("window", { matchMedia });
        expect(largestImagePixels()).toBeGreaterThan(4960 * 7016);
        matchMedia.mockReturnValue({ matches: true });
        expect(largestImagePixels()).toBe(16 * 1024 ** 2);
    });
});

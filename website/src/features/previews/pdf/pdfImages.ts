import { OPS, type PDFPageProxy } from "pdfjs-dist";

/** A4 scanned at 600 dpi has 34.8 million pixels. */
const DESKTOP_IMAGE_PIXELS = 40 * 1024 ** 2;
const TOUCH_IMAGE_PIXELS = 16 * 1024 ** 2;
const IMAGE_OPERATORS = new Set(
    Object.entries(OPS)
        .filter(([name]) => /^paint.*Image/.test(name))
        .map(([, operator]) => operator),
);
/** An image is a unit square stretched to its size on the page, in points. */
const MIN_IMAGE_AREA = 72 * 72;

/** PDF.js drops larger images. Decoding needs about four bytes per pixel. */
export function largestImagePixels(): number {
    return window.matchMedia("(pointer: coarse)").matches
        ? TOUCH_IMAGE_PIXELS
        : DESKTOP_IMAGE_PIXELS;
}

/** PDF.js only logs a dropped image: its placement stays, its drawing does not. */
export function hasDroppedImage(operators: {
    fnArray: number[];
    argsArray: unknown[];
}): boolean {
    return (
        !operators.fnArray.some((operator) => IMAGE_OPERATORS.has(operator)) &&
        operators.fnArray.some((operator, index) => {
            if (operator !== OPS.transform) return false;
            const [a = 0, b = 0, c = 0, d = 0] = operators.argsArray[
                index
            ] as ArrayLike<number> & Iterable<number>;
            return Math.abs(a * d - b * c) >= MIN_IMAGE_AREA;
        })
    );
}

/** One colour all over, judged on a small copy. */
function isBlank(canvas: HTMLCanvasElement): boolean {
    const sample = canvas.ownerDocument.createElement("canvas");
    sample.width = 64;
    sample.height = 64;
    const context = sample.getContext("2d", { willReadFrequently: true });
    if (!context || !canvas.width || !canvas.height) return false;
    context.drawImage(canvas, 0, 0, sample.width, sample.height);
    const pixels = new Uint32Array(
        context.getImageData(0, 0, sample.width, sample.height).data.buffer,
    );
    return pixels.every((pixel) => pixel === pixels[0]);
}

/** Whether a page came out empty because its image was left out. */
export async function lostPageImage(
    page: PDFPageProxy,
    canvas: HTMLCanvasElement,
): Promise<boolean> {
    // Only an empty page is worth reading twice.
    if (!isBlank(canvas)) return false;
    try {
        return hasDroppedImage(await page.getOperatorList());
    } catch {
        return false;
    }
}

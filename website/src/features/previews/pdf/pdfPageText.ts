import type { PDFDocumentProxy } from "pdfjs-dist";
import { foldText, joinRuns, matchParts, type TextRun } from "./pdfText";

/** No real page has more; a damaged one could. */
const MAX_PAGE_CHARACTERS = 500_000;
/** A page full of matches stays quick to draw. The current one always shows. */
export const MAX_PAGE_MARKS = 1000;

/** The text of one page, prepared for searching. */
export async function readPageText(
    document: PDFDocumentProxy,
    number: number,
    signal: AbortSignal,
    isShown: (page: number) => boolean,
): Promise<string> {
    const page = await document.getPage(number);
    signal.throwIfAborted();
    const reader = page.streamTextContent().getReader();
    const stop = () => void reader.cancel(signal.reason).catch(() => {});
    signal.addEventListener("abort", stop, { once: true });
    const runs: TextRun[] = [];
    let characters = 0;
    try {
        while (characters < MAX_PAGE_CHARACTERS) {
            const { value, done } = await reader.read();
            signal.throwIfAborted();
            if (done) break;
            for (const { str, hasEOL } of value.items) {
                if (typeof str !== "string") continue;
                runs.push({ str, hasEOL });
                characters += str.length + 1;
            }
        }
    } finally {
        signal.removeEventListener("abort", stop);
        if (characters >= MAX_PAGE_CHARACTERS) stop();
        // A page on the screen releases its memory when it leaves it.
        if (!isShown(number)) page.cleanup();
    }
    return foldText(joinRuns(runs));
}

/** The drawn, invisible text of a page: one element for each run. */
export type DrawnText = { elements: HTMLElement[]; runs: TextRun[] };

/** Mark the matches on a page. Returns the current one and how to undo it. */
export function markMatches(
    { elements, runs }: DrawnText,
    needle: string,
    current: number | null,
): { current: HTMLElement | null; clear: () => void } {
    const parts = new Map<
        number,
        { from: number; to: number; current: boolean }[]
    >();
    for (const [index, match] of matchParts(runs, needle).entries()) {
        if (index >= MAX_PAGE_MARKS && index !== current) continue;
        for (const { run, from, to } of match) {
            const others = parts.get(run) ?? [];
            others.push({ from, to, current: index === current });
            parts.set(run, others);
        }
    }
    let first: HTMLElement | null = null;
    const changed: number[] = [];
    for (const [run, marks] of parts) {
        const element = elements[run];
        const text = runs[run]?.str ?? "";
        if (!element) continue;
        const nodes: (string | HTMLElement)[] = [];
        let done = 0;
        for (const { from, to, current: isCurrent } of marks) {
            if (from > done) nodes.push(text.slice(done, from));
            const mark = element.ownerDocument.createElement("mark");
            mark.textContent = text.slice(from, to);
            if (isCurrent) {
                mark.className = "pdf-match-current";
                first ??= mark;
            }
            nodes.push(mark);
            done = to;
        }
        if (done < text.length) nodes.push(text.slice(done));
        element.replaceChildren(...nodes);
        changed.push(run);
    }
    return {
        current: first,
        clear() {
            for (const run of changed)
                elements[run]?.replaceChildren(runs[run]?.str ?? "");
        },
    };
}

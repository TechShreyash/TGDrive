import { countMatches, foldText } from "./pdfText";

/** Enough to be useful; more would only cost time and memory. */
export const MAX_MATCHES = 10_000;
/** Characters of page text kept for the next search: a book of 1,000 pages. */
export const MAX_KEPT_CHARACTERS = 4_000_000;
export const MAX_QUERY_CHARACTERS = 200;
/** Work on the main thread before other work gets a turn. */
const SLICE_MS = 10;
const REPORT_MS = 200;
/** Never the same twice, also after the document was opened again. */
let visits = 0;

export type PdfMatch = {
    page: number;
    /** Which match on that page, from 0. */
    index: number;
    /** Changes whenever the reader should be taken to the match. */
    visit: number;
};
export type PdfSearchState = {
    /** The query as it is compared, or "" before a search. */
    needle: string;
    total: number;
    /** The place of the current match among all of them, from 1. */
    ordinal: number;
    current: PdfMatch | null;
    searching: boolean;
    /** There are more matches than are counted. */
    capped: boolean;
    /** Pages whose text could not be read. */
    unreadable: number;
    /** False when no page has text, as in a scan. */
    hasText: boolean;
};
export const NO_SEARCH: PdfSearchState = {
    needle: "",
    total: 0,
    ordinal: 0,
    current: null,
    searching: false,
    capped: false,
    unreadable: 0,
    hasText: false,
};

/**
 * Searches one page after the other, beginning with the page on the screen.
 * It keeps a number for each page and a bounded amount of text.
 */
export class PdfSearch {
    private counts: Uint16Array;
    private texts = new Map<number, string>();
    private keptCharacters = 0;
    private running: AbortController | null = null;
    private state = NO_SEARCH;
    private first = 1;
    /** Pages searched, counted from the first one. */
    private searched = 0;
    /** The reader asked for the next match before it was found. */
    private wantsNext = false;

    constructor(
        private pages: number,
        private readPage: (
            page: number,
            signal: AbortSignal,
        ) => Promise<string>,
        private onChange: (state: PdfSearchState) => void,
    ) {
        this.counts = new Uint16Array(pages + 1);
    }

    start(query: string, firstPage: number): void {
        const needle = foldText(query.slice(0, MAX_QUERY_CHARACTERS)).trim();
        if (needle && needle === this.state.needle) return;
        this.stop();
        this.counts.fill(0);
        this.first = Math.min(this.pages, Math.max(1, firstPage));
        this.searched = 0;
        this.wantsNext = false;
        if (!needle) {
            this.report(NO_SEARCH);
            return;
        }
        this.report({ ...NO_SEARCH, needle, searching: true });
        this.running = new AbortController();
        void this.run(needle, this.running.signal);
    }

    /** Forget the query, but keep the text for the next search. */
    clear(): void {
        this.start("", 1);
    }

    close(): void {
        this.stop();
        this.texts.clear();
        this.keptCharacters = 0;
        this.onChange = () => {};
    }

    move(step: 1 | -1): void {
        const { current, searching } = this.state;
        if (!current) return;
        this.wantsNext = false;
        const index = current.index + step;
        if (index >= 0 && index < this.countOn(current.page)) {
            this.visit(current.page, index);
            return;
        }
        const place = this.placeOf(current.page);
        for (let offset = 1; offset <= this.pages; offset++) {
            const next = (place + step * offset + this.pages * 2) % this.pages;
            if (step > 0 && searching && next >= this.searched) {
                this.wantsNext = true;
                return;
            }
            const page = this.pageAt(next);
            const count = this.countOn(page);
            if (!count) continue;
            this.visit(page, step > 0 ? 0 : count - 1);
            return;
        }
    }

    private stop(): void {
        this.running?.abort();
        this.running = null;
    }

    private pageAt(place: number): number {
        return ((this.first - 1 + place) % this.pages) + 1;
    }

    private placeOf(page: number): number {
        return (page - this.first + this.pages) % this.pages;
    }

    private countOn(page: number): number {
        return this.counts[page] ?? 0;
    }

    private visit(page: number, index: number): void {
        visits += 1;
        this.report({
            ...this.state,
            current: { page, index, visit: visits },
        });
    }

    private report(state: PdfSearchState): void {
        let ordinal = 0;
        if (state.current) {
            ordinal = state.current.index + 1;
            for (let page = 1; page < state.current.page; page++)
                ordinal += this.countOn(page);
        }
        this.state = { ...state, ordinal };
        this.onChange(this.state);
    }

    private async run(needle: string, signal: AbortSignal): Promise<void> {
        let total = 0;
        let unreadable = 0;
        let hasText = false;
        let slice = performance.now();
        let reported = slice;
        for (let place = 0; place < this.pages; place++) {
            const page = this.pageAt(place);
            let text = "";
            try {
                text = await this.textOf(page, signal);
            } catch {
                unreadable += 1;
            }
            if (signal.aborted) return;
            hasText ||= text.trim() !== "";
            const count = countMatches(text, needle, MAX_MATCHES - total);
            this.counts[page] = count;
            this.searched = place + 1;
            total += count;
            const now = performance.now();
            const progress = { total, unreadable, hasText };
            if (count && (!this.state.current || this.wantsNext)) {
                this.wantsNext = false;
                this.state = { ...this.state, ...progress };
                this.visit(page, 0);
                reported = now;
            } else if (now - reported >= REPORT_MS) {
                this.report({ ...this.state, ...progress });
                reported = now;
            }
            if (total >= MAX_MATCHES) break;
            if (now - slice >= SLICE_MS) {
                await new Promise((resolve) => setTimeout(resolve));
                if (signal.aborted) return;
                slice = performance.now();
            }
        }
        const wrap = this.wantsNext;
        this.report({
            ...this.state,
            total,
            unreadable,
            hasText,
            searching: false,
            capped: total >= MAX_MATCHES,
        });
        // Nothing followed the last match, so go on from the first one.
        if (wrap) this.move(1);
    }

    private async textOf(page: number, signal: AbortSignal): Promise<string> {
        const kept = this.texts.get(page);
        if (kept !== undefined) return kept;
        const text = await this.readPage(page, signal);
        signal.throwIfAborted();
        this.texts.set(page, text);
        this.keptCharacters += text.length;
        for (const [oldest, old] of this.texts) {
            if (this.keptCharacters <= MAX_KEPT_CHARACTERS) break;
            this.texts.delete(oldest);
            this.keptCharacters -= old.length;
        }
        return text;
    }
}

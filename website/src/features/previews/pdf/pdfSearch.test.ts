import { afterEach, describe, expect, it, vi } from "vitest";
import { searchSummary } from "./PdfFindBar";
import {
    MAX_KEPT_CHARACTERS,
    MAX_MATCHES,
    NO_SEARCH,
    PdfSearch,
    type PdfSearchState,
} from "./pdfSearch";

function setup(
    texts: string[],
    read = async (page: number, _signal: AbortSignal) => texts[page - 1] ?? "",
) {
    let state = NO_SEARCH;
    const reader = vi.fn(read);
    const search = new PdfSearch(texts.length, reader, (next) => {
        state = next;
    });
    return {
        search,
        reader,
        state: () => state,
        at: () =>
            state.current &&
            ([state.current.page, state.current.index] as const),
        done: () => vi.waitFor(() => expect(state.searching).toBe(false)),
    };
}

afterEach(() => vi.restoreAllMocks());

describe("PDF search", () => {
    it("starts at the open page and moves through all matches in a circle", async () => {
        const { search, reader, state, at, done } = setup([
            "cat",
            "",
            "cat cat",
            "dog",
            "a cat",
        ]);
        search.start("Cat", 3);
        await done();
        expect(reader.mock.calls.map(([page]) => page)).toEqual([
            3, 4, 5, 1, 2,
        ]);
        expect(state().total).toBe(4);
        const seen = [[...at()!, state().ordinal]];
        for (let step = 0; step < 4; step++) {
            search.move(1);
            seen.push([...at()!, state().ordinal]);
        }
        expect(seen).toEqual([
            [3, 0, 2],
            [3, 1, 3],
            [5, 0, 4],
            [1, 0, 1],
            [3, 0, 2],
        ]);
        search.move(-1);
        expect(at()).toEqual([1, 0]);
        search.move(-1);
        expect(at()).toEqual([5, 0]);
        search.move(-1);
        expect(at()).toEqual([3, 1]);
    });

    it("visits the only match again, so the reader returns to it", async () => {
        const { search, state, done } = setup(["", "cat"]);
        search.start("cat", 1);
        await done();
        const { visit } = state().current!;
        search.move(1);
        expect(state().current).toMatchObject({ page: 2, index: 0 });
        expect(state().current!.visit).not.toBe(visit);
    });

    it("waits for pages that are still being read before it goes on", async () => {
        const waiting: ((text: string) => void)[] = [];
        const { search, state, at } = setup(
            ["", "", ""],
            () => new Promise((resolve) => waiting.push(resolve)),
        );
        search.start("cat", 1);
        waiting[0]!("cat");
        await vi.waitFor(() => expect(at()).toEqual([1, 0]));
        search.move(1);
        expect(at()).toEqual([1, 0]);
        await vi.waitFor(() => expect(waiting).toHaveLength(2));
        waiting[1]!("");
        await vi.waitFor(() => expect(waiting).toHaveLength(3));
        waiting[2]!("cat");
        await vi.waitFor(() => expect(at()).toEqual([3, 0]));
        expect(state()).toMatchObject({ total: 2, ordinal: 2 });
    });

    it("reads no page before there is a query, and one page at a time", async () => {
        let running = 0;
        let most = 0;
        const { search, reader, done } = setup(
            Array(30).fill("cat"),
            async () => {
                most = Math.max(most, ++running);
                await Promise.resolve();
                running -= 1;
                return "cat";
            },
        );
        search.start("  ", 1);
        expect(reader).not.toHaveBeenCalled();
        search.start("cat", 1);
        await done();
        expect(most).toBe(1);
        // The text is kept, so another word needs no read.
        search.start("at", 1);
        await done();
        expect(reader).toHaveBeenCalledTimes(30);
    });

    it("drops a search when the query changes or the search closes", async () => {
        const signals: AbortSignal[] = [];
        const { search, state } = setup(["", ""], (_page, signal) => {
            signals.push(signal);
            return new Promise(() => {});
        });
        search.start("cat", 1);
        search.start("dog", 1);
        expect(signals[0]!.aborted).toBe(true);
        expect(state().needle).toBe("dog");
        search.clear();
        expect(signals[1]!.aborted).toBe(true);
        expect(state()).toMatchObject(NO_SEARCH);
    });

    it("keeps a bounded amount of text", async () => {
        const size = MAX_KEPT_CHARACTERS / 4;
        const text = "x".repeat(size);
        const { search, reader, done } = setup(Array(6).fill(text));
        search.start("cat", 1);
        await done();
        expect(
            (search as unknown as { keptCharacters: number }).keptCharacters,
        ).toBeLessThanOrEqual(MAX_KEPT_CHARACTERS);
        search.start("dog", 5);
        await done();
        // Pages 5 and 6 were still there.
        expect(reader.mock.calls.slice(6).map(([page]) => page)).toEqual([
            1, 2, 3, 4,
        ]);
    });

    it("stops counting at the limit", async () => {
        const { search, reader, state, done } = setup(
            Array(9).fill("a".repeat(MAX_MATCHES / 4)),
        );
        search.start("a", 1);
        await done();
        expect(state()).toMatchObject({ total: MAX_MATCHES, capped: true });
        expect(reader).toHaveBeenCalledTimes(4);
        expect(searchSummary(state())).toMatch(/^1 of 10.?000\+$/);
    });

    it("goes on after a page without readable text", async () => {
        const { search, state, done } = setup(["", "", ""], async (page) => {
            if (page === 2) throw new Error("damaged");
            return "cat";
        });
        search.start("cat", 1);
        await done();
        expect(state()).toMatchObject({ total: 2, unreadable: 1 });
    });

    it("tells a scan from a text without matches", async () => {
        for (const [text, summary] of [
            ["", "No text to search"],
            ["words", "No matches"],
        ] as const) {
            const { search, state, done } = setup([text, text]);
            search.start("cat", 1);
            await done();
            expect(searchSummary(state() satisfies PdfSearchState)).toBe(
                summary,
            );
        }
    });
});

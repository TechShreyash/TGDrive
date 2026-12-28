import { describe, expect, it } from "vitest";
import { markMatches, type DrawnText, MAX_PAGE_MARKS } from "./pdfPageText";
import {
    countMatches,
    foldText,
    joinRuns,
    matchParts,
    type TextRun,
} from "./pdfText";

const found = (runs: TextRun[], query: string) =>
    matchParts(runs, foldText(query).trim()).map((parts) =>
        parts.map(({ run, from, to }) => runs[run]!.str.slice(from, to)),
    );

describe("PDF text search", () => {
    it.each([
        ["Übersicht", "ubersicht"],
        ["U\u0308bersicht", "ubersicht"],
        ["don\u2019t \u201cstop\u201d", 'don\'t "stop"'],
        ["1990\u20131995", "1990-1995"],
        ["one \n\t two", "one two"],
        ["syl\u00adlable", "syllable"],
        ["İstanbul", "istanbul"],
        ["한국어 किताब", "한국어 किताब"],
    ])("reads %j as %j", (text, folded) => {
        expect(foldText(text)).toBe(folded);
    });

    it("finds a phrase across pieces and lines", () => {
        const runs = [
            { str: "A long sen" },
            { str: "tence", hasEOL: true },
            { str: "goes on. " },
            { str: "" },
            { str: "Sentence GOES" },
        ];
        expect(found(runs, "sentence  goes")).toEqual([
            ["sen", "tence", "goes"],
            ["Sentence GOES"],
        ]);
        expect(found(runs, "missing")).toEqual([]);
        expect(found(runs, " ")).toEqual([]);
    });

    it("marks the original characters behind an accent or a long space", () => {
        const runs = [{ str: "x  cafe\u0301   noir y" }];
        expect(found(runs, "CAFÉ noir")).toEqual([["cafe\u0301   noir"]]);
        expect(found(runs, "cafe")).toEqual([["cafe\u0301"]]);
    });

    it("counts the matches it can mark", () => {
        const runs = Array.from({ length: 50 }, (_, index) => ({
            str: "aaaa bİb ",
            hasEOL: index % 3 === 0,
        }));
        for (const needle of ["a", "aa", "b", "a b"])
            expect(matchParts(runs, needle)).toHaveLength(
                countMatches(foldText(joinRuns(runs)), needle),
            );
        expect(countMatches("aaaa", "a", 3)).toBe(3);
    });
});

/** As much of an element as marking needs; this suite runs without a browser. */
class FakeElement {
    className = "";
    children: (string | FakeElement)[] = [];
    ownerDocument = { createElement: () => new FakeElement() };
    set textContent(value: string) {
        this.children = [value];
    }
    replaceChildren(...nodes: (string | FakeElement)[]) {
        this.children = nodes;
    }
    show(): string {
        return this.children
            .map((child) =>
                typeof child === "string"
                    ? child
                    : `${child.className ? "{" : "["}${child.show()}${child.className ? "}" : "]"}`,
            )
            .join("");
    }
}

function draw(strings: string[]) {
    const elements = strings.map((text) => {
        const element = new FakeElement();
        element.textContent = text;
        return element;
    });
    return {
        elements,
        drawn: {
            elements: elements as unknown as HTMLElement[],
            runs: strings.map((str) => ({ str })),
        } satisfies DrawnText,
    };
}

describe("marks on a page", () => {
    it("marks every match, the current one differently, and restores the text", () => {
        const { elements, drawn } = draw(["one two one", " tw", "o <b>"]);
        const marks = markMatches(drawn, "two", 1);
        expect(elements.map((element) => element.show())).toEqual([
            "one [two] one",
            " {tw}",
            "{o} <b>",
        ]);
        expect(marks.current).toBe(elements[1]!.children[1]);
        marks.clear();
        expect(elements.map((element) => element.show())).toEqual([
            "one two one",
            " tw",
            "o <b>",
        ]);
    });
    it("limits the marks but always shows the current match", () => {
        const { elements, drawn } = draw(["a".repeat(MAX_PAGE_MARKS + 50)]);
        const marks = markMatches(drawn, "a", MAX_PAGE_MARKS + 20);
        expect(marks.current).not.toBeNull();
        expect(
            elements[0]!.children.filter((child) => typeof child !== "string"),
        ).toHaveLength(MAX_PAGE_MARKS + 1);
    });
});

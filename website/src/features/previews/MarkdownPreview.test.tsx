import { describe, expect, it } from "vitest";
import { MantineProvider } from "@mantine/core";
import { renderToStaticMarkup } from "react-dom/server";
import MarkdownPreview from "./MarkdownPreview";
import { isCostlyMarkdown } from "./markdownCost";

const render = (text: string) =>
    renderToStaticMarkup(
        <MantineProvider>
            <MarkdownPreview text={text} name="notes.md" />
        </MantineProvider>,
    );

const section = `## Release 1.2

Some words with **bold** text, a [link](https://example.test) and \`code\`.

- An item with *some* emphasis
- Another item, which has \`code\` in it

> A quoted remark about the release.

`;

describe("Markdown that could freeze the page", () => {
    it.each([
        ["thousands of nested quotes", ">".repeat(3000) + " x"],
        ["deeply nested lists", "- ".repeat(200) + "x"],
        ["unmatched emphasis", "**a_ ".repeat(6000)],
        ["unfinished comments", " - a<!--".repeat(2000)],
        ["nested images", "![".repeat(3000) + "](a)".repeat(3000)],
        ["many empty quotes", ">\n\n".repeat(6000)],
        ["more than 64 KiB of text", "word ".repeat(14_000)],
    ])("recognizes %s", (_name, text) => {
        expect(isCostlyMarkdown(text)).toBe(true);
        const html = render(text);
        expect(html).toContain('aria-label="Source of notes.md"');
        expect(html).toContain("could slow down this page");
        expect(html).toContain("Show rendered");
    });

    it.each([
        [
            "a long document",
            section.repeat(Math.floor(60_000 / section.length)),
        ],
        ["a short one full of marks", "* **a** _b_ `c` [d](e)\n".repeat(150)],
        ["a rule", "-".repeat(500)],
        ["a table", "| 1 | 2 | 3 |\n".repeat(2000)],
    ])("still renders %s", (_name, text) => {
        expect(isCostlyMarkdown(text)).toBe(false);
    });

    it("renders ordinary Markdown at once", () => {
        const html = render(section);
        expect(html).toContain("<h2>Release 1.2</h2>");
        expect(html).toContain("Show source");
        expect(html).not.toContain("could slow down");
    });
});

/** The rendered document without the toolbar around it. */
const body = (text: string) =>
    /<article[^>]*>(.*)<\/article>/s.exec(render(text))?.[1] ?? "";

describe("Tables, task lists and strikethrough", () => {
    it("renders a table with alignment, inline marks and missing cells", () => {
        const html = body(
            [
                "Before the table",
                "| Name | Size | Note |",
                "|:--|--:|:-:|",
                "| **a** | 1 | `x\\|y` |",
                "| # not a heading | 2 |",
                "| c | 3 | d | dropped |",
                "",
                "After it",
            ].join("\n"),
        );
        expect(html).toContain("<p>Before the table</p>");
        expect(html).toContain("<p>After it</p>");
        expect(html.match(/<th[ >]/g)).toHaveLength(3);
        expect(html.match(/<td[ >]/g)).toHaveLength(9);
        expect(html).toContain('<th style="text-align:right">Size</th>');
        expect(html).toContain("<strong>a</strong>");
        expect(html).toContain("<code>x|y</code>");
        expect(html).toContain("# not a heading</td>");
        expect(html).not.toContain("dropped");
        expect(html).toContain('role="region" aria-label="Table" tabindex="0"');
    });

    it("finds tables in quotes and lists", () => {
        for (const text of [
            "> | a | b |\n> |---|---|\n> | 1 | 2 |",
            "- | a | b |\n  |---|---|\n  | 1 | 2 |",
        ]) {
            const html = body(text);
            expect(html.match(/<th[ >]/g)).toHaveLength(2);
            expect(html).toContain("<td>1</td><td>2</td>");
            expect(html).not.toContain("&gt;");
        }
    });

    it("leaves text with pipes alone when it is not a table", () => {
        for (const text of [
            "a | b\nc | d",
            "| a | b |\n| --- |",
            "| a | b |\n| --- | x |",
            "```\n| a |\n|---|\n```",
        ])
            expect(body(text)).not.toContain("<table");
    });

    it("renders task lists with their state", () => {
        const html = body("- [x] **Done** thing\n- [ ] Open\n- [y] Plain\n");
        expect(html.match(/type="checkbox"/g)).toHaveLength(2);
        expect(html).toMatch(/aria-label="Done"[^>]*> <strong>Done<\/strong>/);
        expect(html).toMatch(/aria-label="To do"[^>]*> Open/);
        expect(html).toContain("[y] Plain");
        expect(html).not.toContain("[x]");
    });

    it("strikes text through only between two marks", () => {
        expect(body("a ~~b **c** d~~ e")).toBe(
            "<p>a <del>b <strong>c</strong> d</del> e</p>",
        );
        expect(body("## ~~Old~~ New")).toContain("<del>Old</del> New");
        expect(body("| a |\n|---|\n| ~~b~~ |")).toContain("<del>b</del>");
        for (const text of ["a ~~b", "a ~~ b ~~ c", "\\~~b~~", "`~~b~~`"])
            expect(body(text)).not.toContain("<del>");
        expect(body("a ~~b")).toBe("<p>a ~~b</p>");
    });

    it("keeps links and images inert and drops HTML inside cells", () => {
        const html = body(
            "| a |\n|---|\n| [t](https://example.test/x) ![p](https://example.test/y) <b onclick=1>z</b> |",
        );
        expect(html).toContain("<span>t</span> <span>p</span>");
        expect(html).not.toMatch(/example\.test|onclick|<b|<a|<img/);
    });

    it("renders the largest automatic table quickly", () => {
        const row = "| `a` | **b** | c |\n";
        const text = "| 1 | 2 | 3 |\n|---|---|---|\n" + row.repeat(700);
        expect(isCostlyMarkdown(text)).toBe(false);
        const started = performance.now();
        expect(body(text).match(/<tr>/g)).toHaveLength(701);
        expect(performance.now() - started).toBeLessThan(2000);
    });
});

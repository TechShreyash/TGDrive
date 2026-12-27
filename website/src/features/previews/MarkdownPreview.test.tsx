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

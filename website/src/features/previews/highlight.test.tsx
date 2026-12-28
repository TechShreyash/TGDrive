import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { displayText, Tokens } from "./CodeText";
import {
    MAX_TOKENS,
    canHighlight,
    highlight,
    type Token,
    type TokenKind,
} from "./highlight";

const plain = (tokens: Token[]) =>
    tokens
        .map((token) => (typeof token === "string" ? token : token[1]))
        .join("");
/** The pieces of one colour. The text itself must always stay complete. */
const pick = (text: string, language: string, kind: TokenKind) => {
    const tokens = highlight(text, language);
    expect(plain(tokens)).toBe(text);
    return tokens.flatMap((token) =>
        typeof token !== "string" && token[0] === kind ? [token[1]] : [],
    );
};

describe("syntax colours", () => {
    it("reads JavaScript with templates, patterns and divisions", () => {
        const code = [
            "// note",
            "const total = a / b / 2; /* two",
            "lines */ const path = /['\"`]\\/x/g;",
            "return `sum ${ {a: `in ${b}`}.a } end` + 'done';",
            "const item = { type: 'x' }; item.class;",
        ].join("\n");
        expect(pick(code, "typescript", "comment")).toEqual([
            "// note",
            "/* two\nlines */",
        ]);
        expect(pick(code, "typescript", "string")).toEqual([
            "/['\"`]\\/x/g",
            "`sum ${",
            "`in ${",
            "}`",
            "} end`",
            "'done'",
            "'x'",
        ]);
        expect(pick(code, "typescript", "keyword")).toEqual([
            "const",
            "const",
            "return",
            "const",
        ]);
        expect(pick(code, "typescript", "number")).toEqual(["2"]);
    });

    it("does not take closing JSX tags for a pattern", () => {
        const code = "<p>{a} <b>one</b> and <i>two</i> <br /> {b} <hr /></p>";
        expect(pick(code, "javascript", "string")).toEqual([]);
    });

    it("reads Python with long strings and decorators", () => {
        const code =
            '@cached\ndef run(x):\n    """Doc\n    # text"""\n    # why\n    return None';
        expect(pick(code, "python", "name")).toEqual(["@cached"]);
        expect(pick(code, "python", "string")).toEqual([
            '"""Doc\n    # text"""',
        ]);
        expect(pick(code, "python", "comment")).toEqual(["# why"]);
        expect(pick(code, "python", "keyword")).toEqual([
            "def",
            "return",
            "None",
        ]);
    });

    it("tells the keys of JSON, YAML and TOML from their values", () => {
        const json = '{"name": "x: y", "size": -1.5e3, "ok": true}';
        expect(pick(json, "json", "name")).toEqual([
            '"name"',
            '"size"',
            '"ok"',
        ]);
        expect(pick(json, "json", "string")).toEqual(['"x: y"']);
        expect(pick(json, "json", "number")).toEqual(["1.5e3"]);

        const yaml =
            "date: 2026-12-28\n- name: don't stop\n  port: 80 # web\n  url: http://a.test/#b\n";
        expect(pick(yaml, "yaml", "name")).toEqual([
            "date",
            "name",
            "port",
            "url",
        ]);
        expect(pick(yaml, "yaml", "string")).toEqual([]);
        expect(pick(yaml, "yaml", "number")).toEqual(["80"]);
        expect(pick(yaml, "yaml", "comment")).toEqual(["# web"]);

        const toml = "[tool.x]\nname = 'a'\n";
        expect(pick(toml, "toml", "name")).toEqual(["[tool.x]", "name"]);
    });

    it("reads shell, SQL, CSS and Rust", () => {
        const shell = 'if [ "$#" -gt 1 ]; then echo $HOME; fi # end';
        expect(pick(shell, "shell", "keyword")).toEqual(["if", "then", "fi"]);
        expect(pick(shell, "shell", "comment")).toEqual(["# end"]);
        expect(pick(shell, "shell", "name")).toEqual(["$HOME"]);
        const sql = "SELECT 'it''s' FROM t -- all";
        expect(pick(sql, "sql", "keyword")).toEqual(["SELECT", "FROM"]);
        expect(pick(sql, "sql", "comment")).toEqual(["-- all"]);
        const css = "@media print {\n  margin-top: 10px !important;\n}";
        expect(pick(css, "css", "keyword")).toEqual(["@media", "!important"]);
        expect(pick(css, "css", "name")).toEqual(["margin-top"]);
        expect(pick(css, "css", "number")).toEqual(["10px"]);
        // A lifetime is not the start of a character.
        const rust = "fn f<'a>(x: &'a str) { let c = '\"'; }";
        expect(pick(rust, "rust", "string")).toEqual(["'\"'"]);
    });

    it("reads tags and leaves a page's script plain", () => {
        const html =
            '<!-- top --><a href="x" title=y>it\'s</a><script>let a = "<b>";</script>';
        expect(pick(html, "html", "comment")).toEqual(["<!-- top -->"]);
        expect(pick(html, "html", "name")).toEqual(["href", "title"]);
        expect(pick(html, "html", "string")).toEqual(['"x"']);
        expect(pick(html, "html", "keyword")).toEqual([
            "<a",
            ">",
            "</a",
            ">",
            "<script",
            ">",
            "</script",
            ">",
        ]);
    });

    it("never closes what the file leaves open", () => {
        expect(pick('say "hello\nnext "line"', "c", "string")).toEqual([
            '"line"',
        ]);
        expect(pick("a = `never", "javascript", "string")).toEqual([]);
        expect(pick("/* open", "c", "comment")).toEqual(["/* open"]);
    });

    it("keeps text and unknown languages plain", () => {
        for (const language of [
            "text",
            "csv",
            "latex",
            "toString",
            undefined,
        ]) {
            expect(canHighlight(language)).toBe(false);
            expect(highlight("if (x) 'y'", language)).toEqual(["if (x) 'y'"]);
        }
    });

    it("stops colouring a file with more pieces than the page can draw", () => {
        const code = "x = 1\n".repeat(MAX_TOKENS + 500);
        const tokens = highlight(code, "python");
        expect(
            tokens.filter((token) => typeof token !== "string"),
        ).toHaveLength(MAX_TOKENS);
        expect(plain(tokens)).toBe(code);
    });

    it.each([
        ["javascript", '"' + '\\"'.repeat(260_000)],
        ["javascript", "(/[".repeat(170_000)],
        ["javascript", "`${".repeat(170_000)],
        ["python", "'''\\'".repeat(100_000)],
        ["c", "'".repeat(500_000)],
        ["yaml", "a ".repeat(250_000)],
        ["html", "<script>".repeat(65_000)],
        ["html", "<!--".repeat(130_000)],
        ["html", '<a b="'.repeat(85_000)],
        ["shell", "$".repeat(500_000)],
    ])("reads 500 KB of broken %s in one pass", (language, text) => {
        const started = performance.now();
        const tokens = highlight(text, language, Infinity);
        // Reading the rest again for every mark would take minutes.
        expect(performance.now() - started).toBeLessThan(3000);
        expect(plain(tokens)).toBe(text);
    });

    it("draws the file's text and never its markup", () => {
        const text = '<img src=x onerror="alert(1)">';
        const html = renderToStaticMarkup(
            <Tokens tokens={highlight(text, "html")} />,
        );
        expect(html).not.toContain("<img");
        expect(html).toContain('<span class="code-keyword">&lt;img</span>');
    });
});

describe("the text itself", () => {
    it("formats complete JSON and keeps the rest", () => {
        expect(displayText('{"a":1}', "json")).toBe('{\n  "a": 1\n}');
        expect(displayText('{"a":', "json")).toBe('{"a":');
        expect(displayText('{"a":1}', "text")).toBe('{"a":1}');
    });
});

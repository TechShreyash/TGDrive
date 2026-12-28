/**
 * A small highlighter for the text viewer. It splits source text into plain
 * and coloured pieces and never produces markup. It walks the text once, so
 * its cost follows the length of the preview. Whatever it is unsure about
 * stays plain: a wrong colour is worse than none.
 */
export type TokenKind = "comment" | "string" | "keyword" | "number" | "name";
/** Plain text, or a coloured piece of it. */
export type Token = string | readonly [kind: TokenKind, text: string];

/** Each coloured piece is one element. The rest of a longer file is plain. */
export const MAX_TOKENS = 20_000;

interface Quote {
    open: string;
    close?: string;
    /** May go on over several lines. */
    lines?: boolean;
    /** Nothing in it is escaped with a backslash. */
    raw?: boolean;
    /** Only holds one character, like 'a' in C. */
    char?: boolean;
    /** Holds ${…} with more code, like a JavaScript template. */
    code?: boolean;
}
interface Grammar {
    line?: readonly string[];
    /** A line comment needs white space or a line start before it. */
    spacedLine?: boolean;
    block?: readonly (readonly [open: string, close: string])[];
    quotes?: readonly Quote[];
    keywords?: ReadonlySet<string>;
    ignoreCase?: boolean;
    /** Holds bare text and values such as 2026-12-28 between its marks. */
    loose?: boolean;
    /** Letters besides a-z, 0-9 and _ that a word can hold. */
    word?: string;
    /** Names such as $variable or @decorator start with one of these. */
    sigils?: string;
    /** A string or word before ":" (or "=") is a key. */
    keys?: ":" | "=" | ":=";
    regex?: boolean;
    /** [section] lines. */
    sections?: boolean;
}

const words = (list: string) => new Set(list.split(" "));
const DOUBLE: Quote = { open: '"' };
const SINGLE: Quote = { open: "'" };
const CHAR: Quote = { open: "'", char: true };
const SLASHES = {
    line: ["//"],
    block: [["/*", "*/"]],
} as const satisfies Grammar;

const C_WORDS =
    "auto bool break case char const continue default do double else enum extern false float for goto if inline int long NULL register return short signed sizeof static struct switch true typedef union unsigned void volatile while";
const JS_WORDS =
    "as async await break case catch class const continue debugger default delete do else export extends false finally for from function if import in instanceof let new null of return static super switch this throw true try typeof undefined var void while with yield";

const GRAMMARS: Readonly<Record<string, Grammar>> = {
    json: {
        ...SLASHES,
        quotes: [DOUBLE],
        keywords: words("true false null"),
        keys: ":",
    },
    yaml: {
        line: ["#"],
        spacedLine: true,
        quotes: [DOUBLE, { ...SINGLE, raw: true }],
        keywords: words("true false null yes no on off True False Null"),
        loose: true,
        word: "-./",
        keys: ":",
    },
    toml: {
        line: ["#"],
        quotes: [
            { open: '"""', lines: true },
            { open: "'''", lines: true, raw: true },
            DOUBLE,
            { ...SINGLE, raw: true },
        ],
        keywords: words("true false inf nan"),
        loose: true,
        word: "-.",
        keys: "=",
        sections: true,
    },
    ini: {
        line: ["#", ";"],
        spacedLine: true,
        quotes: [{ ...DOUBLE, raw: true }],
        keywords: words("true false yes no on off"),
        ignoreCase: true,
        loose: true,
        word: "-.",
        keys: ":=",
        sections: true,
    },
    css: {
        block: [["/*", "*/"]],
        quotes: [DOUBLE, SINGLE],
        keywords: words(
            "@media @import @supports @keyframes @font-face @layer @container @charset @property @use @forward @mixin @include @extend @function @return @if @else @each @for @while !important !default",
        ),
        loose: true,
        word: "-@!",
        sigils: "$",
        keys: ":",
    },
    javascript: {
        ...SLASHES,
        quotes: [DOUBLE, SINGLE, { open: "`", lines: true, code: true }],
        keywords: words(JS_WORDS),
        word: "$",
        sigils: "@",
        regex: true,
    },
    typescript: {
        ...SLASHES,
        quotes: [DOUBLE, SINGLE, { open: "`", lines: true, code: true }],
        keywords: words(
            JS_WORDS +
                " abstract any asserts bigint boolean declare enum implements infer interface is keyof namespace never number object override private protected public readonly satisfies string symbol type unknown",
        ),
        word: "$",
        sigils: "@",
        regex: true,
    },
    python: {
        line: ["#"],
        quotes: [
            { open: '"""', lines: true },
            { open: "'''", lines: true },
            DOUBLE,
            SINGLE,
        ],
        keywords: words(
            "and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return self True try while with yield",
        ),
        sigils: "@",
    },
    shell: {
        line: ["#"],
        spacedLine: true,
        quotes: [DOUBLE, { ...SINGLE, raw: true }],
        keywords: words(
            "break case continue do done elif else esac eval exec exit export fi for function if in local readonly return set shift source then trap unset until while",
        ),
        loose: true,
        word: "-./",
        sigils: "$",
    },
    powershell: {
        line: ["#"],
        block: [["<#", "#>"]],
        quotes: [
            { ...DOUBLE, raw: true },
            { ...SINGLE, raw: true },
        ],
        keywords: words(
            "begin break catch class continue data do dynamicparam else elseif end enum exit filter finally for foreach from function if in param process return switch throw trap try until using while",
        ),
        ignoreCase: true,
        loose: true,
        word: "-",
        sigils: "$",
    },
    sql: {
        line: ["--"],
        block: [["/*", "*/"]],
        quotes: [
            { ...SINGLE, raw: true },
            { ...DOUBLE, raw: true },
        ],
        keywords: words(
            "add all alter and as asc begin between bigint blob boolean by cascade case char check column commit constraint create cross date default delete desc distinct drop else end exists false foreign from full group having if in index inner insert int integer into is join key left like limit not null numeric offset on or order outer primary references returning right rollback select set table text then timestamp transaction trigger true union unique update using values varchar view when where with",
        ),
        ignoreCase: true,
    },
    c: {
        ...SLASHES,
        quotes: [DOUBLE, CHAR],
        keywords: words(C_WORDS),
        sigils: "#",
    },
    cpp: {
        ...SLASHES,
        quotes: [DOUBLE, CHAR],
        keywords: words(
            C_WORDS +
                " alignas catch class co_await co_return co_yield concept consteval constexpr constinit decltype delete dynamic_cast explicit export final friend mutable namespace new noexcept nullptr operator override private protected public reinterpret_cast requires static_assert static_cast template this throw try typeid typename using virtual",
        ),
        sigils: "#",
    },
    csharp: {
        ...SLASHES,
        quotes: [
            { open: '@"', close: '"', lines: true, raw: true },
            DOUBLE,
            CHAR,
        ],
        keywords: words(
            "abstract as async await base bool break byte case catch char class const continue decimal default delegate do double else enum event explicit extern false finally fixed float for foreach get if implicit in init int interface internal is lock long namespace new null object operator out override params private protected public readonly record ref return sbyte sealed set short sizeof static string struct switch this throw true try typeof uint ulong unchecked unsafe ushort using var virtual void volatile when where while yield",
        ),
        sigils: "#",
    },
    java: {
        ...SLASHES,
        quotes: [{ open: '"""', lines: true }, DOUBLE, CHAR],
        keywords: words(
            "abstract assert boolean break byte case catch char class const continue default do double else enum extends false final finally float for if implements import instanceof int interface long native new null package private protected public record return sealed short static strictfp super switch synchronized this throw throws transient true try var void volatile while",
        ),
        sigils: "@",
    },
    kotlin: {
        ...SLASHES,
        quotes: [{ open: '"""', lines: true, raw: true }, DOUBLE, CHAR],
        keywords: words(
            "abstract as break by catch class companion const constructor continue crossinline data do else enum expect false final finally for fun if import in infix init inline inner interface internal is lateinit noinline null object open operator out override package private protected public reified return sealed super suspend tailrec this throw true try typealias val var vararg when where while",
        ),
        sigils: "@",
    },
    rust: {
        ...SLASHES,
        quotes: [
            { open: 'r#"', close: '"#', lines: true, raw: true },
            { ...DOUBLE, lines: true },
            CHAR,
        ],
        keywords: words(
            "as async await bool break char const continue crate dyn else enum extern f32 f64 false fn for i128 i16 i32 i64 i8 if impl in isize let loop match mod move mut pub ref return self Self static str struct super trait true type u128 u16 u32 u64 u8 unsafe use usize where while",
        ),
    },
    go: {
        ...SLASHES,
        quotes: [DOUBLE, CHAR, { open: "`", lines: true, raw: true }],
        keywords: words(
            "any bool break byte case chan const continue default defer else error fallthrough false float32 float64 for func go goto if import int int32 int64 interface iota map nil package range return rune select string struct switch true type uint uint32 uint64 var",
        ),
    },
    ruby: {
        line: ["#"],
        quotes: [DOUBLE, SINGLE],
        keywords: words(
            "alias and begin break case class def do else elsif end ensure extend false for if in include module next nil not or private protected public raise redo require require_relative rescue retry return self super then true undef unless until when while yield",
        ),
        word: "?!",
        sigils: "@$",
    },
    php: {
        line: ["//", "#"],
        block: [["/*", "*/"]],
        quotes: [DOUBLE, SINGLE],
        keywords: words(
            "abstract and array as bool break case catch class const continue declare default do echo else elseif empty enum extends false final finally float fn for foreach function global if implements include include_once instanceof int interface isset list match mixed namespace new null or print private protected public readonly require require_once return self static string switch this throw trait true try unset use var void while yield",
        ),
        sigils: "$",
    },
    swift: {
        ...SLASHES,
        quotes: [{ open: '"""', lines: true }, DOUBLE],
        keywords: words(
            "actor as associatedtype async await break case catch class continue default defer deinit do else enum extension fallthrough false fileprivate final for func guard if import in init inout internal is lazy let mutating nil open operator override private protocol public repeat rethrows return self Self some static struct subscript super switch throw throws true try typealias var weak where while",
        ),
        sigils: "@#",
    },
    dart: {
        ...SLASHES,
        quotes: [
            { open: '"""', lines: true },
            { open: "'''", lines: true },
            DOUBLE,
            SINGLE,
        ],
        keywords: words(
            "abstract as assert async await base bool break case catch class const continue covariant default deferred do double dynamic else enum export extends extension external factory false final finally for get hide if implements import in int interface is late library mixin new null on operator part required rethrow return sealed set show static String super switch sync this throw true try typedef var void when while with yield",
        ),
        sigils: "@",
    },
    lua: {
        line: ["--"],
        block: [["--[[", "]]"]],
        quotes: [
            DOUBLE,
            SINGLE,
            { open: "[[", close: "]]", lines: true, raw: true },
        ],
        keywords: words(
            "and break do else elseif end false for function goto if in local nil not or repeat return then true until while",
        ),
    },
    r: {
        line: ["#"],
        quotes: [DOUBLE, SINGLE],
        keywords: words(
            "break else FALSE for function if in Inf library NA NaN next NULL repeat require return TRUE while",
        ),
        word: ".",
    },
};

/** Languages drawn as tags instead of statements. */
const MARKUP = new Set(["html", "xml"]);

export function canHighlight(language: string | undefined): boolean {
    return (
        language !== undefined &&
        (MARKUP.has(language) || Object.hasOwn(GRAMMARS, language))
    );
}

export function highlight(
    text: string,
    language: string | undefined,
    limit = MAX_TOKENS,
): Token[] {
    if (language !== undefined && MARKUP.has(language))
        return highlightMarkup(text, limit);
    return language !== undefined && Object.hasOwn(GRAMMARS, language)
        ? highlightCode(text, GRAMMARS[language]!, limit)
        : [text];
}

/** Collects pieces and joins the plain text between the coloured ones. */
class Pieces {
    readonly tokens: Token[] = [];
    private plainFrom = 0;
    private coloured = 0;

    constructor(
        private readonly text: string,
        private readonly limit: number,
    ) {}

    get full(): boolean {
        return this.coloured >= this.limit;
    }

    add(kind: TokenKind, from: number, to: number): void {
        if (from > this.plainFrom)
            this.tokens.push(this.text.slice(this.plainFrom, from));
        this.tokens.push([kind, this.text.slice(from, to)]);
        this.plainFrom = to;
        this.coloured++;
    }

    end(): Token[] {
        if (this.plainFrom < this.text.length)
            this.tokens.push(this.text.slice(this.plainFrom));
        return this.tokens;
    }
}

const NUMBER =
    /(?:0[xXbBoO][\da-fA-F_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?)[a-zA-Z%]*/y;
const CHAR_LITERAL = /'(?:[^'\\\n]|\\[^\n][^'\n]{0,10})'/y;
const REGEX =
    /\/(?![*/])(?:[^\\/[\n]|\\[^\n]|\[(?:[^\]\\\n]|\\[^\n])*\])+\/[a-z]*/y;
/** A slash after one of these starts a pattern. After a value it divides. */
const BEFORE_REGEX = "(,=:[!&|?{;+*%~^";

function match(pattern: RegExp, text: string, at: number): number {
    pattern.lastIndex = at;
    return pattern.test(text) ? pattern.lastIndex : at;
}

function isWord(code: number, extra: string): boolean {
    return (
        (code >= 97 && code <= 122) ||
        (code >= 65 && code <= 90) ||
        (code >= 48 && code <= 57) ||
        code === 95 ||
        code > 127 ||
        (extra !== "" && extra.includes(String.fromCharCode(code)))
    );
}

function isDigit(code: number): boolean {
    return code >= 48 && code <= 57;
}

function highlightCode(text: string, grammar: Grammar, limit: number): Token[] {
    const pieces = new Pieces(text, limit);
    const {
        line = [],
        block = [],
        quotes = [],
        keywords,
        word = "",
        sigils = "",
        keys = "",
    } = grammar;
    const { length } = text;
    // Where the search for a closing mark gave up. Another try before that
    // place would read the same text again, and long lines would take forever.
    const gaveUp = new Map<string, number>();
    // Open braces of each JavaScript template that surrounds this place.
    const templates: number[] = [];
    let at = 0;
    let lineStart = true;
    let previous = "";

    /** Where a string that begins at `from` ends, or -1 if it does not. */
    const quoteEnd = (quote: Quote, from: number): number => {
        if (quote.char) {
            const end = match(CHAR_LITERAL, text, from);
            return end > from ? end : -1;
        }
        const close = quote.close ?? quote.open;
        const { lines, raw } = quote;
        if (from <= (gaveUp.get(close) ?? -1)) return -1;
        let index = from;
        while (index < length) {
            const char = text[index];
            if (!raw && char === "\\") index += 2;
            else if (text.startsWith(close, index)) return index + close.length;
            else if (!lines && char === "\n") break;
            else if (quote.code && text.startsWith("${", index)) {
                templates.push(0);
                return index + 2;
            } else index++;
        }
        gaveUp.set(close, index);
        return -1;
    };
    /** Whether only blanks lie between `from` and the mark after a key. */
    const isKey = (from: number): boolean => {
        let index = from;
        while (text[index] === " " || text[index] === "\t") index++;
        const mark = text[index];
        return mark !== undefined && mark !== "" && keys.includes(mark);
    };

    while (at < length && !pieces.full) {
        const code = text.charCodeAt(at);
        const char = text[at]!;
        if (char === "\n") {
            lineStart = true;
            at++;
            continue;
        }
        if (char === " " || char === "\t" || char === "\r") {
            at++;
            continue;
        }
        const begins = lineStart;
        lineStart = false;

        const comment = block.find(([open]) => text.startsWith(open, at));
        if (comment) {
            const [open, close] = comment;
            const end = text.indexOf(close, at + open.length);
            const to = end < 0 ? length : end + close.length;
            pieces.add("comment", at, to);
            at = to;
            continue;
        }
        if (
            line.some((mark) => text.startsWith(mark, at)) &&
            (!grammar.spacedLine || at === 0 || /\s/.test(text[at - 1]!))
        ) {
            const end = text.indexOf("\n", at);
            const to = end < 0 ? length : end;
            pieces.add("comment", at, to);
            at = to;
            continue;
        }
        if (grammar.sections && begins && char === "[") {
            const end = text.indexOf("\n", at);
            const to = end < 0 ? length : end;
            pieces.add("name", at, to);
            at = to;
            continue;
        }
        if (templates.length && (char === "{" || char === "}")) {
            const open = templates.length - 1;
            if (char === "{") templates[open]!++;
            else if (templates[open]! > 0) templates[open]!--;
            else {
                // The template goes on after its ${…}.
                templates.pop();
                const template = quotes.find((quote) => quote.code)!;
                const end = quoteEnd(template, at + 1);
                if (end > 0) {
                    pieces.add("string", at, end);
                    previous = '"';
                    at = end;
                    continue;
                }
            }
            previous = char;
            at++;
            continue;
        }
        // An item of a YAML list can begin with a key.
        if (begins && keys !== "" && text.startsWith("- ", at)) {
            lineStart = true;
            at++;
            continue;
        }
        const quote = quotes.find(({ open }) => text.startsWith(open, at));
        // The apostrophe of a bare word such as don't opens nothing.
        if (
            quote &&
            !(grammar.loose && at > 0 && isWord(text.charCodeAt(at - 1), ""))
        ) {
            const end = quoteEnd(
                quote,
                quote.char ? at : at + quote.open.length,
            );
            if (end > 0) {
                const key = keys !== "" && isKey(end);
                pieces.add(key ? "name" : "string", at, end);
                previous = quote.code && text.endsWith("${", end) ? "{" : '"';
                at = end;
            } else {
                previous = char;
                at += quote.open.length;
            }
            continue;
        }
        if (
            grammar.regex &&
            char === "/" &&
            at > (gaveUp.get("/") ?? -1) &&
            (previous === "" || BEFORE_REGEX.includes(previous))
        ) {
            const end = match(REGEX, text, at);
            if (end > at) {
                pieces.add("string", at, end);
                previous = '"';
                at = end;
                continue;
            }
            const lineEnd = text.indexOf("\n", at);
            gaveUp.set("/", lineEnd < 0 ? length : lineEnd);
        }
        if (isDigit(code)) {
            const end = match(NUMBER, text, at);
            // 2026-12-28, 12:30 and 1.2.3 are bare text, not numbers.
            let to = end;
            if (grammar.loose)
                while (to < length && isWord(text.charCodeAt(to), ".-:")) to++;
            if (to === end) pieces.add("number", at, end);
            previous = "0";
            at = to;
            continue;
        }
        const sigil = sigils.includes(char);
        if (sigil || isWord(code, word)) {
            let end = at + 1;
            while (end < length && isWord(text.charCodeAt(end), word)) end++;
            const value = text.slice(at, end);
            const plain = grammar.ignoreCase ? value.toLowerCase() : value;
            if (sigil && end > at + 1) pieces.add("name", at, end);
            else if (keys !== "" && begins && isKey(end))
                pieces.add("name", at, end);
            else if (
                keywords?.has(plain) &&
                text[at - 1] !== "." &&
                // A property such as { type: … } in JavaScript.
                !(grammar.regex && text[end] === ":" && plain !== "default")
            )
                pieces.add("keyword", at, end);
            // `return /pattern/` divides nothing.
            previous = keywords?.has(plain) ? "(" : "a";
            at = end;
            continue;
        }
        previous = char;
        at++;
    }
    return pieces.end();
}

const TAG_NAME = /<\/?[A-Za-z][\w:.-]*/y;
const ATTRIBUTE = /[^\s"'<>/=]+/y;

/** Tags, attributes and comments. Scripts and styles in a page stay plain. */
function highlightMarkup(text: string, limit: number): Token[] {
    const pieces = new Pieces(text, limit);
    const { length } = text;
    const missing = new Set<string>();
    const upTo = (close: string, from: number): number => {
        if (missing.has(close)) return -1;
        const end = text.indexOf(close, from);
        if (end < 0) missing.add(close);
        return end < 0 ? -1 : end + close.length;
    };
    let lowered: string | undefined;
    let at = 0;
    while (at < length && !pieces.full) {
        const open = text.indexOf("<", at);
        if (open < 0) break;
        const special = (
            [
                ["<!--", "-->", "comment"],
                ["<![CDATA[", "]]>", "string"],
                ["<?", "?>", "keyword"],
                ["<!", ">", "keyword"],
            ] as const
        ).find(([start]) => text.startsWith(start, open));
        if (special) {
            const [start, close, kind] = special;
            const end = upTo(close, open + start.length);
            if (end > 0) pieces.add(kind, open, end);
            at = end > 0 ? end : open + start.length;
            continue;
        }
        const name = match(TAG_NAME, text, open);
        if (name === open) {
            at = open + 1;
            continue;
        }
        pieces.add("keyword", open, name);
        const tag = text.slice(open + 1, name).toLowerCase();
        at = name;
        while (at < length && !pieces.full) {
            const char = text[at]!;
            if (char === ">" || char === "<") break;
            if (char === '"' || char === "'") {
                const end = upTo(char, at + 1);
                if (end > 0) pieces.add("string", at, end);
                at = end > 0 ? end : at + 1;
                continue;
            }
            const end = match(ATTRIBUTE, text, at);
            if (end > at) {
                // An unquoted value reads like the text it is.
                if (text[at - 1] !== "=") pieces.add("name", at, end);
                at = end;
            } else at++;
        }
        if (text[at] === ">") {
            pieces.add("keyword", text[at - 1] === "/" ? at - 1 : at, at + 1);
            at++;
        }
        if (tag === "script" || tag === "style") {
            lowered ??= text.toLowerCase();
            const end = lowered.indexOf("</" + tag, at);
            if (end < 0) break;
            at = end;
        }
    }
    return pieces.end();
}

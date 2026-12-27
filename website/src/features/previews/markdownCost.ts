/** Rendering more text than this can hold up the page for seconds. */
const MAX_CHARACTERS = 64 * 1024;
/** Each level of quotes and lists adds to the renderer's call stack. */
const DEEP_NESTING = /^(?:[ \t]*(?:>|[-*+][ \t]|\d{1,9}[.)][ \t])){100}/m;
/** Marks that open or close something: a heading, a link, emphasis, code. */
const MARKS = /([<>![\]`*_\\=#~&-])\1*/g;
/** The renderer compares unfinished marks with each other, so time grows with
 * the square of their number. 5000 of them can take several seconds. */
const MAX_MARKS = 5000;
/** Real documents have words between their marks. */
const MAX_DENSE_MARKS = 2000;
const DENSE_SHARE = 0.25;

/** Whether drawing this Markdown could freeze or break the page. */
export function isCostlyMarkdown(text: string): boolean {
    if (text.length > MAX_CHARACTERS || DEEP_NESTING.test(text)) return true;
    const marks = text.match(MARKS)?.length ?? 0;
    return (
        marks > MAX_MARKS ||
        (marks > MAX_DENSE_MARKS && marks > text.length * DENSE_SHARE)
    );
}

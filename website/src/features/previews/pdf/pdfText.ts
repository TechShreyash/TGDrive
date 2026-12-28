/** Search the text of a PDF page and find the place of each match on it. */

/** One piece of text as PDF.js places it on the page. */
export type TextRun = { str: string; hasEOL?: boolean };
/** Part of one run: the characters from `from` up to `to`. */
export type RunPart = { run: number; from: number; to: number };

const SAME_SIGN: Record<string, string> = {
    "\u2018": "'",
    "\u2019": "'",
    "\u201a": "'",
    "\u201c": '"',
    "\u201d": '"',
    "\u201e": '"',
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": "-",
    // A soft hyphen shows only where a word is divided.
    "\u00ad": "",
};

/** Case, accents and the shape of quotes make no difference to a search. */
function foldCharacter(character: string): string {
    if (character < "\u0080") return character.toLowerCase();
    const same = SAME_SIGN[character];
    if (same !== undefined) return same;
    return character
        .toLowerCase()
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .normalize("NFC");
}

/**
 * Text prepared for searching. Any amount of space counts as one space, so a
 * phrase is found across lines. `places`, if given, receives the position in the
 * text for each character of the result, and one more for the end.
 */
export function foldText(text: string, places?: number[]): string {
    let folded = "";
    let position = 0;
    let space = false;
    for (const character of text) {
        const start = position;
        position += character.length;
        if (/\s/.test(character)) {
            if (space) continue;
            space = true;
            folded += " ";
            places?.push(start);
            continue;
        }
        const next = foldCharacter(character);
        if (!next) continue;
        space = false;
        folded += next;
        if (places)
            for (let unit = 0; unit < next.length; unit++) places.push(start);
    }
    places?.push(text.length);
    return folded;
}

export function joinRuns(runs: TextRun[]): string {
    let text = "";
    for (const run of runs) text += run.hasEOL ? run.str + "\n" : run.str;
    return text;
}

export function countMatches(
    folded: string,
    needle: string,
    limit = Infinity,
): number {
    if (!needle) return 0;
    let count = 0;
    let at = folded.indexOf(needle);
    while (at >= 0 && count < limit) {
        count += 1;
        at = folded.indexOf(needle, at + needle.length);
    }
    return count;
}

/** Each match as parts of the runs that show it. */
export function matchParts(runs: TextRun[], needle: string): RunPart[][] {
    if (!needle) return [];
    const places: number[] = [];
    const folded = foldText(joinRuns(runs), places);
    const matches: RunPart[][] = [];
    let run = 0;
    let runStart = 0;
    for (
        let at = folded.indexOf(needle);
        at >= 0;
        at = folded.indexOf(needle, at + needle.length)
    ) {
        const last = at + needle.length;
        const begin = places[at] ?? 0;
        const end = Math.max(places[last] ?? 0, (places[last - 1] ?? 0) + 1);
        const parts: RunPart[] = [];
        // Matches are in order, so the runs before this one are done.
        let index = run;
        let start = runStart;
        for (; index < runs.length; index++) {
            const { str, hasEOL } = runs[index]!;
            const next = start + str.length + (hasEOL ? 1 : 0);
            if (start >= end) break;
            const from = Math.max(begin - start, 0);
            const to = Math.min(end - start, str.length);
            if (from < to) parts.push({ run: index, from, to });
            if (next <= end) {
                run = index + 1;
                runStart = next;
            }
            start = next;
        }
        matches.push(parts);
    }
    return matches;
}

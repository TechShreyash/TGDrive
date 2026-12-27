import { PREVIEW_CACHE_PATCHES } from "./movi-player-preview-cache.js";

// The installed slim bundle is hash-pinned by movi-player-build.ts.

function replaceOnce(source: string, before: string, after: string) {
    if (source.split(before).length !== 2)
        throw new Error("The reviewed Movi preview anchor changed.");
    return source.replace(before, () => after);
}

/** Replaces the text from `first` up to, but not including, `next`. */
function cut(source: string, first: string, next: string, rest: string) {
    const start = source.indexOf(first);
    const end = source.indexOf(next, start);
    if (start < 0 || end < 0 || source.indexOf(first, start + 1) >= 0)
        throw new Error("The reviewed Movi preview anchor changed.");
    return source.slice(0, start) + rest + source.slice(end);
}

/**
 * TGDrive shows stored Storyboards, so the player never reads or decodes video
 * for a hover or chapter picture. This takes the preview decoder out, together
 * with the byte cache and read allowances that the installed package adds for it.
 */
export function dropPreviewDecoding(source: string): string {
    let patched = source;
    for (const [before, after] of [...PREVIEW_CACHE_PATCHES].reverse())
        patched = replaceOnce(patched, after, before);
    const request = (offset: string, end: string, openEnded: string) =>
        `fetch(this.url, { headers: await this.buildRequestHeaders({ offset: ${offset}, length: ${end} - ${offset} + 1, openEnded: ${openEnded} }), cache: "no-store", signal: `;
    // One entry for every range of a playing video. videoOpening.ts answers the
    // first one early, and the arrival time feeds the retry deadlines.
    patched = replaceOnce(
        patched,
        `await ${request("R2", "y2", "s2")}this.streamSignal() })`,
        "await this.fetchRange(R2, y2, this.streamSignal(), s2)",
    );
    patched = replaceOnce(
        patched,
        `(async () => ${request("A5", "I3", "false")}g2 }))()`,
        "this.fetchRange(A5, I3, g2, false)",
    );
    patched = replaceOnce(
        patched,
        "  peekHead(A2, I2) {\n",
        `  async fetchRange(offset, end, signal, openEnded) {
    if (signal.aborted) throw signal.reason || new DOMException("Source closed", "AbortError");
    const response = await fetch(this.url, {
      headers: await this.buildRequestHeaders({ offset, length: end - offset + 1, openEnded }),
      cache: "no-store", signal
    });
    return rangeDelivery.observeRangeResponse(response);
  }
  peekHead(A2, I2) {
`,
    );
    patched = cut(
        patched,
        "    if (this.isPreviewGenerating) {\n      if (!C2) return null;",
        "  async generateTimeline(A2 = 8, I2) {",
        "    return null;\n  }\n",
    );
    return cut(
        patched,
        "    if (this.thumbnailBindings) return;\n    const I2 = this._previewGeneration",
        "  releaseSharedThumbModule() {",
        "  }\n",
    );
}

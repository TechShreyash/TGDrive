import { ApiError, sessionExpiryHandler } from "../../../shared/api";
import { cannotDisplay, connectionLost } from "../previewFailure";
import { readBoundedResponse, readSharedMediaError } from "../previewIO";

export const TEXT_BYTES = 256 * 1024;
/** Larger pictures are downloaded, so a phone keeps its memory. */
export const IMAGE_BYTES = 32 * 1024 ** 2;
const TIMEOUT_MS = 5 * 60_000;

/** SVG is not here: it can hold a program, so it opens as text. */
const IMAGE_TYPES: Record<string, string> = {
    avif: "image/avif",
    gif: "image/gif",
    jpeg: "image/jpeg",
    jpg: "image/jpeg",
    png: "image/png",
    webp: "image/webp",
};
const TEXT_EXTENSIONS = new Set(
    (
        "bat bib c cc cfg cjs conf cpp cs css csv cts dart env go h hpp htm html " +
        "ini java js json jsonl jsx kt kts less log lua markdown md mjs mts php " +
        "ps1 py pyi r rb rs rst scss sh bash zsh sql srt svg swift tex toml ts " +
        "tsv tsx txt vtt xml yaml yml"
    ).split(" "),
);
const TEXT_NAMES = /^(dockerfile|makefile|license|readme|\.gitignore|\.env)$/i;

export type EntryView = "text" | "image";

/** What people call this kind of archive. */
export function archiveLabel(name: string): string {
    const [, kind] = /\.(zip|7z|rar)$/i.exec(name) ?? [];
    if (!kind) return "TAR";
    return kind.toLowerCase() === "7z" ? "7z" : kind.toUpperCase();
}

/** How a file inside an archive can be shown here, or null for a download only. */
export function entryView(name: string, size: number): EntryView | null {
    const file = name.slice(name.lastIndexOf("/") + 1);
    const dot = file.lastIndexOf(".");
    const extension = dot > 0 ? file.slice(dot + 1).toLowerCase() : "";
    if (Object.hasOwn(IMAGE_TYPES, extension))
        return size > 0 && size <= IMAGE_BYTES ? "image" : null;
    return TEXT_EXTENSIONS.has(extension) || TEXT_NAMES.test(file)
        ? "text"
        : null;
}

export function entryUrl(
    path: string,
    entry: string,
    auth: string,
    preview = false,
): string {
    const search = new URLSearchParams({ path, entry });
    if (auth) search.set("auth", auth);
    if (preview) search.set("preview", "1");
    return "/api/v1/archive-entry?" + search.toString();
}

/** Null when the bytes are not text. */
export function decodeText(bytes: Uint8Array, cut: boolean): string | null {
    const [first, second] = bytes;
    const encoding =
        first === 0xff && second === 0xfe
            ? "utf-16le"
            : first === 0xfe && second === 0xff
              ? "utf-16be"
              : "utf-8";
    try {
        // A cut may fall inside of a character.
        const text = new TextDecoder(encoding, { fatal: true }).decode(bytes, {
            stream: cut,
        });
        // oxlint-disable-next-line no-control-regex -- these mean a binary file
        return /[\x00-\x07\x0b\x0e-\x1a\x1c-\x1f]/.test(text) ? null : text;
    } catch {
        return null;
    }
}

async function readStart(
    response: Response,
    limit: number,
    signal: AbortSignal,
): Promise<Uint8Array> {
    const reader = response.body?.getReader();
    if (!reader) return new Uint8Array();
    const bytes = new Uint8Array(limit);
    let filled = 0;
    try {
        while (filled < limit) {
            const { done, value } = await reader.read();
            signal.throwIfAborted();
            if (done) break;
            const part = value.subarray(0, limit - filled);
            bytes.set(part, filled);
            filled += part.length;
        }
    } finally {
        // Also ends the reading on the server.
        await reader.cancel().catch(() => {});
    }
    return bytes.subarray(0, filled);
}

async function answerError(
    response: Response,
    auth: string,
    signal: AbortSignal,
): Promise<ApiError> {
    // Only these explain the file itself; the rest is about the access to it.
    if (auth && ![409, 415, 422].includes(response.status))
        return readSharedMediaError(response, signal);
    let detail = "This file could not be read. Try again.";
    let code = "";
    try {
        const body = await readBoundedResponse(response, 4096, signal);
        const data = JSON.parse(new TextDecoder().decode(body)) as {
            detail?: unknown;
            code?: unknown;
        } | null;
        if (typeof data?.detail === "string") detail = data.detail;
        if (typeof data?.code === "string") code = data.code;
    } catch {
        // A proxy answers with a page while TGDrive restarts.
        signal.throwIfAborted();
    }
    return new ApiError(detail, response.status, code);
}

export type EntryContent =
    | { view: "text"; text: string; cut: boolean }
    | { view: "image"; image: Blob };

/** Read one file out of an archive to show it. */
export async function readEntry(
    {
        path,
        entry,
        auth,
        view,
    }: { path: string; entry: string; auth: string; view: EntryView },
    closed: AbortSignal,
): Promise<EntryContent> {
    const signal = AbortSignal.any([closed, AbortSignal.timeout(TIMEOUT_MS)]);
    const expireSession = sessionExpiryHandler();
    try {
        const response = await fetch(entryUrl(path, entry, auth, true), {
            credentials: "same-origin",
            signal,
        });
        if (!auth) expireSession(response.status);
        if (!response.ok) throw await answerError(response, auth, signal);
        if (view === "image") {
            const extension = entry.slice(entry.lastIndexOf(".") + 1);
            return {
                view,
                image: new Blob(
                    [
                        (await readBoundedResponse(
                            response,
                            IMAGE_BYTES,
                            signal,
                        )) as BlobPart,
                    ],
                    // The name decides, never the file: it stays a picture.
                    { type: IMAGE_TYPES[extension.toLowerCase()] },
                ),
            };
        }
        const bytes = await readStart(response, TEXT_BYTES + 1, signal);
        const cut = bytes.length > TEXT_BYTES;
        const text = decodeText(bytes.subarray(0, TEXT_BYTES), cut);
        if (text === null)
            throw cannotDisplay(
                "This file is not readable text. Download it to open it on your device.",
            );
        return { view, text, cut };
    } catch (error) {
        closed.throwIfAborted();
        throw error instanceof ApiError ? error : connectionLost();
    }
}

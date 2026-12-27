export type ImportKind = "remote" | "torrent";

export interface ImportLink {
    url: string;
    client_request_id: string;
}

export interface RefusedLink {
    url: string;
    reason: string;
}

/** The server accepts this many links in one request. */
export const MAX_IMPORT_LINKS = 100;

const LINK_START = /\s+(?=(?:https?:\/\/|magnet:\?))/i;
const BITTORRENT_V1 = /^urn:btih:(?:[a-f0-9]{40}|[a-z2-7]{32})$/i;
// A tracker link can have any ending, so only well-known file types are refused.
const ORDINARY_FILE =
    /\.(?:zip|rar|7z|gz|xz|iso|exe|msi|dmg|apk|deb|mp4|mkv|avi|mov|webm|mp3|flac|m4a|wav|jpe?g|png|gif|webp|pdf|epub|docx?|xlsx?|pptx?|txt|srt)$/i;

/** One link per line. Links pasted side by side are separate links too. */
export function readImportLinks(text: string): string[] {
    const links = text
        .split(/[\r\n]+/)
        .flatMap((line) => line.trim().split(LINK_START))
        .filter(Boolean);
    return [...new Set(links)];
}

function parse(link: string): URL | undefined {
    try {
        return new URL(link);
    } catch {
        return undefined;
    }
}

/** Why this link cannot start, or an empty text. */
export function importLinkProblem(link: string, kind: ImportKind): string {
    const url = parse(link);
    const web =
        Boolean(url && ["http:", "https:"].includes(url.protocol)) &&
        !url?.username &&
        !url?.password;
    if (kind === "remote") {
        if (url?.protocol === "magnet:")
            return "This is a magnet link. Use Import torrent for it.";
        return web ? "" : "Enter a direct HTTP or HTTPS file link.";
    }
    if (!url)
        return "Enter a magnet link or a public HTTP or HTTPS .torrent URL.";
    if (url.protocol === "magnet:" && !url.username && !url.password) {
        const hashes = url.searchParams.getAll("xt");
        if (hashes.some((hash) => BITTORRENT_V1.test(hash))) return "";
    } else if (web)
        return ORDINARY_FILE.test(url.pathname)
            ? "This link is not a torrent. Use Upload from URL for it."
            : "";
    return "Enter a v1 or hybrid magnet link, or a public HTTP or HTTPS .torrent URL.";
}

/** The name to show until the server knows the real one. */
export function importLinkName(link: string, kind: ImportKind): string {
    const url = parse(link);
    const name =
        url?.protocol === "magnet:"
            ? url.searchParams.get("dn")
            : url?.pathname.split("/").at(-1);
    if (!name) return kind === "torrent" ? "Torrent import" : "URL import";
    try {
        return decodeURIComponent(name);
    } catch {
        return name;
    }
}

export interface ImportOptions {
    kind: ImportKind;
    destination: string;
    singleThreaded: boolean;
}

const requestKey = (
    url: string,
    { kind, destination, singleThreaded }: ImportOptions,
    filename = "",
) => JSON.stringify([kind, destination, singleThreaded, filename, url]);

/**
 * Remembers the request IDs of links whose answer never arrived, also after the
 * dialog was closed. Sending such a link again never imports it twice.
 */
export class ImportSubmissions {
    private readonly unanswered = new Map<string, string>();

    private requestId(key: string): string {
        const known = this.unanswered.get(key);
        if (known) return known;
        const id = crypto.randomUUID().replaceAll("-", "_");
        this.unanswered.set(key, id);
        return id;
    }

    /** The ID for a single import. Its row keeps the ID and handles retries. */
    take(url: string, options: ImportOptions, filename?: string): string {
        const key = requestKey(url, options, filename);
        const id = this.requestId(key);
        this.unanswered.delete(key);
        return id;
    }

    /** Start every usable link. The others come back with a reason. */
    async start(
        links: string[],
        options: ImportOptions,
        startLinks: (
            kind: ImportKind,
            links: ImportLink[],
            destination: string,
            singleThreaded: boolean,
        ) => Promise<RefusedLink[]>,
    ): Promise<RefusedLink[]> {
        const { kind, destination, singleThreaded } = options;
        if (links.length > MAX_IMPORT_LINKS)
            throw new Error(
                `Start at most ${MAX_IMPORT_LINKS} links at a time. You have ${links.length}.`,
            );
        const reasons = new Map(
            links.map((url) => [url, importLinkProblem(url, kind)]),
        );
        const valid = links
            .filter((url) => !reasons.get(url))
            .map((url) => ({
                url,
                client_request_id: this.requestId(requestKey(url, options)),
            }));
        if (valid.length) {
            const answers = await startLinks(
                kind,
                valid,
                destination,
                singleThreaded,
            );
            for (const { url, reason } of answers) reasons.set(url, reason);
            // Importing an accepted link again later is a new import.
            for (const { url } of valid)
                if (!reasons.get(url))
                    this.unanswered.delete(requestKey(url, options));
        }
        return links.flatMap((url) => {
            const reason = reasons.get(url);
            return reason ? [{ url, reason }] : [];
        });
    }
}

export const importSubmissions = new ImportSubmissions();

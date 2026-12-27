/**
 * Asks for the first bytes of a video while the player and its decoder still
 * load. The pinned player asks for the size with a HEAD request first, and then
 * for these same bytes. Both answers come from this one request instead.
 */
const OPENING_BYTES = 1024 * 1024;
/** Without an answer by then, the player asks on its own as well. */
const ANSWER_WAIT_MS = 5_000;

/** The parts of the pinned player's HTTP source that opening a video uses. */
export type PinnedHttpSource = {
    url: string;
    resolveSize: () => Promise<number>;
    fetchRangeOrPreview: (
        offset: number,
        end: number,
        signal: AbortSignal,
        openEnded: boolean,
    ) => Promise<Response>;
    setFirstRangeBytes: (bytes: number) => void;
    setFilenameFromDisposition: (header: string | null) => void;
    noteContentType: (header: string | null) => void;
};

let opening: {
    url: string;
    end: number;
    response: Promise<Response>;
    cancel: () => void;
} | null = null;
const prepared = new WeakSet<object>();

/** One video opens at a time; `signal` ends with its preview. */
export function openVideoEarly(
    url: string,
    size: number,
    signal: AbortSignal,
): void {
    opening?.cancel();
    opening = null;
    if (!(size > 0) || signal.aborted) return;
    const controller = new AbortController();
    const cancel = () => controller.abort();
    const end = Math.min(OPENING_BYTES, size) - 1;
    const response = fetch(url, {
        headers: { Range: `bytes=0-${end}` },
        cache: "no-store",
        signal: controller.signal,
    });
    response.catch(() => {}); // The player asks again and reports errors.
    signal.addEventListener("abort", cancel, { once: true });
    opening = { url, end, response, cancel };
}

/** The size of the file, if the early request already brought its start. */
async function openedSize(source: PinnedHttpSource): Promise<number | null> {
    const current = opening;
    if (current?.url !== source.url) return null;
    source.setFirstRangeBytes(current.end + 1);
    let timer: ReturnType<typeof setTimeout> | undefined;
    const answer = await Promise.race([
        current.response.catch(() => null),
        new Promise<"late">((resolve) => {
            timer = setTimeout(resolve, ANSWER_WAIT_MS, "late");
        }),
    ]);
    clearTimeout(timer);
    if (answer === "late" || opening !== current) return null;
    const range = /^bytes 0-(\d+)\/(\d+)$/.exec(
        (answer?.status === 206 && answer.headers.get("Content-Range")) || "",
    );
    const size = Number(range?.[2]);
    if (!answer || Number(range?.[1]) !== current.end || !(size > 0)) {
        opening = null;
        current.cancel();
        return null;
    }
    source.setFilenameFromDisposition(
        answer.headers.get("Content-Disposition"),
    );
    source.noteContentType(answer.headers.get("Content-Type"));
    return size;
}

/** Compatibility adapter for pinned Movi 0.4.1. Anything unexpected keeps its own requests. */
export function installVideoOpening(constructor: { prototype: object }): void {
    const prototype = constructor.prototype as PinnedHttpSource;
    if (prepared.has(prototype)) return;
    prepared.add(prototype);
    const { resolveSize, fetchRangeOrPreview } = prototype;
    prototype.resolveSize = async function () {
        return (await openedSize(this)) ?? resolveSize.call(this);
    };
    prototype.fetchRangeOrPreview = async function (
        offset,
        end,
        signal,
        openEnded,
    ) {
        const current = opening;
        if (current?.url === this.url) {
            opening = null; // Its bytes can be read once.
            if (
                offset === 0 &&
                end === current.end &&
                !openEnded &&
                !signal.aborted
            ) {
                signal.addEventListener("abort", current.cancel, {
                    once: true,
                });
                const answer = await current.response.catch(() => null);
                if (answer?.status === 206) return answer;
            }
            current.cancel();
        }
        return fetchRangeOrPreview.call(this, offset, end, signal, openEnded);
    };
}

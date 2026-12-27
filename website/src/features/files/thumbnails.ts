import { itemPath, type DriveItem } from "../../shared/types";

export const MAX_THUMBNAIL_BYTES = 128 * 1024;
export const THUMBNAIL_CONCURRENCY = 6;
export const THUMBNAIL_MAX_RETRIES = 3;
const BASE_BACKOFF_MS = 500;
const MAX_BACKOFF_MS = 5000;
const candidates = new Set([
    "mp3",
    "flac",
    "m4a",
    "ogg",
    "opus",
    "wav",
    "aac",
    "jpg",
    "jpeg",
    "png",
    "webp",
    "gif",
    "avif",
    "heic",
    "heif",
    "bmp",
    "tif",
    "tiff",
    "svg",
    "mp4",
    "mkv",
    "webm",
    "mov",
    "avi",
    "wmv",
    "asf",
    "m4v",
    "mpeg",
    "mpg",
    "pdf",
]);
export function thumbnailCandidate(item: DriveItem): boolean {
    return (
        item.type === "file" &&
        candidates.has(item.name.split(".").at(-1)?.toLowerCase() || "")
    );
}
/** An address with a version always returns the same image to the owner. */
export function thumbnailUrl(item: DriveItem, auth: string): string {
    const params = new URLSearchParams({ path: itemPath(item) });
    if (auth) params.set("auth", auth);
    else if (item.thumbnail_version)
        params.set("version", item.thumbnail_version);
    return "/api/v1/thumbnail?" + params;
}
export function viewportPriority(
    rect: Pick<DOMRectReadOnly, "top" | "bottom" | "left">,
    viewportHeight: number,
): number {
    if (rect.bottom >= 0 && rect.top <= viewportHeight)
        return Math.max(0, rect.top) * 10000 + Math.max(0, rect.left);
    const distance =
        rect.top > viewportHeight ? rect.top - viewportHeight : -rect.bottom;
    return 1_000_000_000 + distance;
}
type QueueEntry = {
    start: () => void;
    priority: () => number;
};
let active = 0;
const queue: QueueEntry[] = [];
function drain() {
    while (active < THUMBNAIL_CONCURRENCY && queue.length) {
        let bestIndex = 0;
        let bestScore = queue[0]!.priority();
        for (let i = 1; i < queue.length; i++) {
            const score = queue[i]!.priority();
            if (score < bestScore) {
                bestScore = score;
                bestIndex = i;
            }
        }
        queue.splice(bestIndex, 1)[0]!.start();
    }
}
function limited<T>(
    signal: AbortSignal,
    priority: () => number,
    task: () => Promise<T>,
): Promise<T> {
    return new Promise((resolve, reject) => {
        const entry: QueueEntry = {
            priority,
            start: () => {
                signal.removeEventListener("abort", cancelled);
                if (signal.aborted) {
                    cancelled();
                    return;
                }
                active++;
                void task()
                    .then(resolve, reject)
                    .finally(() => {
                        active--;
                        drain();
                    });
            },
        };
        const cancelled = () => {
            const index = queue.indexOf(entry);
            if (index >= 0) queue.splice(index, 1);
            reject(new DOMException("Thumbnail cancelled", "AbortError"));
        };
        if (signal.aborted) {
            cancelled();
            return;
        }
        signal.addEventListener("abort", cancelled, { once: true });
        queue.push(entry);
        drain();
    });
}
function backoffDelay(attempt: number): number {
    return Math.min(BASE_BACKOFF_MS * 2 ** attempt, MAX_BACKOFF_MS);
}
function waitForRetry(delayMs: number, signal: AbortSignal): Promise<void> {
    return new Promise<void>((resolve, reject) => {
        if (signal.aborted) {
            reject(new DOMException("Thumbnail cancelled", "AbortError"));
            return;
        }
        const cancel = () => {
            clearTimeout(timer);
            reject(new DOMException("Thumbnail cancelled", "AbortError"));
        };
        const timer = setTimeout(() => {
            signal.removeEventListener("abort", cancel);
            resolve();
        }, delayMs);
        signal.addEventListener("abort", cancel, { once: true });
    });
}
export async function fetchThumbnail(
    url: string,
    signal: AbortSignal,
    priority: () => number = () => Number.POSITIVE_INFINITY,
): Promise<string | null> {
    for (let attempt = 0; attempt <= THUMBNAIL_MAX_RETRIES; attempt++) {
        let delayMs: number;
        try {
            const result = await fetchThumbnailOnce(url, signal, priority);
            if (typeof result !== "number") return result;
            delayMs = result >= 0 ? result : backoffDelay(attempt);
        } catch (error) {
            if (signal.aborted) throw error;
            delayMs = backoffDelay(attempt);
        }
        if (attempt === THUMBNAIL_MAX_RETRIES) return null;
        // Wait outside the request queue so other visible files can load.
        await waitForRetry(delayMs, signal);
    }
    return null;
}

async function fetchThumbnailOnce(
    url: string,
    signal: AbortSignal,
    priority: () => number,
): Promise<string | number | null> {
    return limited(signal, priority, async () => {
        const response = await fetch(url, {
            credentials: "same-origin",
            headers: { Accept: "image/jpeg, image/png, image/webp" },
            signal: AbortSignal.any([signal, AbortSignal.timeout(10000)]),
            // Only a versioned image is reused without asking the server again.
            cache: url.includes("&version=") ? "default" : "no-cache",
        });
        if ([502, 503, 504].includes(response.status)) {
            await response.body?.cancel();
            const header = response.headers.get("retry-after");
            const retryAfter =
                header !== null && header.trim() !== ""
                    ? Number(header)
                    : Number.NaN;
            return Number.isFinite(retryAfter) && retryAfter >= 0
                ? Math.min(retryAfter * 1000, MAX_BACKOFF_MS)
                : -1;
        }
        const mime = response.headers
            .get("content-type")
            ?.split(";")[0]
            ?.trim();
        if (
            !response.ok ||
            !["image/jpeg", "image/png", "image/webp"].includes(mime || "")
        ) {
            await response.body?.cancel();
            return null;
        }
        if (
            Number(response.headers.get("content-length") || 0) >
            MAX_THUMBNAIL_BYTES
        ) {
            await response.body?.cancel();
            return null;
        }
        const reader = response.body?.getReader();
        if (!reader) return null;
        let length = 0;
        const parts: Uint8Array[] = [];
        try {
            while (true) {
                const chunk = await reader.read();
                if (chunk.done) break;
                length += chunk.value.byteLength;
                if (length > MAX_THUMBNAIL_BYTES) {
                    await reader.cancel();
                    return null;
                }
                parts.push(chunk.value);
            }
        } finally {
            reader.releaseLock();
        }
        if (!length || signal.aborted) return null;
        // The existing image CSP permits data URLs. Never expand it for grid previews.
        let binary = "";
        for (const part of parts)
            for (let i = 0; i < part.length; i += 8192)
                binary += String.fromCharCode(...part.subarray(i, i + 8192));
        return `data:${mime};base64,${btoa(binary)}`;
    });
}

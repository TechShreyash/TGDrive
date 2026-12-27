import { readBoundedResponse } from "../previewIO";

/** The page that plays this video with the browser's own player, if it may. */
export function browserPlayerUrl(
    name: string,
    path: string,
    auth: string,
): string | undefined {
    if (!/\.(mp4|m4v|webm|mov)$/i.test(name)) return undefined;
    return (
        "/stream?" + new URLSearchParams({ path, ...(auth ? { auth } : {}) })
    );
}

export function videoPosterUrl(path: string, auth: string): string {
    return (
        "/api/v1/poster?" +
        new URLSearchParams({ path, ...(auth ? { auth } : {}) })
    );
}

const POSTER_TIMEOUT_MS = 15_000;

/** A missing or unusable stored poster leaves frame decoding to the player. */
export async function loadVideoPoster(
    url: string,
    signal: AbortSignal,
): Promise<Blob | null> {
    const requestSignal = AbortSignal.any([
        signal,
        AbortSignal.timeout(POSTER_TIMEOUT_MS),
    ]);
    try {
        const response = await fetch(url, {
            credentials: "same-origin",
            cache: "no-cache",
            headers: { Accept: "image/jpeg" },
            signal: requestSignal,
        });
        if (
            !response.ok ||
            response.status === 204 ||
            response.headers.get("content-type")?.split(";")[0]?.trim() !==
                "image/jpeg"
        ) {
            await response.body?.cancel();
            return null;
        }
        const bytes = await readBoundedResponse(
            response,
            1024 * 1024,
            requestSignal,
        );
        if (
            bytes.length < 5 ||
            bytes[0] !== 0xff ||
            bytes[1] !== 0xd8 ||
            bytes[2] !== 0xff ||
            bytes.at(-2) !== 0xff ||
            bytes.at(-1) !== 0xd9
        )
            return null;
        return new Blob([bytes.slice()], { type: "image/jpeg" });
    } catch {
        return null;
    }
}

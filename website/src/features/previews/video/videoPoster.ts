import { readBoundedResponse } from "../previewIO";

export function videoPosterUrl(path: string, auth: string): string {
    return (
        "/api/v1/poster?" +
        new URLSearchParams({ path, ...(auth ? { auth } : {}) })
    );
}

/** A missing or unusable stored poster leaves frame decoding to the player. */
export async function loadVideoPoster(
    url: string,
    signal: AbortSignal,
): Promise<Blob | null> {
    // Give stored posters time to arrive without gating player startup on a slow request.
    const requestSignal = AbortSignal.any([signal, AbortSignal.timeout(350)]);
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

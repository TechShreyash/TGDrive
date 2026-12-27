import { ApiError, sessionExpiryHandler } from "../../shared/api";
import { publicMediaFailure } from "../shares/shareOutcome";
import { connectionLost } from "./previewFailure";

export class PreviewLimitError extends Error {}
/** Read no more than limit bytes, releasing the request on every early exit. */
export async function readBoundedResponse(
    response: Response,
    limit: number,
    signal: AbortSignal,
): Promise<Uint8Array> {
    const declared = Number(response.headers.get("Content-Length"));
    if (Number.isFinite(declared) && declared > limit) {
        await response.body?.cancel();
        throw new PreviewLimitError("Preview exceeds the allowed size.");
    }
    const reader = response.body?.getReader();
    if (!reader) throw new Error("The preview response was empty.");
    const abort = () => {
        void reader.cancel().catch(() => {});
    };
    signal.addEventListener("abort", abort, { once: true });
    const chunks: Uint8Array[] = [];
    let size = 0,
        complete = false;
    try {
        signal.throwIfAborted();
        while (true) {
            const { done, value } = await reader.read();
            signal.throwIfAborted();
            if (done) {
                complete = true;
                break;
            }
            size += value.byteLength;
            if (size > limit)
                throw new PreviewLimitError(
                    "Preview exceeds the allowed size.",
                );
            chunks.push(value);
        }
    } finally {
        signal.removeEventListener("abort", abort);
        if (!complete) await reader.cancel().catch(() => {});
        reader.releaseLock();
    }
    const data = new Uint8Array(size);
    let offset = 0;
    for (const chunk of chunks) {
        data.set(chunk, offset);
        offset += chunk.length;
    }
    return data;
}

export async function readSharedMediaError(
    response: Response,
    signal: AbortSignal,
) {
    let code = "";
    try {
        const body = await readBoundedResponse(response, 4096, signal);
        const data: { code?: unknown } | null = JSON.parse(
            new TextDecoder().decode(body),
        );
        if (typeof data?.code === "string") code = data.code;
    } catch {
        // A proxy may return HTML. The HTTP status still identifies the outcome.
        signal.throwIfAborted();
    }
    const error = new ApiError("", response.status, code);
    return new ApiError(
        publicMediaFailure(error).message,
        error.status,
        error.code,
    );
}

/** Read what a viewer shows. Every failure becomes a sentence for the reader. */
export async function readPreviewJson(
    url: string,
    {
        auth,
        limit,
        timeoutMs,
        signal,
    }: { auth: string; limit: number; timeoutMs: number; signal: AbortSignal },
): Promise<unknown> {
    const expireSession = sessionExpiryHandler();
    let response: Response;
    let content: Uint8Array;
    try {
        response = await fetch(url, {
            credentials: "same-origin",
            signal: AbortSignal.any([signal, AbortSignal.timeout(timeoutMs)]),
            headers: { Accept: "application/json" },
        });
        if (!auth) expireSession(response.status);
        else if (!response.ok)
            throw await readSharedMediaError(response, signal);
        content = await readBoundedResponse(response, limit, signal);
    } catch (error) {
        signal.throwIfAborted();
        if (error instanceof ApiError) throw error;
        throw error instanceof PreviewLimitError
            ? new ApiError(
                  "This preview is too large to display. Download the original instead.",
                  413,
              )
            : connectionLost();
    }
    let data: { detail?: unknown; code?: unknown } | null;
    try {
        data = JSON.parse(new TextDecoder().decode(content));
    } catch {
        // A proxy answers with a page while TGDrive restarts.
        throw new ApiError(
            "The server returned an unreadable preview. Try again.",
            502,
        );
    }
    if (!response.ok)
        throw new ApiError(
            typeof data?.detail === "string"
                ? data.detail
                : "This preview could not be loaded. Try again.",
            response.status,
            typeof data?.code === "string" ? data.code : "",
        );
    return data;
}

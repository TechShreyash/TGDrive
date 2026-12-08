export const FIRST_BYTE_TIMEOUT_MS = 6_000;
export const BYTE_IDLE_TIMEOUT_MS = 15_000;
const MAX_TIMER_DELAY_MS = 2_147_483_647;
const INITIAL_RETRY_DELAY_MS = 1_500;
const retryDeadlines = new WeakMap();

export function observeRangeResponse(response, nowMs = Date.now()) {
    if (response.status === 429 || response.status === 503) {
        const hint = response.headers.get("Retry-After")?.trim();
        const delayMs =
            hint && /^\d+$/.test(hint)
                ? Number(hint) * 1_000
                : Date.parse(hint ?? "") - nowMs;
        if (Number.isFinite(delayMs) && delayMs > 0)
            retryDeadlines.set(
                response,
                nowMs + Math.min(delayMs, MAX_TIMER_DELAY_MS),
            );
    }
    return response;
}

export function rangeRetryDeadlineMs(response) {
    return retryDeadlines.get(response) ?? 0;
}

export function receivedRangeEnd(response, offset, requestedEnd, knownSize) {
    const range = /^bytes (\d+)-(\d+)\/(\d+|\*)$/i.exec(
        response.headers.get("Content-Range") ?? "",
    );
    if (response.status !== 206 || !response.body || !range) return;
    const start = Number(range[1]);
    const end = Number(range[2]);
    const size = range[3] === "*" ? knownSize : Number(range[3]);
    if (
        start !== offset ||
        !Number.isSafeInteger(end) ||
        end < start ||
        end > requestedEnd ||
        (range[3] !== "*" && (!Number.isSafeInteger(size) || size < 1)) ||
        (size > 0 &&
            ((knownSize > 0 && knownSize !== size) ||
                end !== Math.min(requestedEnd, size - 1)))
    )
        return;
    return end;
}

export async function waitBeforeRangeFallback(response, signal) {
    const delayMs = Math.max(
        INITIAL_RETRY_DELAY_MS,
        rangeRetryDeadlineMs(response) - Date.now(),
    );
    signal.throwIfAborted();
    await new Promise((resolve) => {
        const finish = () => {
            clearTimeout(timer);
            signal.removeEventListener("abort", finish);
            resolve();
        };
        const timer = setTimeout(finish, delayMs);
        signal.addEventListener("abort", finish, { once: true });
    });
    signal.throwIfAborted();
}

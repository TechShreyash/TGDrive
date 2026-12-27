import { request } from "../../shared/api";

export type FileRequestStatus = {
    queue?: {
        position: number;
        estimated_wait_seconds: number | null;
    } | null;
    phase?:
        | "checking_file"
        | "waiting_for_telegram"
        | "receiving"
        | "retry_wait"
        | "error"
        | null;
    retry_after?: number | null;
    code?: string | null;
    /** What to do about a file that Telegram no longer has. */
    detail?: string;
    /** Whether TGDrive had any bytes of the file to send. */
    started?: boolean;
};

export function fileRequestStatusUrl(
    path: string,
    requestId: string,
    auth?: string | null,
) {
    const params = new URLSearchParams({ path, request_id: requestId });
    if (auth) params.set("auth", auth);
    return "/api/v1/file-status?" + params;
}

export function readFileRequestStatus(
    url: string,
    signal: AbortSignal,
    timeoutMs?: number,
) {
    return request<FileRequestStatus>(url, undefined, {
        signal,
        timeoutMs,
        notifySessionExpiry: !new URL(
            url,
            window.location.origin,
        ).searchParams.has("auth"),
    });
}

/** Poll until stopped. A hidden page asks again when it returns. */
export function watchFileRequestStatus(
    url: string,
    onStatus: (status: FileRequestStatus | null, error?: unknown) => void,
    timeoutMs?: number,
    delayMs = 0,
) {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
        if (document.hidden) {
            document.addEventListener("visibilitychange", poll, {
                once: true,
                signal,
            });
            return;
        }
        let status = null;
        let failure: unknown;
        try {
            status = await readFileRequestStatus(url, signal, timeoutMs);
        } catch (error) {
            failure = error;
        }
        if (signal.aborted) return;
        onStatus(status, failure);
        timer = setTimeout(poll, 2500);
    };
    if (delayMs) timer = setTimeout(poll, delayMs);
    else void poll();
    return () => {
        controller.abort();
        clearTimeout(timer);
    };
}

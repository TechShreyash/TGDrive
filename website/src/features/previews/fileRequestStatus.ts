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
    return request<FileRequestStatus>(url, undefined, { signal, timeoutMs });
}

export function watchFileRequestStatus(
    url: string,
    onStatus: (status: FileRequestStatus | null) => void,
    timeoutMs?: number,
) {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
        let status = null;
        try {
            status = await readFileRequestStatus(
                url,
                controller.signal,
                timeoutMs,
            );
        } catch {
            // Playback and previews continue when status cannot be read.
        }
        if (controller.signal.aborted) return;
        onStatus(status);
        timer = setTimeout(poll, 2500);
    };
    void poll();
    return () => {
        controller.abort();
        clearTimeout(timer);
    };
}

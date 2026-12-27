import { request, sessionExpiryHandler, type Fetcher } from "../../shared/api";

export type SpeedVerdict = "good" | "slow" | "problem" | "skipped";

export interface SpeedStage {
    id: string;
    label: string;
    result: string;
    verdict: SpeedVerdict;
    target: string;
    detail: string;
    advice: string;
    link: string;
}

export interface SpeedReport {
    summary: string;
    finished_at: string;
    seconds: number;
    stages: SpeedStage[];
    notes: string[];
}

export interface SpeedCheckState {
    phase: "idle" | "running" | "finished" | "failed" | "cancelled";
    step: string;
    detail: string;
    steps_done: number;
    steps: number;
    report: SpeedReport | null;
}

export interface BrowserReadings {
    answer_ms?: number;
    download_mbps?: number;
    upload_mbps?: number;
}

const endpoint = "/api/v1/speedcheck";
const KIB = 1024;
const DOWNLOAD_BYTES = 16 * KIB * KIB;
const FIRST_UPLOAD_BYTES = 256 * KIB;
const LARGEST_UPLOAD_BYTES = 4 * KIB * KIB;
/** Slow connections end here with the bytes that arrived. */
const PART_MS = 5000;
const TIMEOUT_MS = 20000;

export const speedCheckApi = {
    state: (signal: AbortSignal) =>
        request<SpeedCheckState>(endpoint, undefined, {
            signal,
            timeoutMs: 15000,
        }),
    start: (telegram: boolean, browser: BrowserReadings) =>
        request<SpeedCheckState>(endpoint, { telegram, browser }),
    cancel: () => request<SpeedCheckState>(endpoint + "/cancel", {}),
    reportUrl: (format: "markdown" | "json") =>
        `${endpoint}/report?format=${format}`,
};

export function median(values: number[]): number | undefined {
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.floor(sorted.length / 2)];
}

export function mbps(bytes: number, milliseconds: number): number {
    return (bytes * 8) / 1000 / Math.max(milliseconds, 1);
}

interface Tools {
    signal: AbortSignal;
    fetcher?: Fetcher;
    now?: () => number;
}

async function send(
    url: string,
    { signal, fetcher = fetch }: Tools,
    options: RequestInit = {},
): Promise<Response> {
    const expireSession = sessionExpiryHandler();
    const response = await fetcher(url, {
        cache: "no-store",
        credentials: "same-origin",
        ...options,
        signal: AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]),
    });
    expireSession(response.status);
    if (!response.ok) throw new Error("The server did not answer the test.");
    return response;
}

async function measureAnswer(tools: Tools): Promise<number | undefined> {
    const now = tools.now ?? (() => performance.now());
    const times: number[] = [];
    // The first request can open a connection, which later ones reuse.
    for (let attempt = 0; attempt < 6; attempt++) {
        const started = now();
        await (await send("/health/live", tools)).text();
        if (attempt > 0) times.push(now() - started);
    }
    return median(times);
}

async function measureDownload(tools: Tools): Promise<number | undefined> {
    const now = tools.now ?? (() => performance.now());
    const response = await send(
        `${endpoint}/browser?size=${DOWNLOAD_BYTES}`,
        tools,
    );
    const reader = response.body?.getReader();
    if (!reader) return undefined;
    // Count from the first bytes on, so the waiting time is not included.
    await reader.read();
    const started = now();
    let bytes = 0;
    let elapsed = 0;
    while (elapsed < PART_MS) {
        const { done, value } = await reader.read();
        if (done) break;
        bytes += value.length;
        elapsed = now() - started;
    }
    await reader.cancel();
    return bytes ? mbps(bytes, elapsed) : undefined;
}

function randomBytes(size: number): Uint8Array<ArrayBuffer> {
    const bytes = new Uint8Array(size);
    // The browser fills at most 64 KiB in one call.
    for (let offset = 0; offset < size; offset += 64 * KIB)
        crypto.getRandomValues(bytes.subarray(offset, offset + 64 * KIB));
    return bytes;
}

async function measureUpload(
    tools: Tools,
    answerMs: number,
): Promise<number | undefined> {
    const now = tools.now ?? (() => performance.now());
    const upload = async (size: number) => {
        const body = randomBytes(size);
        const started = now();
        await (
            await send(`${endpoint}/browser`, tools, { method: "POST", body })
        ).text();
        // The answer needs one more way back, which is not part of the upload.
        return Math.max(1, now() - started - answerMs);
    };
    const first = await upload(FIRST_UPLOAD_BYTES);
    const size = Math.min(
        LARGEST_UPLOAD_BYTES,
        Math.floor((FIRST_UPLOAD_BYTES * PART_MS) / first),
    );
    return size > FIRST_UPLOAD_BYTES
        ? mbps(size, await upload(size))
        : mbps(FIRST_UPLOAD_BYTES, first);
}

/** The way between this browser and the server; a failed part is left out. */
export async function measureBrowser(tools: Tools): Promise<BrowserReadings> {
    const attempt = async (measure: () => Promise<number | undefined>) => {
        try {
            return await measure();
        } catch (cause) {
            if (tools.signal.aborted) throw cause;
            return undefined;
        }
    };
    const answer_ms = await attempt(() => measureAnswer(tools));
    const download_mbps = await attempt(() => measureDownload(tools));
    const upload_mbps = await attempt(() =>
        measureUpload(tools, answer_ms ?? 0),
    );
    return { answer_ms, download_mbps, upload_mbps };
}

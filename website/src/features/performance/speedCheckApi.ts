import { request, sessionExpiryHandler, type Fetcher } from "../../shared/api";

export type SpeedVerdict = "good" | "slow" | "problem" | "skipped";

/** What one account, or several together, reached. */
/** What a reading means for the owner, and the readings it follows from. */
export interface SpeedAnswer {
    id: string;
    label: string;
    result: string;
    reason: string;
}

export interface SpeedStage {
    id: string;
    label: string;
    /** The number inside `result`, or null when nothing was measured. */
    value?: number | null;
    result: string;
    verdict: SpeedVerdict;
    target: string;
    detail: string;
    advice: string;
    link: string;
    /** Telegram only: what each account reached alone. */
    accounts?: {
        label: string;
        result: string;
        problem?: string;
        /** Set when the account was much slower than the others. */
        note?: string;
    }[];
    /** The last comparable check, when this part changed clearly. */
    previous?: { result: string; better: boolean };
}

export interface SpeedReport {
    summary: string;
    finished_at: string;
    seconds: number;
    answers?: SpeedAnswer[];
    stages: SpeedStage[];
    notes: string[];
}

export interface SpeedCheckLimits {
    /** How long each Telegram account is tested. */
    seconds: number;
    /** The most data that the whole check moves each way, such as "1.6 GB". */
    most: string;
    /** How long the check takes, such as "about a minute". */
    takes: string;
}

export interface SpeedCheckState {
    phase: "idle" | "running" | "finished" | "failed" | "cancelled";
    step: string;
    detail: string;
    steps_done: number;
    steps: number;
    /** How much of the expected time is over, from 0 to 1. */
    progress?: number | null;
    /** What the next check may use on this drive, in words. */
    limits?: { normal: SpeedCheckLimits };
    report: SpeedReport | null;
    /** How long ago the server finished measuring the report. */
    report_age_seconds?: number | null;
}

export interface BrowserReadings {
    answer_ms?: number;
    download_mbps?: number;
    upload_mbps?: number;
}

const endpoint = "/api/v1/speedcheck";
const KIB = 1024;
/** The server accepts smaller tests from the visitors of a public demo. */
const DOWNLOAD_BYTES = { owner: 16 * KIB * KIB, visitor: 8 * KIB * KIB };
const LARGEST_UPLOAD_BYTES = { owner: 4 * KIB * KIB, visitor: 2 * KIB * KIB };
const FIRST_UPLOAD_BYTES = 256 * KIB;
/** Slow connections end here with the bytes that arrived. */
const PART_MS = 5000;
const TIMEOUT_MS = 20000;
/** How often a request asks for its turn while other visitors measure. */
const TURNS = 8;
const LONGEST_TURN_SECONDS = 2;

/** The readings of this browser as parameters: they are never stored. */
function parameters(own: BrowserReadings, first: Record<string, string> = {}) {
    const query = new URLSearchParams(first);
    for (const [part, value] of Object.entries(own))
        if (value !== undefined) query.set(part, String(value));
    return query.size ? "?" + query : "";
}

export const speedCheckApi = {
    state: (signal: AbortSignal, own: BrowserReadings = {}) =>
        request<SpeedCheckState>(endpoint + parameters(own), undefined, {
            signal,
            timeoutMs: 15000,
        }),
    start: (telegram: boolean, browser: BrowserReadings) =>
        request<SpeedCheckState>(endpoint, { telegram, browser }),
    cancel: () => request<SpeedCheckState>(endpoint + "/cancel", {}),
    reportUrl: (format: "markdown" | "json", own: BrowserReadings = {}) =>
        endpoint + "/report" + parameters(own, { format }),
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
    /** A visitor of a public demo shares the server with others. */
    visitor?: boolean;
    fetcher?: Fetcher;
    now?: () => number;
}

function pause(milliseconds: number, signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
        const stop = () => {
            clearTimeout(timer);
            reject(signal.reason);
        };
        const timer = setTimeout(() => {
            signal.removeEventListener("abort", stop);
            resolve();
        }, milliseconds);
        if (signal.aborted) stop();
        else signal.addEventListener("abort", stop, { once: true });
    });
}

async function send(
    url: string,
    { signal, fetcher = fetch, now = () => performance.now() }: Tools,
    options: RequestInit = {},
): Promise<{ response: Response; started: number }> {
    for (let turn = 1; ; turn++) {
        const expireSession = sessionExpiryHandler();
        const started = now();
        const response = await fetcher(url, {
            cache: "no-store",
            credentials: "same-origin",
            ...options,
            signal: AbortSignal.any([signal, AbortSignal.timeout(TIMEOUT_MS)]),
        });
        expireSession(response.status);
        if (response.ok) return { response, started };
        const wait = Number(response.headers.get("Retry-After"));
        if (
            response.status !== 429 ||
            !(wait > 0 && wait <= LONGEST_TURN_SECONDS) ||
            turn === TURNS
        )
            throw new Error("The server did not answer the test.");
        // Not everybody should come back at the same moment.
        await pause(wait * 1000 * (0.5 + Math.random()), signal);
    }
}

async function measureAnswer(tools: Tools): Promise<number | undefined> {
    const now = tools.now ?? (() => performance.now());
    const times: number[] = [];
    // The first request can open a connection, which later ones reuse.
    for (let attempt = 0; attempt < 6; attempt++) {
        const { response, started } = await send("/health/live", tools);
        await response.text();
        if (attempt > 0) times.push(now() - started);
    }
    return median(times);
}

async function measureDownload(tools: Tools): Promise<number | undefined> {
    const now = tools.now ?? (() => performance.now());
    const size = DOWNLOAD_BYTES[tools.visitor ? "visitor" : "owner"];
    const { response } = await send(`${endpoint}/browser?size=${size}`, tools);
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
        const { response, started } = await send(`${endpoint}/browser`, tools, {
            method: "POST",
            body,
        });
        await response.text();
        // The answer needs one more way back, which is not part of the upload.
        return Math.max(1, now() - started - answerMs);
    };
    const first = await upload(FIRST_UPLOAD_BYTES);
    const size = Math.min(
        LARGEST_UPLOAD_BYTES[tools.visitor ? "visitor" : "owner"],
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

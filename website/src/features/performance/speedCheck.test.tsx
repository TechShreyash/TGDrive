import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SpeedCheckReport } from "./SpeedCheck";
import {
    mbps,
    measureBrowser,
    median,
    speedCheckApi,
    type SpeedReport,
} from "./speedCheckApi";

const MIB = 1024 * 1024;

beforeEach(() => vi.stubGlobal("window", new EventTarget()));
afterEach(() => vi.unstubAllGlobals());

/** A server whose answers move a clock, so no test waits. */
function server({
    downloadMs = 100,
    uploadMsPerMib = 50,
    status = 200,
}: {
    downloadMs?: number;
    uploadMsPerMib?: number;
    status?: number;
} = {}) {
    let time = 0;
    const uploads: number[] = [];
    const urls: string[] = [];
    const fetcher = async (url: string, options?: RequestInit) => {
        urls.push(url);
        if (options?.method === "POST") {
            const size = (options.body as Uint8Array).length;
            uploads.push(size);
            time += 10 + (size / MIB) * uploadMsPerMib;
            return new Response("{}", { status });
        }
        if (url.includes("?size=")) {
            let sent = 0;
            const total = Number(url.split("=")[1]);
            return new Response(
                new ReadableStream({
                    pull(stream) {
                        if (sent) time += downloadMs;
                        stream.enqueue(new Uint8Array(MIB));
                        sent += MIB;
                        if (sent >= total) stream.close();
                    },
                }),
                { status },
            );
        }
        time += 10;
        return new Response("{}", { status });
    };
    return { fetcher, now: () => time, uploads, urls };
}

describe("measuring the way between browser and server", () => {
    it("measures the answer time, the download and the upload", async () => {
        const { fetcher, now, uploads } = server();
        const readings = await measureBrowser({
            signal: new AbortController().signal,
            fetcher,
            now,
        });
        expect(readings.answer_ms).toBe(10);
        // 1 MiB each 100 ms is about 84 Mbps, in both directions as set up here.
        expect(readings.download_mbps).toBeGreaterThan(70);
        expect(readings.download_mbps).toBeLessThan(100);
        expect(readings.upload_mbps).toBeCloseTo(mbps(MIB, 50), 0);
        expect(uploads).toEqual([256 * 1024, 4 * MIB]);
    });
    it("sends only the first small upload over a slow connection", async () => {
        const { fetcher, now, uploads } = server({ uploadMsPerMib: 40_000 });
        const readings = await measureBrowser({
            signal: new AbortController().signal,
            fetcher,
            now,
        });
        expect(uploads).toEqual([256 * 1024]);
        expect(readings.upload_mbps).toBeCloseTo(mbps(MIB, 40_000), 2);
    });
    it("ends a slow download after five seconds with its speed", async () => {
        const { fetcher, now } = server({ downloadMs: 2000 });
        const readings = await measureBrowser({
            signal: new AbortController().signal,
            fetcher,
            now,
        });
        expect(now()).toBeLessThan(12_000);
        expect(readings.download_mbps).toBeGreaterThan(3);
        expect(readings.download_mbps).toBeLessThan(6);
    });
    it("leaves out parts that fail, but stops when the owner stops it", async () => {
        const { fetcher, now } = server({ status: 500 });
        expect(
            await measureBrowser({
                signal: new AbortController().signal,
                fetcher,
                now,
            }),
        ).toEqual({});
        const controller = new AbortController();
        controller.abort();
        await expect(
            measureBrowser({
                signal: controller.signal,
                fetcher: () => Promise.reject(new Error("aborted")),
                now,
            }),
        ).rejects.toThrow("aborted");
    });
    it("uses the middle value", () => {
        expect(median([9, 1, 5])).toBe(5);
        expect(median([])).toBeUndefined();
    });
});

describe("speed check requests and result", () => {
    it("accepts a failed check as a state instead of a request error", async () => {
        const state = {
            phase: "failed",
            step: "",
            detail: "No space.",
            steps_done: 0,
            steps: 0,
            report: null,
        };
        vi.stubGlobal("fetch", async () => Response.json(state));
        await expect(
            speedCheckApi.state(new AbortController().signal),
        ).resolves.toEqual(state);
    });
    it("shows the summary, a word for each verdict, and help only where needed", () => {
        const stage = {
            id: "a",
            label: "MongoDB answer",
            result: "64 ms",
            target: "5 ms or less",
            link: "https://example.test/docs#database-distance",
            detail: "",
        };
        const report: SpeedReport = {
            summary: "The slowest part is “MongoDB answer”.",
            finished_at: "2026-12-27 10:00 UTC",
            seconds: 60,
            notes: ["A small check ran."],
            stages: [
                { ...stage, verdict: "problem", advice: "Move it closer." },
                { ...stage, id: "b", verdict: "good", advice: "" },
                { ...stage, id: "c", verdict: "skipped", advice: "" },
            ],
        };
        const html = renderToStaticMarkup(<SpeedCheckReport report={report} />);
        expect(html).toContain("The slowest part is");
        for (const word of ["Problem", "Good", "Not measured"])
            expect(html).toContain(word);
        expect(html.match(/How to improve it/g)).toHaveLength(1);
        expect(html).toContain('aria-label="How to improve: MongoDB answer"');
        expect(html).toContain("A small check ran.");
        expect(html).toContain("/api/v1/speedcheck/report?format=json");
    });
});

import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    CheckLimits,
    checkProgress,
    groupStages,
    measuredAgo,
    reachedShare,
    SpeedCheckReport,
} from "./SpeedCheck";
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
    it("sends smaller tests for a visitor of a demo", async () => {
        const { fetcher, now, uploads, urls } = server();
        await measureBrowser({
            signal: new AbortController().signal,
            visitor: true,
            fetcher,
            now,
        });
        expect(uploads).toEqual([256 * 1024, 2 * MIB]);
        expect(urls).toContain(
            "/api/v1/speedcheck/browser?size=" + String(8 * MIB),
        );
    });
    it("waits for its turn without counting the wait", async () => {
        const { fetcher, now, uploads } = server();
        let refusals = 2;
        const readings = await measureBrowser({
            signal: new AbortController().signal,
            fetcher: async (url, options) =>
                options?.method === "POST" && refusals-- > 0
                    ? new Response("{}", {
                          status: 429,
                          headers: { "Retry-After": "0.01" },
                      })
                    : fetcher(url, options),
            now,
        });
        expect(uploads).toHaveLength(2);
        expect(readings.upload_mbps).toBeCloseTo(mbps(MIB, 50), 0);
    });
    it("leaves a part out when the turn is far away or never comes", async () => {
        for (const wait of ["200", "0.001"]) {
            const { fetcher, now } = server();
            let asked = 0;
            const readings = await measureBrowser({
                signal: new AbortController().signal,
                fetcher: async (url, options) => {
                    if (!url.includes("size=")) return fetcher(url, options);
                    asked++;
                    return new Response("{}", {
                        status: 429,
                        headers: { "Retry-After": wait },
                    });
                },
                now,
            });
            expect(asked).toBe(wait === "200" ? 1 : 8);
            expect(readings.download_mbps).toBeUndefined();
            expect(readings.answer_ms).toBe(10);
            expect(readings.upload_mbps).toBeGreaterThan(0);
        }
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
        expect(html).toContain('/api/v1/speedcheck/report?format=json"');
        expect(html).toContain("2026-12-27 10:00 UTC");

        const visitor = renderToStaticMarkup(
            <SpeedCheckReport
                report={report}
                measuredAt={Date.now() - 125_000}
                own={{ answer_ms: 12, download_mbps: undefined }}
            />,
        );
        expect(visitor).toContain("Server measured 2 minutes ago");
        expect(visitor).toContain('report?format=json&amp;answer_ms=12"');
    });
    it("shows the average, each account and what the speeds mean", () => {
        const stage = {
            id: "telegram_upload",
            label: "Server to Telegram, average per account",
            value: 20,
            result: "20 Mbps",
            verdict: "slow" as const,
            target: "40 Mbps or more",
            detail: "The average of 2 of 3 accounts, each tested alone.",
            advice: "",
            link: "",
            accounts: [
                { label: "Account 1 (bot)", result: "61 Mbps", problem: "" },
                {
                    label: "Account 2 (bot)",
                    result: "No result",
                    problem: "x1",
                },
                {
                    label: "Account 3 (bot)",
                    result: "4 Mbps",
                    problem: "",
                    note: "much slower than the others",
                },
            ],
            previous: { result: "120 Mbps", better: true },
        };
        const report: SpeedReport = {
            summary: "Every measured part is fast enough.",
            finished_at: "",
            seconds: 60,
            notes: [],
            answers: [
                {
                    id: "video",
                    label: "Video without waiting",
                    result: "4K",
                    reason: "Needs 25 Mbps, you have 94 Mbps",
                },
            ],
            stages: [
                stage,
                {
                    ...stage,
                    id: "telegram_download",
                    accounts: [],
                    previous: { result: "900 Mbps", better: false },
                },
            ],
        };
        const html = renderToStaticMarkup(<SpeedCheckReport report={report} />);
        // Half of a good speed is half of the bar.
        expect(html).toMatch(/pf-reached.*?width:50%/);
        expect(html).toContain("The average of 2 of 3 accounts");
        expect(html).toMatch(/Better: <\/span>was 120 Mbps/);
        expect(html).toMatch(/Worse: <\/span>was 900 Mbps/);
        expect(html.match(/Each account/g)).toHaveLength(1);
        expect(html).toContain("<small>x1</small>");
        expect(html).toContain("<small>much slower than the others</small>");
        const means = html.indexOf("What this means for you");
        expect(means).toBeGreaterThan(html.indexOf("Every measured part"));
        expect(means).toBeLessThan(html.indexOf("Speed check results"));
        expect(html).toContain("Needs 25 Mbps, you have 94 Mbps");
    });
    it("says before the start what it moves, and moves its bar", () => {
        const limits = { seconds: 4, most: "1.6 GB", takes: "about a minute" };
        expect(
            renderToStaticMarkup(<CheckLimits limits={limits} />).replaceAll(
                "<!-- -->",
                "",
            ),
        ).toContain(
            "It takes about a minute. Each Telegram account is tested alone for about 4 seconds. The whole check moves at most 1.6 GB each way.",
        );
        expect(checkProgress(null)).toBe(0);
        const state = { steps: 10, steps_done: 5 };
        expect(checkProgress({ ...state, progress: 0 })).toBe(0.1);
        expect(checkProgress({ ...state, progress: 1 })).toBe(1);
        // A server that does not know it yet.
        expect(checkProgress(state)).toBeCloseTo(0.55);
    });
    it("shows the usual bar and no list for a single account", () => {
        const report: SpeedReport = {
            summary: "",
            finished_at: "",
            seconds: 60,
            notes: [],
            stages: [
                {
                    id: "telegram_upload",
                    label: "Server to Telegram",
                    value: 20,
                    result: "20 Mbps",
                    verdict: "slow",
                    target: "40 Mbps or more",
                    detail: "",
                    advice: "Add a second bot",
                    link: "",
                    accounts: [{ label: "Account 1 (bot)", result: "20 Mbps" }],
                },
            ],
        };
        const html = renderToStaticMarkup(<SpeedCheckReport report={report} />);
        expect(html).toMatch(/pf-reached.*?width:50%/);
        expect(html).not.toContain("Each account");
        expect(html).not.toContain("What this means for you");
    });
    it("sends the numbers of a visitor only as parameters", async () => {
        const urls: string[] = [];
        vi.stubGlobal("fetch", async (url: string) => {
            urls.push(url);
            return Response.json({ phase: "idle" });
        });
        const { signal } = new AbortController();
        await speedCheckApi.state(signal);
        await speedCheckApi.state(signal, { answer_ms: 5, upload_mbps: 1.5 });
        expect(urls).toEqual([
            "/api/v1/speedcheck",
            "/api/v1/speedcheck?answer_ms=5&upload_mbps=1.5",
        ]);
    });
    it("says how old a shared result is", () => {
        const minute = 60_000;
        expect(measuredAgo(minute - 1)).toBe("Server measured just now");
        expect(measuredAgo(minute)).toBe("Server measured 1 minute ago");
        expect(measuredAgo(90 * minute)).toBe("Server measured 1 hour ago");
        expect(measuredAgo(72 * 60 * minute)).toBe(
            "Server measured 3 days ago",
        );
    });
    it("groups the parts and shows how much of a good value each reached", () => {
        const stage = (id: string, value: number | null, target: string) => ({
            id,
            label: id,
            value,
            result: "",
            verdict: "good" as const,
            target,
            detail: "",
            advice: "",
            link: "",
        });
        expect(
            groupStages([
                stage("disk_write", 1, "80 MiB/s or more"),
                stage("browser_answer", 1, "100 ms or less"),
                stage("a_new_part", 1, "1 ms or less"),
            ]).map(({ title, stages }) => [title, stages.length]),
        ).toEqual([
            ["Your connection", 1],
            ["Server", 2],
        ]);
        expect(reachedShare(stage("a", 20, "80 MiB/s or more"))).toBe(0.25);
        expect(reachedShare(stage("a", 900, "1,500 ms or less"))).toBe(1);
        expect(reachedShare(stage("a", 40, "10 ms or less"))).toBe(0.25);
        expect(reachedShare(stage("a", null, "10 ms or less"))).toBeNull();
    });
});

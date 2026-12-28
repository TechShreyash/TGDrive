import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { ApiError } from "../../shared/api";
import {
    CacheCoverage,
    CacheCapacity,
    coverageRanges,
    cachedFileComplete,
    cachedFileLabel,
    currentPreloadJobs,
    partialCacheNote,
} from "./Preloads";
import { loadPoints, queueWait, recentSamples } from "./TelegramAccountsTab";
import {
    samplesInWindow,
    nearestSampleAt,
    historyDuration,
    metricSegments,
    metricCeiling,
} from "./MetricChart";
import { UsageMeter } from "./UsageMeter";
import StreamMemoryFact from "./StreamMemoryFact";
import ServerSize, { currentLimit, helperStatus } from "./ServerSize";
import {
    GIB,
    MIB,
    performanceApi,
    performanceChanges,
    performanceDraft,
    performanceCategoryDraft,
    type PerformancePreferences,
    type PreloadJob,
    type ResourceSample,
} from "./performanceApi";

export const preferences: PerformancePreferences = {
    revision: '"revision-one"',
    timezone: "Asia/Kolkata",
    auto_preload: true,
    max_concurrent_transfers: null,
    upload_split_mib: 2000,
    upload_limit_bytes_per_second: null,
    download_limit_bytes_per_second: null,
    cache_disk_limit_bytes: null,
    cache_memory_limit_bytes: null,
    staging_limit_bytes: null,
    protected_free_bytes: null,
};
beforeEach(() => vi.stubGlobal("window", new EventTarget()));
afterEach(() => vi.unstubAllGlobals());

describe("performance settings and HTTP boundaries", () => {
    it("keeps explicit resource modes and strict unit conversion separate from effective budgets", () => {
        const draft = performanceDraft(preferences);
        expect(draft.cache_disk_limit_bytes.mode).toBe("automatic");
        expect(
            performanceChanges(
                {
                    ...draft,
                    cache_disk_limit_bytes: { mode: "custom", value: "2.5" },
                    cache_memory_limit_bytes: { mode: "disabled", value: "" },
                    protected_free_bytes: { mode: "none", value: "" },
                },
                preferences,
            ),
        ).toEqual({
            cache_disk_limit_bytes: 2.5 * GIB,
            cache_memory_limit_bytes: 0,
            protected_free_bytes: 0,
        });
        expect(
            performanceDraft({ ...preferences, cache_disk_limit_bytes: 0 })
                .cache_disk_limit_bytes.mode,
        ).toBe("disabled");
        expect(
            performanceDraft({ ...preferences, protected_free_bytes: 0 })
                .protected_free_bytes.mode,
        ).toBe("none");
    });
    it.each(["", "0", "-1", "not-a-number", "Infinity", "1e30"])(
        "rejects custom resource input %s without silently selecting automatic or disabled",
        (value) => {
            expect(() =>
                performanceChanges(
                    {
                        ...performanceDraft(preferences),
                        cache_disk_limit_bytes: { mode: "custom", value },
                    },
                    preferences,
                ),
            ).toThrow("Media disk cache");
        },
    );
    it("rejects an unsupported staging disable mode and preserves category drafts", () => {
        const draft = {
            ...performanceDraft(preferences),
            cache_disk_limit_bytes: { mode: "custom" as const, value: "" },
            staging_limit_bytes: { mode: "custom" as const, value: "4" },
        };
        expect(
            performanceChanges(
                performanceCategoryDraft(draft, preferences, "transfers"),
                preferences,
            ),
        ).toEqual({ staging_limit_bytes: 4 * GIB });
        expect(() =>
            performanceChanges(
                {
                    ...performanceDraft(preferences),
                    staging_limit_bytes: { mode: "disabled", value: "" },
                },
                preferences,
            ),
        ).toThrow("valid mode");
    });
    it("saves only the visible category's owner choices", () => {
        const draft = {
            ...performanceDraft(preferences),
            timezone: "UTC",
            upload_split_mib: "",
        };
        expect(
            performanceChanges(
                performanceCategoryDraft(draft, preferences, "regional"),
                preferences,
            ),
        ).toEqual({ timezone: "UTC" });
        expect(
            performanceChanges(
                performanceCategoryDraft(
                    { ...draft, upload_split_mib: "512" },
                    preferences,
                    "transfers",
                ),
                preferences,
            ),
        ).toEqual({ upload_split_mib: 512 });
        expect(
            performanceChanges(
                performanceCategoryDraft(
                    { ...draft, auto_preload: false },
                    preferences,
                    "cache",
                ),
                preferences,
            ),
        ).toEqual({ auto_preload: false });
    });
    it.each(["", "-1", "1.5", "2001"])(
        "rejects an invalid split size %s",
        (value) => {
            expect(() =>
                performanceChanges(
                    {
                        ...performanceDraft(preferences),
                        upload_split_mib: value,
                    },
                    preferences,
                ),
            ).toThrow("File split size");
        },
    );
    it("saves concurrent transfers within the transfers category", () => {
        const draft = {
            ...performanceDraft(preferences),
            max_concurrent_transfers: { mode: "custom" as const, value: "4" },
        };
        expect(
            performanceChanges(
                performanceCategoryDraft(draft, preferences, "transfers"),
                preferences,
            ),
        ).toEqual({ max_concurrent_transfers: 4 });
        expect(
            performanceChanges(performanceDraft(preferences), {
                ...preferences,
                max_concurrent_transfers: 4,
            }),
        ).toEqual({ max_concurrent_transfers: null });
    });
    it.each(["", "0", "-1", "1.5", "65", "abc"])(
        "rejects an invalid concurrent transfers value %s",
        (value) => {
            expect(() =>
                performanceChanges(
                    {
                        ...performanceDraft(preferences),
                        max_concurrent_transfers: { mode: "custom", value },
                    },
                    preferences,
                ),
            ).toThrow("Concurrent transfers");
        },
    );
    it("rejects unknown timezones without coercion", () => {
        expect(() =>
            performanceChanges(
                { ...performanceDraft(preferences), timezone: "not/a-zone" },
                preferences,
            ),
        ).toThrow("valid timezone");
    });
    it("guards preference writes with the exact revision and same-origin cookies", async () => {
        const fetcher = vi.fn(async () => Response.json(preferences));
        vi.stubGlobal("fetch", fetcher);
        await performanceApi.save(
            { auto_preload: false },
            preferences.revision,
        );
        const [url, options] = fetcher.mock.calls[0] as unknown as [
            string,
            RequestInit,
        ];
        expect(url).toBe("/api/v1/settings/performance");
        expect(options.credentials).toBe("same-origin");
        expect(options.method).toBe("PATCH");
        expect(new Headers(options.headers).get("If-Match")).toBe(
            preferences.revision,
        );
        expect(JSON.parse(options.body as string)).toEqual({
            auto_preload: false,
        });
    });
    it("preserves conflict and preparation-capacity errors for actionable UI", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json(
                    {
                        detail: "Reload the changed settings",
                        code: "SETTINGS_CONFLICT",
                    },
                    { status: 409 },
                ),
            ),
        );
        await expect(
            performanceApi.save({}, preferences.revision),
        ).rejects.toMatchObject({ status: 409, code: "SETTINGS_CONFLICT" });
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json(
                    {
                        detail: "Increase cache capacity",
                        code: "PRELOAD_CAPACITY",
                    },
                    { status: 507 },
                ),
            ),
        );
        await expect(
            performanceApi.prepare("/private-id"),
        ).rejects.toBeInstanceOf(ApiError);
        await expect(performanceApi.prepare("/private-id")).rejects.toThrow(
            "Increase cache capacity",
        );
    });
    it("encodes cancellation IDs and clears one cache file without passing source locations", async () => {
        const fetcher = vi.fn(async () => Response.json({ status: "ok" }));
        vi.stubGlobal("fetch", fetcher);
        await performanceApi.cancel("opaque/id");
        await performanceApi.clear("cache-id");
        await performanceApi.clear();
        const calls = fetcher.mock.calls as unknown as [string, RequestInit][];
        expect(calls[0]?.[0]).toBe("/api/v1/preloads/opaque%2Fid/cancel");
        expect(JSON.parse(calls[1]?.[1].body as string)).toEqual({
            file_id: "cache-id",
        });
        expect(JSON.parse(calls[2]?.[1].body as string)).toEqual({});
    });
});

describe("server size", () => {
    const helpers = {
        running: 1,
        waiting: 2,
        waiting_for: "memory" as const,
        reserved_bytes: 256 * MIB,
        budget_bytes: 640 * MIB,
    };
    it("names the measured server, chosen sizes and what holds work back", () => {
        const html = renderToStaticMarkup(
            <ServerSize
                tuning={{
                    running: true,
                    values: {},
                    reasons: {},
                    server: {
                        cores: 1.5,
                        memory_bytes: 4 * GIB,
                        memory_shared: true,
                    },
                    sizes: {
                        io_threads: 28,
                        transfers: 2,
                        previews: 1,
                        archive_jobs: 1,
                    },
                    helpers,
                    limited_by: ["cpu", "memory"],
                }}
            />,
        );
        expect(html).toContain("1.5 cores");
        expect(html).toContain("4 GiB");
        expect(html).toContain("Shared with other programs");
        expect(html).toContain("1 preview, 1 archive job");
        expect(html).toContain("1 running, 2 waiting for free memory");
        expect(html).toContain("CPU, Free memory");
    });
    it("stays hidden for a report from an older server", () => {
        expect(
            renderToStaticMarkup(
                <ServerSize
                    tuning={{ running: true, values: {}, reasons: {} }}
                />,
            ),
        ).toBe("");
        expect(currentLimit([])).toBe("Nothing waits");
        expect(
            helperStatus({ ...helpers, waiting: 1, waiting_for: "helpers" }),
        ).toBe("1 running, 1 waiting for their turn");
    });
});

describe("cache coverage and observed queue estimates", () => {
    it("explains a partly cached file from its latest preload", () => {
        const job = {
            id: "job",
            file_id: "file",
            name: "a.mkv",
            state: "ready",
            mode: "manual",
            bytes_done: 10,
            target_bytes: 10,
            size: 10,
            start: 0,
            end: 10,
        };
        expect(partialCacheNote()).toContain("recently used parts");
        expect(partialCacheNote(job)).toContain("expired or made room");
        expect(partialCacheNote({ ...job, target_bytes: 4 })).toContain(
            "recently used parts",
        );
        expect(partialCacheNote({ ...job, state: "cancelled" })).toContain(
            "was cancelled",
        );
        expect(partialCacheNote({ ...job, state: "failed" })).toContain(
            "try again",
        );
    });
    it("uses authoritative names and purpose without inferring from identifiers", () => {
        const file = {
            id: "cache-key",
            message_id: 17,
            name: "Episode <1>.mkv",
            size: 100,
            ready_bytes: 100,
            complete: true,
            ready_ranges: [[0, 100]] as [number, number][],
        };
        expect(cachedFileLabel(file)).toBe("Episode <1>.mkv");
        expect(cachedFileLabel({ ...file, purpose: "original" })).toBe(
            "Episode <1>.mkv",
        );
        expect(cachedFileLabel({ ...file, purpose: "poster" })).toBe(
            "Poster for Episode <1>.mkv",
        );
        expect(cachedFileLabel({ ...file, name: "", purpose: "unknown" })).toBe(
            "Cached data · message 17",
        );
        expect(
            cachedFileLabel({ ...file, name: "", message_id: undefined }),
        ).toBe("Cached data · cache-ke");
        const poster = renderToStaticMarkup(
            <CacheCoverage file={{ ...file, purpose: "poster" }} showName />,
        );
        expect(poster).toContain("Poster for Episode &lt;1&gt;.mkv");
        expect(poster).toContain("100% · Poster cached");
        expect(poster).not.toContain("Fully cached");
        const partial = renderToStaticMarkup(
            <CacheCoverage
                file={{ ...file, purpose: "poster", ready_ranges: [[0, 20]] }}
            />,
        );
        expect(partial).toContain("20% · Partial");
        expect(partial).not.toContain("Poster cached");
    });
    it("shows actual tier usage and distinguishes zero capacity from unavailable memory", () => {
        const usage = renderToStaticMarkup(
            <CacheCapacity
                label="Memory cache"
                used={80 * MIB}
                limit={256 * MIB}
            />,
        );
        expect(usage).toContain("80 MiB");
        expect(usage).toContain("256 MiB");
        expect(usage).toContain("31%");
        expect(usage).toContain(
            'aria-valuetext="80 MiB of 256 MiB used (31%)"',
        );
        const partial = renderToStaticMarkup(
            <CacheCapacity label="Memory cache" used={MIB} limit={256 * MIB} />,
        );
        expect(partial).toContain("&lt;1%");
        expect(partial).toContain(
            'aria-valuetext="1 MiB of 256 MiB used (less than 1%)"',
        );
        const empty = renderToStaticMarkup(
            <CacheCapacity label="Memory cache" used={0} limit={256 * MIB} />,
        );
        expect(empty).toContain('aria-valuetext="0 B of 256 MiB used (0%)"');
        const disabled = renderToStaticMarkup(
            <CacheCapacity
                label="Disk cache"
                used={0}
                limit={0}
                disabled
                unavailable
            />,
        );
        expect(disabled).toContain("Disabled");
        expect(disabled).not.toContain("<progress");
        const pressure = renderToStaticMarkup(
            <CacheCapacity
                label="Memory cache"
                used={20}
                limit={0}
                unavailable
            />,
        );
        expect(pressure).toContain("Unavailable");
        expect(pressure).not.toContain("Disabled");
        expect(pressure).not.toContain("NaN");
    });
    it("uses the latest per-file job before searching or showing old failures", () => {
        const job = (
            file_id: string,
            state: string,
            name: string,
        ): PreloadJob => ({
            id: name,
            file_id,
            state,
            name,
            mode: "manual",
            bytes_done: 0,
            target_bytes: 100,
            size: 100,
            start: 0,
            end: 100,
        });
        const newest = job("finished", "ready", "Renamed movie.mp4");
        const active = job("active", "preparing", "Streaming movie.mp4");
        const cancelled = job("stopped", "cancelled", "Stopped movie.mp4");
        const jobs = currentPreloadJobs([
            newest,
            active,
            cancelled,
            job("finished", "failed", "Old movie.mp4"),
            job("active", "failed", "Old streaming movie.mp4"),
            job("stopped", "failed", "Old stopped movie.mp4"),
        ]);
        expect(jobs).toEqual([newest, active, cancelled]);
        expect(jobs.filter((value) => value.name.includes("Old"))).toEqual([]);
        expect(jobs.filter((value) => value.state === "failed")).toEqual([]);
    });
    it("filters selected history without fabricating samples or joining missing intervals", () => {
        const samples = Array.from({ length: 31 }, (_, index) => ({
            at: index * 30,
        }));
        expect(samplesInWindow(samples, 60)).toEqual([
            { at: 840 },
            { at: 870 },
            { at: 900 },
        ]);
        expect(samplesInWindow(samples, 900)).toHaveLength(31);
        expect(samplesInWindow([{ at: Number.NaN }], 300)).toEqual([]);
        expect(nearestSampleAt([{ at: 0 }, { at: 60 }, { at: 180 }], 100)).toBe(
            60,
        );
        expect(nearestSampleAt([], 100)).toBeNull();
        expect(historyDuration(225)).toBe("3 min 45 sec");
        expect(historyDuration(3600)).toBe("1 hr");
        expect(historyDuration(90000)).toBe("1 day 1 hr");
    });
    it("plots real timestamp spacing and leaves null readings and source changes as gaps", () => {
        const sample = (
            at: number,
            value: number | null,
            scope: "cgroup" | "host" = "cgroup",
        ): ResourceSample => ({
            at,
            cpu_percent: value,
            cpu_scope: scope,
            memory_bytes: null,
            memory_limit_bytes: null,
            received_bytes_per_second: null,
            sent_bytes_per_second: null,
            network_interface: "eth0",
        });
        expect(
            metricSegments(
                [sample(1, 0), sample(4, 50), sample(10, 100)],
                "cpu_percent",
                100,
                "cpu_scope",
            ),
        ).toEqual(["0,112 200,62 600,12"]);
        expect(
            metricSegments(
                [
                    sample(1, 10),
                    sample(4, null),
                    sample(7, 50),
                    sample(10, 60, "host"),
                ],
                "cpu_percent",
                100,
                "cpu_scope",
            ),
        ).toEqual(["0,102", "400,62", "600,52"]);
        expect(
            metricSegments([sample(1, 10), sample(40, 20)], "cpu_percent", 100),
        ).toHaveLength(2);
        expect(metricCeiling(0)).toBe(0);
        expect(metricCeiling(12 * MIB)).toBe(20 * MIB);
    });
    it("keeps charts within a recent continuous window and rejects polling gaps", () => {
        const history = [{ at: 1 }, { at: 4 }, { at: 400 }, { at: 403 }];
        expect(recentSamples(history)).toEqual([{ at: 400 }, { at: 403 }]);
        expect(recentSamples([{ at: 0 }, { at: 300 }, { at: 301 }])).toEqual([
            { at: 300 },
            { at: 301 },
        ]);
    });
    it("does not invent resource utilization when the limit is unavailable", () => {
        const html = renderToStaticMarkup(
            <UsageMeter
                label="RAM cache"
                used={0}
                total={0}
                detail="Disabled"
            />,
        );
        expect(html).toContain("Disabled");
        expect(html).not.toContain("progress");
        expect(
            renderToStaticMarkup(
                <UsageMeter label="Server RAM" used={50} total={100} />,
            ),
        ).toContain('value="50"');
    });
    it("shows sampled CPU as a percentage and preserves an unknown baseline", () => {
        expect(
            renderToStaticMarkup(
                <UsageMeter
                    label="Container CPU"
                    used={25}
                    total={100}
                    percent
                />,
            ),
        ).toContain("25.0%");
        const missing = renderToStaticMarkup(
            <UsageMeter
                label="Container CPU"
                used={NaN}
                total={100}
                percent
                unavailableLabel="Measuring…"
            />,
        );
        expect(missing).toContain("Measuring…");
        expect(missing).not.toContain("0.0%");
        expect(missing).not.toContain("progress");
    });
    it("shows the separate effective stream memory budget and tolerates older snapshots", () => {
        expect(renderToStaticMarkup(<StreamMemoryFact />)).toBe("");
        const html = renderToStaticMarkup(
            <StreamMemoryFact
                scratch={{
                    bytes: MIB,
                    max_bytes: 2 * MIB,
                    configured_max_bytes: 32 * MIB,
                    peak_bytes: 2 * MIB,
                    active_streams: 4,
                    waiting_heads: 2,
                }}
            />,
        );
        expect(html).toContain("1 / 2 MB");
        expect(html).not.toContain("32 MB");
        expect(html).toContain("4 streams · 2 waiting for memory");
        expect(html).toContain("separate from retained cache");
    });
    it("merges verified coverage, clips EOF and ignores invalid ranges", () => {
        expect(
            coverageRanges(
                [
                    [8, 20],
                    [-2, 4],
                    [3, 8],
                    [9, 7],
                    [Number.NaN, 8],
                ],
                10,
            ),
        ).toEqual([[0, 10]]);
        expect(coverageRanges([[0, 10]], 0)).toEqual([]);
    });
    it("paints fragmented cached ranges at their byte offsets without claiming complete", () => {
        expect(
            cachedFileComplete({
                id: "x",
                name: "Video",
                size: 100,
                ready_bytes: 100,
                complete: true,
                ready_ranges: [
                    [0, 10],
                    [90, 100],
                ],
            }),
        ).toBe(false);
        expect(
            cachedFileComplete({
                id: "x",
                name: "Video",
                size: 100,
                ready_bytes: 0,
                complete: false,
                ready_ranges: [
                    [0, 50],
                    [50, 100],
                ],
            }),
        ).toBe(true);
        const html = renderToStaticMarkup(
            <CacheCoverage
                file={{
                    id: "x",
                    name: "Video",
                    size: 100,
                    ready_bytes: 99,
                    complete: true,
                    ready_ranges: [
                        [0, 10],
                        [90, 100],
                    ],
                }}
            />,
        );
        expect(html).toContain('x="900"');
        expect(html).toContain('width="100"');
        expect(html).not.toContain("Complete");
        expect(html).toContain("20 / 100 B cached");
        expect(html).toContain("20% · Partial");
        expect(html).toContain('data-complete="false"');
        const complete = renderToStaticMarkup(
            <CacheCoverage
                file={{
                    id: "ready",
                    name: "Ready",
                    size: 100,
                    ready_bytes: 0,
                    complete: false,
                    ready_ranges: [
                        [0, 50],
                        [50, 100],
                    ],
                }}
            />,
        );
        expect(complete).toContain('data-complete="true"');
        expect(complete).toContain(
            'width="1000" height="8" class="cache-coverage-ready"',
        );
        expect(complete).toContain("100% · Fully cached");
    });
    it("does not turn missing queue samples into a zero wait promise", () => {
        expect(queueWait(null)).toBe("Estimating…");
        expect(queueWait(Number.NaN)).toBe("Estimating…");
        expect(queueWait(0)).toBe("Less than 1s");
        expect(queueWait(61)).toBe("About 2m");
        expect(loadPoints([], "active", 5)).toBe("");
    });
    it("uses measured byte differences and real sample spacing for throughput", () => {
        expect(
            loadPoints(
                [
                    { at: 0, active: 0, queued: 0 },
                    { at: 3, active: 0, queued: 0 },
                    { at: 9, active: 0, queued: 0 },
                ],
                "active",
                1,
            ),
        ).toBe("0,120 200,120 600,120");
    });
});

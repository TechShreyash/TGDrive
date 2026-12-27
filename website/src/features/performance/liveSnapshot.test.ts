import { afterEach, describe, expect, it, vi } from "vitest";
import { newestSharedSample, withEarlierSamples } from "./liveSnapshot";
import { performanceApi, type PerformanceSnapshot } from "./performanceApi";

const at = (...times: number[]) => times.map((time) => ({ at: time }));
function snapshot(
    times: { telegram?: number[]; server?: number[]; traffic?: number[] },
    startedAt = 1,
) {
    return {
        telegram: { history: at(...(times.telegram ?? [])) },
        server: { history: at(...(times.server ?? [])) },
        traffic: {
            started_at: startedAt,
            history: at(...(times.traffic ?? [])),
        },
    } as unknown as PerformanceSnapshot;
}
const times = (value: PerformanceSnapshot) =>
    [value.telegram, value.server, value.traffic].map((section) =>
        section?.history?.map((sample) => sample.at),
    );

afterEach(() => vi.unstubAllGlobals());

describe("live performance samples", () => {
    it("asks only for the shown sections and for samples it does not have", async () => {
        const urls: URL[] = [];
        vi.stubGlobal("fetch", async (url: string) => {
            urls.push(new URL(url, "https://drive.example"));
            return Response.json({});
        });
        await performanceApi.snapshot();
        await performanceApi.snapshot(undefined, 1700000000.25);
        const sections = urls[0]!.searchParams.get("include")!.split(",");
        expect(sections).toContain("cache_usage");
        expect(sections).not.toContain("cache");
        expect(sections).not.toContain("timings");
        expect(urls[0]!.searchParams.has("history_since")).toBe(false);
        expect(urls[1]!.searchParams.get("history_since")).toBe(
            "1700000000.25",
        );
    });

    it("continues every chart from the oldest newest sample", () => {
        const first = snapshot({
            telegram: [1, 4, 7],
            server: [2, 5, 8],
            traffic: [3, 6, 9],
        });
        const since = newestSharedSample(first);
        expect(since).toBe(7);
        const next = withEarlierSamples(
            first,
            snapshot({ telegram: [10], server: [8, 11], traffic: [9, 12] }),
        );
        expect(times(next)).toEqual([
            [1, 4, 7, 10],
            [2, 5, 8, 11],
            [3, 6, 9, 12],
        ]);
        expect(newestSharedSample(undefined)).toBeUndefined();
        expect(newestSharedSample(snapshot({}))).toBeUndefined();
    });

    it("keeps five minutes and starts again after a gap or a restart", () => {
        const first = snapshot({
            telegram: [0, 290],
            server: [0, 290],
            traffic: [0, 290],
        });
        const later = { telegram: [310], server: [330], traffic: [] };
        expect(times(withEarlierSamples(first, snapshot(later)))).toEqual([
            [290, 310],
            [330],
            [0, 290],
        ]);
        expect(times(withEarlierSamples(first, snapshot(later, 2)))).toEqual([
            [310],
            [330],
            [],
        ]);
    });
});

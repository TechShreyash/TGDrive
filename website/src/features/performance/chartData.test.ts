import { describe, expect, it } from "vitest";
import {
    byteCeiling,
    historyDuration,
    lineSegments,
    nearestSampleAt,
    rateCeiling,
    samplesInWindow,
} from "./chartData";

const MIB = 1024 ** 2;
const MBPS = 1e6 / 8;

describe("chart data", () => {
    it("filters selected history without fabricating samples", () => {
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

    it("plots real time spacing and leaves missing readings and source changes as gaps", () => {
        const sample = (at: number, value: number | null, from = "cgroup") => ({
            at,
            value,
            from,
        });
        type Sample = ReturnType<typeof sample>;
        const value = (entry: Sample) => entry.value;
        const from = (entry: Sample) => entry.from;
        expect(
            lineSegments(
                [sample(1, 0), sample(4, 50), sample(11, 100)],
                value,
                100,
                from,
            ),
        ).toEqual([
            [
                [0, 100],
                [30, 50],
                [100, 0],
            ],
        ]);
        expect(
            lineSegments(
                [
                    sample(1, 10),
                    sample(4, null),
                    sample(7, 50),
                    sample(11, 60, "host"),
                ],
                value,
                100,
                from,
            ),
        ).toEqual([[[0, 90]], [[60, 50]], [[100, 40]]]);
        expect(
            lineSegments([sample(1, 10), sample(40, 20)], value, 100),
        ).toHaveLength(2);
    });

    it("chooses round limits for memory and for speeds", () => {
        expect(byteCeiling(0)).toBe(0);
        expect(byteCeiling(12 * MIB)).toBe(20 * MIB);
        expect(rateCeiling(0)).toBe(MBPS);
        expect(rateCeiling(Number.NaN)).toBe(MBPS);
        expect(rateCeiling(0.2 * MBPS)).toBe(MBPS);
        expect(rateCeiling(58.7 * MBPS)).toBe(100 * MBPS);
        expect(rateCeiling(1000 * MBPS)).toBe(1000 * MBPS);
        expect(rateCeiling(1200 * MBPS)).toBe(2000 * MBPS);
    });
});

import { describe, expect, it } from "vitest";
import {
    failedItemsList,
    formatDuration,
    rebuildPercent,
    type ThumbnailRebuild,
} from "./ThumbnailSettings";

it("reports checked files rather than implying byte completion while finding files", () => {
    const state = {
        status: "running",
        total: 0,
        processed: 0,
    } as ThumbnailRebuild;
    expect(rebuildPercent(state)).toBeUndefined();
    expect(rebuildPercent({ ...state, total: 100, processed: 23 })).toBe(23);
    expect(rebuildPercent({ ...state, status: "completed" })).toBe(100);
    expect(rebuildPercent({ ...state, total: 2, processed: 4 })).toBe(100);
});

describe("ThumbnailSettings helpers", () => {
    it("formats elapsed and ETA durations clearly", () => {
        expect(formatDuration(undefined)).toBeUndefined();
        expect(formatDuration(null)).toBeUndefined();
        expect(formatDuration(Number.NaN)).toBeUndefined();
        expect(formatDuration(0)).toBe("0s");
        expect(formatDuration(45.8)).toBe("45s");
        expect(formatDuration(125)).toBe("2m 5s");
        expect(formatDuration(3661)).toBe("1h 1m 1s");
    });

    it("prefers the full failed_files list over recent_issues", () => {
        const failed_files = Array.from({ length: 7 }, (_, i) => ({
            name: `file_${i}.mp4`,
            reason: "generation_failed",
        }));
        const state = {
            status: "paused",
            phase: "Paused",
            total: 10,
            processed: 7,
            generated: 0,
            skipped: 0,
            failed: 7,
            source_bytes: 0,
            failed_files,
            recent_issues: failed_files.slice(-5),
        } as ThumbnailRebuild;
        expect(failedItemsList(state)).toHaveLength(7);
        expect(
            failedItemsList({ ...state, failed_files: undefined }),
        ).toHaveLength(5);
    });
});

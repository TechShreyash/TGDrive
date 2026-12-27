import { describe, expect, it } from "vitest";
import {
    PictureSyncGuard,
    type PictureLag,
    type PictureSyncAction,
} from "./pictureSync";

/** Feed one lag value every 250 ms and collect the actions with their times. */
function run(
    guard: PictureSyncGuard,
    startMs: number,
    durationMs: number,
    lag: PictureLag,
): [number, PictureSyncAction][] {
    const actions: [number, PictureSyncAction][] = [];
    for (let now = startMs; now <= startMs + durationMs; now += 250) {
        const action = guard.observe(lag, now);
        if (action) actions.push([now - startMs, action]);
    }
    return actions;
}

describe("PictureSyncGuard", () => {
    it("skips, then pauses both, then stops correcting for good", () => {
        const guard = new PictureSyncGuard();
        expect(run(guard, 0, 20000, 1.5)).toEqual([
            [2000, "skip"],
            [4250, "pause"],
            [6500, "stop"],
        ]);
        expect(guard.summary).toEqual({
            worstSeconds: 1.5,
            skips: 1,
            pauses: 1,
            stopped: true,
        });
    });

    it("ignores small and short delays", () => {
        const guard = new PictureSyncGuard();
        expect(run(guard, 0, 10000, 0.49)).toEqual([]);
        expect(run(guard, 11000, 1500, 2)).toEqual([]);
        expect(run(guard, 13000, 1000, 0)).toEqual([]);
        expect(run(guard, 14250, 1500, 2)).toEqual([]);
    });

    it("keeps counting while a late picture waits, then acts once it plays again", () => {
        const guard = new PictureSyncGuard();
        expect(run(guard, 0, 500, 3)).toEqual([]);
        expect(run(guard, 750, 5000, "waiting")).toEqual([]);
        expect(run(guard, 6000, 1000, 3)).toEqual([[250, "skip"]]);
    });

    it("starts over after a pause or seek", () => {
        const guard = new PictureSyncGuard();
        run(guard, 0, 1750, 3);
        guard.observe(null, 2000);
        expect(run(guard, 2250, 1750, 3)).toEqual([]);
        expect(guard.observe(3, 4250)).toBe("skip");
    });

    it("forgets late time once the picture has caught up", () => {
        const guard = new PictureSyncGuard();
        run(guard, 0, 1750, 3);
        guard.observe("waiting", 2000);
        guard.observe(0.1, 2250);
        expect(run(guard, 2500, 1750, 3)).toEqual([]);
    });

    it("starts again with a skip after thirty steady seconds", () => {
        const guard = new PictureSyncGuard();
        expect(run(guard, 0, 2000, 1)).toEqual([[2000, "skip"]]);
        run(guard, 2250, 30000, 0);
        expect(run(guard, 33000, 2000, 1)).toEqual([[2000, "skip"]]);
    });

    it("does not count waiting or a viewer's pause as steady playback", () => {
        const guard = new PictureSyncGuard();
        run(guard, 0, 2000, 1);
        run(guard, 2250, 60000, null);
        expect(run(guard, 63000, 2000, 1)).toEqual([[2000, "pause"]]);
    });

    it("stays stopped even after playback becomes steady", () => {
        const guard = new PictureSyncGuard();
        run(guard, 0, 7000, 1);
        run(guard, 7250, 60000, 0);
        expect(run(guard, 68000, 10000, 1)).toEqual([]);
    });
});

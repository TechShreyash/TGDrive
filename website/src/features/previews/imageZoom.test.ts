import { describe, expect, it } from "vitest";
import {
    MAX_SCALE,
    closeUpScale,
    fitScale,
    panBy,
    restage,
    stepScale,
    wheelFactor,
    zoomAt,
} from "./imageZoom";

const stage = { width: 800, height: 600 };
const photo = { width: 4000, height: 3000 };
const icon = { width: 16, height: 16 };

describe("image zoom", () => {
    it("fits a large picture and never enlarges a small one", () => {
        expect(fitScale(photo, stage)).toBeCloseTo(0.2);
        expect(fitScale(icon, stage)).toBe(1);
        // Some SVG files do not have a size of their own.
        expect(fitScale({ width: 0, height: 0 }, stage)).toBe(1);
    });

    it("keeps the point under the pointer in place", () => {
        const point = { x: 100, y: -50 };
        const view = zoomAt(null, 1, point, photo, stage)!;
        // The picture's point below the pointer: (100, -50) / 0.2.
        expect((point.x - view.x) / view.scale).toBeCloseTo(500);
        expect((point.y - view.y) / view.scale).toBeCloseTo(-250);
        const closer = zoomAt(view, 2, point, photo, stage)!;
        expect((point.x - closer.x) / closer.scale).toBeCloseTo(500);
    });

    it("returns to the fitted view and stops at the largest scale", () => {
        const view = zoomAt(null, 1, { x: 0, y: 0 }, photo, stage);
        expect(zoomAt(view, 0.1, { x: 0, y: 0 }, photo, stage)).toBeNull();
        expect(zoomAt(view, 99, { x: 0, y: 0 }, photo, stage)?.scale).toBe(
            MAX_SCALE,
        );
    });

    it("never drags the picture off the stage", () => {
        const view = zoomAt(null, 1, { x: 0, y: 0 }, photo, stage);
        expect(panBy(view, 1e6, -1e6, photo, stage)).toEqual({
            scale: 1,
            x: (4000 - 800) / 2,
            y: -(3000 - 600) / 2,
        });
        // A side that fits stays centred.
        const wide = { width: 4000, height: 500 };
        const banner = zoomAt(null, 1, { x: 0, y: 0 }, wide, stage);
        expect(panBy(banner, 50, 50, wide, stage)).toMatchObject({
            x: 50,
            y: 0,
        });
        expect(panBy(null, 5, 5, photo, stage)).toBeNull();
    });

    it("keeps or drops the zoom when the stage changes", () => {
        const view = zoomAt(null, 0.25, { x: 0, y: 0 }, photo, stage);
        expect(restage(view, photo, { width: 400, height: 300 })?.scale).toBe(
            0.25,
        );
        expect(restage(view, photo, { width: 1600, height: 900 })).toBeNull();
        expect(restage(null, photo, stage)).toBeNull();
    });

    it("stops at the actual size between two button steps", () => {
        expect(stepScale(0.8, 1)).toBe(1);
        expect(stepScale(1, 1)).toBeCloseTo(1.5);
        expect(stepScale(1.2, -1)).toBe(1);
        expect(stepScale(1, -1)).toBeCloseTo(1 / 1.5);
        expect(stepScale(0.2, 1)).toBeCloseTo(0.3);
    });

    it("shows the actual size of a photo, and twice an icon", () => {
        expect(closeUpScale(0.2)).toBe(1);
        expect(closeUpScale(0.9)).toBeCloseTo(1.8);
        expect(closeUpScale(1)).toBe(2);
    });

    it("reads every kind of wheel, and one notch never jumps far", () => {
        const wheel = (deltaY: number, deltaMode = 0, ctrlKey = false) =>
            wheelFactor({ deltaY, deltaMode, ctrlKey });
        expect(wheel(-100)).toBeGreaterThan(1);
        expect(wheel(100) * wheel(-100)).toBeCloseTo(1);
        expect(wheel(3, 1)).toBeCloseTo(wheel(48));
        expect(wheel(-5, 0, true)).toBeGreaterThan(wheel(-5));
        expect(wheel(-1e6)).toBeLessThan(1.5);
    });
});

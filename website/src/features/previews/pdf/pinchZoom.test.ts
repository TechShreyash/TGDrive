import { beforeEach, describe, expect, it, vi } from "vitest";
import { followPinch } from "./pinchZoom";

type Finger = [x: number, y: number];

function touch(target: EventTarget, type: string, fingers: Finger[]) {
    const event = new Event(type, { cancelable: true });
    Object.assign(event, {
        touches: fingers.map(([clientX, clientY]) => ({ clientX, clientY })),
    });
    target.dispatchEvent(event);
    return event;
}

describe("pinch zoom", () => {
    beforeEach(() => {
        vi.stubGlobal("requestAnimationFrame", (run: () => void) => {
            run();
            return 1;
        });
        vi.stubGlobal("cancelAnimationFrame", () => {});
        return () => vi.unstubAllGlobals();
    });
    function setup(allowed: { least: number; most: number } | null) {
        const scrollBy = vi.fn();
        const area = Object.assign(new EventTarget(), { scrollBy });
        const style = { transform: "", transformOrigin: "" };
        const content = {
            style,
            getBoundingClientRect: () => ({ left: 10, top: -500 }),
        };
        const begin = vi.fn(() => allowed);
        const zoom = vi.fn();
        const stop = followPinch(
            area as unknown as HTMLElement,
            content as unknown as HTMLElement,
            { begin, zoom },
        );
        return { area, style, begin, zoom, scrollBy, stop };
    }

    it("stretches the pages around the fingers and zooms once at the end", () => {
        const { area, style, begin, zoom } = setup({ least: 0.5, most: 4 });
        touch(area, "touchstart", [[100, 200]]);
        expect(begin).not.toHaveBeenCalled();
        touch(area, "touchstart", [
            [100, 200],
            [200, 200],
        ]);
        expect(begin).toHaveBeenCalledWith({ x: 150, y: 200 });
        const move = touch(area, "touchmove", [
            [60, 220],
            [260, 220],
        ]);
        expect(move.defaultPrevented).toBe(true);
        expect(style).toEqual({
            transform: "translate(10px, 20px) scale(2)",
            transformOrigin: "140px 700px",
        });
        expect(zoom).not.toHaveBeenCalled();
        touch(area, "touchend", [[60, 220]]);
        touch(area, "touchend", []);
        expect(zoom).toHaveBeenCalledExactlyOnceWith(2, { x: 160, y: 220 });
        expect(style).toEqual({ transform: "", transformOrigin: "" });
    });

    it("stays within the allowed zoom", () => {
        const { area, zoom } = setup({ least: 0.5, most: 1.5 });
        touch(area, "touchstart", [
            [100, 0],
            [200, 0],
        ]);
        touch(area, "touchmove", [
            [0, 0],
            [900, 0],
        ]);
        touch(area, "touchend", []);
        expect(zoom).toHaveBeenCalledWith(1.5, { x: 450, y: 0 });
    });

    it("moves the pages when two fingers keep their distance", () => {
        const { area, zoom, scrollBy } = setup({ least: 0.5, most: 4 });
        touch(area, "touchstart", [
            [100, 300],
            [200, 300],
        ]);
        touch(area, "touchmove", [
            [90, 250],
            [190, 250],
        ]);
        touch(area, "touchend", []);
        expect(zoom).not.toHaveBeenCalled();
        expect(scrollBy).toHaveBeenCalledWith({
            left: 10,
            top: 50,
            behavior: "instant",
        });
    });

    it("leaves one finger to the browser, and everything after it stopped", () => {
        const { area, style, stop, zoom } = setup({ least: 0.5, most: 4 });
        expect(touch(area, "touchmove", [[5, 5]]).defaultPrevented).toBe(false);
        touch(area, "touchstart", [
            [100, 0],
            [200, 0],
        ]);
        touch(area, "touchmove", [
            [100, 0],
            [300, 0],
        ]);
        stop();
        expect(style.transform).toBe("");
        touch(area, "touchend", []);
        expect(zoom).not.toHaveBeenCalled();
    });
});

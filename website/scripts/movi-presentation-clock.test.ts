import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PresentationClock } from "./movi-presentation-clock.ts";

describe("Movi presentation clock", () => {
    const pending = new Map<number, FrameRequestCallback>();
    let frameId = 0;
    let focused = true;
    let visible = true;

    beforeEach(() => {
        pending.clear();
        focused = true;
        visible = true;
        vi.useFakeTimers();
        vi.stubGlobal(
            "requestAnimationFrame",
            (callback: FrameRequestCallback) => {
                pending.set(++frameId, callback);
                return frameId;
            },
        );
        vi.stubGlobal("cancelAnimationFrame", (id: number) => {
            pending.delete(id);
        });
        vi.stubGlobal("window", new EventTarget());
        vi.stubGlobal(
            "document",
            Object.defineProperties(new EventTarget(), {
                visibilityState: {
                    get: () => (visible ? "visible" : "hidden"),
                },
                hasFocus: { value: () => focused },
            }),
        );
    });

    afterEach(() => {
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    function fireAnimationFrame() {
        const entry = pending.entries().next().value;
        if (!entry) throw new Error("No pending browser animation frame");
        const [id, frame] = entry;
        pending.delete(id);
        frame(performance.now());
    }

    it("uses browser frames first and gives each request a single winner", () => {
        const clock = new PresentationClock();
        const draw = vi.fn();
        clock.schedule(draw, 24);
        fireAnimationFrame();
        vi.advanceTimersByTime(150);
        expect(draw).toHaveBeenCalledTimes(1);
        expect(clock.pending).toBe(false);
    });

    it("keeps a stalled foreground player moving until native cadence recovers", () => {
        const clock = new PresentationClock();
        const draw = vi.fn(() => clock.schedule(draw, 20));
        clock.schedule(draw, 20);
        vi.advanceTimersByTime(74);
        expect(draw).not.toHaveBeenCalled();
        vi.advanceTimersByTime(1);
        const firstMissedDeadline = clock.lastMissedDeadlineAtMs;
        expect(firstMissedDeadline).toEqual(expect.any(Number));
        vi.advanceTimersByTime(85);
        expect(draw).toHaveBeenCalledTimes(4);
        expect(clock.lastMissedDeadlineAtMs).toBe(firstMissedDeadline);
        expect(pending.size).toBe(1);
        expect(clock.takeNativeCallbacks()).toBe(0);
        fireAnimationFrame();
        vi.advanceTimersByTime(16);
        fireAnimationFrame();
        expect(draw).toHaveBeenCalledTimes(4);
        vi.advanceTimersByTime(16);
        fireAnimationFrame();
        expect(draw).toHaveBeenCalledTimes(6);
        expect(clock.takeNativeCallbacks()).toBe(3);
        vi.advanceTimersByTime(74);
        expect(draw).toHaveBeenCalledTimes(6);
        clock.cancel();
    });

    it("cancels timers on pause and leaves hidden or unfocused pages to browser scheduling", () => {
        const clock = new PresentationClock();
        const draw = vi.fn();
        clock.schedule(draw, 24);
        focused = false;
        vi.advanceTimersByTime(150);
        expect(draw).not.toHaveBeenCalled();
        expect(clock.pending).toBe(true);
        fireAnimationFrame();
        expect(draw).toHaveBeenCalledTimes(1);
        visible = false;
        focused = true;
        clock.schedule(draw, 24);
        vi.advanceTimersByTime(150);
        expect(draw).toHaveBeenCalledTimes(1);
        visible = true;
        clock.schedule(draw, 24);
        clock.cancel();
        vi.advanceTimersByTime(150);
        expect(draw).toHaveBeenCalledTimes(1);
        expect(clock.pending).toBe(false);
        expect(pending.size).toBe(0);
    });
    it("recovers on native 30 Hz callbacks even with a 120 fps source", () => {
        const clock = new PresentationClock();
        const draw = vi.fn(() => clock.schedule(draw, 120));
        clock.schedule(draw, 120);
        vi.advanceTimersByTime(50);
        expect(draw).toHaveBeenCalledTimes(1);
        for (let index = 0; index < 3; index++) {
            vi.advanceTimersByTime(33);
            fireAnimationFrame();
        }
        const afterRecovery = draw.mock.calls.length;
        vi.advanceTimersByTime(49);
        expect(draw).toHaveBeenCalledTimes(afterRecovery);
        clock.cancel();
    });

    it("rearms on focus even when the pending browser frame never fires", () => {
        const clock = new PresentationClock();
        const draw = vi.fn();
        focused = false;
        clock.schedule(draw, 30);
        vi.advanceTimersByTime(200);
        expect(draw).not.toHaveBeenCalled();
        focused = true;
        window.dispatchEvent(new Event("focus"));
        vi.advanceTimersByTime(50);
        expect(draw).toHaveBeenCalledTimes(1);
        expect(clock.pending).toBe(false);
    });
});

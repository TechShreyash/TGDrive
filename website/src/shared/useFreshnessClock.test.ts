import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    isFresh,
    nextExpiryDeadline,
    startFreshnessClock,
} from "./useFreshnessClock";

describe("useFreshnessClock helpers", () => {
    let visibility: EventTarget & { hidden: boolean };

    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(10000);
        visibility = Object.assign(new EventTarget(), { hidden: false });
        vi.stubGlobal("document", visibility);
    });

    afterEach(() => {
        vi.restoreAllMocks();
        vi.unstubAllGlobals();
        vi.useRealTimers();
    });

    it("selects the earliest future deadline and evaluates freshness", () => {
        expect(nextExpiryDeadline([null, 9000, 15000, 12000], 10000)).toBe(
            12000,
        );
        expect(nextExpiryDeadline([null, 9000, 10000], 10000)).toBeNull();
        expect(isFresh(12000, 10000)).toBe(true);
        expect(isFresh(10000, 10000)).toBe(false);
        expect(isFresh(null, 10000)).toBe(false);
    });

    it("fires at the next expiry and ignores hidden visibilitychange events", async () => {
        const refresh = vi.fn();
        const stop = startFreshnessClock(15000, refresh);
        await vi.advanceTimersByTimeAsync(4999);
        expect(refresh).not.toHaveBeenCalled();

        await vi.advanceTimersByTimeAsync(1);
        expect(refresh).toHaveBeenCalledTimes(1);

        visibility.hidden = true;
        visibility.dispatchEvent(new Event("visibilitychange"));
        expect(refresh).toHaveBeenCalledTimes(1);

        visibility.hidden = false;
        visibility.dispatchEvent(new Event("visibilitychange"));
        expect(refresh).toHaveBeenCalledTimes(2);

        stop();
        visibility.dispatchEvent(new Event("visibilitychange"));
        expect(refresh).toHaveBeenCalledTimes(2);
    });

    it("re-arms instead of getting stuck when a timer wakes up before nextExpiry", async () => {
        const callbacks: { fn: () => void; delay: number }[] = [];
        vi.stubGlobal("setTimeout", (fn: () => void, delay: number) => {
            callbacks.push({ fn, delay });
            return callbacks.length;
        });
        vi.stubGlobal("clearTimeout", () => {});

        const refresh = vi.fn();
        const stop = startFreshnessClock(15000, refresh);
        expect(callbacks).toHaveLength(1);
        expect(callbacks[0]!.delay).toBe(5000);

        // Simulate an early wakeup 1ms before nextExpiry.
        vi.setSystemTime(14999);
        callbacks[0]!.fn();
        expect(refresh).not.toHaveBeenCalled();
        expect(callbacks).toHaveLength(2);
        expect(callbacks[1]!.delay).toBe(1);

        vi.setSystemTime(15000);
        callbacks[1]!.fn();
        expect(refresh).toHaveBeenCalledTimes(1);
        stop();
    });
});

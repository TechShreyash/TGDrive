import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
    createPolledResource,
    startPolledResource,
    type PolledResourceHandle,
    type PolledResourceLoader,
    type PolledResourceOptions,
} from "./usePolledResource";

let visibility: EventTarget & { hidden: boolean };
const stops: (() => void)[] = [];

function start(
    load: PolledResourceLoader,
    intervalMs: number | null,
    options?: PolledResourceOptions,
) {
    const stop = startPolledResource(load, intervalMs, options);
    stops.push(stop);
    return stop;
}

function create(
    load: PolledResourceLoader,
    intervalMs: number | null,
    options?: PolledResourceOptions,
): PolledResourceHandle {
    const handle = createPolledResource(load, intervalMs, options);
    stops.push(handle.stop);
    return handle;
}

describe("usePolledResource", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        visibility = Object.assign(new EventTarget(), { hidden: false });
        vi.stubGlobal("document", visibility);
    });

    afterEach(() => {
        for (const stop of stops.splice(0)) stop();
        vi.restoreAllMocks();
        vi.unstubAllGlobals();
        vi.useRealTimers();
    });

    it("polls immediately and schedules subsequent polls at intervalMs", async () => {
        const load = vi.fn<PolledResourceLoader>().mockResolvedValue(true);
        start(load, 10000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(9999);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(2);
    });

    it("does not fire an immediate duplicate request when intervalMs changes", async () => {
        const load = vi.fn<PolledResourceLoader>().mockResolvedValue(true);
        const handle = create(load, 15000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(1000);
        handle.update(3000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(1999);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(2);
    });

    it("pauses polling while hidden and resumes immediately when visible", async () => {
        const load = vi.fn<PolledResourceLoader>().mockResolvedValue(true);
        start(load, 5000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        visibility.hidden = true;
        visibility.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(30000);
        expect(load).toHaveBeenCalledTimes(1);

        visibility.hidden = false;
        visibility.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(2);

        await vi.advanceTimersByTimeAsync(5000);
        expect(load).toHaveBeenCalledTimes(3);
    });

    it("defers initial poll if started while hidden until tab becomes visible", async () => {
        visibility.hidden = true;
        const load = vi.fn<PolledResourceLoader>().mockResolvedValue(true);
        start(load, null);
        await vi.advanceTimersByTimeAsync(10000);
        expect(load).not.toHaveBeenCalled();

        visibility.hidden = false;
        visibility.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);
    });

    it("preserves intervalMs on failure unless backoffMs is explicitly provided", async () => {
        const load = vi
            .fn<PolledResourceLoader>()
            .mockResolvedValueOnce(false)
            .mockRejectedValueOnce(new Error("Offline"))
            .mockResolvedValue(true);
        start(load, 60000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(5000);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(54999);
        expect(load).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(2);

        await vi.advanceTimersByTimeAsync(59999);
        expect(load).toHaveBeenCalledTimes(2);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(3);
    });

    it("uses explicit backoffMs on failure and restores intervalMs on success", async () => {
        const load = vi
            .fn<PolledResourceLoader>()
            .mockResolvedValueOnce(false)
            .mockRejectedValueOnce(new Error("Offline"))
            .mockResolvedValue(true);
        start(load, 20000, { backoffMs: 5000 });
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(4999);
        expect(load).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(2);

        await vi.advanceTimersByTimeAsync(4999);
        expect(load).toHaveBeenCalledTimes(2);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(3);

        await vi.advanceTimersByTimeAsync(20000);
        expect(load).toHaveBeenCalledTimes(4);
    });

    it("schedules the next poll using a dynamic numeric return delay", async () => {
        const load = vi
            .fn<PolledResourceLoader>()
            .mockResolvedValueOnce(1500)
            .mockResolvedValue(12000);
        start(load, 60000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(1499);
        expect(load).toHaveBeenCalledTimes(1);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(2);

        await vi.advanceTimersByTimeAsync(11999);
        expect(load).toHaveBeenCalledTimes(2);
        await vi.advanceTimersByTimeAsync(1);
        expect(load).toHaveBeenCalledTimes(3);
    });

    it("stops polling when loader returns null even across visibility changes", async () => {
        const load = vi
            .fn<PolledResourceLoader>()
            .mockResolvedValueOnce(true)
            .mockResolvedValueOnce(null);
        start(load, 3000);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(3000);
        expect(load).toHaveBeenCalledTimes(2);

        await vi.advanceTimersByTimeAsync(60000);
        expect(load).toHaveBeenCalledTimes(2);

        visibility.hidden = true;
        visibility.dispatchEvent(new Event("visibilitychange"));
        visibility.hidden = false;
        visibility.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(60000);
        expect(load).toHaveBeenCalledTimes(2);
    });

    it("does not retry static resources (intervalMs === null) on failure or tab switch", async () => {
        const load = vi.fn<PolledResourceLoader>().mockResolvedValueOnce(false);
        start(load, null, { backoffMs: 5000 });
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(30000);
        expect(load).toHaveBeenCalledTimes(1);

        visibility.hidden = true;
        visibility.dispatchEvent(new Event("visibilitychange"));
        visibility.hidden = false;
        visibility.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(30000);
        expect(load).toHaveBeenCalledTimes(1);
    });

    it("does not retry static resources when loader throws", async () => {
        const load = vi
            .fn<PolledResourceLoader>()
            .mockRejectedValueOnce(new Error("422 bad range"));
        start(load, null);
        await vi.advanceTimersByTimeAsync(0);
        expect(load).toHaveBeenCalledTimes(1);

        await vi.advanceTimersByTimeAsync(60000);
        expect(load).toHaveBeenCalledTimes(1);
    });

    it("does not overlap slow in-flight requests and aborts cleanly on stop", async () => {
        let resolveFirst!: (value: boolean) => void;
        const load = vi.fn<PolledResourceLoader>().mockImplementationOnce(
            () =>
                new Promise((resolve) => {
                    resolveFirst = resolve;
                }),
        );
        const stop = start(load, 5000);
        const signal = load.mock.calls[0]![0];
        expect(signal.aborted).toBe(false);

        visibility.dispatchEvent(new Event("visibilitychange"));
        expect(load).toHaveBeenCalledTimes(1);

        stop();
        stops.pop();
        expect(signal.aborted).toBe(true);

        resolveFirst(true);
        await vi.advanceTimersByTimeAsync(60000);
        visibility.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(60000);
        expect(load).toHaveBeenCalledTimes(1);
    });
});

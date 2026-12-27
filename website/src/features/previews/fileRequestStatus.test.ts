import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { watchFileRequestStatus } from "./fileRequestStatus";

const page = Object.assign(new EventTarget(), { hidden: false });

beforeEach(() => {
    vi.useFakeTimers();
    page.hidden = false;
    vi.stubGlobal("document", page);
    vi.stubGlobal("window", { location: { origin: "https://drive.test" } });
});
afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("file request status", () => {
    it("asks nothing for a file that arrives within the delay", async () => {
        const fetcher = vi.fn(async () =>
            Response.json({ phase: "receiving" }),
        );
        vi.stubGlobal("fetch", fetcher);
        const onStatus = vi.fn();
        const stop = watchFileRequestStatus("/status", onStatus, 1000, 1000);
        await vi.advanceTimersByTimeAsync(900);
        stop();
        await vi.advanceTimersByTimeAsync(10_000);
        expect(fetcher).not.toHaveBeenCalled();

        watchFileRequestStatus("/status", onStatus, 1000, 1000);
        await vi.advanceTimersByTimeAsync(1_100);
        expect(onStatus).toHaveBeenCalledWith(
            { phase: "receiving" },
            undefined,
        );
    });

    it("pauses while the page is hidden and asks again on return", async () => {
        const fetcher = vi.fn(async () => Response.json({}));
        vi.stubGlobal("fetch", fetcher);
        const stop = watchFileRequestStatus("/status", vi.fn());
        await vi.advanceTimersByTimeAsync(100);
        expect(fetcher).toHaveBeenCalledOnce();
        page.hidden = true;
        await vi.advanceTimersByTimeAsync(60_000);
        expect(fetcher).toHaveBeenCalledOnce();

        page.hidden = false;
        page.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(100);
        expect(fetcher).toHaveBeenCalledTimes(2);

        page.hidden = true;
        await vi.advanceTimersByTimeAsync(5_000);
        stop();
        page.hidden = false;
        page.dispatchEvent(new Event("visibilitychange"));
        await vi.advanceTimersByTimeAsync(5_000);
        expect(fetcher).toHaveBeenCalledTimes(2);
    });
});

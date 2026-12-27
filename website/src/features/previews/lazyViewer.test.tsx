import { afterEach, describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { importViewer, lazyViewer, ViewerUnavailable } from "./lazyViewer";

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe("viewers that load on first use", () => {
    it("imports a viewer again after one failure", async () => {
        vi.useFakeTimers();
        const load = vi
            .fn<() => Promise<string>>()
            .mockRejectedValueOnce(new TypeError("Failed to fetch"))
            .mockResolvedValue("viewer");
        const viewer = importViewer(load);
        await vi.advanceTimersByTimeAsync(900);
        expect(load).toHaveBeenCalledOnce();
        await vi.advanceTimersByTimeAsync(200);
        await expect(viewer).resolves.toBe("viewer");
        expect(load).toHaveBeenCalledTimes(2);
    });

    it("reports a viewer that fails twice", async () => {
        const load = vi.fn(() => Promise.reject(new Error("Offline")));
        await expect(importViewer(load, 0)).rejects.toThrow("Offline");
        expect(load).toHaveBeenCalledTimes(2);
    });

    it("offers a reload, which ends uploads, only after another try", () => {
        const reload = vi.fn();
        const onRetry = vi.fn();
        vi.stubGlobal("window", { location: { reload } });
        const first = renderToStaticMarkup(
            <ViewerUnavailable offerReload={false} onRetry={onRetry} />,
        );
        expect(first).toContain("Viewer could not load");
        expect(first).toContain("Try Again");
        expect(first).toContain("download the original");
        expect(first).not.toContain("Reload");

        const second = renderToStaticMarkup(
            <ViewerUnavailable offerReload onRetry={onRetry} />,
        );
        expect(second).toContain("Reload Viewer");
        expect(second).toContain("Reloading stops uploads");
        expect(second).toContain("download the original");

        const press = (offerReload: boolean) =>
            ViewerUnavailable({
                offerReload,
                onRetry,
            }).props.action.props.onClick();
        press(false);
        expect([onRetry.mock.calls.length, reload.mock.calls.length]).toEqual([
            1, 0,
        ]);
        press(true);
        expect([onRetry.mock.calls.length, reload.mock.calls.length]).toEqual([
            1, 1,
        ]);
    });

    it("shows what is loading", () => {
        const Viewer = lazyViewer<object>("Loading PDF viewer…", () =>
            Promise.reject(new Error("unused")),
        );
        expect(renderToStaticMarkup(<Viewer />)).toContain(
            "Loading PDF viewer…",
        );
    });
});

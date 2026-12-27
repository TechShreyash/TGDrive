import { afterEach, describe, expect, it, vi } from "vitest";
import { preloadVideoEngine } from "./MoviPlayerAdapter";
import { videoSaveIntervalMs } from "./videoProgressHelpers";

afterEach(() => vi.unstubAllGlobals());

describe("playback costs", () => {
    it("saves an owner's position in the database twice a minute", () => {
        expect(videoSaveIntervalMs("server")).toBe(30_000);
        expect(videoSaveIntervalMs("share")).toBe(5_000);
        expect(videoSaveIntervalMs("demo")).toBe(5_000);
    });

    it("asks once for the engine, in a way the player's request can reuse", () => {
        const links: Record<string, string>[] = [];
        vi.stubGlobal("document", {
            getElementById: (id: string) =>
                links.find((link) => link.id === id) ?? null,
            createElement: () => ({}),
            head: {
                append: (link: Record<string, string>) => links.push(link),
            },
        });
        preloadVideoEngine();
        preloadVideoEngine();
        expect(links).toHaveLength(1);
        expect(links[0]).toMatchObject({
            rel: "preload",
            as: "fetch",
            crossOrigin: "anonymous",
        });
        expect(links[0]!.href).toContain(".wasm");
    });
});

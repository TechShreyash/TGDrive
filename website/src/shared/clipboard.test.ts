import { afterEach, describe, expect, it, vi } from "vitest";
import { copyText } from "./clipboard";

/** Safari's rule: the write must start during the click, before any waiting. */
class FakeClipboardItem {
    constructor(public data: Record<string, Promise<Blob>>) {}
}

function stubClipboard(clipboard: unknown, item: unknown = FakeClipboardItem) {
    vi.stubGlobal("navigator", { clipboard });
    vi.stubGlobal("ClipboardItem", item);
}

function delayed() {
    let resolve!: (value: string) => void;
    let reject!: (cause: Error) => void;
    const text = new Promise<string>((yes, no) => {
        resolve = yes;
        reject = no;
    });
    return { text, resolve, reject };
}

describe("copyText", () => {
    afterEach(() => vi.unstubAllGlobals());

    it("starts the write during the click and supplies the address later", async () => {
        const written: string[] = [];
        const write = vi.fn(async ([item]: FakeClipboardItem[]) => {
            written.push(await (await item!.data["text/plain"]!).text());
        });
        const writeText = vi.fn();
        stubClipboard({ write, writeText });
        const link = delayed();
        const copying = copyText(link.text);
        expect(write).toHaveBeenCalledOnce();
        link.resolve("https://drive.example/file");
        await expect(copying).resolves.toBe(true);
        expect(written).toEqual(["https://drive.example/file"]);
        expect(writeText).not.toHaveBeenCalled();
    });

    it.each([
        ["no delayed writes", {}, undefined],
        [
            "a refused delayed write",
            { write: () => Promise.reject(new Error("refused")) },
            FakeClipboardItem,
        ],
        [
            "a delayed write that throws",
            { write: () => {} },
            class {
                constructor() {
                    throw new TypeError("promises are not supported");
                }
            },
        ],
    ])("copies the usual way with %s", async (_, clipboard, item) => {
        const writeText = vi.fn(async () => {});
        stubClipboard({ ...clipboard, writeText }, item);
        await expect(copyText(Promise.resolve("link"))).resolves.toBe(true);
        expect(writeText).toHaveBeenCalledWith("link");
    });

    it("writes known text directly", async () => {
        const writeText = vi.fn(async () => {});
        const write = vi.fn();
        stubClipboard({ write, writeText });
        await expect(copyText("link")).resolves.toBe(true);
        expect(writeText).toHaveBeenCalledWith("link");
        expect(write).not.toHaveBeenCalled();
    });

    it("reports a browser that refuses, so the address can be shown", async () => {
        const refuse = () => Promise.reject(new Error("NotAllowedError"));
        stubClipboard({ write: refuse, writeText: refuse });
        await expect(copyText(Promise.resolve("link"))).resolves.toBe(false);
        await expect(copyText("link")).resolves.toBe(false);
        stubClipboard(undefined);
        await expect(copyText(Promise.resolve("link"))).resolves.toBe(false);
    });

    it("passes on the server's reason when the address never arrives", async () => {
        const write = vi.fn(async ([item]: FakeClipboardItem[]) => {
            await item!.data["text/plain"];
        });
        stubClipboard({ write, writeText: vi.fn() });
        const link = delayed();
        const copying = copyText(link.text);
        link.reject(new Error("Not authenticated"));
        await expect(copying).rejects.toThrow("Not authenticated");
    });
});

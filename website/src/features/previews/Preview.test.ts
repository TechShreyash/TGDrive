import { afterEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { displayText } from "./CodeText";
import Preview, {
    imagePlaceholder,
    loadPreview,
    nativePreviewKind,
    previewRetryDelay,
} from "./Preview";
import { fileUrl, type DriveItem } from "../../shared/types";
import { api } from "../../shared/api";
afterEach(() => vi.unstubAllGlobals());

describe("the files beside the open one", () => {
    const file = (name: string) =>
        ({ id: name, name, type: "file", path: "/" }) as DriveItem;
    const files = [file("a.png"), file("b.png"), file("c.zip")];
    const render = (item: DriveItem, siblings?: DriveItem[]) =>
        renderToStaticMarkup(
            createElement(Preview, {
                item,
                siblings,
                auth: "",
                onNavigate: vi.fn(),
                onClose: vi.fn(),
            }),
        );
    const state = (html: string, name: string) =>
        new RegExp(`aria-label="${name}"[^>]*aria-disabled="(\\w+)"`).exec(
            html,
        )?.[1];

    it("ends at the first and the last file", () => {
        const first = render(files[0]!, files);
        expect(state(first, "Previous file")).toBe("true");
        expect(state(first, "Next file")).toBe("false");
        expect(first).toContain('title="Next: b.png"');
        // A file without a preview must not end the walk.
        const last = render(files[2]!, files);
        expect(last).toContain("file-details");
        expect(state(last, "Previous file")).toBe("false");
        expect(state(last, "Next file")).toBe("true");
    });

    it("offers no other file when there is none", () => {
        expect(render(files[0]!, [files[0]!])).not.toContain("Next file");
        expect(render(files[0]!)).not.toContain("Next file");
    });
});
describe("bounded safe previews", () => {
    it("retries a full Telegram queue twice without shortening its retry delay", () => {
        const status = {
            phase: "retry_wait" as const,
            code: "TELEGRAM_QUEUE_FULL",
            retry_after: 17,
        };
        expect(previewRetryDelay(status, 0)).toBe(17000);
        expect(previewRetryDelay(status, 1)).toBe(17000);
        expect(previewRetryDelay(status, 2)).toBeNull();
        expect(previewRetryDelay({ ...status, retry_after: 0 }, 0)).toBe(1000);
    });
    it("does not auto-retry permanent, unclassified or invalid preview failures", () => {
        expect(previewRetryDelay({}, 0)).toBeNull();
        expect(
            previewRetryDelay({ phase: "error", code: "FILE_REMOVED" }, 0),
        ).toBeNull();
        expect(
            previewRetryDelay({ code: "TELEGRAM_QUEUE_FULL" }, 0),
        ).toBeNull();
        for (const seconds of [-1, Number.NaN, Infinity, 2147484])
            expect(
                previewRetryDelay(
                    {
                        phase: "retry_wait",
                        code: "TELEGRAM_QUEUE_FULL",
                        retry_after: seconds,
                    },
                    0,
                ),
            ).toBeNull();
    });
    it("gives unavailable share guidance without expiring the owner session", async () => {
        const events = new EventTarget();
        const expired = vi.fn();
        events.addEventListener("tgdrive:auth-required", expired);
        vi.stubGlobal("window", events);
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json({ detail: "private data" }, { status: 401 }),
            ),
        );
        await expect(
            loadPreview("/id", "share token", new AbortController().signal),
        ).rejects.toThrow("Ask the owner for a new link.");
        expect(expired).not.toHaveBeenCalled();
    });
    it("preserves the public password outcome from a bounded preview response", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json(
                    { code: "SHARE_PASSWORD_REQUIRED", detail: "private data" },
                    { status: 403 },
                ),
            ),
        );
        await expect(
            loadPreview("/id", "share token", new AbortController().signal),
        ).rejects.toMatchObject({
            status: 403,
            code: "SHARE_PASSWORD_REQUIRED",
            message: "This link requires a password.",
        });
    });
    it("gives public retry guidance without exposing service failure details", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json({ detail: "private data" }, { status: 503 }),
            ),
        );
        await expect(
            loadPreview("/id", "share token", new AbortController().signal),
        ).rejects.toThrow(
            "The shared item could not load. Check your connection and try again.",
        );
    });
    it("keeps a missing media object distinct from an unavailable share link", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json(
                    { detail: "Private media detail" },
                    { status: 404 },
                ),
            ),
        );
        await expect(
            loadPreview("/id", "share token", new AbortController().signal),
        ).rejects.toMatchObject({
            status: 404,
            message:
                "The shared item could not load. Check your connection and try again.",
        });
    });
    it("does not let a delayed preview 401 dismiss a newer login", async () => {
        const events = new EventTarget();
        const expired = vi.fn();
        events.addEventListener("tgdrive:auth-required", expired);
        vi.stubGlobal("window", events);
        let finish!: (response: Response) => void;
        vi.stubGlobal(
            "fetch",
            vi.fn((url: string) =>
                url.startsWith("/api/v1/preview?")
                    ? new Promise<Response>((resolve) => {
                          finish = resolve;
                      })
                    : Promise.resolve(Response.json({ status: "ok" })),
            ),
        );
        const pending = loadPreview(
            "/id",
            "",
            new AbortController().signal,
        ).catch((error) => error);
        await api.login("owner");
        finish(
            Response.json(
                { detail: "Old preview session expired" },
                { status: 401 },
            ),
        );
        expect(await pending).toBeInstanceOf(Error);
        expect(expired).not.toHaveBeenCalled();
    });
    it("formats valid JSON while preserving incomplete JSON and markup as text", () => {
        expect(displayText('{"ok":true}', "json")).toBe('{\n  "ok": true\n}');
        expect(displayText('{"incomplete":', "json")).toBe('{"incomplete":');
        expect(displayText("<script>alert(1)</script>", "html")).toBe(
            "<script>alert(1)</script>",
        );
        expect(nativePreviewKind("drawing.svg")).toBe("image");
        expect(nativePreviewKind("clip.MP4")).toBe("video");
    });
    it("shows the stored thumbnail while a large picture loads", () => {
        const item = {
            id: "photo",
            name: 'My "photo".jpg',
            path: "/folder",
            type: "file",
            size: 12 * 1024 ** 2,
        } as DriveItem;
        expect(imagePlaceholder(item, "scoped token")).toBe(
            'url("/api/v1/thumbnail?path=%2Ffolder%2Fphoto&auth=scoped+token")',
        );
        expect(
            imagePlaceholder({ ...item, size: 200 * 1024 }, ""),
        ).toBeUndefined();
    });
    it("keeps original download policy separate from preview/playback", () => {
        const url = new URL(
            fileUrl("/folder/id", "scoped token", true),
            "https://drive.test",
        );
        expect(url.searchParams.get("download")).toBe("1");
        expect(url.searchParams.get("auth")).toBe("scoped token");
        expect(url.searchParams.has("quality")).toBe(false);
        expect(fileUrl("/folder/id")).not.toContain("download");
    });
    it("passes scoped authorization and cancellation to the descriptor request", async () => {
        const fetcher = vi.fn(async () =>
            Response.json({
                kind: "text",
                text: "safe",
                size: 4,
                language: "text",
            }),
        );
        vi.stubGlobal("fetch", fetcher);
        const controller = new AbortController();
        expect(
            await loadPreview("/id", "share secret", controller.signal),
        ).toMatchObject({ text: "safe" });
        const [url, options] = fetcher.mock.calls[0] as unknown as [
            string,
            RequestInit,
        ];
        expect(
            new URL(url, "https://drive.test").searchParams.get("auth"),
        ).toBe("share secret");
        expect(options.credentials).toBe("same-origin");
        expect(options.signal).toBeInstanceOf(AbortSignal);
        controller.abort();
        expect(options.signal?.aborted).toBe(true);
    });
    it("rejects oversized and malformed responses instead of rendering them", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => new Response("x".repeat(2 * 1024 * 1024 + 1))),
        );
        await expect(
            loadPreview("/id", "", new AbortController().signal),
        ).rejects.toThrow("too large");
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => Response.json({ kind: "text", text: 17 })),
        );
        await expect(
            loadPreview("/id", "", new AbortController().signal),
        ).rejects.toThrow("invalid preview");
    });
    it.each([
        { kind: "unsupported", size: -1 },
        { kind: "unsupported", size: "10" },
        { kind: "unsupported", size: 10, reason: { text: "untrusted object" } },
        { kind: "unsupported", size: 10, reason: "x".repeat(2001) },
        { kind: "text", text: "safe", size: 4, language: {} },
        { kind: "text", text: "safe", size: 4, truncated: "yes" },
    ])("rejects invalid optional descriptor fields: %j", async (data) => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => Response.json(data)),
        );
        await expect(
            loadPreview("/id", "", new AbortController().signal),
        ).rejects.toThrow("invalid preview");
    });
    it("preserves a zero-byte unsupported file and its plain-text explanation", async () => {
        const data = {
            kind: "unsupported",
            size: 0,
            reason: "This format does not have a browser preview.",
        };
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => Response.json(data)),
        );
        await expect(
            loadPreview("/id", "", new AbortController().signal),
        ).resolves.toEqual(data);
    });
    it("preserves actionable authorization and backend errors", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json(
                    { detail: "This link has expired." },
                    { status: 403 },
                ),
            ),
        );
        await expect(
            loadPreview("/id", "", new AbortController().signal),
        ).rejects.toThrow("expired");
    });
});

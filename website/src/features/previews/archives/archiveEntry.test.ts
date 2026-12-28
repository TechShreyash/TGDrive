import { afterEach, describe, expect, it, vi } from "vitest";
import { archiveEntries } from "./ArchivePreview";
import {
    archiveLabel,
    decodeText,
    entryUrl,
    entryView,
    IMAGE_BYTES,
    readEntry,
    TEXT_BYTES,
} from "./archiveEntry";

const bytes = (text: string) => new TextEncoder().encode(text);
const open = (entry: string, auth = "") =>
    readEntry(
        { path: "/id", entry, auth, view: entryView(entry, 5) ?? "text" },
        new AbortController().signal,
    );

afterEach(() => vi.unstubAllGlobals());

it.each([
    ["files.ZIP", "ZIP"],
    ["files.7Z", "7z"],
    ["files.part1.rar", "RAR"],
    ["zip.tar", "TAR"],
    ["7z.tar.gz", "TAR"],
    ["files.tzst", "TAR"],
])("calls %s a %s", (name, label) => {
    expect(archiveLabel(name)).toBe(label);
});

function answer(body: BodyInit | null, init?: ResponseInit) {
    const fetching = vi.fn(async (_url: string, _init: RequestInit) => {
        return new Response(body, init);
    });
    vi.stubGlobal("fetch", fetching);
    return fetching;
}

describe("a file inside a ZIP", () => {
    it.each([
        ["docs/Notes.TXT", 10, "text"],
        ["README", 10, "text"],
        ["a/.gitignore", 10, "text"],
        ["photo.JPG", 10, "image"],
        ["photo.jpg", 0, null],
        ["huge.png", IMAGE_BYTES + 1, null],
        ["page.html", 10, "text"],
        ["drawing.svg", 10, "text"],
        ["movie.mp4", 10, null],
        ["report.pdf", 10, null],
        ["constructor", 10, null],
        ["x.constructor", 10, null],
        [".txt", 10, null],
        ["folder.txt/data", 10, null],
    ] as const)("shows %s of %i bytes as %s", (name, size, view) => {
        expect(entryView(name, size)).toBe(view);
    });

    it("keeps unusual names intact in the address", () => {
        const name = "a&b=c/#1 50%?.txt";
        const url = new URL(entryUrl("/id", name, "token", true), "https://x");
        expect(url.pathname).toBe("/api/v1/archive-entry");
        expect(Object.fromEntries(url.searchParams)).toEqual({
            path: "/id",
            entry: name,
            auth: "token",
            preview: "1",
        });
        expect(entryUrl("/id", "a", "")).toBe(
            "/api/v1/archive-entry?path=%2Fid&entry=a",
        );
    });

    it("reads text in UTF-8 and UTF-16, but no binary file", () => {
        expect(decodeText(bytes("\ufeffa\tb\r\n"), false)).toBe("a\tb\r\n");
        expect(
            decodeText(new Uint8Array([0xff, 0xfe, 0x41, 0, 0x42, 0]), false),
        ).toBe("AB");
        expect(decodeText(new Uint8Array([0, 1, 2]), false)).toBeNull();
        expect(decodeText(new Uint8Array([0x61, 0xe9]), false)).toBeNull();
        // Only a cut explains half a character.
        const half = bytes("aé").subarray(0, 2);
        expect(decodeText(half, true)).toBe("a");
        expect(decodeText(half, false)).toBeNull();
    });

    it("stops reading long text after its first part", async () => {
        let sent = 0;
        const cancelled = vi.fn();
        answer(
            new ReadableStream({
                pull(controller) {
                    sent += 1;
                    controller.enqueue(new Uint8Array(65536).fill(97));
                },
                cancel: cancelled,
            }),
        );
        const content = await open("big.log");
        expect(content).toMatchObject({ view: "text", cut: true });
        expect(content.view === "text" && content.text.length).toBe(TEXT_BYTES);
        expect(cancelled).toHaveBeenCalledOnce();
        expect(sent).toBeLessThan(8);
    });

    it("gives a picture the type of its name, whatever the server says", async () => {
        answer("<script>", { headers: { "Content-Type": "text/html" } });
        const content = await open("a.png");
        expect(content.view === "image" && content.image.type).toBe(
            "image/png",
        );
    });

    it("explains a file that cannot open, also to a visitor", async () => {
        for (const auth of ["", "token"]) {
            answer(JSON.stringify({ detail: "This file is damaged." }), {
                status: 422,
            });
            await expect(open("a.txt", auth)).rejects.toMatchObject({
                status: 422,
                message: "This file is damaged.",
            });
        }
        answer(JSON.stringify({ detail: "Private reason" }), { status: 503 });
        await expect(open("a.txt", "token")).rejects.not.toThrow("Private");
    });

    it("reports a lost connection and stays silent when closed", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => {
                throw new TypeError("network");
            }),
        );
        await expect(open("a.txt")).rejects.toThrow("Could not reach TGDrive");
        const controller = new AbortController();
        controller.abort();
        await expect(
            readEntry(
                { path: "/id", entry: "a.txt", auth: "", view: "text" },
                controller.signal,
            ),
        ).rejects.toMatchObject({ name: "AbortError" });
    });

    it("accepts the reason of a blocked file only as text", () => {
        const entry = { name: "a", directory: false, size: 1, encrypted: true };
        const listing = (problem: unknown) =>
            archiveEntries({
                kind: "archive",
                entries: [{ ...entry, problem }],
            });
        expect(listing("Locked")[0]!.problem).toBe("Locked");
        expect(() => listing({ html: "x" })).toThrow("invalid directory entry");
    });
});

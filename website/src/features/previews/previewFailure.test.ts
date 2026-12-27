import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../../shared/api";
import { loadPreview } from "./Preview";
import {
    cannotDisplay,
    connectionLost,
    mediaElementError,
    previewFailure,
} from "./previewFailure";

afterEach(() => vi.unstubAllGlobals());

const advice = "Restore it from a configured channel backup.";
const missing = new ApiError(advice, 404, "TELEGRAM_FILE_MISSING");
const busy = new ApiError(
    "Telegram origin queue is full; retry shortly",
    503,
    "TELEGRAM_QUEUE_FULL",
);

describe("one failure outcome for every viewer", () => {
    it("gives the owner the restore advice and tells a visitor less", () => {
        expect(previewFailure(missing, "")).toEqual({
            kind: "retry",
            message: advice,
        });
        const visitor = previewFailure(missing, "share");
        expect(visitor.kind).toBe("retry");
        expect(visitor.message).toContain("This file is unavailable");
        for (const { message } of [visitor, previewFailure(missing, "")])
            expect(message).not.toContain("browser");
    });
    it.each(["", "share"])("offers another try when busy (%j)", (auth) => {
        const failure = previewFailure(busy, auth);
        expect(failure.kind).toBe("retry");
        expect(failure.message).toContain("Try again in a moment");
        expect(previewFailure(connectionLost(), auth).kind).toBe("retry");
    });
    it.each([401, 403, 410])("ends a visitor's access after %s", (status) => {
        const failure = previewFailure(new ApiError("Private", status), "x");
        expect(failure.kind).toBe("unavailable");
        expect(failure.message).not.toContain("Private");
    });
    it("asks a visitor for a password that was added", () => {
        const error = new ApiError("", 403, "SHARE_PASSWORD_REQUIRED");
        expect(previewFailure(error, "share").kind).toBe("password");
    });
    it("offers only the download for a file no browser can show", () => {
        expect(previewFailure(cannotDisplay("Damaged ZIP."), "")).toEqual({
            kind: "unsupported",
            message: "Damaged ZIP.",
        });
        const visitor = previewFailure(cannotDisplay("Private"), "share");
        expect(visitor.kind).toBe("unsupported");
        expect(visitor.message).not.toContain("Private");
    });
    it("replaces the browser's own words for a failed request", async () => {
        expect(
            previewFailure(new TypeError("Failed to fetch"), "").message,
        ).toContain("Check your connection");
        vi.stubGlobal(
            "fetch",
            vi.fn(async () => {
                throw new TypeError("Failed to fetch");
            }),
        );
        for (const auth of ["", "share"])
            await expect(
                loadPreview("/id", auth, new AbortController().signal),
            ).rejects.toThrow(
                "Could not reach TGDrive. Check your connection and try again.",
            );
    });
    it("keeps the server's code, so the owner sees what to restore", async () => {
        vi.stubGlobal(
            "fetch",
            vi.fn(async () =>
                Response.json(
                    { detail: advice, code: missing.code },
                    { status: 404 },
                ),
            ),
        );
        await expect(
            loadPreview("/id", "", new AbortController().signal),
        ).rejects.toMatchObject({ message: advice, code: missing.code });
    });
});

describe("a failed image or audio file", () => {
    const kind = (...args: Parameters<typeof mediaElementError>) =>
        previewFailure(mediaElementError(...args), "").kind;

    it("blames the browser only after it received the file", () => {
        expect(kind({ phase: null, started: true }, false)).toBe("unsupported");
        expect(kind({ phase: null, started: false }, false)).toBe("retry");
        expect(kind({ phase: null, started: true }, true)).toBe("retry");
        expect(kind({}, false)).toBe("retry");
    });
    it("names Telegram when Telegram failed", () => {
        expect(
            mediaElementError(
                { phase: "error", code: missing.code, detail: advice },
                false,
            ),
        ).toMatchObject({ message: advice, code: missing.code });
        expect(
            mediaElementError({ phase: "error", started: true }, false).message,
        ).toContain("Telegram could not deliver");
        expect(
            mediaElementError(
                { phase: "retry_wait", code: busy.code, retry_after: 3 },
                false,
            ).message,
        ).toContain("waiting queue is full");
    });
});

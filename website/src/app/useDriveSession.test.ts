import { describe, expect, it } from "vitest";
import { deriveTelegramWarning } from "./useDriveSession";

describe("deriveTelegramWarning", () => {
    it("returns null when telegram is ready with no issues", () => {
        expect(
            deriveTelegramWarning({
                telegram_ready: true,
                telegram_issues: [],
            }),
        ).toBeNull();
    });

    it("returns null when telegram is not ready in demo or recovery_only mode", () => {
        expect(
            deriveTelegramWarning({ telegram_ready: false, demo: true }),
        ).toBeNull();
        expect(
            deriveTelegramWarning({
                telegram_ready: false,
                recovery_only: true,
            }),
        ).toBeNull();
    });

    it("returns default actionable warning when no usable account is connected", () => {
        const warning = deriveTelegramWarning({
            telegram_ready: false,
            demo: false,
            recovery_only: false,
        });
        expect(warning).not.toBeNull();
        expect(warning?.reconnecting).toBe(false);
        expect(warning?.detail).toContain(
            "No usable Telegram account is connected",
        );
    });

    it("marks warning as reconnecting only when every issue is TELEGRAM_RECONNECTING", () => {
        expect(
            deriveTelegramWarning({
                telegram_issues: [
                    { code: "TELEGRAM_RECONNECTING", detail: "Reconnecting…" },
                ],
            }),
        ).toEqual({ detail: "Reconnecting…", reconnecting: true });

        expect(
            deriveTelegramWarning({
                telegram_issues: [
                    { code: "TELEGRAM_RECONNECTING", detail: "Reconnecting…" },
                    { code: "BOT_REVOKED", detail: "Token revoked" },
                ],
            }),
        ).toEqual({ detail: "Reconnecting…", reconnecting: false });
    });
});

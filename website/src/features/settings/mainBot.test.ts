import { describe, expect, it } from "vitest";
import {
    botTokenError,
    mainBotLabel,
    mainBotName,
    mainBotSummary,
} from "./mainBot";

describe("Main Bot card", () => {
    it("names every state in plain words", () => {
        expect(mainBotLabel({ state: "connected" })).toBe("Connected");
        expect(mainBotLabel({ state: "missing_permissions" })).toBe(
            "Missing permissions",
        );
        expect(mainBotLabel({ state: "connected", checking: true })).toBe(
            "Checking connection…",
        );
        expect(mainBotLabel({ state: "not_configured", checking: true })).toBe(
            "Not set up",
        );
        expect(mainBotLabel({ state: "off", checking: true })).toBe("Off");
    });

    it("summarizes a bot whose name is unknown by its state alone", () => {
        const unnamed = { display_name: null, username: null };
        expect(mainBotSummary({ state: "off", ...unnamed })).toBe("Off");
        expect(
            mainBotSummary({ state: "off", ...unnamed, username: "d_bot" }),
        ).toBe("@d_bot · Off");
    });

    it("prefers the Telegram name, then the username", () => {
        expect(
            mainBotName({ display_name: " Drive ", username: "d_bot" }),
        ).toBe("Drive");
        expect(mainBotName({ display_name: null, username: "d_bot" })).toBe(
            "@d_bot",
        );
        expect(mainBotName({ display_name: null, username: null })).toBe(
            "Main Bot",
        );
    });

    it("catches an incomplete token before asking Telegram", () => {
        expect(botTokenError("  123456:" + "a".repeat(30) + " ")).toBe("");
        for (const token of [
            "",
            "@drive_bot",
            "123456:",
            "12:" + "a".repeat(30),
        ])
            expect(botTokenError(token)).toContain("BotFather");
    });
});

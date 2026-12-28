import { describe, expect, it } from "vitest";
import { parseUserId, userLabel } from "./allowedUsers";

describe("Allowed User IDs", () => {
    it("accepts a pasted numeric ID", () => {
        expect(parseUserId(" 7012345678 ", [])).toEqual({ id: 7012345678 });
    });

    it.each([
        ["", "Enter a Telegram user ID."],
        ["@asha", "not a username"],
        ["+15555550100", "not a username"],
        ["12.5", "not a username"],
        ["-1001234567890", "group or channel ID"],
        ["0", "not a valid"],
        [String(2 ** 52), "not a valid"],
    ])("explains why %j cannot be added", (value, message) => {
        expect(parseUserId(value, [])).toEqual({
            error: expect.stringContaining(message),
        });
    });

    it("does not replace someone already listed", () => {
        const users = [{ id: 7, name: "Asha" }];
        expect(parseUserId("7", users)).toEqual({
            error: "This person can already send files.",
        });
    });

    it("falls back to the ID without a nickname", () => {
        expect(userLabel({ id: 7, name: null })).toBe("7");
        expect(userLabel({ id: 7, name: "Asha" })).toBe("Asha");
    });
});

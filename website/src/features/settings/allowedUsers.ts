import type { AllowedUser } from "../../shared/api";

/** Telegram user IDs use at most 52 bits, which a browser holds exactly. */
const USER_ID_LIMIT = 2 ** 52;

export function userLabel(user: AllowedUser): string {
    return user.name || String(user.id);
}

export function parseUserId(
    value: string,
    users: readonly AllowedUser[],
): { id: number } | { error: string } {
    const text = value.trim();
    if (!text) return { error: "Enter a Telegram user ID." };
    if (/^-\d+$/.test(text))
        return {
            error: "That is a group or channel ID. Enter the person’s own ID.",
        };
    if (!/^\d+$/.test(text))
        return {
            error: "Enter the numeric ID, not a username or phone number.",
        };
    const id = Number(text);
    if (id <= 0 || id >= USER_ID_LIMIT)
        return { error: "That is not a valid Telegram user ID." };
    if (users.some((user) => user.id === id))
        return { error: "This person can already send files." };
    return { id };
}

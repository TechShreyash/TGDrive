import type { MainBotState } from "../../shared/types";

export const CONNECTIONS_URL = "/?view=connections";

const LABELS: Record<MainBotState, string> = {
    connected: "Connected",
    reconnecting: "Reconnecting automatically",
    credentials_revoked: "Token no longer works",
    missing_permissions: "Missing permissions",
    unavailable: "Needs attention",
    not_configured: "Not set up",
};

export function mainBotLabel(bot: { state: MainBotState; checking?: boolean }) {
    return bot.checking && bot.state !== "not_configured"
        ? "Checking connection…"
        : LABELS[bot.state];
}

export function mainBotName(bot: {
    display_name: string | null;
    username: string | null;
}): string {
    return (
        bot.display_name?.trim() ||
        (bot.username ? "@" + bot.username : "Main Bot")
    );
}

/** Returns what to fix, or an empty string when the token looks complete. */
export function botTokenError(token: string): string {
    return /^[1-9][0-9]{4,14}:[A-Za-z0-9_-]{20,}$/.test(token.trim())
        ? ""
        : "Paste the complete token from BotFather. It looks like 123456789:ABC…";
}

import type { MainBotState } from "../../shared/types";

export const CONNECTIONS_URL = "/?view=connections";

const LABELS: Record<MainBotState, string> = {
    connected: "Connected",
    reconnecting: "Reconnecting automatically",
    credentials_revoked: "Token no longer works",
    missing_permissions: "Missing permissions",
    unavailable: "Needs attention",
    off: "Off",
    not_configured: "Not set up",
};

export function mainBotLabel(bot: { state: MainBotState; checking?: boolean }) {
    return bot.checking && !["off", "not_configured"].includes(bot.state)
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

/** One line for pages which only link to the card. */
export function mainBotSummary(bot: {
    state: MainBotState;
    display_name: string | null;
    username: string | null;
}): string {
    return bot.display_name?.trim() || bot.username
        ? `${mainBotName(bot)} · ${mainBotLabel(bot)}`
        : mainBotLabel(bot);
}

/** Returns what to fix, or an empty string when the token looks complete. */
export function botTokenError(token: string): string {
    return /^[1-9][0-9]{4,14}:[A-Za-z0-9_-]{20,}$/.test(token.trim())
        ? ""
        : "Paste the complete token from BotFather. It looks like 123456789:ABC…";
}

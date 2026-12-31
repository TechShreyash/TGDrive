import { afterEach, beforeEach, expect, it } from "vitest";
import { setTimezone, type DriveProtection } from "../../shared/types";
import { backupChannelNotice } from "./backupNotice";

const now = Date.parse("2026-12-27T09:15:00Z");
const minutes = (count: number) => now / 1000 + count * 60;

function notice(
    channel: Partial<NonNullable<DriveProtection["independent_backup"]>>,
    unprotected = 0,
) {
    return backupChannelNotice(
        {
            state: "protected",
            metadata_revision: 9,
            protected_revision: 9,
            independent_backup: {
                enabled: true,
                phase: "waiting",
                protected_revision: 4,
                last_success_at: "2026-12-27T05:15:00Z",
                error: null,
                ...channel,
            },
            summary: {
                restore_point_at: "2026-12-27T09:14:00Z",
                restore_point_revision: 9 - unprotected,
                unprotected_changes: unprotected,
            },
        },
        now,
    );
}

beforeEach(() => setTimezone("UTC"));
afterEach(() => setTimezone(""));

it("says until when the backup channel waits", () => {
    const error = { code: "REPLICA_FLOOD_WAIT", retry_at: minutes(60) };
    expect(notice({ error })).toMatch(
        /^Saved in the main channel\. The backup channel waits until 10:15.*\.$/,
    );
    expect(notice({ error }, 108)).toMatch(
        /^The latest changes are not in a backup yet\. The backup channel waits/,
    );
    const tomorrow = { retry_at: minutes(24 * 60) };
    expect(notice({ error: tomorrow })).toMatch(/until .*28.*9:15/);
});

it("does not claim a wait that is over", () => {
    const error = { detail: "Telegram asked to wait.", retry_at: minutes(-1) };
    expect(notice({ error })).toBe(
        "Saved in the main channel. The backup channel needs attention. Telegram asked to wait.",
    );
});

it.each([
    ["paused", "The backup channel is paused."],
    ["syncing", "Files are being copied to the backup channel."],
])("describes the %s phase", (phase, text) => {
    expect(notice({ phase })).toBe(`Saved in the main channel. ${text}`);
});

it("does not sound like a fault between two backups", () => {
    expect(notice({ phase: "idle" }, 3)).toBe(
        "Your latest changes are saved in the database. The next backup adds them automatically.",
    );
    expect(notice({ phase: "protected" })).toBe(
        "The backup channel gets the latest changes with its next backup.",
    );
});

import { formatTime, type DriveProtection } from "../../shared/types";

/**
 * Say what the backup channel does while it lacks the newest changes, and
 * whether the main channel already has them.
 */
export function backupChannelNotice(
    recovery: DriveProtection,
    now = Date.now(),
): string {
    const channel = recovery.independent_backup;
    const { summary } = recovery;
    const retryAt = channel?.error?.retry_at ?? 0;
    let notice = "";
    if (channel?.phase === "paused") notice = "The backup channel is paused.";
    else if (retryAt * 1000 > now)
        notice = `The backup channel waits until ${formatTime(retryAt, now)}.`;
    else if (channel?.error)
        notice = ["The backup channel needs attention.", channel.error.detail]
            .filter(Boolean)
            .join(" ");
    else if (channel?.phase === "syncing")
        notice = "Files are being copied to the backup channel.";
    // Between two backups this is normal, so it must not sound like a fault.
    if (!notice)
        return summary && summary.unprotected_changes > 0
            ? "Your latest changes are saved in the database. The next backup adds them automatically."
            : "The backup channel gets the latest changes with its next backup.";
    if (!summary) return notice;
    if (summary.unprotected_changes > 0)
        return `The latest changes are not in a backup yet. ${notice}`;
    return summary.restore_point_at
        ? `Saved in the main channel. ${notice}`
        : notice;
}

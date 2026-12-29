"""Which pinned backup may be replaced, and what the owner decided about others.

A restore finds a backup by the pinned message of a channel. Two installations of
one drive could hide each other's backups there, for example an old server that
still runs after a restore on a new one.
"""

from __future__ import annotations

from typing import Any

from tgdrive.recovery.backup import pin_conflict

_KEY = "pin_conflicts"


def open_conflicts(rows) -> list[dict[str, Any]]:
    """Return the pinned backups that wait for the owner's decision."""
    return [row for row in (rows or {}).values() if not row.get("approved")]


class ChannelPins:
    """Judge the pinned message of the main or the backup channel."""

    def __init__(self, database, journal, storage_channel: int) -> None:
        self._database, self._journal = database, journal
        self._main = storage_channel

    def _name(self, channel: int) -> str:
        return "main" if channel == self._main else "backup"

    def _made_since_restore(self) -> dict[str, Any]:
        """Select the main channel's own backups, not those of the drive before."""
        catalog = self._database.catalog.find_one({"_id": "catalog"}) or {}
        return {
            "status": "confirmed",
            "channel_id": self._main,
            "restore": catalog.get("replica_activation_id"),
        }

    def newest(self, channel: int) -> int:
        """Return the message that this installation pinned last, or 0.

        Telegram numbers the messages of a channel in the order they were sent, and
        the newest pinned message is the one that a restore finds.
        """
        point = self._journal.get("restore_point") or {}
        found = [0]
        if channel == point.get("backup_channel"):
            found.append(point.get("backup_message_id") or 0)
        # Without a pin, if the main channel already had a newer backup.
        if channel == point.get("source_channel") and point.get("source_pinned", True):
            found.append(point.get("source_message_id") or 0)
        if channel == self._main:
            row = self._database.backups.find_one(
                self._made_since_restore(), sort=[("message_id", -1)]
            )
            found.append((row or {}).get("message_id") or 0)
        return max(found)

    def made_here(self, channel: int, message: int) -> bool:
        """Return whether the saved state names this message as an own backup."""
        point = self._journal.get("restore_point") or {}
        return bool(
            (channel, message)
            in {
                (point.get("source_channel"), point.get("source_message_id")),
                (point.get("backup_channel"), point.get("backup_message_id")),
            }
            or self._database.backups.find_one(
                {"channel_id": channel, "message_id": message}
            )
            or self._journal.owns_publication(channel, message)
        )

    def approved(self, channel: int, message: int) -> bool:
        """Return whether the owner chose to pin a new backup above this one."""
        row = (self._journal.get(_KEY) or {}).get(self._name(channel)) or {}
        return row.get("message_id") == message and bool(row.get("approved"))

    def may_replace(
        self, channel: int, message: int, pinned, *, drive_id, revision, first
    ) -> bool:
        """Decide about a backup that the saved state does not know.

        ``pinned`` describes it; its drive is empty if it cannot be opened. The
        ``first`` backup after a restore or an upgrade follows the file that the
        drive came from, which can be newer or have an older key.
        """
        if pinned["drive_id"] is None or first:
            return first and pinned["drive_id"] in (None, drive_id)
        if pinned["drive_id"] != drive_id or pinned["revision"] > revision:
            return False
        newest, digest = self.newest(channel), pinned["sha256"]
        return (
            not newest
            or message < newest
            # Sent later, by this installation: it was killed before it saved that.
            or self._database.backups.find_one({"sha256": digest}) is not None
            or self._journal.has_intent(f"bundle:{channel}:{digest}")
        )

    def save_conflict(self, channel: int, message: int, pinned, *, drive_id) -> str:
        """Remember what is pinned, so that the owner can decide; say it in words."""
        rows = dict(self._journal.get(_KEY) or {})
        rows[self._name(channel)] = {
            "channel": self._name(channel),
            "message_id": message,
            "created_at": pinned.get("created_at"),
            "files": pinned.get("files"),
            "readable": pinned["drive_id"] is not None,
            "same_drive": pinned["drive_id"] == drive_id,
        }
        self._journal.set(_KEY, rows)
        return pin_conflict(
            "storage channel" if channel == self._main else "backup channel"
        )

    def clear(self, channel: int) -> None:
        rows = dict(self._journal.get(_KEY) or {})
        if rows.pop(self._name(channel), None) is not None:
            self._journal.set(_KEY, rows)

    def approve(self, messages: list[int]) -> bool:
        """Accept exactly the backups that the owner has seen."""
        rows = dict(self._journal.get(_KEY) or {})
        shown = {row["message_id"] for row in open_conflicts(rows)}
        if not shown or shown != set(messages):
            return False
        approved = {name: row | {"approved": True} for name, row in rows.items()}
        self._journal.set(_KEY, approved)
        return True

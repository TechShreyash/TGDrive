"""Shared backup errors."""

from __future__ import annotations


class BackupError(RuntimeError):
    """A checkpoint or explicit restore failed; retry timing contains no credentials."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class BackupTooLarge(BackupError, ValueError):
    """The drive needs a larger file than one Telegram message can hold."""


class RecoveryConflict(BackupError):
    """Local metadata cannot safely mutate the configured remote drive."""

    code = "RECOVERY_REQUIRED"


def pin_conflict(channel: str) -> str:
    """Explain why a pinned backup was left in place."""
    return (
        f"Another TGDrive backup is pinned in the {channel}, and it is not an "
        "older one of this drive. A second installation may be using this channel. "
        "Stop it. If this is the right installation, unpin that message in Telegram "
        "and make a new backup."
    )

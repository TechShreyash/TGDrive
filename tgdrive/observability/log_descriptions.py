"""Allowlisted descriptions for owner events and their support copies."""

from enum import StrEnum
from typing import Literal, NamedTuple


class SystemOperation(StrEnum):
    SHARE_CREATE = "SHARE_CREATE"
    SHARE_UPDATE = "SHARE_UPDATE"
    SHARE_REVOKE = "SHARE_REVOKE"
    BACKUP_NOW = "BACKUP_NOW"
    BACKUP_CONFIGURE = "BACKUP_CONFIGURE"
    CONNECTION_CHECK = "CONNECTION_CHECK"
    CONNECTION_SETTINGS = "CONNECTION_SETTINGS"
    BOT_SETTINGS = "BOT_SETTINGS"
    PERFORMANCE_SETTINGS = "PERFORMANCE_SETTINGS"
    CLEAR_PRELOAD_CACHE = "CLEAR_PRELOAD_CACHE"


SystemArea = Literal["Sharing", "Backups", "Connections", "Settings", "Maintenance"]


class OperationDetails(NamedTuple):
    area: SystemArea
    completed: str
    completed_next_step: str
    failed: str
    failed_next_step: str


SYSTEM_OPERATIONS: dict[str, OperationDetails] = {
    SystemOperation.SHARE_CREATE: OperationDetails(
        "Sharing",
        "A share link was created.",
        "Manage the link in Shared Links.",
        "A share link could not be created.",
        "Check that the item is still in My Files, then try again.",
    ),
    SystemOperation.SHARE_UPDATE: OperationDetails(
        "Sharing",
        "A share link was updated.",
        "Review the link in Shared Links.",
        "A share link could not be updated.",
        "Check that the link is still in Shared Links, then try again.",
    ),
    SystemOperation.SHARE_REVOKE: OperationDetails(
        "Sharing",
        "A share link was revoked.",
        "Review any remaining links in Shared Links.",
        "A share link could not be revoked.",
        "Refresh Shared Links and try again if the link is still active.",
    ),
    SystemOperation.BACKUP_NOW: OperationDetails(
        "Backups",
        "TGDrive confirmed a backup.",
        "Review the restore point in Storage & Backups.",
        "TGDrive could not confirm the requested backup.",
        "Check the backup status in Storage & Backups before trying again.",
    ),
    SystemOperation.BACKUP_CONFIGURE: OperationDetails(
        "Backups",
        "Channel Backup was configured.",
        "Follow the first backup in Storage & Backups.",
        "Channel Backup could not be configured.",
        "Check the backup bot and channel permissions in Storage & Backups.",
    ),
    SystemOperation.CONNECTION_CHECK: OperationDetails(
        "Connections",
        "A Telegram connection passed its check.",
        "Review the account status in Connections.",
        "A Telegram connection failed its check.",
        "Open Connections to review the account, channel access, and any retry time.",
    ),
    SystemOperation.CONNECTION_SETTINGS: OperationDetails(
        "Connections",
        "Connection settings were saved.",
        "Review the active accounts in Connections.",
        "Connection settings could not be saved.",
        "Review the current settings and any account warnings in Connections.",
    ),
    SystemOperation.BOT_SETTINGS: OperationDetails(
        "Settings",
        "Bot Mode settings were saved.",
        "Review the current preferences in Bot Mode.",
        "Bot Mode settings could not be saved.",
        "Check the selected upload folder in Bot Mode and try again.",
    ),
    SystemOperation.PERFORMANCE_SETTINGS: OperationDetails(
        "Settings",
        "Performance settings were saved.",
        "Review the current values in Performance Settings.",
        "Performance settings could not be saved.",
        "Refresh Performance Settings and check the values before saving.",
    ),
    SystemOperation.CLEAR_PRELOAD_CACHE: OperationDetails(
        "Maintenance",
        "Cached preload data was cleared.",
        "Prepare the file again from Preloads if you still need it.",
        "Cached preload data could not be cleared.",
        "Open Preloads and try clearing the cached data again.",
    ),
}

BOT_CHECK_MY_FILES = "Check My Files before sending the attachment again in Telegram."


TRANSFER_DIAGNOSTICS = {
    "UPLOAD_INTERRUPTED": (
        "TGDrive stopped before the upload finished.",
        "Start a new upload.",
    ),
    "IMPORT_INTERRUPTED": (
        "TGDrive stopped before this import finished.",
        "Start a new import.",
    ),
    "BOT_IMPORT_INTERRUPTED_AFTER_SEND": (
        "TGDrive stopped after this bot import started sending.",
        BOT_CHECK_MY_FILES,
    ),
    "ARCHIVE_INTERRUPTED": (
        "TGDrive stopped before the archive job finished.",
        "Start the archive or PDF password operation again.",
    ),
    "RECOVERY_REQUIRED": (
        "Storage recovery is required.",
        "Follow the recovery guidance in Storage & Backups.",
    ),
    "DATABASE_UNAVAILABLE": (
        "The database was unavailable.",
        "Restore MongoDB access and retry the transfer.",
    ),
    "STAGING_FULL": (
        "There was not enough temporary storage.",
        "Free unrelated disk space and retry the transfer.",
    ),
    "TELEGRAM_CREDENTIALS_REVOKED": (
        "Telegram rejected the account credentials.",
        "Repair the account in Connections and retry.",
    ),
    "TELEGRAM_CHANNEL_ACCESS": (
        "The account could not access the storage channel.",
        "Check channel access in Connections and retry.",
    ),
    "TELEGRAM_ACCOUNT_REMOVED": (
        "The Telegram account was removed.",
        "Review the available accounts in Connections and retry.",
    ),
    "REMOTE_RETRIES_EXHAUSTED": (
        "The source could not be downloaded after retrying.",
        "Check source availability or use another link.",
    ),
    "REMOTE_URL_BLOCKED": (
        "TGDrive blocked access to the source.",
        "Check the source and outbound network policy before retrying.",
    ),
    "REMOTE_FILE_TOO_LARGE": (
        "The source exceeded the upload limit.",
        "Check the configured upload limit.",
    ),
    "CHECKPOINT_FAILED": (
        "The backup checkpoint could not be confirmed.",
        "Check Storage & Backups before retrying.",
    ),
    "TRANSPORT_INTERRUPTED": (
        "The connection was interrupted.",
        "Restore the connection and retry the transfer.",
    ),
    "REMOTE_HTTP_ERROR": (
        "The source returned an error.",
        "Check source availability and access before retrying.",
    ),
}

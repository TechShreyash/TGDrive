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
    WEBDAV_SETTINGS = "WEBDAV_SETTINGS"
    WEBDAV_ACCESS_CREATE = "WEBDAV_ACCESS_CREATE"
    WEBDAV_ACCESS_REVOKE = "WEBDAV_ACCESS_REVOKE"
    PERFORMANCE_SETTINGS = "PERFORMANCE_SETTINGS"
    CLEAR_PRELOAD_CACHE = "CLEAR_PRELOAD_CACHE"
    APP_START = "APP_START"
    APP_STOP = "APP_STOP"
    APP_RECOVERY = "APP_RECOVERY"
    DATA_DIRECTORY = "DATA_DIRECTORY"
    AUTOMATIC_TUNING = "AUTOMATIC_TUNING"
    WORK_CONTINUED = "WORK_CONTINUED"
    DATABASE_CONNECTION = "DATABASE_CONNECTION"
    DATABASE_OWNER = "DATABASE_OWNER"
    STORAGE_CHANNEL = "STORAGE_CHANNEL"
    ACCOUNT_CONNECTION = "ACCOUNT_CONNECTION"
    ACCOUNT_SIGN_IN = "ACCOUNT_SIGN_IN"
    ACCOUNT_CHANNEL = "ACCOUNT_CHANNEL"
    ACCOUNT_WAIT = "ACCOUNT_WAIT"
    BACKUP_AUTOMATIC = "BACKUP_AUTOMATIC"
    OWNER_SIGN_IN = "OWNER_SIGN_IN"


SystemArea = Literal[
    "Sharing",
    "Backups",
    "Connections",
    "Settings",
    "Maintenance",
    "System",
    "Database",
    "Sign-ins",
]


class OperationDetails(NamedTuple):
    """What an operation says for each outcome, always without private values.

    ``{count}``, ``{version}`` and ``{wait}`` are filled from the event. The
    ``_many`` texts describe several events that were joined into one.
    """

    area: SystemArea
    completed: str
    completed_next_step: str | None
    # Also used for a warning: an operation has either failures or warnings.
    failed: str
    failed_next_step: str
    completed_many: str | None = None
    failed_many: str | None = None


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
        "Review the restore point in Backups.",
        "TGDrive could not confirm the requested backup.",
        "Check the backup status in Backups before trying again.",
    ),
    SystemOperation.BACKUP_CONFIGURE: OperationDetails(
        "Backups",
        "Channel Backup was configured.",
        "Follow the first backup in Backups.",
        "Channel Backup could not be configured.",
        "Check the backup bot and channel permissions in Backups.",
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
        "Bot import settings were saved.",
        "Review the current preferences under Settings → Bot imports.",
        "Bot import settings could not be saved.",
        "Check the selected folder under Settings → Bot imports and try again.",
    ),
    SystemOperation.WEBDAV_SETTINGS: OperationDetails(
        "Settings",
        "WebDAV access was turned on or off.",
        "Review it under Settings → WebDAV.",
        "WebDAV access could not be turned on or off.",
        "Refresh Settings → WebDAV and try again.",
    ),
    SystemOperation.WEBDAV_ACCESS_CREATE: OperationDetails(
        "Settings",
        "An app password for WebDAV was created.",
        "Review the app passwords under Settings → WebDAV.",
        "An app password for WebDAV could not be created.",
        "Refresh Settings → WebDAV and try again.",
    ),
    SystemOperation.WEBDAV_ACCESS_REVOKE: OperationDetails(
        "Settings",
        "An app password for WebDAV was revoked.",
        "Review the remaining app passwords under Settings → WebDAV.",
        "An app password for WebDAV could not be revoked.",
        "Refresh Settings → WebDAV and check whether it is still listed.",
    ),
    SystemOperation.PERFORMANCE_SETTINGS: OperationDetails(
        "Settings",
        "Performance settings were saved.",
        "Review the current values in Settings.",
        "Performance settings could not be saved.",
        "Refresh Settings and check the values before saving.",
    ),
    SystemOperation.CLEAR_PRELOAD_CACHE: OperationDetails(
        "Maintenance",
        "Cached preload data was cleared.",
        "Prepare the file again from Preloads if you still need it.",
        "Cached preload data could not be cleared.",
        "Open Preloads and try clearing the cached data again.",
    ),
    SystemOperation.APP_START: OperationDetails(
        "System",
        "TGDrive {version} started.",
        None,
        "TGDrive {version} could not start.",
        "Read the container log for the reason. TGDrive tries again on its own.",
        failed_many="TGDrive {version} could not start {count} times.",
    ),
    SystemOperation.APP_STOP: OperationDetails(
        "System",
        "TGDrive {version} stopped.",
        None,
        "TGDrive {version} stopped with an error.",
        "Read the container log for the reason.",
    ),
    SystemOperation.APP_RECOVERY: OperationDetails(
        "System",
        "Storage recovery finished.",
        None,
        "TGDrive opened storage recovery instead of the drive.",
        "Open TGDrive and follow the steps on the Storage recovery page.",
    ),
    SystemOperation.DATA_DIRECTORY: OperationDetails(
        "System",
        "The data folder is stored on a volume.",
        None,
        "The next update deletes unfinished uploads and these logs, because the "
        "data folder is not on a volume.",
        "Mount a volume at the data folder, then restart TGDrive.",
    ),
    SystemOperation.AUTOMATIC_TUNING: OperationDetails(
        "System",
        "Automatic tuning chose the limits for this server.",
        "See how they change in Performance → Server.",
        "Automatic tuning could not measure this server.",
        "TGDrive keeps the last limits. Check Performance → Server.",
    ),
    SystemOperation.WORK_CONTINUED: OperationDetails(
        "System",
        "An unfinished transfer continues after the restart.",
        "Follow it in Transfers.",
        "Unfinished transfers could not continue after the restart.",
        "Open Transfers to see what they need.",
        completed_many="{count} unfinished transfers continue after the restart.",
    ),
    SystemOperation.DATABASE_CONNECTION: OperationDetails(
        "Database",
        "MongoDB answers again. Paused work continues.",
        None,
        "TGDrive lost its connection to MongoDB. File changes wait until it is back.",
        "Check that MongoDB is running and reachable. TGDrive reconnects on its own.",
        "MongoDB answered again {count} times. Paused work continues.",
        "TGDrive lost its connection to MongoDB {count} times.",
    ),
    SystemOperation.DATABASE_OWNER: OperationDetails(
        "Database",
        "This TGDrive uses the database.",
        None,
        "Another TGDrive took over the database, so this one stopped.",
        "Run only one TGDrive with each database.",
    ),
    SystemOperation.STORAGE_CHANNEL: OperationDetails(
        "Connections",
        "The storage channel can be used again.",
        None,
        "TGDrive could not use the storage channel.",
        "Check in Connections that the channel exists and that the bots are "
        "administrators in it.",
        "The storage channel could be used again {count} times.",
        "TGDrive could not use the storage channel {count} times.",
    ),
    SystemOperation.ACCOUNT_CONNECTION: OperationDetails(
        "Connections",
        "A Telegram account is connected again.",
        None,
        "A Telegram account is not connected. Other accounts do its work.",
        "TGDrive tries again on its own. If it stays disconnected, open Connections.",
        "Telegram accounts connected again {count} times.",
        "Telegram accounts lost their connection {count} times.",
    ),
    SystemOperation.ACCOUNT_SIGN_IN: OperationDetails(
        "Connections",
        "A Telegram account can sign in again.",
        None,
        "Telegram no longer accepts the sign-in of an account.",
        "Open Connections and replace the bot token, or sign in to the account again.",
        "Telegram accounts could sign in again {count} times.",
        "Telegram refused the sign-in of accounts {count} times.",
    ),
    SystemOperation.ACCOUNT_CHANNEL: OperationDetails(
        "Connections",
        "A Telegram account can use the storage channel again.",
        None,
        "A Telegram account lost its access to the storage channel.",
        "Make the account an administrator of the channel again. TGDrive checks it "
        "on its own.",
        "Telegram accounts could use the storage channel again {count} times.",
        "Telegram accounts lost their access to the storage channel {count} times.",
    ),
    SystemOperation.ACCOUNT_WAIT: OperationDetails(
        "Connections",
        "A Telegram account works again after its pause.",
        None,
        "Telegram asked an account to pause for {wait}.",
        "Nothing to do. Other accounts continue, and this one returns on its own.",
        failed_many="Telegram asked accounts to pause {count} times.",
    ),
    SystemOperation.BACKUP_AUTOMATIC: OperationDetails(
        "Backups",
        "A backup of the drive was saved in Telegram.",
        None,
        "Automatic backups are failing. TGDrive keeps trying.",
        "Open Backups to see the reason.",
        completed_many="{count} backups of the drive were saved in Telegram.",
    ),
    SystemOperation.OWNER_SIGN_IN: OperationDetails(
        "Sign-ins",
        "The owner signed in.",
        None,
        "A sign-in with a wrong password was refused.",
        "If this was not you, use a long password that you use nowhere else.",
        failed_many="{count} sign-ins with a wrong password were refused.",
    ),
}

BOT_CHECK_MY_FILES = "Check My Files before sending the file again in Telegram."


class TransferTexts(NamedTuple):
    """One transfer, and several files of one folder, torrent or archive."""

    completed: str
    completed_many: str
    failed: str
    failed_many: str
    cancelled: str
    cancelled_many: str


_IMPORTS = TransferTexts(
    "The file was imported.",
    "{count} files were imported.",
    "The import failed.",
    "{count} files could not be imported.",
    "The import was cancelled.",
    "{count} imports were cancelled.",
)
TRANSFER_TEXTS: dict[str, TransferTexts] = {
    "Uploads": TransferTexts(
        "The file was uploaded.",
        "{count} files were uploaded.",
        "The upload failed.",
        "{count} files could not be uploaded.",
        "The upload was cancelled.",
        "{count} uploads were cancelled.",
    ),
    "URL imports": _IMPORTS._replace(completed="The file was imported from its link."),
    "Torrents": _IMPORTS._replace(
        completed="The torrent was imported.",
        failed="The torrent import failed.",
        failed_many="{count} files of a torrent could not be imported.",
        cancelled="The torrent import was cancelled.",
    ),
    "Bot imports": _IMPORTS._replace(
        completed="The file sent to your Telegram bot was saved."
    ),
    "Archives": TransferTexts(
        "The archive job finished.",
        "{count} archive jobs finished.",
        "The archive job failed.",
        "{count} files of an archive could not be saved.",
        "The archive job was cancelled.",
        "{count} archive jobs were cancelled.",
    ),
    "Trash": TransferTexts(
        "The item was deleted permanently.",
        "{count} items were deleted permanently.",
        "The item could not be deleted permanently.",
        "{count} items could not be deleted permanently.",
        "The deletion was cancelled.",
        "{count} deletions were cancelled.",
    ),
    "Transfers": TransferTexts(
        "The transfer finished.",
        "{count} transfers finished.",
        "The transfer failed.",
        "{count} transfers failed.",
        "The transfer was cancelled.",
        "{count} transfers were cancelled.",
    ),
}

# Why a transfer failed, and what helps. The first text follows the sentence that
# names the failed action, so it explains only the reason.
TRANSFER_DIAGNOSTICS: dict[str, tuple[str | None, str]] = {
    "TRANSFER_FAILED": (
        None,
        "Open Transfers to see the error, then try again.",
    ),
    "TELEGRAM_NOT_CONNECTED": (
        "No Telegram account was connected.",
        "Open Connections, repair an account and retry the transfer.",
    ),
    "EMPTY_FILE": (
        "The file is empty, and Telegram does not store empty files.",
        "Choose a file that has content.",
    ),
    "FILE_TOO_LARGE": (
        "The file is larger than the upload limit.",
        "Check the upload limit in Settings.",
    ),
    "FILE_CHANGED": (
        "The file on the server changed before it was sent.",
        "Upload the file again.",
    ),
    "DESTINATION_MISSING": (
        "The destination folder or the source item no longer exists.",
        "Choose another folder and start again.",
    ),
    "TORRENT_NO_PEERS": (
        "No other computer sent the torrent's data in time.",
        "Check that the torrent has seeders, then retry.",
    ),
    "TORRENT_FAILED": (
        "The torrent could not be downloaded.",
        "Open Transfers to see the error, or use another torrent.",
    ),
    "ARCHIVE_FAILED": (
        "The archive could not be read or created.",
        "Open Transfers to see the error. Check the file and its password.",
    ),
    "REMOTE_ADDRESS": (
        "The address of the source was not found.",
        "Check the link for typing errors.",
    ),
    "REMOTE_INCOMPLETE": (
        "The source ended the download before it was complete.",
        "Retry the import, or use another link.",
    ),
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
        "Follow the recovery guidance in Backups.",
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
        "Check Backups before retrying.",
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

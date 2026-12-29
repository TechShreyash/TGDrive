"""Bounded Telegram transport for independent, journaled channel replicas.

Existing documents are sent with messages.sendMedia/InputMediaDocument rather
than forwarded or downloaded/re-uploaded. The caller persists random IDs before
calling this layer, and must retain them after any ambiguous provider response.
https://core.telegram.org/method/messages.sendMedia
Account-wide deduplication and temporary in-flight duplicates:
https://core.telegram.org/api/updates#updatemessageid-updates
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import re
import secrets
import stat
import time
from collections.abc import Awaitable, Callable
from contextlib import ExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from telethon import TelegramClient, functions, types, utils
from telethon.errors import (
    NetworkMigrateError,
    PhoneMigrateError,
    RandomIdDuplicateError,
    UserMigrateError,
)

from tgdrive.core.concurrency import owned_worker
from tgdrive.recovery.recovery_file import MAX_STAGED_RECOVERY_BYTES
from tgdrive.recovery.stopping import file_sha256
from tgdrive.storage.capacity import (
    measure_capacity,
    probe_for_directory,
    require_headroom,
)
from tgdrive.telegram.channel_state import (
    fetch_channel_state,
    storage_bot_rights_problem,
    storage_channel_problem,
)
from tgdrive.telegram.telethon_client import SessionFile
from tgdrive.transfers.bandwidth import BudgetedReader, FileBandwidth, payload_timeout

BACKUP_NAME = "tgdrive-backup.tgdb"
MAX_CAPSULE_BYTES = MAX_STAGED_RECOVERY_BYTES
# Telegram returns at most 100 messages for one channels.getMessages request.
MAX_READ_BATCH = 100
# Sends stay one request each, so a smaller group limits work repeated after a
# crash while still sharing the read and the check.
MAX_COPY_BATCH = 25
CHANNEL_CHECK_SECONDS = 30


@dataclass(frozen=True, slots=True)
class CopyRequest:
    """One source document with the send identity that was saved for it."""

    message_id: int
    size: int
    random_id: int


@dataclass(slots=True)
class CopyOutcome:
    """What is known about a group, also when a later request in it failed."""

    # Source message -> destination message that Telegram accepted.
    sent: dict[int, int] = field(default_factory=dict)
    # Source messages whose copy was read back and matched.
    verified: set[int] = field(default_factory=set)
    # Source message -> reason its document cannot be copied.
    unavailable: dict[int, str] = field(default_factory=dict)
    # Source messages Telegram answered with RANDOM_ID_DUPLICATE.
    in_flight: set[int] = field(default_factory=set)


# Errors about one document, not about the channel or the connection.
_DOCUMENT_REASONS = {
    "REPLICA_MESSAGE_MISSING": "missing",
    "REPLICA_DOCUMENT_MISSING": "missing",
    "REPLICA_PROTECTED": "protected",
    "REPLICA_SIZE_MISMATCH": "changed",
}
_BLOCK = 512 * 1024
_worker = owned_worker
_BOT = re.compile(r"[1-9][0-9]{4,14}:[A-Za-z0-9_-]{20,}")
_REPLICA_CHANNEL_PROBLEMS = {
    "CHANNEL_TYPE": (
        "REPLICA_CHANNEL_TYPE",
        "Use a dedicated private broadcast channel, not a group.",
    ),
    "CHANNEL_PUBLIC": (
        "REPLICA_PUBLIC_CHANNEL",
        "Both TGDrive channels must be private. Remove the public "
        "channel username in Telegram, then retry.",
    ),
    "CHANNEL_AUTO_DELETE": (
        "REPLICA_AUTO_DELETE",
        "Turn off Telegram auto-delete in both TGDrive channels "
        "before continuing. Auto-delete would remove stored files "
        "and their backups.",
    ),
    "CHANNEL_PROTECTED": (
        "REPLICA_PROTECTED",
        "This channel restricts saving or copying content. Remove the "
        "restriction in Telegram before using channel backups.",
    ),
    "CHANNEL_LEFT": (
        "REPLICA_ACCESS",
        "The backup bot no longer belongs to this channel. Add it "
        "again as an administrator before resuming.",
    ),
}


class ReplicaRequestPacer:
    """Serialize replica calls and retain conservative pacing across retries."""

    def __init__(self, *, interval=1.0, maximum_interval=4.0, clock=None, sleep=None):
        self.interval = self.minimum_interval = interval
        self.maximum_interval = maximum_interval
        self._clock = clock or time.monotonic
        self._sleep = sleep or asyncio.sleep
        self._next_at = 0.0
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def slot(self):
        async with self._lock:
            delay = self._next_at - self._clock()
            if delay > 0:
                await self._sleep(delay)
            try:
                yield
            finally:
                self._next_at = self._clock() + self.interval

    def slow_down(self):
        self.interval = min(self.maximum_interval, self.interval * 2)

    def reset(self):
        # Retain the next slot: confirming a checkpoint must not create a burst.
        self.interval = self.minimum_interval


class ReplicaTransportError(RuntimeError):
    """A credential-free error suitable for the owner-facing replica report."""

    def __init__(
        self,
        detail: str,
        code: str = "REPLICA_TRANSPORT",
        *,
        retry_after: float | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        self.code = code
        self.retry_after = retry_after
        self.retryable = retryable
        self.operation: str | None = None


def _transfer_seconds(size: int) -> float:
    """Allow 512 KiB/s for one upload and one download of a recovery file."""
    return 180 + 2 * size / (512 * 1024)


def _provider_error(error: Exception) -> ReplicaTransportError:
    name = type(error).__name__
    if name in {"PhoneMigrateError", "NetworkMigrateError", "UserMigrateError"}:
        return ReplicaTransportError(
            "Telegram could not finish connecting the backup bot to its data "
            "center. Retry the backup operation.",
            "REPLICA_DC_MIGRATION",
            retryable=True,
        )
    if name == "RandomIdDuplicateError":
        return ReplicaTransportError(
            "Telegram is still completing this message. Backup will retry the "
            "same saved operation after a short wait.",
            "REPLICA_IN_FLIGHT",
            retry_after=5,
            retryable=True,
        )
    seconds = getattr(error, "seconds", None)
    if (
        (type(seconds) is int or type(seconds) is float)
        and math.isfinite(seconds)
        and (seconds > 0 or name in {"FloodWaitError", "SlowModeWaitError"})
    ):
        return ReplicaTransportError(
            "Telegram requested a pause. Backup will resume after the wait.",
            "REPLICA_FLOOD_WAIT",
            retry_after=max(1, seconds),
            retryable=True,
        )
    if name in {
        "AccessTokenExpiredError",
        "AccessTokenInvalidError",
        "AuthKeyUnregisteredError",
        "AuthKeyInvalidError",
        "AuthKeyDuplicatedError",
        "SessionRevokedError",
        "UserDeactivatedError",
        "UserDeactivatedBanError",
        "TokenInvalidError",
        "UnauthorizedError",
    }:
        return ReplicaTransportError(
            "The backup bot cannot sign in. Check its token or replace the bot.",
            "REPLICA_CREDENTIALS",
        )
    if name in {
        "ChannelPrivateError",
        "ChannelInvalidError",
        "ChatAdminRequiredError",
        "UserNotParticipantError",
        "ChatWriteForbiddenError",
        "PeerIdInvalidError",
        "ChatForbiddenError",
        "UserBannedInChannelError",
    }:
        return ReplicaTransportError(
            "The backup bot needs administrator access to both private channels. "
            "Check channel IDs and its post, edit and delete permissions.",
            "REPLICA_ACCESS",
        )
    if name in {"ChatForwardsRestrictedError", "MediaTtlInvalidError"}:
        return ReplicaTransportError(
            "Telegram content protection prevents copying. Disable Restrict Saving "
            "Content on the dedicated TGDrive channels, then retry.",
            "REPLICA_PROTECTED",
        )
    if name in {
        "FileReferenceExpiredError",
        "FileReferenceInvalidError",
        "FilerefUpgradeNeededError",
    }:
        return ReplicaTransportError(
            "Telegram's file reference expired. Backup will fetch it again and retry.",
            "REPLICA_FILE_REFERENCE",
            retryable=True,
        )
    if isinstance(error, (TimeoutError, OSError)) or name in {
        "ServerError",
        "RpcCallFailError",
        "TimedOutError",
        "FloodError",
    }:
        return ReplicaTransportError(
            "Telegram could not confirm the operation. It is safe to resume the "
            "same backup operation after connectivity returns.",
            "REPLICA_UNAVAILABLE",
            retryable=True,
        )
    return ReplicaTransportError(
        "Telegram rejected the backup operation. Check channel access and retry; "
        "the existing confirmed backup has been preserved.",
        "REPLICA_PROVIDER_ERROR",
    )


def _integer(value: Any, name: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ReplicaTransportError(f"Invalid {name}.", "REPLICA_INPUT")
    return value


def _channel(value: Any) -> int:
    return _integer(value, "channel ID", minimum=-(1 << 63), maximum=-1)


def _message(value: Any) -> int:
    return _integer(value, "message ID", minimum=1, maximum=(1 << 31) - 1)


def _random(value: Any) -> int:
    value = _integer(
        value, "operation identity", minimum=-(1 << 63), maximum=(1 << 63) - 1
    )
    if value == 0:
        raise ReplicaTransportError("Invalid operation identity.", "REPLICA_INPUT")
    return value


class ReplicaTransport:
    """One independent backup bot, with no unbounded history/search operations.

    The backup bot must be an administrator in source and destination channels:
    a fresh source message supplies its current file reference, while an actual
    destination message is independently confirmed before a replica is counted.
    A native client may be injected for offline transport-contract tests.
    """

    def __init__(
        self,
        settings,
        bot_token: str,
        *,
        client=None,
        pacer=None,
        bandwidth: FileBandwidth | None = None,
    ) -> None:
        self._settings = settings
        self._token = bot_token.strip() if isinstance(bot_token, str) else ""
        self._client: TelegramClient | None = client
        self._started = False
        self._lock = asyncio.Lock()
        self._pacer = pacer or ReplicaRequestPacer()
        self._peers = {}
        self._checked: dict[int, tuple[float, bool]] = {}
        self._session_file: Path | None = None
        self._bandwidth = bandwidth

    def _persistent_session(self, identity: int) -> Path:
        """Keep backup authorization separate from primary bots and rotated tokens."""
        fingerprint = hashlib.sha256(
            (
                f"{self._settings.api_id}\0"
                f"{self._settings.api_hash.get_secret_value()}\0{self._token}"
            ).encode()
        ).hexdigest()[:24]
        directory = self._settings.resolved_data_dir / "sessions"
        path = directory / f"backup-bot-{identity}-{fingerprint}.session"
        try:
            if directory.is_symlink():
                raise ValueError("Unsafe session directory")
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory.chmod(0o700)
            # Precreate privately before SQLite opens it. Reject existing links,
            # special files and sidecar links rather than following them.
            for candidate in (
                path,
                path.with_name(path.name + "-journal"),
                path.with_name(path.name + "-wal"),
                path.with_name(path.name + "-shm"),
            ):
                try:
                    info = candidate.lstat()
                except FileNotFoundError:
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Unsafe session file")
                candidate.chmod(0o600)
            descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("Unsafe session file")
                os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)
        except OSError, ValueError:
            raise ReplicaTransportError(
                "The saved backup bot session cannot be opened safely. "
                "Check DATA_DIR session storage and permissions before retrying.",
                "REPLICA_SESSION",
            ) from None
        return path

    async def _request(self, operation, call, *args, **kwargs):
        async with self._pacer.slot():
            try:
                return await call(*args, **kwargs)
            except (
                PhoneMigrateError,
                NetworkMigrateError,
                UserMigrateError,
                ValueError,
            ):
                # Login owns the bounded DC handoff; inspect owns unresolved peers.
                raise
            except ReplicaTransportError:
                raise
            except Exception as error:
                mapped = _provider_error(error)
                mapped.operation = operation
                if mapped.code == "REPLICA_FLOOD_WAIT":
                    self._pacer.slow_down()
                raise mapped from None

    async def _peer(self, channel):
        # Cache only the input peer, never channel privacy, permissions or TTL.
        client = self._ready()
        if channel not in self._peers:
            self._peers[channel] = await self._request(
                "resolve_peer", client.get_input_entity, channel
            )
        return self._peers[channel]

    @asynccontextmanager
    async def _guard(self, seconds: float = 90):
        try:
            async with payload_timeout(seconds):
                yield
        except ReplicaTransportError:
            raise
        except Exception as error:
            raise _provider_error(error) from None

    async def start(self) -> None:
        if self._started:
            return
        if not _BOT.fullmatch(self._token):
            raise ReplicaTransportError(
                "Enter a valid backup bot token.", "REPLICA_CREDENTIALS"
            )
        identity = int(self._token.split(":", 1)[0])
        primary = getattr(self._settings, "bot_tokens", ())
        if any(int(token.split(":", 1)[0]) == identity for token in primary):
            raise ReplicaTransportError(
                "Use a separate backup bot; this bot is already a primary storage bot.",
                "REPLICA_SAME_BOT",
            )
        if self._client is None:
            self._session_file = self._persistent_session(identity)
            try:
                self._client = TelegramClient(
                    SessionFile(str(self._session_file)),
                    self._settings.api_id,
                    self._settings.api_hash.get_secret_value(),
                    receive_updates=False,
                    flood_sleep_threshold=0,
                    request_retries=0,
                    raise_last_call_error=True,
                    connection_retries=0,
                    timeout=15,
                    auto_reconnect=True,
                )
            except Exception:
                raise ReplicaTransportError(
                    "The saved backup bot session could not be read. Preserve "
                    "the session file and check its storage before retrying.",
                    "REPLICA_SESSION",
                ) from None
            self._client.parse_mode = ""
        try:
            async with self._guard(30):
                if self._session_file is not None:
                    self._persistent_session(identity)
                await self._client.connect()
                account = None
                for attempt in range(2):
                    try:
                        # Telethon's is_user_authorized() catches every RPCError,
                        # including FloodWait, and treats it as a signed-out
                        # session. get_me() only treats Unauthorized as signed
                        # out, so provider waits reach the durable coordinator.
                        account = await self._request("get_me", self._client.get_me)
                        if account is None:
                            account = await self._request(
                                "sign_in", self._client.sign_in, bot_token=self._token
                            )
                        break
                    except PhoneMigrateError, NetworkMigrateError, UserMigrateError:
                        # With request_retries=0, Telethon switches DC but raises
                        # before retrying authorization. Retry only sign-in;
                        # durable message retries remain owned by the journal.
                        if attempt:
                            raise
                if (
                    account is None
                    or not getattr(account, "bot", False)
                    or getattr(account, "id", None) != identity
                ):
                    raise ReplicaTransportError(
                        "The backup bot identity did not match its token.",
                        "REPLICA_CREDENTIALS",
                    )
                if self._session_file is not None:
                    self._persistent_session(identity)
            self._started = True
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        self._started = False
        self._peers.clear()
        self._checked.clear()
        if self._client is not None:
            with suppress(Exception):
                async with asyncio.timeout(10):
                    await cast(Awaitable[None], self._client.disconnect())

    def _ready(self) -> TelegramClient:
        if not self._started or self._client is None:
            raise ReplicaTransportError(
                "Connect the backup bot before continuing.", "REPLICA_NOT_CONNECTED"
            )
        return self._client

    async def inspect(self, channel: int, *, writable: bool = True) -> dict:
        chat, _ = await self._inspect_channel(channel, writable=writable)
        return {"id": channel, "title": str(chat.title)[:256], "private": True}

    async def _check_channel(self, channel: int, *, writable: bool) -> None:
        """Recheck access, privacy and auto-delete at most every 30 seconds."""
        checked_at, was_writable = self._checked.get(channel, (float("-inf"), False))
        if (
            time.monotonic() - checked_at >= CHANNEL_CHECK_SECONDS
            or writable > was_writable
        ):
            await self._inspect_channel(channel, writable=writable)

    async def _inspect_channel(self, channel: int, *, writable: bool):
        self._ready()
        channel = _channel(channel)

        async def resolve_peer(target: int):
            try:
                return await self._peer(target)
            except ValueError:
                raise ReplicaTransportError(
                    f"The backup bot cannot access channel {target}. Check the "
                    "channel ID and add the bot as an administrator in both "
                    "private channels, then retry.",
                    "REPLICA_ACCESS",
                ) from None

        async with self._guard(25):
            chat, full_chat = await fetch_channel_state(
                self._client,
                channel,
                get_peer=resolve_peer,
                call=lambda req: self._request(
                    "channels.getFullChannel", self._client, req
                ),
            )
            problem = storage_channel_problem(
                chat,
                full_chat,
                check_forwarding=True,
                check_membership=True,
            )
            if problem is not None:
                code, detail = _REPLICA_CHANNEL_PROBLEMS[problem[0]]
                raise ReplicaTransportError(detail, code)
            self._require_channel_permissions(chat, writable=writable)
            self._checked[channel] = time.monotonic(), writable
            return chat, full_chat

    @staticmethod
    def _require_channel_permissions(chat, *, writable: bool) -> None:
        problem = storage_bot_rights_problem(
            chat,
            require_pin=writable,
            required_rights=None if writable else (),
        )
        if problem is not None:
            raise ReplicaTransportError(
                "Add the backup bot as an administrator in both private "
                "channels with post, edit and delete permissions.",
                "REPLICA_PERMISSIONS",
            )

    async def _pinned_message(
        self, channel: int, *, writable_if_unpinned: bool = False
    ) -> int | None:
        chat, full = await self._inspect_channel(channel, writable=False)
        if (
            type(getattr(full, "id", None)) is not int
            or full.id != utils.resolve_id(channel)[0]
            or not hasattr(full, "pinned_msg_id")
        ):
            raise ReplicaTransportError(
                "Telegram returned incomplete or mismatched channel details.",
                "REPLICA_CHANNEL_UNVERIFIED",
            )
        identity = full.pinned_msg_id
        if identity is not None:
            return _message(identity)
        if writable_if_unpinned:
            self._require_channel_permissions(chat, writable=True)
        return None

    async def pinned_message(
        self, channel: int, *, writable_if_unpinned: bool = False
    ) -> int | None:
        """Read the current pin and validate the channel from the same response."""
        async with self._lock, self._guard(25):
            return await self._pinned_message(
                channel, writable_if_unpinned=writable_if_unpinned
            )

    @staticmethod
    def _document(channel: int, message_id: int, message):
        if message is None or getattr(message, "id", None) != message_id:
            raise ReplicaTransportError(
                "A required channel message is missing. Restore channel access or "
                "choose another confirmed recovery point.",
                "REPLICA_MESSAGE_MISSING",
            )
        peer = getattr(message, "peer_id", None)
        if peer is not None and utils.get_peer_id(peer) != channel:
            raise ReplicaTransportError(
                "Telegram returned a message from an unexpected channel.",
                "REPLICA_VERIFY_FAILED",
            )
        document = getattr(message, "document", None)
        if document is None:
            raise ReplicaTransportError(
                "The required message no longer contains a document.",
                "REPLICA_DOCUMENT_MISSING",
            )
        if getattr(message, "noforwards", False) or getattr(
            getattr(message, "media", None), "ttl_seconds", None
        ):
            raise ReplicaTransportError(
                "The required document is protected or expires automatically.",
                "REPLICA_PROTECTED",
            )
        return message, document

    async def _get(self, channel: int, message_id: int):
        client = self._ready()
        message = await self._request(
            "channels.getMessages", client.get_messages, channel, ids=message_id
        )
        return self._document(channel, message_id, message)

    async def _read(self, channel: int, message_ids: list[int]) -> dict[int, Any]:
        """Read up to 100 messages; a deleted one is absent from the result."""
        client = self._ready()
        messages = await self._request(
            "channels.getMessages", client.get_messages, channel, ids=message_ids
        )
        expected, found = set(message_ids), {}
        for message in messages:
            identity = getattr(message, "id", None)
            if message is None:
                continue
            if identity not in expected or identity in found:
                raise ReplicaTransportError(
                    "Telegram returned an unexpected backup document.",
                    "REPLICA_VERIFY_FAILED",
                )
            found[identity] = message
        return found

    async def _documents(
        self, channel: int, sizes: dict[int, int]
    ) -> tuple[dict[int, Any], dict[int, str]]:
        """Return the usable documents and the reason for each one that is not."""

        def sort_out(messages, wanted):
            for message_id in wanted:
                try:
                    message, document = self._document(
                        channel, message_id, messages.get(message_id)
                    )
                    if getattr(document, "size", None) != sizes[message_id]:
                        raise ReplicaTransportError(
                            "The document size differs from the catalog.",
                            "REPLICA_SIZE_MISMATCH",
                        )
                except ReplicaTransportError as error:
                    if error.code not in _DOCUMENT_REASONS:
                        raise
                    unusable[message_id] = _DOCUMENT_REASONS[error.code]
                else:
                    usable[message_id] = message, document

        usable: dict[int, Any] = {}
        unusable: dict[int, str] = {}
        sort_out(await self._read(channel, list(sizes)), sizes)
        if unusable:
            # Ask again before telling the owner that a file is lost.
            again, unusable = list(unusable), {}
            sort_out(await self._read(channel, again), again)
        return usable, unusable

    async def _sent(self, channel: int, result: Any, random_id: int) -> int:
        if isinstance(result, types.UpdateShortSentMessage):
            return _message(result.id)
        updates = (
            [result.update]
            if isinstance(result, types.UpdateShort)
            else getattr(result, "updates", ())
        )
        if any(isinstance(row, types.UpdateNewScheduledMessage) for row in updates):
            raise ReplicaTransportError(
                "Telegram scheduled the backup instead of confirming delivery.",
                "REPLICA_NOT_CONFIRMED",
                retryable=True,
            )
        identity = next(
            (
                row.id
                for row in updates
                if isinstance(row, types.UpdateMessageID) and row.random_id == random_id
            ),
            None,
        )
        if identity is None:
            identity = next(
                (
                    row.message.id
                    for row in updates
                    if isinstance(
                        row, (types.UpdateNewMessage, types.UpdateNewChannelMessage)
                    )
                    and getattr(row.message, "peer_id", None) is not None
                    and utils.get_peer_id(row.message.peer_id) == channel
                ),
                None,
            )
        if identity is None:
            raise ReplicaTransportError(
                "Telegram did not confirm a destination message. Resume the same "
                "operation; do not start a second copy.",
                "REPLICA_NOT_CONFIRMED",
                retryable=True,
            )
        return _message(identity)

    async def _send_copy(self, channel: int, document, random_id: int) -> int:
        peer = await self._peer(channel)
        result = await self._request(
            "messages.sendMedia",
            self._client,
            functions.messages.SendMediaRequest(
                peer=peer,
                media=types.InputMediaDocument(id=utils.get_input_document(document)),
                message="",
                random_id=random_id,
                silent=True,
            ),
        )
        return await self._sent(channel, result, random_id)

    async def copy_many(
        self,
        source_channel: int,
        destination_channel: int,
        requests: list[CopyRequest],
        outcome: CopyOutcome,
        *,
        stopped: Callable[[], bool] = lambda: False,
    ) -> None:
        """Copy one group and read the copies back.

        ``outcome`` is filled as replies arrive, so the caller can save every
        accepted send even if this raises or is cancelled.
        """
        self._ready()
        source_channel, destination_channel = (
            _channel(source_channel),
            _channel(destination_channel),
        )
        if source_channel == destination_channel:
            raise ReplicaTransportError(
                "Choose a backup channel different from the source channel.",
                "REPLICA_SAME_CHANNEL",
            )
        if not 1 <= len(requests) <= MAX_COPY_BATCH:
            raise ReplicaTransportError("Invalid copy group.", "REPLICA_INPUT")
        sizes = {}
        for request in requests:
            _random(request.random_id)
            sizes[_message(request.message_id)] = _integer(
                request.size, "document size", minimum=0, maximum=(1 << 63) - 1
            )
        async with self._lock, self._guard(90 + 15 * len(requests)):
            await self._inspect_channel(source_channel, writable=False)
            await self._inspect_channel(destination_channel, writable=True)
            documents, unavailable = await self._documents(source_channel, sizes)
            outcome.unavailable.update(unavailable)
            for request in requests:
                if request.message_id not in documents:
                    continue
                if stopped():
                    break
                await self._check_channel(destination_channel, writable=True)
                try:
                    outcome.sent[request.message_id] = await self._send_copy(
                        destination_channel,
                        documents[request.message_id][1],
                        request.random_id,
                    )
                except ReplicaTransportError as error:
                    if error.code != "REPLICA_IN_FLIGHT":
                        raise
                    outcome.in_flight.add(request.message_id)
            if outcome.sent:
                copies = await self._read(
                    destination_channel, list(outcome.sent.values())
                )
                for source, identity in list(outcome.sent.items()):
                    if identity not in copies:
                        raise ReplicaTransportError(
                            "Telegram accepted a copy but did not show it yet. "
                            "Backup will check the same message again.",
                            "REPLICA_NOT_CONFIRMED",
                            retryable=True,
                        )
                    if not self._is_copy(
                        destination_channel, identity, copies, documents[source][1]
                    ):
                        # Never remember a message that is not this document.
                        del outcome.sent[source]
                        raise ReplicaTransportError(
                            "Telegram's copied document did not match the source. "
                            "The replica has not been marked protected.",
                            "REPLICA_VERIFY_FAILED",
                        )
                    outcome.verified.add(source)
        if outcome.in_flight:
            raise _provider_error(RandomIdDuplicateError(request=None))

    def _is_copy(self, channel, identity, copies, document) -> bool:
        sent, copied = self._document(channel, identity, copies.get(identity))
        return (
            copied.size == document.size
            and copied.id == document.id
            and copied.access_hash == document.access_hash
            and getattr(sent, "fwd_from", None) is None
        )

    async def confirmed_copies(
        self,
        source_channel: int,
        destination_channel: int,
        copies: list[tuple[int, int, int]],
    ) -> set[int]:
        """Check sends whose verification was interrupted.

        Each row is (source message, sent message, size). Returns the source
        messages whose sent message really is their copy.
        """
        self._ready()
        if not 1 <= len(copies) <= MAX_READ_BATCH:
            raise ReplicaTransportError("Invalid verification batch.", "REPLICA_INPUT")
        async with self._lock, self._guard():
            await self._check_channel(source_channel, writable=False)
            await self._check_channel(destination_channel, writable=False)
            documents, _ = await self._documents(
                source_channel, {source: size for source, _, size in copies}
            )
            sent = await self._read(
                destination_channel, [identity for _, identity, _ in copies]
            )
            confirmed = set()
            for source, identity, _size in copies:
                with suppress(ReplicaTransportError):
                    if source in documents and self._is_copy(
                        destination_channel, identity, sent, documents[source][1]
                    ):
                        confirmed.add(source)
            return confirmed

    async def unusable_documents(
        self, channel: int, documents: list[tuple[int, int]]
    ) -> dict[int, str]:
        """Check up to 100 documents and return the reason for each lost one."""
        self._ready()
        channel = _channel(channel)
        if not 1 <= len(documents) <= MAX_READ_BATCH:
            raise ReplicaTransportError("Invalid verification batch.", "REPLICA_INPUT")
        sizes: dict[int, int] = {}
        for message_id, size in documents:
            _integer(size, "document size", minimum=0, maximum=(1 << 63) - 1)
            if sizes.setdefault(_message(message_id), size) != size:
                raise ReplicaTransportError(
                    "Conflicting sizes for a backup document.", "REPLICA_SIZE_MISMATCH"
                )
        async with self._lock, self._guard():
            await self._check_channel(channel, writable=False)
            unusable = (await self._documents(channel, sizes))[1]
        # A protected document cannot be copied, but it is still there to read.
        return {key: why for key, why in unusable.items() if why != "protected"}

    async def verify(self, channel: int, message_id: int, expected_size: int) -> None:
        """Verify an existing committed document without reading original bytes."""
        self._ready()
        channel, message_id = _channel(channel), _message(message_id)
        _integer(expected_size, "document size", minimum=0, maximum=(1 << 63) - 1)
        async with self._lock, self._guard():
            await self.inspect(channel, writable=False)
            _, document = await self._get(channel, message_id)
            if getattr(document, "size", None) != expected_size:
                raise ReplicaTransportError(
                    "The channel document does not match its catalog size. "
                    "Preserve the current catalog and choose another recovery point.",
                    "REPLICA_SIZE_MISMATCH",
                )

    @staticmethod
    def _capsule(
        document, filename: str = "tgdrive-backup.tgdb", *, older_names: bool = False
    ) -> int:
        size = getattr(document, "size", None)
        names = [
            row.file_name
            for row in getattr(document, "attributes", ())
            if isinstance(row, types.DocumentAttributeFilename)
        ]
        name = names[0] if len(names) == 1 else ""
        # 2.0 and 2.1 named each backup after its own ID.
        older = older_names and re.fullmatch(r"tgdrive-[A-Za-z0-9_-]+\.tgdb", name)
        if name != filename and not older:
            if name == "drive.json":
                raise ReplicaTransportError(
                    "The pinned drive.json is only a file list from an older TGDrive. "
                    "Preserve the channel and open a .tgdb backup in Backups with "
                    "its original recovery key. This channel must not initialize a "
                    "new drive.",
                    "LEGACY_BACKUP_REQUIRES_UPGRADE",
                )
            raise ReplicaTransportError(
                "The selected message has a different document type. Choose a "
                "confirmed TGDrive recovery checkpoint.",
                "REPLICA_DOCUMENT_TYPE",
            )
        if type(size) is not int or not 0 < size <= MAX_CAPSULE_BYTES:
            raise ReplicaTransportError(
                "The selected recovery archive exceeds the bounded transport "
                "size. Choose a supported confirmed checkpoint.",
                "REPLICA_ARCHIVE_INVALID",
            )
        return size

    async def _read_to(
        self, document, target, size: int, *, outstanding_bytes=0
    ) -> str:
        client = self._ready()
        digest = hashlib.sha256()
        count = 0
        iterator = client.iter_download(
            document, request_size=_BLOCK, chunk_size=_BLOCK, file_size=size
        )
        try:
            async for block in iterator:
                if not isinstance(block, (bytes, bytearray, memoryview)):
                    raise ReplicaTransportError(
                        "Telegram returned an invalid recovery archive block.",
                        "REPLICA_VERIFY_FAILED",
                    )
                count += len(block)
                if count > size or count > MAX_CAPSULE_BYTES:
                    raise ReplicaTransportError(
                        "The recovery archive exceeded its declared size.",
                        "REPLICA_VERIFY_FAILED",
                    )
                if self._bandwidth is not None:
                    await self._bandwidth.download.acquire(len(block))
                digest.update(block)
                if target is not None:

                    def write_block(block=block):
                        directory = Path(target.name).parent
                        try:
                            require_headroom(
                                measure_capacity(
                                    directory,
                                    probe_directory=probe_for_directory(
                                        self._settings, directory
                                    ),
                                ),
                                len(block),
                                reserve_bytes=self._settings.min_free_bytes,
                                outstanding_bytes=outstanding_bytes,
                            )
                        except OSError:
                            raise ReplicaTransportError(
                                "Recovery download capacity is unavailable or full. "
                                "Check the backing-capacity probe and free space.",
                                "REPLICA_LOCAL_SPACE",
                            ) from None
                        if target.write(block) != len(block):
                            raise OSError("Incomplete recovery archive write")

                    await _worker(write_block)
        finally:
            close: Callable[[], Awaitable[None]] | None = getattr(
                iterator, "aclose", None
            )
            if callable(close):
                await close()
        if count != size:
            raise ReplicaTransportError(
                "Telegram returned an incomplete recovery archive. Retry the "
                "same operation.",
                "REPLICA_VERIFY_FAILED",
                retryable=True,
            )
        return digest.hexdigest()

    async def _verify_capsule(self, channel, message_id, size, digest, filename):
        _, document = await self._get(channel, message_id)
        if (
            self._capsule(document, filename) != size
            or await self._read_to(document, None, size) != digest
        ):
            raise ReplicaTransportError(
                "The remote recovery archive checksum did not match. "
                "The previous confirmed recovery point has been preserved.",
                "REPLICA_VERIFY_FAILED",
            )

    async def verify_capsule(
        self, channel: int, message_id: int, size: int, digest: str
    ) -> None:
        """Recheck the acknowledged encrypted file without staging another copy."""
        self._ready()
        channel, message_id = _channel(channel), _message(message_id)
        async with self._lock, self._guard(_transfer_seconds(size)):
            await self.inspect(channel, writable=False)
            await self._verify_capsule(channel, message_id, size, digest, BACKUP_NAME)

    @staticmethod
    def _pin_request(peer, message_id: int):
        return functions.messages.UpdatePinnedMessageRequest(
            peer=peer, id=message_id, silent=True
        )

    async def pin(self, channel: int, message_id: int) -> None:
        """Pin a file again that ``verify_capsule`` has checked."""
        client = self._ready()
        channel, message_id = _channel(channel), _message(message_id)
        async with self._lock, self._guard():
            await self.inspect(channel)
            peer = await self._peer(channel)
            await self._request(
                "messages.updatePinnedMessage",
                client,
                self._pin_request(peer, message_id),
            )

    async def _publish(
        self,
        channel: int,
        path: Path,
        *,
        random_id: int,
        caption: str,
        pin: bool,
        filename: str,
        expected_size: int,
        expected_sha256: str,
        can_pin: Callable[[], Awaitable[bool]] | None,
    ) -> int | None:
        client = self._ready()
        channel, random_id, path = _channel(channel), _random(random_id), Path(path)
        if not isinstance(caption, str) or len(caption) > 1024:
            raise ReplicaTransportError("Invalid checkpoint caption.", "REPLICA_INPUT")
        async with self._lock, self._guard(_transfer_seconds(expected_size)):
            await self.inspect(channel)
            size = path.stat().st_size
            if not 0 < size <= MAX_CAPSULE_BYTES:
                raise ReplicaTransportError(
                    "The recovery file exceeds Telegram's 2000 MiB document limit.",
                    "REPLICA_ARCHIVE_TOO_LARGE",
                )
            with ExitStack() as opened:
                # Own a late open even if cancellation discards its returned handle.
                source = await _worker(lambda: opened.enter_context(path.open("rb")))
                digest = await _worker(file_sha256, source)
                if size != expected_size or digest != expected_sha256:
                    raise ReplicaTransportError(
                        "The staged recovery archive changed before publication.",
                        "REPLICA_VERIFY_FAILED",
                    )
                source.seek(0)
                uploaded = await self._request(
                    "upload_recovery_bundle",
                    client.upload_file,
                    BudgetedReader(source, self._bandwidth.upload)
                    if self._bandwidth is not None
                    else source,
                    file_name=filename,
                    file_size=size,
                    part_size_kb=512,
                )
            peer = await self._peer(channel)
            result = await self._request(
                "messages.sendMedia",
                self._client,
                functions.messages.SendMediaRequest(
                    peer=peer,
                    media=types.InputMediaUploadedDocument(
                        file=uploaded,
                        mime_type="application/octet-stream",
                        attributes=[types.DocumentAttributeFilename(filename)],
                        force_file=True,
                    ),
                    message=caption,
                    random_id=random_id,
                    silent=True,
                ),
            )
            identity = await self._sent(channel, result, random_id)
            await self._verify_capsule(
                channel, identity, expected_size, expected_sha256, filename
            )
            if pin:

                async def pin_checkpoint():
                    if can_pin is not None and not await can_pin():
                        return False
                    await client(self._pin_request(peer, identity))
                    return True

                if not await self._request(
                    "messages.updatePinnedMessage", pin_checkpoint
                ):
                    return None
            return identity

    async def _download(
        self,
        channel: int,
        message_id: int | None,
        destination: Path,
        *,
        filename: str,
        outstanding_bytes=0,
    ) -> int:
        self._ready()
        channel, destination = _channel(channel), Path(destination)
        if message_id is not None:
            message_id = _message(message_id)
        async with self._lock:
            async with self._guard():
                if message_id is None:
                    message_id = await self._pinned_message(channel)
                    if message_id is None:
                        raise ReplicaTransportError(
                            "No recovery checkpoint is pinned. Enter a confirmed "
                            "TGDrive replica checkpoint message ID.",
                            "REPLICA_CHECKPOINT_MISSING",
                        )
                else:
                    await self.inspect(channel, writable=False)
                _, document = await self._get(channel, message_id)
                size = self._capsule(document, filename, older_names=True)
            if destination.exists():
                raise ReplicaTransportError(
                    "The recovery destination file already exists. Preserve it "
                    "and choose a new temporary destination.",
                    "REPLICA_LOCAL_EXISTS",
                )
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = destination.with_name(
                destination.name + "." + secrets.token_hex(8)
            )
            try:
                with temporary.open("xb", buffering=0) as target:
                    temporary.chmod(0o600)
                    async with self._guard(_transfer_seconds(size)):
                        await self._read_to(
                            document, target, size, outstanding_bytes=outstanding_bytes
                        )
                    target.flush()
                    os.fsync(target.fileno())
                # Link creates the final name exclusively; a concurrent file is
                # preserved instead of overwritten by a recovery download.
                os.link(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
            return message_id

    async def download(
        self,
        channel: int,
        message_id: int | None,
        destination: Path,
        *,
        outstanding_bytes=0,
    ) -> int:
        """Download a confirmed replica capsule by ID or latest pinned message."""
        return await self._download(
            channel,
            message_id,
            destination,
            filename=BACKUP_NAME,
            outstanding_bytes=outstanding_bytes,
        )

    async def publish(
        self,
        channel: int,
        path: Path,
        *,
        random_id: int,
        caption: str,
        pin: bool,
        expected_size: int,
        expected_sha256: str,
        can_pin: Callable[[], Awaitable[bool]] | None = None,
    ) -> int | None:
        return await self._publish(
            channel,
            path,
            random_id=random_id,
            caption=caption,
            pin=pin,
            filename=BACKUP_NAME,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            can_pin=can_pin,
        )

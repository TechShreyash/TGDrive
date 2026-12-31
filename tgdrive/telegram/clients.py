"""Telethon client adapters with bounded uploads, reads, and account requests."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import io
import logging
import math
import mimetypes
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, TypedDict, cast, overload
from weakref import WeakKeyDictionary

from telethon import events, functions, types, utils
from telethon.errors import (
    FileIdInvalidError,
    FilePart0MissingError,
    FilePartMissingError,
    FilePartsInvalidError,
    FileReferenceExpiredError,
    FileReferenceInvalidError,
    FilerefUpgradeNeededError,
    FloodPremiumWaitError,
    FloodWaitError,
    MediaEmptyError,
    MediaInvalidError,
    RandomIdDuplicateError,
    RPCError,
)
from telethon.extensions import html
from telethon.sessions import StringSession

from tgdrive.core import encryption, sizing
from tgdrive.core.concurrency import await_owned, journalled
from tgdrive.core.config import Settings
from tgdrive.media.block_cache import BlockCache, client_block_cache
from tgdrive.media.media_scheduler import (
    MediaPriorityScope,
    MediaScheduler,
    ReassignMediaRead,
    effective_priority,
    media_priority,
    read_alternative,
)
from tgdrive.media.port import MediaErrorInfo, data_center_of
from tgdrive.settings.managed_settings import connection_key
from tgdrive.telegram.client_identity import IdentityCache, account_identity
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.connection_errors import (
    TelegramConnectionError,
    connection_problem,
)
from tgdrive.telegram.media_types import (
    _DOWNLOAD_BLOCK,
    BotModeProtocol,
    MediaDescription,
    MediaDescriptor,
    ProgressCallback,
    TelegramMediaSelection,
    TelegramMessage,
    _block_identity,
    _document_info,
    _media_options,
    _photo_size,
    _variant_id,
)
from tgdrive.telegram.telethon_client import (
    MediaTelegramClient,
    SessionFile,
    request_retries,
)
from tgdrive.transfers.bandwidth import (
    payload_timeout,
    provider_seconds,
    provider_timeout,
)
from tgdrive.transfers.file_window import FileWindow, RepeatedFile

log = logging.getLogger(__name__)

_DOWNLOAD_REQUEST = 512 * 1024
_DOWNLOAD_PREFETCH = 4
# One part never waits longer than this, even while others of its account arrive.
_DOWNLOAD_PART_SECONDS = 60.0
# The speed of a connection is judged after this many parts, or this much time.
PACE_PARTS, PACE_SECONDS = 16, 3.0
STARTUP_TIMEOUT_SECONDS = 45.0
DISCONNECT_TIMEOUT_SECONDS = 10.0
# A part may wait this long with no part of the same file being confirmed.
PART_STALL_SECONDS = 120.0
# Attempts for one part after a Telegram server error / a lost connection.
PART_SERVER_ATTEMPTS, PART_NETWORK_ATTEMPTS = 5, 3
# Confirmed parts before a document may keep one more part in flight.
WINDOW_GROWTH_PARTS = 8
SEND_TIMEOUT_SECONDS = 60.0
# Copying a stored file needs no assembly, and its callers allow 45 seconds.
COPY_TIMEOUT_SECONDS = 12.0
SEND_ATTEMPTS = 3
READ_TIMEOUT_SECONDS = 60.0
# Uploaded files whose message is not sent yet, per account.
UNSENT_FILES = 64
HELD_BOT_MESSAGES = 5_000

_MISSING_FILE_ERRORS = (
    FileIdInvalidError,
    FilePart0MissingError,
    FilePartMissingError,
    FilePartsInvalidError,
)

# Staged reads must not queue behind database calls in Python's default pool.
_staged_reads = ThreadPoolExecutor(
    sizing.current().disk_threads, thread_name_prefix="tgdrive-upload-read"
)


async def _worker[**P, T](
    callback: Callable[P, T], *args: P.args, **kwargs: P.kwargs
) -> T:
    """Run a staged-file read, draining through cancellation."""
    call = partial(callback, *args, **kwargs)
    return await await_owned(
        asyncio.get_running_loop().run_in_executor(_staged_reads, call)
    )


__all__ = [
    "_DOWNLOAD_BLOCK",
    "BotModeProtocol",
    "Client",
    "MediaDescription",
    "MediaDescriptor",
    "ProgressCallback",
    "TelegramMediaSelection",
    "TelegramMessage",
    "_block_identity",
    "_document_info",
    "_media_options",
    "_photo_size",
    "_variant_id",
    "build_bot_mode_client",
    "build_client_pool",
    "classify_telethon_error",
    "client_entries",
]

_BlockCache = BlockCache
_client_block_cache = client_block_cache


def classify_telethon_error(error: BaseException) -> MediaErrorInfo | None:
    """Translate Telethon errors into transport-neutral MediaErrorInfo."""
    if isinstance(error, (FloodWaitError, FloodPremiumWaitError)):
        return MediaErrorInfo("flood_wait", seconds=max(1, int(error.seconds)))
    if isinstance(error, RPCError):
        return MediaErrorInfo("rpc")
    return None


class _NamedFile(Protocol):
    @property
    def name(self) -> str | Path: ...


class _UploadSource(Protocol):
    def read(self, size: int, /) -> bytes: ...

    def verify(self, expected_sha256: str | None, /) -> None: ...


class _CaptionOptions(TypedDict, total=False):
    caption: str


@dataclass(slots=True)
class _Line:
    """What the last parts told about one connection."""

    arrived_at: float = -math.inf
    parts: int = 0
    seconds: float = 0.0


@dataclass(slots=True)
class _UnsentFile:
    """File parts Telegram confirmed, kept until their message is sent."""

    source: tuple[object, ...]
    media: types.InputMediaUploadedDocument
    cover: bytes | None


class Client:
    """Adapt one Telegram account to the pool's transfer and media operations."""

    _download_block_cache: _BlockCache
    # For each data center: when a part last arrived, and the seconds that one takes.
    # One far away needs longer for every account.
    download_part_samples: Mapping[int | None, tuple[float, float]] = MappingProxyType(
        {}
    )
    # Bot messages are held while this account or its access has to be verified.
    _bot_ready = True
    _bot_accepts = False
    _bot_handler: Callable[[Any], Awaitable[None]] | None = None
    _download_timeout_floor = 5.0
    _download_reassignment_interval = 0.25
    _download_part_timeout = 0.0
    _download_part_arrived_at = -math.inf

    def __init__(
        self,
        *,
        name: str,
        settings: Settings,
        bot_token: str | None = None,
        session_string: str | None = None,
        updates: bool = False,
    ) -> None:
        from tgdrive.media.generated_thumbnails import preview_cache_dir

        self._thumbnail_directory = preview_cache_dir(settings.resolved_cache_dir)
        self._token = bot_token
        self._upload_pipeline = getattr(settings, "telegram_upload_pipeline", 4)
        self._media_scheduler = MediaScheduler(
            limit=getattr(settings, "telegram_request_limit", 8),
            rate=getattr(settings, "telegram_parts_per_second", 48),
        )
        self._premium = bool(session_string)
        self.display_name: str | None = None
        self.username: str | None = None
        self._identity_cache = IdentityCache(settings.resolved_data_dir)
        self._identity_task: asyncio.Task | None = None
        self._connection_task: asyncio.Task | None = None
        self.connection_error: TelegramConnectionError | None = None
        self._bot_ready = not updates
        self._held_messages: deque[Any] = deque(maxlen=HELD_BOT_MESSAGES)
        self._held_tasks: set[asyncio.Task] = set()
        self._authenticated_id: int | None = None
        self._identity_pool: ClientPool | None = None
        self._identity_next_refresh = 0.0
        self.identity_retry_at: float | None = None
        if bot_token:
            identity = bot_token.split(":", 1)[0]
            prefix = "bot-mode" if updates else "storage-bot"
            self.name = f"{prefix}-{identity}"
        elif session_string:
            identity = hashlib.sha256(session_string.encode()).hexdigest()[:24]
            self.name = f"premium-session-{identity}"
        else:
            self.name = name
        directory = settings.resolved_data_dir / "sessions"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        session = (
            StringSession(session_string)
            if session_string
            else SessionFile(str(directory / self.name))
        )
        self.native = MediaTelegramClient(
            session,
            settings.api_id,
            settings.api_hash.get_secret_value(),
            receive_updates=updates,
            flood_sleep_threshold=0,
            request_retries=2,
            # Keep the error type: retry and failover rules depend on it.
            raise_last_call_error=True,
            connection_retries=3,
            timeout=20,
            auto_reconnect=True,
            # The session file remembers the last message seen, so the bot also
            # receives what was sent while TGDrive was not running.
            catch_up=updates,
        )
        self.native.parse_mode = ""

    @property
    def is_connected(self) -> bool:
        return self.connection_error is None and self.native.is_connected()

    async def start(self) -> None:
        if self._connection_task is not None and not self._connection_task.done():
            return
        try:
            async with asyncio.timeout(STARTUP_TIMEOUT_SECONDS):
                await self.native.connect()
                if not await self.native.is_user_authorized():
                    if not self._token:
                        raise TelegramConnectionError(
                            "This Premium session is no longer authorized. Open "
                            "Connections and sign in to the same account again, then "
                            "retry.",
                            "TELEGRAM_CREDENTIALS_REVOKED",
                            client_name=self.name,
                        )
                    await self.native.sign_in(bot_token=self._token)
                me = await self._check_account()
                self._authenticated_id = me.id
                session_name = getattr(self.native.session, "filename", None)
                if session_name:
                    await asyncio.to_thread(Path(session_name).chmod, 0o600)
                if isinstance(self.native, MediaTelegramClient):
                    await self._refresh_main_endpoint()
                deadline = None
                if self._identity_pool is not None:
                    deadline = await self._saved_identity_deadline()
                    if deadline > time.time():
                        await self._identity_pool.defer_client(self.name, deadline)
                self._start_identity_refresh(seed=me, deadline=deadline)
                self.connection_error = None
                self._connection_task = asyncio.create_task(
                    self._watch_connection(), name=f"telegram-repair-{self.name}"
                )
        except BaseException:
            with suppress(TimeoutError, Exception):
                async with asyncio.timeout(DISCONNECT_TIMEOUT_SECONDS):
                    await cast(Awaitable[None], self.native.disconnect())
            raise

    async def _check_account(self) -> types.User:
        # Telethon only returns InputPeerUser when input_peer=True.
        me = cast(types.User | None, await self.native.get_me())
        if me is None:
            raise TelegramConnectionError(
                "Telegram no longer confirms this account. Open Connections "
                "and verify its credentials; saved progress is preserved.",
                "TELEGRAM_CREDENTIALS_REVOKED",
                client_name=self.name,
            )
        if self._authenticated_id is not None and me.id != self._authenticated_id:
            raise TelegramConnectionError(
                "Telegram account identity mismatch. Open Connections "
                "and verify the original account.",
                "TELEGRAM_CREDENTIALS_REVOKED",
                client_name=self.name,
            )
        if self._token:
            expected_id = int(self._token.split(":", 1)[0])
            if not me.bot or me.id != expected_id:
                raise TelegramConnectionError(
                    "Telegram bot session identity mismatch. Open Connections "
                    "and verify its credentials.",
                    "TELEGRAM_CREDENTIALS_REVOKED",
                    client_name=self.name,
                )
        elif self._premium:
            if me.bot or not me.premium:
                raise RuntimeError(
                    "Configured Premium session is not a Premium user account"
                )
            self.name = f"premium-user-{me.id}"
        return me

    def _repair_failure(self, error: Exception) -> bool:
        problem = connection_problem(
            error, "bot" if self._token else "user", client_name=self.name
        )
        transient = (
            isinstance(error, (OSError, TimeoutError))
            or (isinstance(error, RPCError) and (error.code or 0) >= 500)
            or isinstance(error, (FloodWaitError, FloodPremiumWaitError))
        )
        self.connection_error = problem or TelegramConnectionError(
            "Telegram transport is unavailable; reconnecting automatically. "
            "Saved files and upload progress are preserved."
            if transient
            else "Telegram connection requires owner verification. Open Connections "
            "and refresh; saved files and upload progress are preserved.",
            "TELEGRAM_RECONNECTING" if transient else "TELEGRAM_CONNECTION_UNAVAILABLE",
            client_name=self.name,
        )
        return problem is None and transient

    @journalled
    async def _disconnect_transport(self) -> None:
        # Native disconnect shields its cleanup; cancellation must join it.
        await cast(Awaitable[None], self.native.disconnect())

    async def _wait_reconnect(self, delay: float) -> None:
        await asyncio.sleep(delay)

    async def _watch_connection(self) -> None:
        while True:
            # This future completes only after native automatic retries finish.
            try:
                await self.native.disconnected
            except Exception as error:
                if not self._repair_failure(error):
                    return
            self.connection_error = TelegramConnectionError(
                "Telegram transport is unavailable; reconnecting automatically. "
                "Saved files and upload progress are preserved.",
                "TELEGRAM_RECONNECTING",
                client_name=self.name,
            )
            self._bot_ready = False
            delay = 5.0
            while True:
                wait = delay
                if self._identity_pool is not None:
                    deadline = await self._identity_pool.account_retry_at(self.name)
                    wait = max(wait, deadline - time.time())
                await self._wait_reconnect(wait)
                try:
                    # Retire update tasks/exported senders from the dead connection.
                    await self._disconnect_transport()
                    async with asyncio.timeout(45):
                        await self.native.connect()
                        await self._check_account()
                except Exception as error:
                    retry = self._repair_failure(error)
                    if not retry:
                        # Never leave an unverified transport available to callers.
                        with suppress(Exception):
                            await self._disconnect_transport()
                        log.warning(
                            "Telegram repair stopped for %s (%s)",
                            self.name,
                            type(error).__name__,
                        )
                        return
                    log.warning(
                        "Telegram transport repair failed for %s (%s)",
                        self.name,
                        type(error).__name__,
                    )
                    delay = min(delay * 2, 30)
                    if isinstance(error, (FloodWaitError, FloodPremiumWaitError)):
                        delay = max(delay, error.seconds + 0.25)
                        if self._identity_pool is not None:
                            await self._identity_pool.defer_client(
                                self.name, time.time() + delay
                            )
                else:
                    self.connection_error = None
                    if self._bot_accepts:
                        self.accept_messages()
                    if self._identity_pool is not None:
                        await self._identity_pool._notify_leases()
                    log.info("Telegram transport restored for %s", self.name)
                    break

    async def _refresh_main_endpoint(self) -> None:
        """Refresh a stale same-DC address only during startup, with rollback.

        Never choose media-only endpoints for the main RPC connection. Telethon
        continues to own exported senders and migration for file downloads.
        """
        session = self.native.session
        if session is None or not all(
            hasattr(session, name) for name in ("dc_id", "server_address", "port")
        ):
            return
        previous = (session.dc_id, session.server_address, session.port)
        try:
            async with asyncio.timeout(8):
                config = await self.native(functions.help.GetConfigRequest())
            options = [
                option
                for option in config.dc_options
                if option.id == previous[0]
                and not option.media_only
                and not option.cdn
                and bool(option.ipv6) == (":" in previous[1])
                and not getattr(option, "tcpo_only", False)
            ]
        except OSError, RPCError, TimeoutError:
            return  # A failed optional refresh cannot prevent startup.
        if not options:
            return
        selected = options[0]
        replacement = (previous[0], selected.ip_address, selected.port)
        if replacement == previous:
            return
        await cast(Awaitable[None], self.native.disconnect())
        try:
            session.set_dc(*replacement)
            session.save()
            async with asyncio.timeout(15):
                await self.native.connect()
                if not await self.native.is_user_authorized():
                    raise RuntimeError("Refreshed Telegram endpoint lost authorization")
        except BaseException as error:
            try:
                await cast(Awaitable[None], self.native.disconnect())
                session.set_dc(*previous)
                session.save()
                # Bound the rollback like the attempt: an unreachable previous
                # address must not hang startup or hide the original error.
                async with asyncio.timeout(15):
                    await self.native.connect()
            except Exception:
                log.warning("Telegram endpoint rollback could not reconnect")
            if isinstance(error, asyncio.CancelledError):
                raise
            log.warning("Telegram endpoint refresh failed; restored previous address")

    def configure_transport(
        self, *, upload_pipeline: int, request_limit: int, parts_per_second: float
    ) -> None:
        if type(upload_pipeline) is not int or upload_pipeline < 1:
            raise ValueError("Upload pipeline must be at least 1")
        self._media_scheduler.configure(limit=request_limit, rate=parts_per_second)
        self._upload_pipeline = upload_pipeline

    @property
    def identity_refreshing(self) -> bool:
        return self._identity_task is not None and not self._identity_task.done()

    def bind_identity_pool(self, pool: ClientPool) -> None:
        self._identity_pool = pool

    def bind_bandwidth(self, bandwidth) -> None:
        self._bandwidth = bandwidth

    async def _admit_payload(self, count: int, *, upload: bool = False) -> None:
        bandwidth = getattr(self, "_bandwidth", None)
        if bandwidth is not None:
            budget = bandwidth.upload if upload else bandwidth.download
            await budget.acquire(count)

    def refresh_identity(self) -> None:
        if self.identity_refreshing or time.monotonic() < self._identity_next_refresh:
            return
        self._identity_next_refresh = time.monotonic() + 5
        self._start_identity_refresh()

    def _start_identity_refresh(
        self, *, seed: types.User | None = None, deadline: float | None = None
    ) -> None:
        if not self.identity_refreshing:
            self._identity_task = asyncio.create_task(
                self._refresh_identity(seed, deadline)
            )

    async def _saved_identity_deadline(self) -> float:
        try:
            return await asyncio.to_thread(self._identity_cache.retry_at, self.name)
        except Exception:
            return 0.0

    async def _refresh_identity(
        self, seed: types.User | None, deadline: float | None
    ) -> None:
        delay = 5.0
        if deadline is None:
            deadline = await self._saved_identity_deadline()
            if deadline > time.time() and self._identity_pool is not None:
                await self._identity_pool.defer_client(self.name, deadline)
        if seed is not None:
            try:
                saved = await asyncio.to_thread(self._identity_cache.read, self.name)
                if saved and any(saved.values()):
                    self.display_name, self.username = (
                        saved["display_name"],
                        saved["username"],
                    )
                    if deadline <= time.time():
                        return
            except Exception:
                saved = None  # The optional cache cannot prevent client startup.
        if deadline > time.time():
            self.identity_retry_at = deadline
            await self._wait_identity_retry(deadline - time.time())
            seed = None
        while True:
            self.identity_retry_at = None
            try:
                if seed is None:
                    if self._identity_pool is None:
                        async with asyncio.timeout(8):
                            account = cast(
                                types.User | None, await self.native.get_me()
                            )
                    else:
                        async with (
                            self._identity_pool.lease(
                                client_name=self.name, premium=self._premium
                            ),
                            asyncio.timeout(8),
                        ):
                            account = cast(
                                types.User | None, await self.native.get_me()
                            )
                else:
                    account = seed
                expected_id = int(self.name.rsplit("-", 1)[1])
                if (
                    account is None
                    or account.id != expected_id
                    or bool(account.bot) != bool(self._token)
                ):
                    raise ValueError("Telegram identity does not match this client")
                identity = account_identity(account)
                if not any(identity.values()):
                    raise ValueError("Telegram name is unavailable")
                self.display_name, self.username = (
                    identity["display_name"],
                    identity["username"],
                )
                # A failed optional cache write retries without repeating Telegram RPCs.
                seed = account
                await asyncio.to_thread(self._identity_cache.write, self.name, identity)
                return
            except asyncio.CancelledError:
                raise
            except FloodWaitError as error:
                wait = max(delay, float(error.seconds) + 0.25)
                deadline = time.time() + wait
                with suppress(Exception):
                    await asyncio.to_thread(
                        self._identity_cache.defer, self.name, deadline
                    )
                if self._identity_pool is not None:
                    await self._identity_pool.defer_client(self.name, deadline)
                seed = None
            except Exception:
                wait = delay
                if seed is not None and not (self.display_name or self.username):
                    seed = None
            self.identity_retry_at = time.time() + wait
            await self._wait_identity_retry(wait)
            delay = min(delay * 2, 300)

    async def _wait_identity_retry(self, delay: float) -> None:
        await asyncio.sleep(delay)

    async def stop(self) -> None:
        if self._connection_task is not None:
            self._connection_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._connection_task
            self._connection_task = None
        if self._identity_task is not None:
            self._identity_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._identity_task
            self._identity_task = None
        self.identity_retry_at = None
        self._bot_ready = self._bot_handler is None
        self._bot_accepts = False
        for task in tuple(self._held_tasks):
            task.cancel()
        await asyncio.gather(*self._held_tasks, return_exceptions=True)
        await self._disconnect_transport()

    async def renew_token(self, token: str) -> None:
        """Adopt a new token for this same bot, reconnecting only if it must."""
        self._token = token
        if self._connection_task is None:
            return  # The next start signs in with it.
        if self.is_connected:
            with suppress(Exception):
                async with asyncio.timeout(20):
                    await self._check_account()
                    return
        await self.stop()
        await self.start()

    async def _defer_read(self, error: FloodWaitError | FloodPremiumWaitError) -> None:
        deadline = time.time() + max(1, error.seconds) + 0.25
        pool = getattr(self, "_identity_pool", None)
        if pool is not None:
            await pool.defer_client(self.name, deadline)
        cache = getattr(self, "_identity_cache", None)
        if cache is not None:
            with suppress(Exception):
                await asyncio.to_thread(cache.defer, self.name, deadline)

    async def set_commands(self, commands: Sequence[tuple[str, str]]) -> None:
        """Fill Telegram's own command menu for private chats with this bot."""
        await self.native(
            functions.bots.SetBotCommandsRequest(
                scope=types.BotCommandScopeUsers(),
                lang_code="",
                commands=[types.BotCommand(name, text) for name, text in commands],
            )
        )

    async def send_chat(
        self,
        chat_id: int,
        text: str,
        *,
        random_id: int,
        buttons: Any = None,
        silent: bool = False,
    ) -> int:
        """Send a message and return its ID.

        The same ``random_id`` again returns that one message, also after its
        first reply was lost.
        """
        plain, entities = html.parse(text)
        result: Any = await self.native(
            functions.messages.SendMessageRequest(
                peer=await self.native.get_input_entity(chat_id),
                message=plain,
                entities=entities,
                reply_markup=self.native.build_reply_markup(buttons),
                silent=silent,
                no_webpage=True,
                random_id=random_id,
            )
        )
        if isinstance(result, types.UpdateShortSentMessage):
            return result.id
        for update in result.updates:
            if (
                isinstance(update, types.UpdateMessageID)
                and update.random_id == random_id
            ):
                return update.id
        raise RuntimeError("Telegram did not return the message it sent")

    async def edit_chat(
        self, chat_id: int, message_id: int, text: str, *, buttons: Any = None
    ) -> None:
        await self.native.edit_message(
            chat_id,
            message_id,
            text,
            buttons=buttons,
            parse_mode="html",
            link_preview=False,
        )

    @overload
    async def get_messages(
        self, channel: int, *, message_ids: int
    ) -> TelegramMessage | None: ...

    @overload
    async def get_messages(
        self, channel: int, *, message_ids: Sequence[int]
    ) -> list[TelegramMessage | None]: ...

    async def get_messages(
        self, channel: int, *, message_ids: int | Sequence[int]
    ) -> TelegramMessage | list[TelegramMessage | None] | None:
        scheduler = getattr(self, "_media_scheduler", None)
        try:
            async with scheduler.request() if scheduler is not None else nullcontext():
                # Coalesced media lookups run under a shared priority scope.
                # Upload verification and checkpoint reads use the ordinary RPC.
                if isinstance(message_ids, int) and isinstance(
                    media_priority.get(), MediaPriorityScope
                ):
                    async with asyncio.timeout(8):
                        result = await self._look_up(channel, message_ids)
                else:
                    async with asyncio.timeout(READ_TIMEOUT_SECONDS):
                        result = await self.native.get_messages(
                            channel, ids=message_ids
                        )
        except (FloodWaitError, FloodPremiumWaitError) as error:
            if scheduler is not None:
                await scheduler.flood(max(1, error.seconds) + 0.25)
            await self._defer_read(error)
            raise
        if isinstance(result, list):
            return [TelegramMessage(self, item) if item else None for item in result]
        return TelegramMessage(self, result) if result else None

    async def _sent(
        self,
        channel: int,
        result: Any,
        *,
        on_confirmed=None,
        size: int | None = None,
        document_id: int | None = None,
    ) -> TelegramMessage:
        if any(
            isinstance(item, types.UpdateNewScheduledMessage)
            or getattr(
                getattr(item, "message", None), "video_processing_pending", False
            )
            for item in result.updates
        ):
            raise RuntimeError(
                "Telegram is processing scheduled media; no delivered storage "
                "message has been confirmed. Preserve the source for recovery."
            )
        message_id = next(
            (
                item.id
                for item in result.updates
                if isinstance(item, types.UpdateMessageID)
            ),
            None,
        )
        if message_id is None:
            message_id = next(
                (
                    item.message.id
                    for item in result.updates
                    if hasattr(item, "message")
                ),
                None,
            )
        if message_id is None:
            raise RuntimeError(
                "Telegram has not confirmed the storage message; "
                "retry the same operation"
            )
        if on_confirmed is not None:
            await on_confirmed(message_id)
        delivered = self._delivered(channel, result, message_id, size, document_id)
        if delivered is not None:
            return delivered
        message = await self.get_messages(channel, message_ids=message_id)
        if message is None:
            raise RuntimeError(
                "Telegram confirmed a message that cannot yet be fetched"
            )
        return message

    def _delivered(
        self,
        channel: int,
        result: Any,
        message_id: int,
        size: int | None,
        document_id: int | None,
    ) -> TelegramMessage | None:
        """The stored message from Telegram's reply, if it is the file just sent."""
        if size is None and document_id is None:
            return None
        for update in result.updates:
            message = getattr(update, "message", None)
            if (
                not isinstance(message, types.Message)
                or message.id != message_id
                or utils.get_peer_id(message.peer_id) != channel
            ):
                continue
            native = cast(Any, message)
            document = native.document
            if (
                isinstance(document, types.Document)
                and size in (None, document.size)
                and document_id in (None, document.id)
            ):
                entities = {
                    utils.get_peer_id(entity): entity
                    for entity in (*result.users, *result.chats)
                }
                native._finish_init(self.native, entities, None)
                return TelegramMessage(self, native)
        return None

    supports_generated_thumbnails = True

    def bind_send_gate(
        self,
        gate: Callable[[int], Awaitable[None]],
        defer_channel: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._send_gate = gate
        self._defer_channel = defer_channel

    async def _publish(
        self,
        channel: int,
        request: Any,
        *,
        before_dispatch: Callable[[], Awaitable[None]] | None = None,
        seconds: float = SEND_TIMEOUT_SECONDS,
    ) -> Any:
        gate = getattr(self, "_send_gate", None)
        if gate is not None:
            await gate(channel)
        if before_dispatch is not None:
            await before_dispatch()
        for attempt in range(1, SEND_ATTEMPTS + 1):
            try:
                async with provider_timeout(seconds):
                    return await self.native(request)
            except FloodWaitError as exc:
                # Save*Part FloodWait happens before this boundary and is
                # account-scoped. SendMedia may be channel-scoped: every writer
                # observes this cooldown.
                setattr(exc, "tgdrive_channel_flood", True)  # noqa: B010 - third-party error metadata.
                defer = getattr(self, "_defer_channel", None)
                if defer is not None:
                    await defer(time.time() + exc.seconds + 0.25)
                raise
            except TimeoutError, RandomIdDuplicateError:
                if attempt == SEND_ATTEMPTS:
                    raise
                # The reply was lost or the first request is still being handled.
                # The same random_id makes Telegram return that one message.
                if gate is not None:
                    await gate(channel)
        raise AssertionError("unreachable")

    async def send_staged(
        self,
        channel: int,
        path: Path,
        *,
        file_name: str,
        random_id: int,
        progress: ProgressCallback | None = None,
        caption: str = "",
        offset: int = 0,
        size: int | None = None,
        expected_sha256: str | None = None,
        before_dispatch: Callable[[], Awaitable[None]] | None = None,
        preview_name: str | None = None,
        thumbnail: bytes | None = None,
        generate_thumbnail: bool = True,
        nonce: str | None = None,
    ) -> TelegramMessage:
        length = (
            (await asyncio.to_thread(path.stat)).st_size - offset
            if size is None
            else size
        )
        unsent = self._unsent_files()
        source = (channel, path, offset, length, expected_sha256, nonce)

        async def upload() -> _UnsentFile:
            ready = await self._upload_document(
                path,
                source=source,
                file_name=file_name,
                progress=progress,
                offset=offset,
                length=length,
                expected_sha256=expected_sha256,
                preview_name=preview_name,
                thumbnail=thumbnail,
                generate_thumbnail=generate_thumbnail,
                nonce=nonce,
            )
            if expected_sha256 is not None:
                # Without a checksum a later call could mean other bytes.
                unsent[random_id] = ready
                unsent.move_to_end(random_id)
                while len(unsent) > UNSENT_FILES:
                    unsent.popitem(last=False)
            return ready

        ready = unsent.get(random_id)
        reused = ready is not None and ready.source == source
        if ready is None or not reused:
            ready = await upload()
        elif progress is not None:
            value = progress(length, length)
            if inspect.isawaitable(value):
                await value
        peer = await self.native.get_input_entity(channel)

        def request(media: types.InputMediaUploadedDocument) -> Any:
            return functions.messages.SendMediaRequest(
                peer=peer,
                media=media,
                message=caption,
                random_id=random_id,
                silent=True,
            )

        # Gate is consumed inside _publish right before the durable SendMedia RPC.
        try:
            result = await self._publish(
                channel, request(ready.media), before_dispatch=before_dispatch
            )
        except RPCError as exc:
            if isinstance(exc, _MISSING_FILE_ERRORS) or (
                reused and isinstance(exc, (MediaEmptyError, MediaInvalidError))
            ):
                # Telegram keeps unsent parts only for a while. It rejected this
                # request, so sending the same bytes again cannot store two files.
                unsent.pop(random_id, None)
                ready = await upload()
            elif ready.media.thumb is not None and "THUMB" in str(exc).upper():
                ready.media.thumb = None
            else:
                raise
            result = await self._publish(channel, request(ready.media))
        message = await self._sent(channel, result, size=length)
        unsent.pop(random_id, None)
        directory = getattr(self, "_thumbnail_directory", None)
        if ready.cover and directory is not None:
            from tgdrive.media.generated_thumbnails import save

            with suppress(OSError):
                await asyncio.to_thread(
                    save, directory, channel, message.id, ready.cover
                )
        return message

    async def send_unpublished(
        self,
        path: Path,
        *,
        size: int,
        nonce: str,
        progress: ProgressCallback | None = None,
    ) -> None:
        """Upload a file like ``send_staged``, but make no message of it.

        Telegram forgets parts that no message uses, so nothing has to be removed.
        A file shorter than ``size`` is sent again and again.
        """
        with RepeatedFile(path) as window:
            await self._upload_parts(
                window,
                length=size,
                file_name="unpublished.bin",
                progress=progress,
                nonce=nonce,
            )

    def _unsent_files(self) -> OrderedDict[int, _UnsentFile]:
        return self.__dict__.setdefault("_unsent", OrderedDict())

    async def _upload_document(
        self,
        path: Path,
        *,
        source: tuple[object, ...],
        file_name: str,
        progress: ProgressCallback | None,
        offset: int,
        length: int,
        expected_sha256: str | None,
        preview_name: str | None,
        thumbnail: bytes | None,
        generate_thumbnail: bool,
        nonce: str | None,
    ) -> _UnsentFile:
        from tgdrive.media.generated_thumbnails import generate

        cover = thumbnail
        if cover is None and generate_thumbnail and offset == 0:
            cover = await generate(path, preview_name or file_name)
        if nonce is not None:
            # Telegram sees only ciphertext under a random name, with no preview.
            file_name = secrets.token_hex(8) + ".bin"
        with FileWindow(path, offset, length, name=file_name) as window:
            uploaded = await self._upload_parts(
                window,
                length=length,
                file_name=file_name,
                progress=progress,
                nonce=nonce,
            )
            if expected_sha256 is not None:
                window.verify(expected_sha256)
        uploaded_thumbnail = None
        if cover and nonce is None:
            try:
                async with payload_timeout(4):

                    class CoverSource(io.BytesIO):
                        def verify(self, _expected):
                            pass

                    uploaded_thumbnail = await self._upload_parts(
                        CoverSource(cover),
                        length=len(cover),
                        file_name="thumbnail.jpg",
                        progress=None,
                    )
            except OSError, TimeoutError, RPCError:
                pass  # A failed optional thumbnail must not fail the original.
        media = types.InputMediaUploadedDocument(
            file=uploaded,
            thumb=uploaded_thumbnail,
            mime_type="application/octet-stream"
            if nonce is not None
            else mimetypes.guess_type(file_name)[0] or "application/octet-stream",
            attributes=[types.DocumentAttributeFilename(file_name)],
            force_file=True,
        )
        return _UnsentFile(source, media, cover)

    async def _upload_parts(
        self,
        source: _UploadSource,
        *,
        length: int,
        file_name: str,
        progress: ProgressCallback | None,
        nonce: str | None = None,
    ) -> types.InputFile | types.InputFileBig:
        """Pipeline bounded idempotent protocol parts; publish only after all ACKs."""
        part_size = 512 * 1024
        part_count = math.ceil(length / part_size)
        file_id = secrets.randbits(63)
        big = length > 10 * 1024 * 1024
        digest = hashlib.md5(usedforsecurity=False) if not big else None
        pending: set[asyncio.Task[int]] = set()
        acknowledged = 0
        loop = asyncio.get_running_loop()
        stall = provider_seconds(PART_STALL_SECONDS)
        replies: set[asyncio.Timeout] = set()
        extra = steady = 0
        scheduler = self._media_scheduler
        started, moved = time.monotonic(), scheduler.bytes
        paused = scheduler.paused_seconds

        async def deliver(request: Any) -> Any:
            """Wait for one part, for as long as this file keeps progressing."""
            async with asyncio.timeout(stall) as reply:
                replies.add(reply)
                try:
                    # The loop below retries; Telethon must not multiply that.
                    with request_retries.set(0):
                        accepted = await self.native(request)
                finally:
                    replies.discard(reply)
            if stall is not None:
                for other in replies:
                    if not other.expired():
                        other.reschedule(loop.time() + stall)
            return accepted

        async def send(
            request: functions.upload.SaveBigFilePartRequest
            | functions.upload.SaveFilePartRequest,
            count: int,
        ) -> int:
            nonlocal extra, steady
            attempt = 0
            while True:
                try:
                    async with self._media_scheduler.request():
                        await self._admit_payload(count, upload=True)
                        if not await deliver(request):
                            raise OSError(
                                "Telegram did not acknowledge the upload part"
                            )
                    self._media_scheduler.record_bytes(count, upload=True)
                    return count
                except (FloodWaitError, FloodPremiumWaitError) as error:
                    extra = steady = 0
                    await self._media_scheduler.flood(max(1, error.seconds) + 0.25)
                    await self._defer_read(error)
                    # The shared scheduler, not each worker, observes the wait.
                    # Flood waits do not consume the transient network retry
                    # budget or discard successfully acknowledged sibling parts.
                except (OSError, TimeoutError, RPCError) as error:
                    if isinstance(error, RPCError) and getattr(error, "code", 0) < 500:
                        raise
                    attempt += 1
                    if attempt >= (
                        PART_SERVER_ATTEMPTS
                        if isinstance(error, RPCError)
                        else PART_NETWORK_ATTEMPTS
                    ):
                        raise
                    await asyncio.sleep(0.25 * (2 ** (attempt - 1)))

        async def collect() -> None:
            nonlocal pending, acknowledged, extra, steady
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            # Retrieve every outcome even if another completed part failed.
            results = await asyncio.gather(*done, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException):
                    raise result
                acknowledged += result
                steady += 1
            if steady >= WINDOW_GROWTH_PARTS:
                steady = 0
                extra = min(extra + 1, self._upload_pipeline)
            if progress is not None:
                value = progress(acknowledged, length)
                if inspect.isawaitable(value):
                    await value

        def window() -> int:
            # Two request slots stay free so that uploads never block playback.
            spare = self._media_scheduler.effective_limit - 2
            return max(self._upload_pipeline, min(self._upload_pipeline + extra, spare))

        def read_part(index: int) -> bytes:
            """Prepare one part in the reading thread, not on the event loop."""
            part = encryption.crypt(nonce, index * part_size, source.read(part_size))
            if digest is not None:
                digest.update(part)
            return part

        async def wait_for_pipeline_slot() -> None:
            while len(pending) >= window():
                await collect()

        try:
            for index in range(part_count):
                await wait_for_pipeline_slot()
                # FileWindow must outlive reads through repeated cancellation.
                payload = await _worker(read_part, index)
                expected = min(part_size, length - index * part_size)
                if len(payload) != expected:
                    raise OSError("Staged file ended before the declared upload length")
                # The limit can change while the file read is in progress.
                await wait_for_pipeline_slot()
                request = (
                    functions.upload.SaveBigFilePartRequest(
                        file_id=file_id,
                        file_part=index,
                        file_total_parts=part_count,
                        bytes=payload,
                    )
                    if big
                    else functions.upload.SaveFilePartRequest(
                        file_id=file_id,
                        file_part=index,
                        bytes=payload,
                    )
                )
                pending.add(asyncio.create_task(send(request, len(payload))))
            while pending:
                await collect()
            pool = getattr(self, "_identity_pool", None)
            ended = time.monotonic()
            paused = scheduler.paused_seconds - paused
            # Nearly every large send has short FloodWaits. They do not count as its
            # time. A send with long ones, or beside other transfers of this account,
            # says nothing about its speed.
            if (
                pool is not None
                and paused <= (ended - started) / 4
                and scheduler.bytes - moved <= 1.1 * length
            ):
                pool.record_upload(self, length, started, ended, paused)
            source.verify(None)
        finally:
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        if big:
            return types.InputFileBig(id=file_id, parts=part_count, name=file_name)
        assert digest is not None
        return types.InputFile(
            id=file_id,
            parts=part_count,
            name=file_name,
            md5_checksum=digest.hexdigest(),
        )

    async def send_document(
        self, channel: int, document: str | Path | _NamedFile, **options: Any
    ) -> TelegramMessage:
        path = Path(document if isinstance(document, (str, Path)) else document.name)
        caption: _CaptionOptions = (
            {"caption": options.get("caption") or ""} if "caption" in options else {}
        )
        return await self.send_staged(
            channel,
            path,
            file_name=options.get("file_name", path.name),
            random_id=options.get("random_id", secrets.randbits(63)),
            progress=options.get("progress"),
            **caption,
        )

    async def copy_media(
        self,
        channel: int,
        message: Any,
        *,
        random_id: int,
        caption: str | None = None,
        on_confirmed: Callable[[int], Awaitable[None]] | None = None,
    ) -> TelegramMessage:
        result = await self._publish(
            channel,
            functions.messages.SendMediaRequest(
                peer=await self.native.get_input_entity(channel),
                media=utils.get_input_media(message.media),
                message=(message.raw_text or "") if caption is None else caption,
                random_id=random_id,
                silent=True,
            ),
            seconds=COPY_TIMEOUT_SECONDS,
        )
        document = getattr(getattr(message, "media", None), "document", None)
        return await self._sent(
            channel,
            result,
            on_confirmed=on_confirmed,
            document_id=getattr(document, "id", None),
        )

    async def get_pinned_message_id(self, channel: int) -> int | None:
        """Discover the channel's latest pin without bot-prohibited history/search."""
        peer = await self.native.get_input_entity(channel)
        input_channel = utils.get_input_channel(peer)
        assert input_channel is not None
        result = await self.native(
            functions.channels.GetFullChannelRequest(input_channel)
        )
        identity = getattr(result.full_chat, "pinned_msg_id", None)
        if identity is not None and (type(identity) is not int or identity <= 0):
            raise RuntimeError("Telegram returned an invalid pinned message identity")
        return identity

    async def storage_channel_problem(
        self, channel: int, *, require_pin: bool
    ) -> tuple[str, str] | None:
        """Read current retention, privacy and bot rights without changing messages."""
        from tgdrive.telegram.channel_state import (
            fetch_channel_state,
            storage_bot_rights_problem,
            storage_channel_problem,
        )

        chat, full_chat = await fetch_channel_state(self.native, channel)
        return storage_channel_problem(chat, full_chat) or storage_bot_rights_problem(
            chat,
            require_pin=require_pin,
            # Premium accounts only publish; storage bots also clean up.
            required_rights=("post_messages",)
            if getattr(self, "_premium", False)
            else None,
        )

    async def pin_message(
        self, channel: int, message_id: int, *, silent: bool = True
    ) -> object:
        """Pin a known message; channel administrators require edit_messages."""
        if type(message_id) is not int or message_id <= 0:
            raise ValueError("Pinned message identity must be a positive integer")
        return await self.native(
            functions.messages.UpdatePinnedMessageRequest(
                peer=await self.native.get_input_entity(channel),
                id=message_id,
                silent=silent,
            )
        )

    async def delete_messages(
        self, channel: int, message_ids: int | Sequence[int]
    ) -> object:
        return await self.native.delete_messages(channel, message_ids, revoke=True)

    async def download_media(
        self,
        message: object,
        *,
        file_name: str,
        progress: ProgressCallback | None = None,
    ) -> Any:
        received = 0

        async def paced_progress(current, total):
            nonlocal received
            await self._admit_payload(max(0, current - received))
            received = current
            if progress is not None:
                pending = progress(current, total)
                if inspect.isawaitable(pending):
                    await pending

        native: Any = getattr(message, "native", message)
        return await self.native.download_media(
            native,
            file=file_name,
            progress_callback=cast(Any, paced_progress),
        )

    async def download_thumbnail(
        self,
        message: object,
        *,
        max_bytes: int = 128 * 1024,
        target_size: int = 320,
        max_dimension: int = 640,
    ) -> bytes | None:
        """Read one advertised image thumbnail; never download the document.

        Telegram's regular download_media defaults to the entire original when
        no thumbnail is supplied. Build an explicit thumbnail location instead,
        reject oversized advertised sizes, and bound even a malformed response.
        Animated/video thumbnails and SVG sticker outlines are not requested.
        """
        native = getattr(message, "native", message)
        document = getattr(native, "document", None)
        photo = getattr(native, "photo", None)
        if isinstance(document, types.Document):
            media, sizes = document, document.thumbs or []
            location_type = types.InputDocumentFileLocation
        elif isinstance(photo, types.Photo):
            media, sizes = photo, photo.sizes
            location_type = types.InputPhotoFileLocation
        else:
            return None
        max_bytes = min(max_bytes, 128 * 1024)
        max_dimension = min(max_dimension, 640)
        choices = []
        stripped = []
        for size in sizes:
            if isinstance(size, types.PhotoStrippedSize):
                if 0 < len(size.bytes) <= max_bytes:
                    stripped.append(size)
                continue
            if not isinstance(
                size,
                (types.PhotoSize, types.PhotoSizeProgressive, types.PhotoCachedSize),
            ):
                continue
            amount = _photo_size(size)
            dimension = max(size.w, size.h)
            if (
                amount is not None
                # An empty document thumb selector requests the original.
                and isinstance(size.type, str)
                and bool(size.type)
                and 0 < amount <= max_bytes
                and min(size.w, size.h) > 0
                and dimension <= max_dimension
            ):
                choices.append((size, dimension, amount))
        if not choices:
            if stripped:
                result = utils.stripped_photo_to_jpg(stripped[0].bytes)
                return result if 0 < len(result) <= max_bytes else None
            return None
        # Prefer the smallest rendition which fills a 320px tile. If none
        # reaches that size, use the largest smaller rendition, never original.
        selected, _dimension, _amount = min(
            choices,
            key=lambda choice: (
                choice[1] < target_size,
                abs(choice[1] - target_size),
                choice[2],
            ),
        )
        if isinstance(selected, types.PhotoCachedSize):
            return selected.bytes
        location = location_type(
            id=media.id,
            access_hash=media.access_hash,
            file_reference=media.file_reference,
            thumb_size=selected.type,
        )
        request_size = 32 * 1024
        iterator = self.native.iter_download(
            location,
            request_size=request_size,
            chunk_size=request_size,
            limit=(max_bytes + request_size - 1) // request_size + 1,
            dc_id=media.dc_id,
        )
        data = bytearray()
        scheduler = getattr(self, "_media_scheduler", None)
        try:
            while True:
                if scheduler is None:
                    part = await anext(iterator, None)
                else:
                    async with scheduler.request():
                        part = await anext(iterator, None)
                    if part is not None:
                        scheduler.record_bytes(len(part))
                if part is None:
                    break
                await self._admit_payload(len(part))
                if len(data) + len(part) > max_bytes:
                    return None
                data.extend(part)
            return bytes(data) or None
        except (FloodWaitError, FloodPremiumWaitError) as error:
            if scheduler is not None:
                await scheduler.flood(max(1, error.seconds) + 0.25)
            await self._defer_read(error)
            raise
        finally:
            await iterator.close()

    @staticmethod
    def describe_media(message: object) -> MediaDescription:
        options = _media_options(message)
        return MediaDescription(
            original=options[0][0] if options else None,
            variants=[descriptor for descriptor, _ in options[1:]],
        )

    @staticmethod
    def select_media_variant(
        message: object, quality_id: str | None
    ) -> TelegramMediaSelection | object:
        if quality_id in {None, "original"}:
            return getattr(message, "source_message", message)
        for descriptor, media in _media_options(message):
            if descriptor["id"] == quality_id:
                return TelegramMediaSelection(message, descriptor, media)
        raise ValueError("The requested media quality is unavailable for this file")

    supports_uncached_media = True

    def reads_directly(self, message: object) -> bool:
        """Whether this file can be read without connecting to its data center."""
        check = getattr(self.native, "reads_directly", None)
        return check is None or check(data_center_of(message))

    def _is_overtaken(self, started: float, sender: Any) -> bool:
        """Whether another account should answer instead, asked while one waits.

        The connection is replaced as well, and also if it only sends nothing while
        the other accounts deliver: a new one is usually fast again.
        """
        now = time.monotonic()
        alternative = read_alternative.get()
        overtaken = (
            alternative is not None
            and effective_priority(media_priority.get()) in ("demand", "playback")
            and alternative(self, now - started)
        )
        pool = getattr(self, "_identity_pool", None)
        silent = now - max(started, self._line(sender).arrived_at)
        if overtaken or (
            pool is not None
            and sender is not None
            and pool.others_deliver(self, self._data_center(sender), silent)
        ):
            self._renew(sender)
        return overtaken

    def _data_center(self, sender: Any) -> int | None:
        find = getattr(self.native, "data_center", None)
        return None if find is None else find(sender)

    def _line(self, sender: Any) -> _Line:
        lines = self.__dict__.setdefault("_lines", WeakKeyDictionary())
        return lines.setdefault(sender or self, _Line())

    def _renew(self, sender: Any) -> None:
        if self.native.renew_connection(sender):
            line = self._line(sender)
            line.parts, line.seconds = 0, 0.0

    def _measure_pace(self, started: float, now: float, sender: Any) -> None:
        """Compare the time that this connection needs for a part while parts are due.

        Unlike the time of one part, it does not grow with the number of open parts.
        """
        line = self._line(sender)
        line.parts += 1
        line.seconds += now - max(started, line.arrived_at)
        line.arrived_at = now
        if line.parts < PACE_PARTS and line.seconds < PACE_SECONDS:
            return
        seconds = line.seconds / line.parts
        line.parts, line.seconds = 0, 0.0
        pool = getattr(self, "_identity_pool", None)
        if pool is not None and pool.is_outpaced(
            self, self._data_center(sender), seconds
        ):
            self._renew(sender)

    def _reassigned(self, started: float, sender: Any) -> ReassignMediaRead:
        now = time.monotonic()
        self._keep_sample(self._data_center(sender), now, now - started)
        return ReassignMediaRead()

    def _keep_sample(self, place: int | None, now: float, seconds: float) -> None:
        self.download_part_samples = {
            **self.download_part_samples,
            place: (now, seconds),
        }

    async def _look_up(self, channel: int, message_id: int) -> Any:
        """Ask for the message of a file, but not for long on a slow connection."""
        started, sender = time.monotonic(), getattr(self.native, "_sender", None)
        interval = self._download_reassignment_interval
        lookup = asyncio.create_task(self.native.get_messages(channel, ids=message_id))
        try:
            while not lookup.done():
                await asyncio.wait({lookup}, timeout=interval)
                if not lookup.done() and self._is_overtaken(started, sender):
                    raise self._reassigned(started, sender)
            return lookup.result()
        finally:
            lookup.cancel()
            await asyncio.gather(lookup, return_exceptions=True)

    async def _next_download_part(self, iterator):
        # Measure the native read only. Scheduler admission, bandwidth pacing,
        # and the HTTP consumer may legitimately wait much longer.
        timeout = max(self._download_timeout_floor, self._download_part_timeout)
        started = time.monotonic()
        # Telegram answers the parts of one account in turn, and after about 1 GB it
        # answers slowly. An account whose other parts arrive is slow, not dead.
        expires = started + timeout
        deadline = asyncio.timeout(timeout)
        interval = self._download_reassignment_interval
        loop = asyncio.get_running_loop()
        timer = None
        reassign = False

        def check_progress():
            nonlocal timer, reassign, expires
            now = time.monotonic()
            if deadline.expired():
                return
            reassign = self._is_overtaken(started, getattr(iterator, "_sender", None))
            if reassign:
                deadline.reschedule(loop.time())
                return
            arrived = min(
                self._download_part_arrived_at + timeout,
                started + _DOWNLOAD_PART_SECONDS,
            )
            if arrived > expires:
                expires = arrived
                deadline.reschedule(loop.time() + expires - now)
            if now + interval < expires:
                timer = loop.call_later(interval, check_progress)  # noqa: F821 - deleted last

        try:
            async with deadline:
                if interval < timeout:
                    timer = loop.call_later(interval, check_progress)
                part = await anext(iterator, None)
        except TimeoutError:
            if reassign:
                raise self._reassigned(
                    started, getattr(iterator, "_sender", None)
                ) from None
            self._download_part_timeout = min(
                60.0, max(self._download_part_timeout, 2 * timeout)
            )
            raise
        finally:
            if timer is not None:
                timer.cancel()
            # It refers to itself and to the task that gets the part. Without this,
            # hundreds of finished parts stay in memory until Python looks for them.
            del check_progress
        if part is not None:
            now = self._download_part_arrived_at = time.monotonic()
            elapsed = now - started
            if len(part) == _DOWNLOAD_REQUEST:
                sender = getattr(iterator, "_sender", None)
                place = self._data_center(sender)
                previous = self.download_part_samples.get(place)
                mean = (
                    elapsed
                    if previous is None or now - previous[0] >= 60
                    else (previous[1] * 0.75 + elapsed * 0.25)
                )
                self._keep_sample(place, now, max(0.001, mean))
                self._measure_pace(started, now, sender)
            self._download_part_timeout = min(
                60.0, max(self._download_part_timeout * 0.95, elapsed * 4)
            )
        return part

    async def stream_media(
        self,
        message: object,
        *,
        limit: int,
        offset: int,
        use_cache: bool = True,
        repeat: int = 1,
        progress: Callable[[int], object] | None = None,
    ) -> AsyncGenerator[bytes]:
        """Yield ordered MiB blocks with at most four windows of read-ahead.

        ``repeat`` reads the same blocks several times without a pause in between.
        ``progress`` gets the size of each part when it arrives, in any order.
        """
        if limit <= 0:
            return
        if offset < 0:
            raise ValueError("Download offset cannot be negative")
        refreshed = 0
        generation = 0
        refresh_lock = asyncio.Lock()
        selection_id = getattr(message, "variant_id", None)

        def media_identity(value: object) -> tuple[str, int] | None:
            native = getattr(value, "native", value)
            for kind in ("document", "photo"):
                media = getattr(native, kind, None)
                if media is not None:
                    return kind, media.id
            return None

        original_identity = media_identity(message)

        async def read_remote_block(index: int) -> bytes:
            identity = _block_identity(message, index)
            if (
                not getattr(self.native, "supports_parallel_reads", False)
                or identity is None
                or identity[1] <= _DOWNLOAD_REQUEST
                or self._download_part_timeout > self._download_timeout_floor
            ):
                # Unknown size, one request, or a slow link: read in order.
                return await read_span(index, 0, _DOWNLOAD_BLOCK)
            halves = [
                asyncio.create_task(read_span(index, start, start + _DOWNLOAD_REQUEST))
                for start in (0, _DOWNLOAD_REQUEST)
            ]
            try:
                first, second = await asyncio.gather(*halves)
            finally:
                for half in halves:
                    half.cancel()
                await asyncio.gather(*halves, return_exceptions=True)
            # Never join bytes across a gap; the caller checks the block length.
            return first + second if len(first) == _DOWNLOAD_REQUEST else first

        async def read_span(index: int, start: int, end: int) -> bytes:
            nonlocal message, refreshed, generation
            data = bytearray()
            size = end - start
            while len(data) < size:
                version = generation
                # Real Telethon messages also have a download_media method.
                # Only our explicit selection wrapper owns a rendition target.
                target: Any = (
                    message.download_media
                    if isinstance(message, TelegramMediaSelection)
                    else getattr(message, "native", message)
                )
                iterator = self.native.iter_download(
                    target,
                    offset=index * _DOWNLOAD_BLOCK + start + len(data),
                    request_size=_DOWNLOAD_REQUEST,
                    limit=(size - len(data) + _DOWNLOAD_REQUEST - 1)
                    // _DOWNLOAD_REQUEST,
                )
                try:
                    while len(data) < size:
                        scheduler = getattr(self, "_media_scheduler", None)
                        async with (
                            scheduler.request()
                            if scheduler is not None
                            else nullcontext()
                        ):
                            part = await self._next_download_part(iterator)
                        if part is None:
                            break
                        if scheduler is not None:
                            scheduler.record_bytes(len(part))
                        await self._admit_payload(len(part))
                        if progress is not None:
                            progress(len(part))
                        data.extend(part[: size - len(data)])
                    return bytes(data)
                except (FloodWaitError, FloodPremiumWaitError) as error:
                    scheduler = getattr(self, "_media_scheduler", None)
                    if scheduler is not None:
                        await scheduler.flood(max(1, error.seconds) + 0.25)
                    await self._defer_read(error)
                    raise
                except (
                    FileReferenceExpiredError,
                    FileReferenceInvalidError,
                    FilerefUpgradeNeededError,
                ):
                    async with refresh_lock:
                        if version == generation:
                            if refreshed >= 2:
                                raise
                            refreshed += 1
                            native: Any = getattr(message, "native", message)
                            fresh = await self.get_messages(
                                native.chat_id, message_ids=native.id
                            )
                            if fresh is None:
                                raise FileNotFoundError(
                                    "Stored Telegram message was removed"
                                ) from None
                            if (
                                original_identity is not None
                                and media_identity(fresh) != original_identity
                            ):
                                raise FileNotFoundError(
                                    "Stored Telegram media was replaced"
                                ) from None
                            message = self.select_media_variant(fresh, selection_id)
                            generation += 1
                finally:
                    await iterator.close()
            return bytes(data)

        async def read_block(index: int) -> bytes:
            if not use_cache:
                return await read_remote_block(index)
            identity = _block_identity(message, index)
            if identity is None:
                return await read_remote_block(index)
            media_key, expected = identity
            cache = _client_block_cache(self)
            key = (id(self), getattr(self, "name", None), *media_key)
            return await cache.get(key, expected, lambda: read_remote_block(index))

        pending: deque[asyncio.Task[bytes]] = deque()
        tasks: set[asyncio.Task[bytes]] = set()
        next_index = offset
        end = offset + limit * repeat

        def schedule() -> None:
            nonlocal next_index
            task = asyncio.create_task(
                read_block(offset + (next_index - offset) % limit)
            )
            pending.append(task)
            tasks.add(task)
            next_index += 1

        for _ in range(min(_DOWNLOAD_PREFETCH, limit * repeat)):
            schedule()
        try:
            while pending:
                task = pending.popleft()
                data = await task
                tasks.discard(task)
                if not data:
                    return
                yield data
                if len(data) < _DOWNLOAD_BLOCK:
                    return
                if next_index < end:
                    schedule()
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    def register_bot(self, mode: BotModeProtocol) -> None:
        async def dispatch(event: Any) -> None:
            if not event.is_private:
                return
            if not self._bot_ready:
                # Account verification must finish before bot actions resume.
                self._held_messages.append(event)
                return
            message = TelegramMessage(self, event.message)
            if not mode.allows(event.sender_id):
                await mode._unauthorized(self, message)
                return
            words = message.text.split()
            command = words[0].split("@")[0].lower() if words else ""
            label = message.text.strip().casefold()
            if message.document or message.photo:
                await mode._file(self, message)
            elif command in {"/start", "/help"} or label == "help":
                await mode._help(self, message)
            elif command in {"/set_folder", "/folders"} or label == "choose folder":
                await mode._set_folder(self, message)
            elif command == "/current_folder" or label == "current folder":
                await mode._current_folder(self, message)
            elif command == "/cancel":
                await mode._cancel(self, message)
            else:
                await mode._folder_query(self, message)

        async def press(event: Any) -> None:
            if self._bot_ready and event.is_private:
                await mode._button(self, event)

        self._bot_handler = dispatch
        self.native.add_event_handler(dispatch, events.NewMessage(incoming=True))
        self.native.add_event_handler(press, events.CallbackQuery())

    async def skip_missed_messages(self) -> None:
        """Begin with new messages, not with those sent while the bot was off."""
        session = self.native.session
        if isinstance(session, SessionFile):
            await asyncio.to_thread(session.forget_updates)

    def accept_messages(self) -> None:
        """Handle new messages, beginning with those that arrived meanwhile."""
        self._bot_ready = self._bot_accepts = True
        handler = self._bot_handler
        if handler is None:
            return
        held = [self._held_messages.popleft() for _ in range(len(self._held_messages))]

        async def handle() -> None:
            for event in held:
                try:
                    await handler(event)
                except Exception:
                    log.exception("A held bot message could not be handled")

        if held:
            task = asyncio.create_task(handle(), name=f"telegram-held-{self.name}")
            self._held_tasks.add(task)
            task.add_done_callback(self._held_tasks.discard)


def client_entries(settings: Settings):
    """``(key, identity, factory)`` per configured account for ``ClientPool``.

    The key changes when the credential or API application changes, so
    ``ClientPool.reconfigure`` keeps every other client running.
    """
    bots = [
        (
            connection_key("bot", settings.api_id, settings.api_hash, token),
            "storage-bot-" + token.split(":", 1)[0],
            partial(
                Client, name=f"storage-bot-{index}", settings=settings, bot_token=token
            ),
        )
        for index, token in enumerate(settings.bot_tokens, 1)
    ]
    users = [
        (
            connection_key("user", settings.api_id, settings.api_hash, session),
            None,
            partial(
                Client,
                name=f"premium-user-{index}",
                settings=settings,
                session_string=session,
            ),
        )
        for index, session in enumerate(settings.string_sessions, 1)
    ]
    return bots, users


def build_client_pool(settings: Settings) -> ClientPool:
    """Create lazy client factories with the configured account admission limits."""
    bots, users = client_entries(settings)
    return ClientPool(
        bot_clients=bots,
        user_clients=users,
        allow_partial_start=True,
        media_send_interval=1.0,
        uploads_per_bot=settings.telegram_uploads_per_bot,
        media_cache_dir=settings.resolved_data_dir / "media-cache",
        media_per_bot=getattr(settings, "telegram_media_per_bot", 3),
        max_media_queue=getattr(settings, "telegram_max_queue", 256),
    )


def build_bot_mode_client(settings: Settings) -> Client | None:
    """Create the client that receives messages when a Main Bot is configured."""
    token = settings.main_bot_token_value
    if not token or not settings.managed_main_bot_enabled:
        return None
    return Client(
        name="tgdrive-main-bot", settings=settings, bot_token=token, updates=True
    )

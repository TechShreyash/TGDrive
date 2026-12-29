"""Media connection ownership and tuning for the pinned Telethon 1.46.0.

This module relies on private Telethon attributes. ``tests/telegram/
test_telethon_client.py`` drives them through the installed version, so an
upgrade that moves them fails there first.
"""

import asyncio
import logging
import secrets
import sqlite3
import struct
import time
from collections import deque
from collections.abc import Awaitable
from contextlib import closing, suppress
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass
from typing import Any, cast
from weakref import WeakKeyDictionary

from telethon import TelegramClient, functions
from telethon.errors import RPCError
from telethon.extensions.messagepacker import MessagePacker
from telethon.network import MTProtoSender
from telethon.network.mtprotostate import MTProtoState
from telethon.sessions import SQLiteSession
from telethon.tl.alltlobjects import LAYER

from tgdrive.core.concurrency import journalled

log = logging.getLogger(__name__)

# An unanswered ping this old means the connection is dead rather than busy.
PING_GRACE_SECONDS = 5.0

# Large uploads use their own connections, so queued parts cannot delay the
# account's metadata requests and downloads on the main connection.
UPLOAD_CONNECTIONS = 2
UPLOAD_CONNECT_SECONDS = 15.0
UPLOAD_IDLE_SECONDS = 60.0

# Longest time to connect to the data center of a file.
READ_CONNECT_SECONDS = 15.0

# The new connection can be slow as well. It is replaced after 2 seconds, then after
# 4 and so on. Ten quiet minutes start this again.
RENEW_FIRST_SECONDS, RENEW_LONGEST_SECONDS = 2.0, 600.0

_FILE_PARTS = (
    functions.upload.SaveFilePartRequest,
    functions.upload.SaveBigFilePartRequest,
)


def _constructor(request: Any) -> bytes:
    return struct.pack("<I", request.CONSTRUCTOR_ID)


_FILE_PART_PREFIXES = tuple(
    prefix + _constructor(part)
    for part in _FILE_PARTS
    for prefix in (b"", _constructor(functions.InvokeWithoutUpdatesRequest))
)

# Callers with their own retry loop set this to 0, so attempts do not multiply.
request_retries: ContextVar[int | None] = ContextVar("request_retries", default=None)


class SessionFile(SQLiteSession):
    """The session file of one account, saved without waiting for the disk.

    Telethon saves every account once a minute on the event loop. By default each
    save waits until the disk confirms it, and a busy disk then stops every
    request and stream for seconds. With a write-ahead log SQLite writes the
    change and leaves the timing to the system: the file stays valid after a
    power cut, which can only undo the last few saves.
    """

    def _cursor(self):
        opening = self._conn is None
        cursor = super()._cursor()
        if opening:
            # Some network drives have no write-ahead log; they keep the default.
            with suppress(sqlite3.Error):
                [mode] = cursor.execute("PRAGMA journal_mode=WAL").fetchone()
                if mode == "wal":
                    cursor.execute("PRAGMA synchronous=NORMAL")
        return cursor

    def forget_updates(self) -> None:
        """Make the next sign-in ask Telegram only for new messages.

        Call this from a worker thread, before the client connects.
        """
        with closing(sqlite3.connect(self.filename, timeout=10)) as database, database:
            database.execute("DELETE FROM update_state")


class _MediaState(MTProtoState):
    """Send file parts as they are; encrypted and packed media never shrinks."""

    def write_data_as_message(self, buffer, data, content_related, *, after_id=None):
        if after_id is not None or not data.startswith(_FILE_PART_PREFIXES):
            return super().write_data_as_message(
                buffer, data, content_related, after_id=after_id
            )
        message_id = self._get_new_msg_id()
        sequence = self._get_seq_no(content_related)
        buffer.write(struct.pack("<qii", message_id, sequence, len(data)))
        buffer.write(data)
        return message_id


class _MediaPacker(MessagePacker):
    """Never send, or send again after a reconnect, a request nobody awaits."""

    async def get(self):
        while True:
            self._deque = deque(
                state for state in self._deque if not state.future.cancelled()
            )
            if self._deque:
                return await super().get()
            self._ready.clear()
            await self._ready.wait()


@dataclass(eq=False, slots=True)
class _UploadConnection:
    sender: Any
    active: int = 0
    used_at: float = 0.0


class MediaTelegramClient(TelegramClient):
    # One connection carries several file requests at once.
    supports_parallel_reads = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._default_retries = 0
        super().__init__(*args, **kwargs)
        self._pings: WeakKeyDictionary[Any, tuple[int | None, float]] = (
            WeakKeyDictionary()
        )
        self._renewed: WeakKeyDictionary[Any, tuple[float, float]] = WeakKeyDictionary()
        self._upload_connections: list[_UploadConnection] = []
        self._upload_connect_lock = asyncio.Lock()
        self._upload_connect_after = 0.0
        # Connections to other data centers that are being opened for a read.
        self._borrowing: set[asyncio.Task[Any]] = set()
        self._tune(self._sender)

    @property
    def _request_retries(self) -> int:
        override = request_retries.get()
        return self._default_retries if override is None else override

    @_request_retries.setter
    def _request_retries(self, value: int) -> None:
        self._default_retries = value

    def _tune(self, sender: Any) -> None:
        """Replace the unused outgoing queue of a sender that never connected."""
        sender._state = _MediaState(sender.auth_key, loggers=self._log)
        sender._send_queue = _MediaPacker(sender._state, loggers=self._log)

    async def __call__(self, request: Any, *args: Any, **kwargs: Any) -> Any:
        if not isinstance(request, functions.upload.SaveBigFilePartRequest):
            return await super().__call__(request, *args, **kwargs)
        connection = await self._upload_connection()
        if connection is None:
            return await super().__call__(request, *args, **kwargs)
        connection.active += 1
        try:
            return await self._call(connection.sender, request, *args, **kwargs)
        finally:
            connection.active -= 1
            connection.used_at = time.monotonic()

    async def _upload_connection(self) -> _UploadConnection | None:
        """Pick the least busy upload connection, or None to use the main one."""
        if not self._no_updates:
            return None  # A second session must never receive this bot's updates.
        live = [c for c in self._upload_connections if c.sender.is_connected()]
        if len(live) < UPLOAD_CONNECTIONS and all(c.active for c in live):
            if self._upload_connect_lock.locked() and live:
                return min(live, key=lambda c: c.active)
            async with self._upload_connect_lock:
                # Another part may have connected while this one waited.
                live = [c for c in self._upload_connections if c.sender.is_connected()]
                if not live or (
                    len(live) < UPLOAD_CONNECTIONS and all(c.active for c in live)
                ):
                    self._upload_connections = live
                    await self._open_upload_connection()
                live = list(self._upload_connections)
        return min(live, key=lambda c: c.active) if live else None

    async def _open_upload_connection(self) -> None:
        if (
            time.monotonic() < self._upload_connect_after
            or not self._sender.is_connected()
            or not self._sender.auth_key
            or self.session is None
        ):
            return
        # The same key signs in this second session without another login.
        sender = MTProtoSender(
            self._sender.auth_key,
            loggers=self._log,
            retries=self._connection_retries,
            delay=self._retry_delay,
            connect_timeout=self._timeout,
        )
        self._tune(sender)
        try:
            async with asyncio.timeout(UPLOAD_CONNECT_SECONDS):
                await sender.connect(
                    self._connection(
                        self.session.server_address,
                        self.session.port,
                        self.session.dc_id,
                        loggers=self._log,
                        proxy=self._proxy,
                        local_addr=self._local_addr,
                    )
                )
                init = copy(self._init_request)
                init.query = functions.help.GetConfigRequest()
                request = functions.InvokeWithLayerRequest(
                    LAYER, functions.InvokeWithoutUpdatesRequest(init)
                )
                await cast(Awaitable[object], sender.send(request))
        except (OSError, RPCError, TimeoutError) as error:
            # Uploads keep working on the main connection meanwhile.
            self._upload_connect_after = time.monotonic() + 60
            log.warning(
                "Telegram upload connection unavailable (%s)", type(error).__name__
            )
            await journalled(sender.disconnect)()
        except BaseException:
            await journalled(sender.disconnect)()
            raise
        else:
            self._upload_connections.append(
                _UploadConnection(sender, used_at=time.monotonic())
            )

    @staticmethod
    async def _close_upload_connection(connection: _UploadConnection) -> None:
        sender = connection.sender
        # Telethon cancels waiters here, which would look like a cancelled job.
        for state in (*sender._pending_state.values(), *sender._send_queue._deque):
            if not state.future.done():
                state.future.set_exception(ConnectionError("Connection was closed"))
                state.future.exception()  # Nobody awaits pings and receipts.
        await sender.disconnect()

    async def _clean_exported_senders(self):
        """Telethon calls this every minute while connected."""
        await super()._clean_exported_senders()
        for state, sender in list(self._borrowed_senders.values()):
            if state._n:
                self._check_stalled(sender)
        for connection in self._upload_connections:
            if connection.active:
                self._check_stalled(connection.sender)
        now = time.monotonic()
        idle = [
            connection
            for connection in self._upload_connections
            if not connection.active and now - connection.used_at > UPLOAD_IDLE_SECONDS
        ]
        # Forget them all first, so no part starts on one while another closes.
        self._upload_connections = [
            connection
            for connection in self._upload_connections
            if connection not in idle
        ]
        for connection in idle:
            await self._close_upload_connection(connection)

    async def _disconnect(self):
        # The lock keeps a connection being opened now from outliving this one.
        async with self._upload_connect_lock:
            connections, self._upload_connections = self._upload_connections, []
            for connection in connections:
                await self._close_upload_connection(connection)
            borrowing = list(self._borrowing)
            for task in borrowing:
                task.cancel()
            await asyncio.gather(*borrowing, return_exceptions=True)
            await super()._disconnect()

    async def _call(self, sender: Any, request: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic()
        try:
            return await super()._call(sender, request, *args, **kwargs)
        except asyncio.CancelledError:
            if time.monotonic() - started >= 1:
                self._check_stalled(sender)
            raise

    def _check_stalled(self, sender: Any) -> None:
        """Ping a connection that may be dead, and reconnect it if it stays silent.

        Telethon itself only pings the main connection. A slow connection still
        answers, and reconnecting sends every other pending request again.
        """
        if not sender._transport_connected():
            return
        now = time.monotonic()
        waiting, since = self._pings.get(sender, (None, now))
        if sender._ping is None:
            sender._keepalive_ping(secrets.randbits(63))
            self._pings[sender] = sender._ping, now
        elif sender._ping != waiting:
            self._pings[sender] = sender._ping, now
        elif now - since >= PING_GRACE_SECONDS:
            del self._pings[sender]
            sender._keepalive_ping(None)

    def renew_connection(self, sender: Any) -> bool:
        """Move the open requests of a connection that crawls to a new one.

        After lost packets TCP needs seconds to get fast again, and some ways to
        Telegram stay slow. A new connection starts fast and takes another way.
        Telegram gets the open requests again, as after every lost connection.
        """
        now = time.monotonic()
        if (
            sender is None
            or (sender is self._sender and not self._no_updates)
            or not sender._transport_connected()
        ):
            return False
        renewed_at, wait = self._renewed.get(sender, (0.0, 0.0))
        if now < renewed_at + wait:
            return False
        if now > renewed_at + wait + RENEW_LONGEST_SECONDS:
            wait = 0.0
        wait = min(max(2 * wait, RENEW_FIRST_SECONDS), RENEW_LONGEST_SECONDS)
        self._renewed[sender] = now, wait
        sender._start_reconnect(None)
        return True

    def _iter_download(self, file, **kwargs):
        iterator = super()._iter_download(file, **kwargs)
        # Native close() uses None for "no sender". The lazy first anext()
        # can be cancelled before _init assigns this field for the first time.
        iterator._sender = None
        return iterator

    async def _create_exported_sender(self, dc_id):
        # Telethon registers the sender in its pool only after authorization.
        # Until then this method owns it, including any running transport tasks.
        dc = await self._get_dc(dc_id)
        sender = MTProtoSender(None, loggers=self._log)
        self._tune(sender)
        try:
            await sender.connect(
                self._connection(
                    dc.ip_address,
                    dc.port,
                    dc.id,
                    loggers=self._log,
                    proxy=self._proxy,
                    local_addr=self._local_addr,
                )
            )
            auth = await self(functions.auth.ExportAuthorizationRequest(dc_id))
            init = copy(self._init_request)
            init.query = functions.auth.ImportAuthorizationRequest(
                id=auth.id, bytes=auth.bytes
            )
            request = functions.InvokeWithLayerRequest(LAYER, init)
            await cast(Awaitable[object], sender.send(request))
        except BaseException:
            await journalled(sender.disconnect)()
            raise
        return sender

    def reads_directly(self, dc_id: int | None) -> bool:
        """Whether files of this data center need no new connection first."""
        if not dc_id or self.session is None or dc_id == self.session.dc_id:
            return True
        _state, sender = self._borrowed_senders.get(dc_id, (None, None))
        return sender is not None and sender.is_connected()

    def data_center(self, sender: Any) -> int | None:
        """Where a connection for reading leads to."""
        home = self.session.dc_id if self.session is not None else None
        return getattr(sender, "dc_id", None) or home

    async def _borrow_exported_sender(self, dc_id):
        if self.reads_directly(dc_id):
            return await self._borrow(dc_id)
        # The first connection to another data center takes about two seconds. A
        # read that gives up earlier must not throw it away, or the next read
        # would start from zero again.
        task = asyncio.create_task(self._connect_and_borrow(dc_id))
        self._borrowing.add(task)
        task.add_done_callback(self._borrowing.discard)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.add_done_callback(self._return_unused)
            raise
        if task.cancelled():
            raise ConnectionError("Connection was closed")
        return task.result()

    def _return_unused(self, borrowed: asyncio.Task[Any]) -> None:
        """Give back a connection whose read ended before it was open."""
        if borrowed.cancelled() or borrowed.exception() is not None:
            return
        state, _sender = self._borrowed_senders.get(
            borrowed.result().dc_id, (None, None)
        )
        if state is not None:
            state.add_return()

    async def _connect_and_borrow(self, dc_id):
        async with asyncio.timeout(READ_CONNECT_SECONDS):
            return await self._borrow(dc_id)

    async def _borrow(self, dc_id):
        async with self._borrow_sender_lock:
            state, sender = self._borrowed_senders.get(dc_id, (None, None))
            if (
                state is not None
                and not state.need_connect()
                and not sender.is_connected()
            ):
                # Telethon gave up reconnecting this one but would lend it again.
                # The state keeps counting borrowers of both senders.
                sender = cast(Any, await self._create_exported_sender(dc_id))
                sender.dc_id = dc_id
                self._borrowed_senders[dc_id] = state, sender
                state.add_borrow()
                return sender
        return await super()._borrow_exported_sender(dc_id)

    async def _return_exported_sender(self, sender):
        try:
            await super()._return_exported_sender(sender)
        except asyncio.CancelledError:
            # Native return only suspends while acquiring the pool lock. Once
            # acquired, it decrements synchronously. close() clears its handle
            # even on cancellation, so finish this pending return exactly once.
            await journalled(super()._return_exported_sender)(sender)
            raise

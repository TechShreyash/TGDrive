"""Behaviour that depends on the internals of the installed Telethon version."""

import asyncio
import gzip
import io
import shutil
import sqlite3
import struct
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
import telethon
from telethon import functions, types
from telethon.crypto import AuthKey
from telethon.errors import ServerError
from telethon.network.requeststate import RequestState
from telethon.sessions import MemorySession, SQLiteSession
from telethon.tl.core.gzippacked import GzipPacked

from tests.media.test_telegram_cache import message
from tgdrive.telegram import telethon_client
from tgdrive.telegram.telethon_client import (
    MediaTelegramClient,
    SessionFile,
    request_retries,
)

PART = b"\0" * (512 * 1024)  # Highly compressible, so skipping gzip is visible.
SMALL = functions.upload.SaveFilePartRequest(file_id=1, file_part=0, bytes=PART)
BIG = functions.upload.SaveBigFilePartRequest(
    file_id=1, file_part=0, file_total_parts=1, bytes=PART
)


def client(**options: Any) -> MediaTelegramClient:
    return MediaTelegramClient(MemorySession(), 1, "a" * 32, **options)


async def packed(native: MediaTelegramClient, request: Any) -> bytes:
    """The bytes the installed sender would encrypt for one queued request."""
    queue = native._sender._send_queue
    queue.append(RequestState(request))
    batch, data = cast(Any, await queue.get())
    assert len(batch) == 1
    return data


def test_telethon_version_is_the_one_these_overrides_were_written_for():
    assert telethon.__version__ == "1.46.0", (
        "Read tgdrive/telegram/telethon_client.py against the new version first."
    )


@pytest.mark.parametrize("request_part", [SMALL, BIG], ids=["small", "big"])
@pytest.mark.parametrize("wrapped", [False, True], ids=["plain", "without-updates"])
async def test_file_parts_are_sent_without_a_compression_attempt(
    monkeypatch, request_part, wrapped
):
    compress = Mock(side_effect=gzip.compress)
    monkeypatch.setattr("telethon.tl.core.gzippacked.gzip.compress", compress)
    request = (
        functions.InvokeWithoutUpdatesRequest(request_part) if wrapped else request_part
    )
    data = await packed(client(), request)
    compress.assert_not_called()
    message_id, sequence, length = struct.unpack("<qii", data[:16])
    assert message_id and sequence == 1  # A content message, so Telegram answers it.
    assert data[16:] == bytes(request) and length == len(bytes(request))


async def test_other_requests_are_still_compressed():
    request = functions.messages.SendMessageRequest(
        types.InputPeerSelf(), "a" * 4096, random_id=1
    )
    data = await packed(client(), request)
    constructor = struct.unpack("<I", data[16:20])[0]
    assert constructor == GzipPacked.CONSTRUCTOR_ID
    assert len(data) < 1024


async def test_cancelled_requests_are_neither_sent_nor_resent():
    native = client()
    queue = native._sender._send_queue
    cancelled = RequestState(SMALL)
    cancelled.future.cancel()
    wanted = RequestState(functions.PingRequest(5))
    # Telethon queues pending requests again this way after a reconnect.
    queue.extend([cancelled, wanted])
    batch, _data = await queue.get()
    assert batch == [wanted]
    queue.append(cancelled)
    waiting = asyncio.create_task(queue.get())
    await asyncio.sleep(0)
    assert not waiting.done()
    queue.append(wanted)
    batch, _data = await asyncio.wait_for(waiting, 1)
    assert batch == [wanted]


@pytest.mark.parametrize("override, attempts", [(None, 3), (0, 1)])
async def test_repeated_server_errors_keep_their_type(monkeypatch, override, attempts):
    monkeypatch.setattr("telethon.client.users.asyncio.sleep", AsyncMock())
    native = client(request_retries=2, raise_last_call_error=True)
    calls = 0

    def send(_request, ordered=False):
        nonlocal calls
        calls += 1
        reply = asyncio.get_running_loop().create_future()
        reply.set_exception(ServerError(None, "INTERNAL"))
        return reply

    sender = SimpleNamespace(send=send)
    with pytest.raises(ServerError), request_retries.set(override):
        await native._call(sender, SMALL)
    assert calls == attempts


class Sender:
    """The part of MTProtoSender the client touches after construction."""

    def __init__(self, *, connected: bool = True, reply: Any = None) -> None:
        self.connected = connected
        self.reply = reply
        self.requests: list[Any] = []
        self.auth_key = AuthKey(b"k" * 256)
        self._ping: int | None = None
        self.pings: list[int | None] = []
        self.reconnects = 0
        self._pending_state: dict[int, Any] = {}
        self._send_queue: Any = SimpleNamespace(_deque=[])
        self.disconnected_count = 0

    def is_connected(self) -> bool:
        return self.connected

    def _transport_connected(self) -> bool:
        return self.connected

    def _keepalive_ping(self, identity: int | None) -> None:
        self.pings.append(identity)
        if self._ping is None:
            self._ping = identity

    def _start_reconnect(self, _error: Exception | None) -> None:
        self.reconnects += 1

    async def connect(self, _connection: Any) -> bool:
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False
        self.disconnected_count += 1

    def send(self, request: Any, ordered: bool = False) -> asyncio.Future:
        self.requests.append(request)
        reply = asyncio.get_running_loop().create_future()
        if self.reply is not None:
            reply.set_result(self.reply)
        return reply


async def test_dead_download_connection_is_replaced_and_every_borrow_returned():
    native = client()
    dead, replacement = Sender(), Sender()
    native._create_exported_sender = AsyncMock(side_effect=[dead, replacement])
    first = await native._borrow_exported_sender(4)
    assert first is dead
    assert await native._borrow_exported_sender(4) is dead
    dead.connected = False  # Telethon gave up reconnecting.
    second = await native._borrow_exported_sender(4)
    assert second is replacement
    assert await native._borrow_exported_sender(4) is replacement
    state, pooled = native._borrowed_senders[4]
    assert pooled is replacement and state._n == 4
    for sender in (first, first, second, second):
        await native._return_exported_sender(sender)
    assert state._n == 0


async def test_read_that_gives_up_leaves_its_new_connection_to_the_next_read():
    native: Any = client()
    sender, opening = Sender(), asyncio.Event()
    native.session.set_dc(2, "127.0.0.1", 443)

    async def create(_dc_id):
        await opening.wait()
        return sender

    native._create_exported_sender = AsyncMock(side_effect=create)
    assert native.reads_directly(2) and native.reads_directly(None)
    assert not native.reads_directly(4)
    first = asyncio.create_task(native._borrow_exported_sender(4))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(native._borrow_exported_sender(4))
    opening.set()
    assert await second is sender
    native._create_exported_sender.assert_awaited_once_with(4)
    state, _sender = native._borrowed_senders[4]
    assert native.reads_directly(4) and state._n == 1


async def never_opens(_dc_id: int) -> None:
    await asyncio.Event().wait()


async def test_a_connection_that_never_opens_lets_the_next_read_try(monkeypatch):
    monkeypatch.setattr(telethon_client, "READ_CONNECT_SECONDS", 0.01)
    native: Any = client()
    sender = Sender()
    native._create_exported_sender = AsyncMock(side_effect=never_opens)
    with pytest.raises(TimeoutError):
        await native._borrow_exported_sender(4)
    native._create_exported_sender = AsyncMock(return_value=sender)
    assert await native._borrow_exported_sender(4) is sender


async def test_closing_an_account_ends_a_connection_that_is_being_opened():
    native: Any = client()
    native._sender = Sender()
    native._create_exported_sender = AsyncMock(side_effect=never_opens)
    read = asyncio.create_task(native._borrow_exported_sender(4))
    while not native._create_exported_sender.await_count:  # noqa: ASYNC110
        await asyncio.sleep(0)
    await native._disconnect()
    with pytest.raises(ConnectionError):
        await read
    assert not native._borrowing and not native._borrowed_senders


async def test_stalled_connection_is_pinged_and_replaced_only_when_silent(monkeypatch):
    now = 100.0
    monkeypatch.setattr(telethon_client.time, "monotonic", lambda: now)
    native, sender = client(), Sender()
    native._check_stalled(sender)
    assert len(sender.pings) == 1 and sender.pings[0] is not None
    native._check_stalled(sender)  # Another read of the same stall.
    assert len(sender.pings) == 1
    sender._ping = None  # The slow connection answered.
    now = 110.0
    native._check_stalled(sender)
    assert len(sender.pings) == 2
    now = 116.0
    native._check_stalled(sender)
    assert sender.pings[2] is None  # Telethon reconnects on an unanswered ping.


async def test_a_crawling_connection_is_replaced_once_in_a_while(monkeypatch):
    now = 100.0
    monkeypatch.setattr(telethon_client.time, "monotonic", lambda: now)
    native, sender = client(receive_updates=False), Sender()
    assert native.renew_connection(sender)
    assert not native.renew_connection(sender)  # Another part of the same stall.
    waits = []
    for _ in range(10):  # Each new connection is slow as well.
        asked = now
        while not native.renew_connection(sender):
            now += 1
        waits.append(now - asked)
    assert waits == [2, 4, 8, 16, 32, 64, 128, 256, 512, 600]
    now += 1201
    assert native.renew_connection(sender)
    now += 2
    assert native.renew_connection(sender)
    assert not native.renew_connection(None)  # Not connected yet.
    assert not native.renew_connection(Sender(connected=False))


async def test_a_connection_that_receives_messages_is_not_replaced():
    native: Any = client(receive_updates=True)
    native._sender = sender = Sender()
    assert not native.renew_connection(sender)
    assert native.renew_connection(Sender())  # Files of another data center.


async def test_only_a_request_given_up_after_a_while_checks_its_connection(monkeypatch):
    now = 100.0
    monkeypatch.setattr(telethon_client.time, "monotonic", lambda: now)
    native, sender = client(), Sender()
    for waited, pings in ((0.1, 0), (30, 1)):
        read = asyncio.create_task(native._call(sender, SMALL))
        while not sender.requests:  # noqa: ASYNC110 - observe the synthetic sender.
            await asyncio.sleep(0)
        now += waited
        read.cancel()
        with pytest.raises(asyncio.CancelledError):
            await read
        assert len(sender.pings) == pings
        sender.requests.clear()


@pytest.fixture
def uploads(monkeypatch):
    """A connected client whose extra connections are synthetic."""
    native: Any = client(receive_updates=False)
    native.session.set_dc(2, "127.0.0.1", 443)
    main = Sender(reply=True)
    native._sender = main
    opened: list[Sender] = []

    def create(auth_key, **_options):
        assert auth_key is main.auth_key
        sender = Sender(connected=False, reply=True)
        opened.append(sender)
        return sender

    monkeypatch.setattr(telethon_client, "MTProtoSender", create)
    monkeypatch.setattr(native, "_tune", lambda _sender: None)
    return SimpleNamespace(native=native, main=main, opened=opened)


def parts(sender: Sender) -> int:
    return sum(
        isinstance(getattr(request, "query", None), type(BIG))
        for request in sender.requests
    )


async def test_large_uploads_leave_the_main_connection_free(uploads):
    native, main, opened = uploads.native, uploads.main, uploads.opened
    assert await native(SMALL) is True  # Small files skip the extra setup.
    assert not opened and len(main.requests) == 1
    await native(BIG)
    assert len(opened) == 1 and len(main.requests) == 1
    # A second connection opens only when the first one is busy.
    opened[0].reply = None
    held = asyncio.create_task(native(BIG))
    while parts(opened[0]) < 2:  # noqa: ASYNC110 - observe the synthetic sender.
        await asyncio.sleep(0)
    await asyncio.gather(*(native(BIG) for _ in range(3)))
    assert len(opened) == 2 and parts(opened[1]) == 3
    held.cancel()
    await asyncio.gather(held, return_exceptions=True)

    for connection in native._upload_connections:
        connection.used_at = time.monotonic() - 120
    await native._clean_exported_senders()
    assert not native._upload_connections
    assert all(not sender.connected for sender in opened)


async def test_uploads_fall_back_to_the_main_connection(uploads, monkeypatch):
    native, main = uploads.native, uploads.main
    failing = Mock(connect=AsyncMock(side_effect=OSError), disconnect=AsyncMock())
    create = Mock(return_value=failing)
    monkeypatch.setattr(telethon_client, "MTProtoSender", create)
    assert await native(BIG) is True
    assert await native(BIG) is True
    assert parts(main) == 2
    create.assert_called_once()  # The failed attempt is not repeated for each part.
    failing.disconnect.assert_awaited_once()


async def test_bot_that_receives_messages_never_opens_a_second_session(uploads):
    uploads.native._no_updates = False
    await uploads.native(BIG)
    assert not uploads.opened and len(uploads.main.requests) == 1


async def test_disconnect_reports_lost_parts_as_a_connection_error(uploads):
    native = uploads.native
    await native(BIG)
    sender = uploads.opened[0]
    lost = [asyncio.get_running_loop().create_future() for _ in range(2)]
    sender._pending_state[1] = SimpleNamespace(future=lost[0])
    sender._send_queue._deque.append(SimpleNamespace(future=lost[1]))
    native._updates_handle = native._keepalive_handle = None
    await native._disconnect()
    assert not sender.connected and not native._upload_connections
    for reply in lost:
        with pytest.raises(ConnectionError):
            await reply
    main = cast(Any, uploads.main)
    assert main.disconnected_count == 1
    await native(BIG)
    assert len(uploads.opened) == 1  # Nothing reopens after the main connection.


def test_real_sender_exposes_every_private_name_used_here():
    sender = client()._sender
    for name in (
        "_state",
        "_send_queue",
        "_pending_state",
        "_ping",
        "_keepalive_ping",
        "_start_reconnect",
        "_transport_connected",
    ):
        assert hasattr(sender, name)
    assert isinstance(sender._send_queue, telethon_client._MediaPacker)
    assert sender._send_queue._state is sender._state
    assert isinstance(sender._state, telethon_client._MediaState)
    buffer = io.BytesIO()
    sender._state.write_data_as_message(buffer, bytes(functions.PingRequest(1)), True)
    assert buffer.getvalue()


def test_message_from_a_send_reply_accepts_the_installed_client():
    stored: Any = message(9, 3, channel_id=1234567890)
    stored._finish_init(client(), {}, None)
    assert stored.chat_id == -1001234567890 and stored.document.id == 9


def test_session_file_is_saved_without_waiting_for_the_disk(tmp_path):
    path = tmp_path / "storage-bot.session"
    session = SessionFile(str(path))
    session.set_dc(4, "149.154.167.92", 443)
    session.auth_key = AuthKey(b"k" * 256)
    session.save()
    assert session._execute("PRAGMA journal_mode") == ("wal",)
    # 1 is NORMAL: a save writes the log but does not wait for the disk.
    assert session._execute("PRAGMA synchronous") == (1,)

    # A killed process leaves its log behind; the next one reads both files.
    left = tmp_path / "killed"
    left.mkdir()
    for file in tmp_path.glob("storage-bot.session*"):
        shutil.copy(file, left)
    assert (left / "storage-bot.session-wal").stat().st_size
    session.close()
    # Older TGDrive versions open the same file with Telethon's own class.
    for opened in (
        SessionFile(str(left / "storage-bot.session")),
        SQLiteSession(str(path)),
    ):
        assert opened.dc_id == 4
        assert opened.auth_key == AuthKey(b"k" * 256)
        opened.close()
    assert not path.with_name(path.name + "-wal").exists()


def test_forgetting_updates_keeps_the_sign_in(tmp_path):
    path = str(tmp_path / "bot-mode.session")
    earlier = SessionFile(path)
    earlier.set_dc(4, "149.154.167.92", 443)
    earlier.auth_key = AuthKey(b"k" * 256)
    now = datetime.now(UTC)
    earlier.set_update_state(0, types.updates.State(90, 0, now, 7, 0))
    earlier.save()
    earlier.close()

    session = SessionFile(path)
    session.forget_updates()
    assert list(session.get_update_states()) == []
    assert session.auth_key == AuthKey(b"k" * 256) and session.dc_id == 4
    session.close()


def test_session_file_works_where_a_write_ahead_log_does_not(tmp_path, monkeypatch):
    class Cursor(sqlite3.Cursor):
        def execute(self, statement, *values):
            if statement == "PRAGMA journal_mode=WAL":
                raise sqlite3.OperationalError("locking protocol")
            return super().execute(statement, *values)

    monkeypatch.setattr(
        SQLiteSession,
        "_cursor",
        lambda session, original=SQLiteSession._cursor: Cursor(
            original(session).connection
        ),
    )
    session = SessionFile(str(tmp_path / "network.session"))
    session.set_dc(2, "149.154.167.51", 443)
    session.save()
    assert session._execute("PRAGMA journal_mode") == ("delete",)
    assert session._execute("PRAGMA synchronous") == (2,)
    session.close()

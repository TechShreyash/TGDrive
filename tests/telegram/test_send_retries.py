"""A failed send keeps the uploaded parts and never stores a second message."""

import asyncio
import hashlib
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from telethon import functions, types
from telethon.errors import (
    FilePartMissingError,
    FloodWaitError,
    RandomIdDuplicateError,
    ServerError,
)

from tests.media.test_telegram_cache import message
from tgdrive.media.media_scheduler import MediaScheduler
from tgdrive.telegram import clients
from tgdrive.telegram.clients import Client
from tgdrive.telegram.telethon_client import request_retries

CHANNEL = -1001234567890
PART = 512 * 1024
PAYLOAD = b"a" * PART + b"tail"
SHA256 = hashlib.sha256(PAYLOAD).hexdigest()


class Native:
    def __init__(self) -> None:
        self.parts: list[Any] = []
        self.sends: list[Any] = []
        self.outcomes: list[Any] = []
        self.get_input_entity = AsyncMock(
            return_value=types.InputPeerChannel(channel_id=1234567890, access_hash=1)
        )
        self.get_messages = AsyncMock(
            return_value=message(5, len(PAYLOAD), channel_id=1234567890)
        )
        self._self_id = 1
        self._mb_entity_cache = SimpleNamespace(get=lambda _identity: None)
        self.updates: list[Any] | None = None

    async def __call__(self, request: Any) -> Any:
        if not isinstance(request, functions.messages.SendMediaRequest):
            assert request_retries.get() == 0
            self.parts.append(request)
            return True
        self.sends.append(request)
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome == "lost":
            await asyncio.Event().wait()
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(
            updates=self.updates
            or [types.UpdateMessageID(id=77, random_id=request.random_id)],
            users=[],
            chats=[],
        )


def client(native: Native) -> Client:
    value = Client.__new__(Client)
    value.native = native  # type: ignore[assignment]
    value.name = "storage-bot-1"
    value._upload_pipeline = 4
    value._media_scheduler = MediaScheduler(limit=8, rate=100_000)
    return value


@pytest.fixture
def staged(tmp_path):
    path = tmp_path / "file.bin"
    path.write_bytes(PAYLOAD)
    return path


async def send(account: Client, path, **options: Any):
    options.setdefault("expected_sha256", SHA256)
    return await account.send_staged(
        CHANNEL,
        path,
        file_name="file.bin",
        random_id=42,
        generate_thumbnail=False,
        **options,
    )


@pytest.mark.parametrize(
    "error",
    [
        FloodWaitError(request=None, capture=5),
        ServerError(None, "INTERNAL"),
        ConnectionError("connection lost"),
    ],
    ids=["flood", "server", "connection"],
)
async def test_retry_after_a_failed_send_reuses_the_uploaded_parts(staged, error):
    native = Native()
    native.outcomes = [error]
    account = client(native)
    progress = AsyncMock()
    with pytest.raises(type(error)):
        await send(account, staged, progress=progress)
    assert len(native.parts) == 2
    progress.reset_mock()
    boundary = AsyncMock()
    assert (await send(account, staged, progress=progress, before_dispatch=boundary)).id
    assert len(native.parts) == 2  # No byte was sent twice.
    boundary.assert_awaited_once()
    progress.assert_awaited_once_with(len(PAYLOAD), len(PAYLOAD))
    first, second = native.sends
    assert first.random_id == second.random_id == 42
    assert first.media.file.id == second.media.file.id
    assert not account._unsent_files()


@pytest.mark.parametrize("change", ["checksum", "nonce", "none"])
async def test_only_the_same_verified_bytes_are_reused(staged, change):
    native = Native()
    native.outcomes = [ConnectionError("lost")]
    account = client(native)
    options: dict[str, Any] = {"expected_sha256": None} if change == "none" else {}
    with pytest.raises(ConnectionError):
        await send(account, staged, **options)
    if change == "checksum":
        staged.write_bytes(b"b" * len(PAYLOAD))
        options["expected_sha256"] = hashlib.sha256(staged.read_bytes()).hexdigest()
    elif change == "nonce":
        options["nonce"] = "0" * 32
        from tgdrive.core import encryption

        encryption.configure("e" * 64)
    await send(account, staged, **options)
    assert len(native.parts) == 4
    assert native.sends[0].media.file.id != native.sends[1].media.file.id


async def test_expired_parts_are_uploaded_again_once(staged):
    native = Native()
    native.outcomes = [
        ConnectionError("lost"),
        FilePartMissingError(request=None, capture=1),
    ]
    account = client(native)
    with pytest.raises(ConnectionError):
        await send(account, staged)
    boundary = AsyncMock()
    assert (await send(account, staged, before_dispatch=boundary)).id == 77
    assert len(native.parts) == 4
    boundary.assert_awaited_once()
    assert {request.random_id for request in native.sends} == {42}
    assert native.sends[1].media.file.id != native.sends[2].media.file.id

    native.outcomes = [FilePartMissingError(request=None, capture=1)] * 2
    with pytest.raises(FilePartMissingError):
        await send(account, staged)
    assert len(native.parts) == 8


async def test_unsent_files_are_bounded(staged, monkeypatch):
    monkeypatch.setattr(clients, "UNSENT_FILES", 2)
    native = Native()
    account = client(native)
    for identity in range(4):
        native.outcomes = [ConnectionError("lost")]
        with pytest.raises(ConnectionError):
            await account.send_staged(
                CHANNEL,
                staged,
                file_name="file.bin",
                random_id=identity,
                expected_sha256=SHA256,
                generate_thumbnail=False,
            )
    assert list(account._unsent_files()) == [2, 3]


@pytest.mark.parametrize(
    "outcome", ["lost", RandomIdDuplicateError(request=None)], ids=["lost", "in-flight"]
)
async def test_unanswered_send_is_repeated_with_the_same_identity(
    staged, monkeypatch, outcome
):
    monkeypatch.setattr(clients, "SEND_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setitem(Client._publish.__kwdefaults__, "seconds", 0.02)
    native = Native()
    native.outcomes = [outcome, outcome]
    account = client(native)
    gate, boundary = AsyncMock(), AsyncMock()
    account.bind_send_gate(gate)
    assert (await send(account, staged, before_dispatch=boundary)).id == 77
    assert len(native.sends) == 3 and len(native.parts) == 2
    assert {request.random_id for request in native.sends} == {42}
    assert gate.await_count == 3  # A repeated send still keeps the pace.
    boundary.assert_awaited_once()

    native.outcomes = ["lost"] * 3
    with pytest.raises(TimeoutError):
        await send(account, staged)


async def test_flood_wait_on_a_send_is_never_repeated_early(staged):
    native = Native()
    native.outcomes = [FloodWaitError(request=None, capture=30)]
    account = client(native)
    defer = AsyncMock()
    account.bind_send_gate(AsyncMock(), defer)
    with pytest.raises(FloodWaitError):
        await send(account, staged)
    assert len(native.sends) == 1
    assert defer.await_args is not None
    assert defer.await_args.args[0] >= time.time() + 29


@pytest.mark.parametrize("reply", ["same", "other-size", "other-id", "bare"])
async def test_reply_with_the_stored_message_saves_the_readback(staged, reply):
    native = Native()
    size = len(PAYLOAD) + (reply == "other-size")
    stored = message(
        9, size, message_id=77 + (reply == "other-id"), channel_id=1234567890
    )
    native.updates = [types.UpdateMessageID(id=77, random_id=42)]
    if reply != "bare":
        native.updates.append(types.UpdateNewChannelMessage(stored, pts=1, pts_count=1))
    sent = await send(client(native), staged)
    assert sent.id == 77 and sent.document is not None
    assert native.get_messages.await_count == (reply != "same")
    if reply == "same":
        assert sent.native.document.id == 9 and sent.native.chat_id == CHANNEL
        assert sent.document.file_size == len(PAYLOAD)


async def test_slow_link_keeps_its_parts_while_any_part_is_confirmed(
    staged, monkeypatch
):
    monkeypatch.setattr(clients, "PART_STALL_SECONDS", 0.5)
    staged.write_bytes(b"x" * (PART * 4))
    native = Native()
    order = asyncio.Lock()
    original = Native.__call__

    async def slow(request):
        if isinstance(request, functions.upload.SaveFilePartRequest):
            async with order:  # One connection confirms parts one after another.
                await asyncio.sleep(0.2)
        return await original(native, request)

    account = client(native)
    account.native = slow  # type: ignore[assignment]
    slow.get_input_entity = native.get_input_entity  # type: ignore[attr-defined]
    slow.get_messages = native.get_messages  # type: ignore[attr-defined]
    await send(account, staged, expected_sha256=None)
    assert len(native.parts) == 4  # The last part waited 0.8 s without a retry.


async def test_part_without_a_reply_is_sent_again(staged, monkeypatch):
    monkeypatch.setattr(clients, "PART_STALL_SECONDS", 0.05)
    native = Native()
    original = Native.__call__
    lost = 1

    async def unreliable(request):
        nonlocal lost
        if lost and isinstance(request, functions.upload.SaveFilePartRequest):
            lost -= 1
            await asyncio.Event().wait()
        return await original(native, request)

    account = client(native)
    account.native = unreliable  # type: ignore[assignment]
    unreliable.get_input_entity = native.get_input_entity  # type: ignore[attr-defined]
    unreliable.get_messages = native.get_messages  # type: ignore[attr-defined]
    async with asyncio.timeout(2):
        await send(account, staged)
    assert sorted(part.file_part for part in native.parts) == [0, 1]
    assert account._media_scheduler.timeouts == 1


async def test_window_grows_on_a_steady_link_and_leaves_room_for_reads(staged):
    staged.write_bytes(b"x" * (PART * 80))
    native = Native()
    original = Native.__call__
    active = peak = 0
    peaks = []
    full = asyncio.Event()

    async def measured(request):
        nonlocal active, peak
        if not isinstance(request, functions.upload.SaveBigFilePartRequest):
            return await original(native, request)
        active += 1
        peak = max(peak, active)
        peaks.append(peak)
        if peak == 6:
            full.set()
        try:
            if request.file_part >= 17:
                # Sixteen confirmed parts have opened the window by two.
                await asyncio.wait_for(full.wait(), 5)
            elif request.file_part >= 4:
                await asyncio.sleep(0.005)
            return await original(native, request)
        finally:
            active -= 1

    account = client(native)
    account.native = measured  # type: ignore[assignment]
    measured.get_input_entity = native.get_input_entity  # type: ignore[attr-defined]
    measured.get_messages = native.get_messages  # type: ignore[attr-defined]
    await send(account, staged, expected_sha256=None)
    assert max(peaks[:8]) <= 4  # It starts at the configured pipeline.
    assert peak == 6  # Two of the eight request slots stay free.

"""Offline contracts for the real Telethon request types used by the adapter."""

from __future__ import annotations

import asyncio
import gc
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest
from telethon import events, functions, types
from telethon.errors import (
    FileReferenceExpiredError,
    FileReferenceInvalidError,
    FilerefUpgradeNeededError,
)

from tgdrive.core import encryption
from tgdrive.media import media_scheduler
from tgdrive.media.media_scheduler import MediaScheduler
from tgdrive.telegram import clients
from tgdrive.telegram.bot_commands import BotCommandRouter
from tgdrive.telegram.clients import Client, TelegramMessage
from tgdrive.transfers.bandwidth import FileBandwidth, PayloadBudget

MIB = 1024**2
CHANNEL = -1001234567890


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,media,handler",
    [
        ("/start", False, "_help"),
        ("Help", False, "_help"),
        ("Choose folder", False, "_set_folder"),
        ("/set_folder@mybot Projects", False, "_set_folder"),
        ("/folders", False, "_set_folder"),
        ("Current folder", False, "_current_folder"),
        ("/cancel", False, "_cancel"),
        ("Projects", False, "_folder_query"),
        ("   ", False, "_folder_query"),
        ("Choose folder", True, "_file"),
        ("Help", True, "_file"),
    ],
)
async def test_bot_transport_routes_menu_commands_and_media_captions(
    text, media, handler
):
    native = SimpleNamespace(add_event_handler=Mock())
    client = transport_client(native)
    handlers = {
        name: AsyncMock()
        for name in (
            "_help",
            "_set_folder",
            "_current_folder",
            "_cancel",
            "_folder_query",
            "_file",
            "_unauthorized",
        )
    }
    mode = SimpleNamespace(allows=lambda user_id: user_id == 1, **handlers)
    client.register_bot(cast(Any, mode))
    dispatch = native.add_event_handler.call_args_list[0].args[0]
    message = native_message()
    message.raw_text = text
    if not media:
        message.file = None
    event = SimpleNamespace(is_private=True, sender_id=1, message=message)
    await dispatch(event)
    handlers[handler].assert_awaited_once()
    assert sum(item.await_count for item in handlers.values()) == 1

    event.is_private = False
    await dispatch(event)
    assert sum(item.await_count for item in handlers.values()) == 1
    event.is_private, event.sender_id = True, 999
    await dispatch(event)
    handlers["_unauthorized"].assert_awaited_once()
    assert sum(item.await_count for item in handlers.values()) == 2


async def test_a_link_with_a_preview_picture_is_not_an_imported_file():
    link = types.Message(
        id=5,
        peer_id=types.PeerUser(1),
        date=None,
        message="https://example.com/page",
        media=types.MessageMediaWebPage(
            types.WebPage(
                id=1,
                url="https://example.com/page",
                display_url="example.com",
                hash=0,
                photo=types.Photo(
                    id=2,
                    access_hash=3,
                    file_reference=b"",
                    date=None,
                    sizes=[types.PhotoSize("x", 10, 10, 100)],
                    dc_id=2,
                ),
            )
        ),
    )
    message = TelegramMessage(transport_client(SimpleNamespace()), link)
    assert message.photo is None and message.document is None
    reply = AsyncMock()
    message.reply_text = reply  # type: ignore[method-assign]
    router = BotCommandRouter(
        folder_settings=cast(Any, None),
        get_transfers=lambda: None,
        operation_id=cast(Any, None),
    )
    await router.folder_query(None, message)
    assert reply.await_args is not None
    assert "Upload from URL" in reply.await_args.args[0]
    message.text = "hello"
    await router.folder_query(None, message)
    assert "Upload from URL" not in reply.await_args.args[0]


@pytest.mark.asyncio
async def test_bot_transport_routes_buttons_from_private_chats_only():
    native = SimpleNamespace(add_event_handler=Mock())
    client = transport_client(native)
    mode = SimpleNamespace(_button=AsyncMock())
    client.register_bot(cast(Any, mode))
    press, trigger = native.add_event_handler.call_args_list[1].args
    assert isinstance(trigger, events.CallbackQuery)
    await press(SimpleNamespace(is_private=False))
    mode._button.assert_not_awaited()
    event = SimpleNamespace(is_private=True)
    await press(event)
    mode._button.assert_awaited_once_with(client, event)


@pytest.mark.asyncio
async def test_command_menu_is_set_for_private_chats():
    native = AsyncMock()
    client = transport_client(native)
    await client.set_commands([("help", "Show how to use this bot")])
    [request] = native.await_args_list[0].args
    assert isinstance(request, functions.bots.SetBotCommandsRequest)
    assert isinstance(request.scope, types.BotCommandScopeUsers)
    assert [(row.command, row.description) for row in request.commands] == [
        ("help", "Show how to use this bot")
    ]


@pytest.mark.asyncio
async def test_bot_transport_returns_editable_replies_and_preserves_literal_text():
    sent = native_message()
    sent.edit = AsyncMock()
    original = native_message()
    original.reply = AsyncMock(return_value=sent)
    client = transport_client(SimpleNamespace())
    message = TelegramMessage(client, original)
    reply = await message.reply_text("Saving <file>…", reply_markup="menu")
    assert isinstance(reply, TelegramMessage)
    original.reply.assert_awaited_once_with(
        "Saving <file>…", buttons="menu", parse_mode=None
    )
    await reply.edit_text("Saved <file>", reply_markup="new buttons")
    sent.edit.assert_awaited_once_with(
        "Saved <file>", buttons="new buttons", parse_mode=None
    )


@pytest.mark.asyncio
async def test_bot_transport_opt_in_html_preserves_explicit_buttons():
    sent = native_message()
    sent.edit = AsyncMock()
    original = native_message()
    original.reply = AsyncMock(return_value=sent)
    client = transport_client(SimpleNamespace())
    message = TelegramMessage(client, original)
    reply = await message.reply_text(
        "<b>Receiving</b> · 42%", reply_markup="menu", parse_mode="html"
    )
    original.reply.assert_awaited_once_with(
        "<b>Receiving</b> · 42%", buttons="menu", parse_mode="html"
    )
    await reply.edit_text("<b>Saved ✓</b>", reply_markup="folder", parse_mode="html")
    sent.edit.assert_awaited_once_with(
        "<b>Saved ✓</b>", buttons="folder", parse_mode="html"
    )


def native_message(message_id: int = 77) -> Any:
    return SimpleNamespace(
        id=message_id,
        chat_id=CHANNEL,
        sender_id=1,
        raw_text="caption",
        photo=None,
        file=SimpleNamespace(size=3, name="file.bin"),
    )


class NativeTransport:
    delete_messages: AsyncMock

    def __init__(self) -> None:
        self.requests: list[Any] = []
        self.get_input_entity = AsyncMock(
            return_value=types.InputPeerChannel(channel_id=123, access_hash=456)
        )
        self.get_messages = AsyncMock(return_value=native_message())
        self.fail_first = False

    async def __call__(self, request: Any) -> Any:
        self.requests.append(request)
        if self.fail_first and len(self.requests) == 1:
            raise ConnectionError("synthetic ambiguous send")
        return SimpleNamespace(
            updates=[types.UpdateMessageID(id=77, random_id=request.random_id)]
        )


def transport_client(native: Any) -> Client:
    client = Client.__new__(Client)
    client.name = "storage-bot-123456"
    client.native = native
    client._upload_parts = AsyncMock(
        side_effect=[
            types.InputFileBig(id=1, parts=1, name="file.bin"),
            types.InputFileBig(id=2, parts=1, name="file.bin"),
        ]
    )
    return client


@pytest.mark.asyncio
async def test_an_unpublished_upload_sends_encrypted_parts_and_no_message(
    tmp_path: Path,
) -> None:
    requests = []

    class Transport:
        async def __call__(self, request):
            requests.append(request)
            return True

    client = Client.__new__(Client)
    client.native = cast(Any, Transport())
    client._media_scheduler = MediaScheduler()
    client.configure_transport(upload_pipeline=2, request_limit=8, parts_per_second=48)
    staged = tmp_path / "file.bin"
    # Shorter than the upload, so it is read again from its start.
    staged.write_bytes(b"a" * MIB + b"b" * 7)
    done = []
    nonce = encryption.new_nonce()
    size = 3 * MIB // 2
    await client.send_unpublished(
        staged, size=size, nonce=nonce, progress=lambda sent, _: done.append(sent)
    )
    # No request that would make a message of the parts.
    assert {type(request) for request in requests} == {
        functions.upload.SaveFilePartRequest
    }
    sent = b"".join(
        request.bytes for request in sorted(requests, key=lambda item: item.file_part)
    )
    repeated = b"a" * MIB + b"b" * 7 + b"a" * (MIB // 2 - 7)
    assert sent == encryption.crypt(nonce, 0, repeated)
    assert done[-1] == size


@pytest.mark.asyncio
async def test_send_replays_real_raw_request_with_the_persisted_random_id(
    tmp_path: Path,
) -> None:
    native = NativeTransport()
    native.fail_first = True
    client = transport_client(native)
    staged = tmp_path / "file.bin"
    staged.write_bytes(b"abc")
    operation_id = -(2**62) + 123
    progress = AsyncMock()
    with pytest.raises(ConnectionError, match="ambiguous"):
        await client.send_staged(
            CHANNEL,
            staged,
            file_name="file.bin",
            random_id=operation_id,
            progress=progress,
        )
    sent = await client.send_staged(
        CHANNEL, staged, file_name="file.bin", random_id=operation_id, progress=progress
    )

    assert sent.id == 77
    assert len(native.requests) == 2
    assert all(
        isinstance(value, functions.messages.SendMediaRequest)
        for value in native.requests
    )
    assert [value.random_id for value in native.requests] == [operation_id] * 2
    assert [value.media.file.id for value in native.requests] == [1, 2]
    assert all(value.silent for value in native.requests)
    assert all(
        isinstance(value.media, types.InputMediaUploadedDocument)
        and value.media.force_file
        for value in native.requests
    )
    assert native.requests[-1].media.attributes == [
        types.DocumentAttributeFilename(file_name="file.bin")
    ]
    assert all(
        call.kwargs["progress"] is progress
        for call in cast(AsyncMock, client._upload_parts).await_args_list
    )
    native.get_messages.assert_awaited_once_with(CHANNEL, ids=77)


@pytest.mark.parametrize("pause_during_read", [False, True])
async def test_upload_pipeline_reduction_drains_parts_before_admitting_more(
    tmp_path, monkeypatch, pause_during_read
):
    sent = [asyncio.Event() for _ in range(3)]
    first_collected = asyncio.Event()
    release = [asyncio.Event() for _ in range(3)]
    reads = count()
    read_started = asyncio.Event()
    resume_read = asyncio.Event()
    read_finished = asyncio.Event()
    submitted = []

    class MultipartTransport(NativeTransport):
        async def __call__(self, request: Any) -> Any:
            if isinstance(request, functions.upload.SaveFilePartRequest):
                index = request.file_part
                submitted.append(index)
                sent[index].set()
                await release[index].wait()
                return True
            return await super().__call__(request)

    async def progress(acknowledged, _length):
        if acknowledged == MIB // 2:
            first_collected.set()

    async def read_part(call, *args):
        if pause_during_read and next(reads) == 1:
            read_started.set()
            await resume_read.wait()
            read_finished.set()
        return call(*args)

    clock = count()
    monkeypatch.setattr(clients, "_worker", read_part)
    monkeypatch.setattr(
        media_scheduler, "time", SimpleNamespace(monotonic=lambda: next(clock))
    )
    client = Client.__new__(Client)
    client.native = cast(Any, MultipartTransport())
    client._media_scheduler = MediaScheduler()
    client.configure_transport(upload_pipeline=2, request_limit=8, parts_per_second=48)
    staged = tmp_path / "file.bin"
    staged.write_bytes(b"a" * (3 * MIB // 2))

    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        send = tasks.create_task(
            client.send_staged(
                CHANNEL,
                staged,
                file_name=staged.name,
                random_id=17,
                progress=progress,
                generate_thumbnail=False,
            )
        )
        try:
            await sent[0 if pause_during_read else 1].wait()
            if pause_during_read:
                await read_started.wait()
            client.configure_transport(
                upload_pipeline=1, request_limit=8, parts_per_second=48
            )
            if pause_during_read:
                resume_read.set()
                await read_finished.wait()
                expected = [0]
            else:
                release[0].set()
                await first_collected.wait()
                expected = [0, 1]
            # Give the producer's newly scheduled RPC, if any, one turn to run.
            await asyncio.sleep(0)
            assert submitted == expected
        finally:
            resume_read.set()
            for part in release:
                part.set()

    assert send.result().id == 77
    assert submitted == [0, 1, 2]


async def test_native_bot_download_uses_live_shared_payload_limit():
    first_progress = asyncio.Event()
    allow_next_report = asyncio.Event()
    second_report = asyncio.Event()
    reported = []

    async def download(_message, *, file, progress_callback):
        await progress_callback(512, 1536)
        first_progress.set()
        await allow_next_report.wait()
        second_report.set()
        await progress_callback(1536, 1536)
        return file

    limits = FileBandwidth()
    limits.download = PayloadBudget(clock=lambda: 0.0)
    client = transport_client(SimpleNamespace(download_media=download))
    client.bind_bandwidth(limits)

    async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
        result = tasks.create_task(
            client.download_media(
                native_message(),
                file_name="photo.part",
                progress=lambda size, _: reported.append(size),
            )
        )
        try:
            await first_progress.wait()
            await limits.configure(None, 1024)
            allow_next_report.set()
            await second_report.wait()
            assert reported == [512]
            assert limits.snapshot()["download"]["waiting"] == 1
        finally:
            allow_next_report.set()
            await limits.configure(None, None)

    assert result.result() == "photo.part"
    assert reported == [512, 1536]
    assert limits.snapshot()["download"]["admitted_bytes"] == 1536


@pytest.mark.asyncio
async def test_send_document_preserves_explicit_operation_id(tmp_path: Path) -> None:
    client = transport_client(SimpleNamespace())
    client.send_staged = AsyncMock(return_value="confirmed")
    staged = tmp_path / "checkpoint.json"
    result = await client.send_document(
        CHANNEL, staged, file_name="drive.json", random_id=999
    )
    assert result == "confirmed"
    client.send_staged.assert_awaited_once_with(
        CHANNEL, staged, file_name="drive.json", random_id=999, progress=None
    )


@pytest.mark.asyncio
async def test_copy_and_delete_keep_public_transport_contracts() -> None:
    native = NativeTransport()
    native.delete_messages = AsyncMock(return_value=2)
    client = transport_client(native)
    media = types.InputMediaDocument(
        id=types.InputDocument(id=12, access_hash=34, file_reference=b"fresh")
    )
    original = SimpleNamespace(media=media, raw_text="literal <caption>")
    copied = await client.copy_media(CHANNEL, original, random_id=456)
    request = native.requests[0]
    assert copied.id == 77
    assert isinstance(request, functions.messages.SendMediaRequest)
    assert request.random_id == 456 and request.media is media
    assert request.message == "literal <caption>"
    assert await client.delete_messages(CHANNEL, [77, 78]) == 2
    native.delete_messages.assert_awaited_once_with(CHANNEL, [77, 78], revoke=True)


class DownloadIterator:
    def __init__(self, steps: list[Any]) -> None:
        self.steps = iter(steps)
        self.closed = False

    def __aiter__(self) -> DownloadIterator:
        return self

    async def __anext__(self) -> bytes:
        value = next(self.steps, None)
        if value is None:
            raise StopAsyncIteration
        if isinstance(value, BaseException):
            raise value
        return value

    async def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_type",
    [FileReferenceExpiredError, FileReferenceInvalidError, FilerefUpgradeNeededError],
)
async def test_stream_refresh_resumes_after_partial_buffer_without_duplication(
    error_type: Any,
) -> None:
    stale, refreshed = native_message(), native_message()
    first = DownloadIterator([b"a" * (MIB // 2), error_type(request=None)])
    second = DownloadIterator([b"b" * (MIB // 2), b"unused"])
    native = SimpleNamespace(
        iter_download=Mock(side_effect=[first, second]),
        get_messages=AsyncMock(return_value=refreshed),
    )
    client = transport_client(native)
    chunks = [part async for part in client.stream_media(stale, limit=1, offset=3)]
    assert chunks == [b"a" * (MIB // 2) + b"b" * (MIB // 2)]
    calls = native.iter_download.call_args_list
    assert [call.kwargs["offset"] for call in calls] == [3 * MIB, 3 * MIB + MIB // 2]
    assert all(call.kwargs["request_size"] == 512 * 1024 for call in calls)
    assert calls[1].args[0] is refreshed
    native.get_messages.assert_awaited_once_with(CHANNEL, ids=77)
    assert first.closed and second.closed


@pytest.mark.asyncio
async def test_a_stream_can_read_the_same_blocks_again_and_count_the_parts() -> None:
    native = SimpleNamespace(
        iter_download=Mock(
            side_effect=lambda *_, offset, **__: DownloadIterator(
                [bytes([offset // MIB]) * (MIB // 2) for _ in range(2)]
            )
        )
    )
    parts: list[int] = []
    chunks = [
        part[0]
        async for part in transport_client(native).stream_media(
            native_message(), limit=2, offset=1, repeat=3, progress=parts.append
        )
    ]
    assert chunks == [1, 2, 1, 2, 1, 2]
    assert parts == [MIB // 2] * 12


@pytest.mark.asyncio
async def test_read_parts_leave_memory_at_once() -> None:
    """Without waiting until Python looks for objects that refer to themselves."""

    def read(*_arguments: Any, **_options: Any) -> DownloadIterator:
        return DownloadIterator([bytes(MIB // 2), bytes(MIB // 2)])

    def finished() -> set[asyncio.Task[Any]]:
        # Not isinstance: it asks an object, and weak proxies of other tests can be dead.
        found = (o for o in gc.get_objects() if issubclass(type(o), asyncio.Task))
        return {item for item in found if item.done()}

    client = transport_client(SimpleNamespace(iter_download=read))
    gc.collect()
    gc.disable()
    earlier = finished()  # Of other tests.
    try:
        async for _ in client.stream_media(
            native_message(), limit=30, offset=0, use_cache=False
        ):
            pass
        await asyncio.sleep(0)
        assert len(finished() - earlier) < 5
    finally:
        gc.enable()


@pytest.mark.asyncio
async def test_removed_message_is_a_visible_stream_failure() -> None:
    stream = DownloadIterator([FileReferenceExpiredError(request=None)])
    native = SimpleNamespace(
        iter_download=Mock(return_value=stream),
        get_messages=AsyncMock(return_value=None),
    )
    client = transport_client(native)
    with pytest.raises(FileNotFoundError, match="removed"):
        _ = [
            part
            async for part in client.stream_media(native_message(), limit=1, offset=0)
        ]
    assert stream.closed


@pytest.mark.asyncio
async def test_reference_refresh_retry_is_bounded_and_closes_each_iterator() -> None:
    streams = [
        DownloadIterator([FileReferenceExpiredError(request=None)]) for _ in range(3)
    ]
    native = SimpleNamespace(
        iter_download=Mock(side_effect=streams),
        get_messages=AsyncMock(return_value=native_message()),
    )
    client = transport_client(native)
    with pytest.raises(FileReferenceExpiredError):
        _ = [
            part
            async for part in client.stream_media(native_message(), limit=1, offset=0)
        ]
    assert native.get_messages.await_count == 2
    assert all(stream.closed for stream in streams)


@pytest.mark.asyncio
async def test_large_download_offset_is_not_truncated_to_32_bits() -> None:
    stream = DownloadIterator([b"tail"])
    native = SimpleNamespace(iter_download=Mock(return_value=stream))
    chunks = [
        part
        async for part in transport_client(native).stream_media(
            native_message(), limit=1, offset=4096
        )
    ]
    assert chunks == [b"tail"]
    assert native.iter_download.call_args.kwargs["offset"] == 4 * 1024**3
    assert stream.closed


@pytest.mark.asyncio
async def test_bot_chat_messages_are_html_without_previews_and_control_sound():
    replies = [
        types.UpdateShortSentMessage(id=41, pts=1, pts_count=1, date=None),
        types.Updates(
            updates=[types.UpdateMessageID(id=42, random_id=9)],
            users=[],
            chats=[],
            date=None,
            seq=0,
        ),
    ]
    native = AsyncMock(side_effect=replies)
    native.get_input_entity.return_value = types.InputPeerUser(7, 1)
    native.build_reply_markup = Mock(return_value="markup")
    client = transport_client(native)
    options: Any = {"buttons": "open", "silent": True, "random_id": 9}
    assert await client.send_chat(7, "<b>Hi</b>", **options) == 41
    assert await client.send_chat(7, "<b>Hi</b>", **options) == 42
    for call in native.await_args_list:
        [request] = call.args
        # The same request identity makes Telegram store only one message.
        assert request.random_id == 9 and request.message == "Hi"
        assert isinstance(request.entities[0], types.MessageEntityBold)
        assert request.silent and request.no_webpage
        assert request.reply_markup == "markup"
    await client.edit_chat(7, 41, "<b>Bye</b>")
    native.edit_message.assert_awaited_once_with(
        7, 41, "<b>Bye</b>", buttons=None, parse_mode="html", link_preview=False
    )

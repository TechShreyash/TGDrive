"""Files identified by the catalog need Telegram only for missing blocks."""

import asyncio
import hashlib
import time

import pytest

from tests.media.test_multipart_streaming import MultipartClient, stream
from tests.media.test_streaming import response_body
from tests.support.media_fixtures import build_parts
from tgdrive.media import media_metadata
from tgdrive.media.media_policy import MediaCachePolicy
from tgdrive.media.media_reader import BLOCK, media_cache_for
from tgdrive.media.port import (
    StoredDocument,
    TelegramFileNotFound,
    block_identity_for,
    stored_document,
)
from tgdrive.media.posters import load_poster
from tgdrive.media.preloading import PreloadManager
from tgdrive.telegram.client_pool import ClientPool

CHANNEL = -100123


async def test_catalog_and_message_give_the_same_block_keys():
    size = 2 * BLOCK + 5
    client = MultipartClient([b"x" * size])
    pool = ClientPool([client])
    message = await client.get_messages(-1000000000123, message_ids=101)
    stored = stored_document(
        pool, -1000000000123, {"message_id": 101, "document_id": 9001, "size": size}
    )
    assert stored is not None
    for index in range(4):
        # Blocks cached before this change stay usable.
        assert block_identity_for(pool, stored, index) == block_identity_for(
            pool, message, index
        )
    last = stored.block(2)
    assert last is not None and last[1] == 5
    assert stored.block(3) is None


async def test_cached_file_is_served_while_every_account_is_rate_limited():
    contents = [b"a" * BLOCK + b"first", b"second"]
    client = MultipartClient(contents)
    pool = ClientPool([client])
    await pool.start()
    try:
        whole = b"".join(contents)
        assert await response_body(await stream(pool, contents)) == whole
        await pool.defer_client(client.name, time.time() + 600)
        client.fetches.clear()
        client.reads.clear()
        async with asyncio.timeout(2):
            response = await stream(pool, contents, f"bytes={BLOCK - 2}-{BLOCK + 6}")
            assert await response_body(response) == whole[BLOCK - 2 : BLOCK + 7]
        assert client.fetches == client.reads == []
        assert (await pool.health()).active_leases == 0
    finally:
        await media_cache_for(pool).close()
        await pool.stop()


async def test_seeks_reuse_the_message_and_a_failed_read_fetches_it_again():
    contents = [b"a" * (4 * BLOCK)]
    client = MultipartClient(contents)
    pool = ClientPool([client])
    await pool.start()
    try:
        for index in range(3):
            response = await stream(
                pool, contents, f"bytes={index * BLOCK}-{index * BLOCK + 3}"
            )
            assert await response_body(response) == b"aaaa"
        assert client.fetches == [101]

        async def fail_once(_message, _index):
            client.before_chunk = None
            raise OSError("synthetic stalled read")

        client.before_chunk = fail_once
        response = await stream(pool, contents, f"bytes={3 * BLOCK}-{3 * BLOCK + 3}")
        assert await response_body(response) == b"aaaa"
        assert client.fetches == [101, 101]
    finally:
        await media_cache_for(pool).close()
        await pool.stop()


@pytest.mark.parametrize("failure", ["missing", "size", "replacement"])
async def test_first_missing_block_checks_the_message_once_before_headers(failure):
    contents = [b"abc"]
    client = MultipartClient(contents)
    if failure == "missing":
        client.contents.clear()
    elif failure == "size":
        client.sizes[101] += 1
    else:
        client.document_ids[101] += 1
    pool = ClientPool([client])
    await pool.start()
    try:
        began = time.monotonic()
        with pytest.raises(TelegramFileNotFound):
            await stream(pool, contents)
        # A definite answer is not retried like a transport failure.
        assert time.monotonic() - began < 1
        assert client.fetches == [101] and client.reads == []
        assert (await pool.health()).active_leases == 0
    finally:
        await media_cache_for(pool).close()
        await pool.stop()


async def test_user_account_without_the_message_falls_back_to_a_bot():
    contents = [b"abc"]
    user = MultipartClient(contents, name="user")
    user.contents.clear()
    bot = MultipartClient(contents, name="bot")
    pool = ClientPool([bot], [user])
    await pool.start()
    try:
        assert await response_body(await stream(pool, contents)) == b"abc"
        assert user.fetches == bot.fetches == [101]
    finally:
        await media_cache_for(pool).close()
        await pool.stop()


async def test_parts_without_a_document_id_are_still_validated_first():
    contents = [b"abc"]
    client = MultipartClient(contents)
    pool = ClientPool([client])
    await pool.start()
    parts = build_parts(contents, identities=False)
    try:
        for expected in ([101], [101, 101]):
            response = await stream(pool, contents, parts=parts)
            assert await response_body(response) == b"abc"
            assert client.fetches == expected
    finally:
        await media_cache_for(pool).close()
        await pool.stop()


async def test_recent_messages_expire_and_stay_bounded(monkeypatch):
    class Account:
        def __init__(self):
            self.calls = []

        async def get_messages(self, _channel, *, message_ids):
            self.calls.append(message_ids)
            return object()

    media_metadata._RECENT.clear()
    monkeypatch.setattr(media_metadata, "MAX_RECENT_MESSAGES", 2)
    first, second = Account(), Account()
    message = await media_metadata.get_recent_message(first, CHANNEL, 1)
    assert await media_metadata.get_recent_message(first, CHANNEL, 1) is message
    # Accounts never share a message: its access hash belongs to one of them.
    assert await media_metadata.get_recent_message(second, CHANNEL, 1) is not message
    await media_metadata.get_recent_message(second, CHANNEL, 2)
    assert len(media_metadata._RECENT) == 2
    assert await media_metadata.get_recent_message(first, CHANNEL, 1) is not message
    assert first.calls == [1, 1]
    monkeypatch.setattr(media_metadata, "RECENT_MESSAGE_SECONDS", 0)
    await media_metadata.get_recent_message(second, CHANNEL, 3)
    await media_metadata.get_recent_message(second, CHANNEL, 3)
    assert second.calls == [1, 2, 3, 3]
    assert len(media_metadata._RECENT) <= 2
    media_metadata._RECENT.clear()


async def test_preparing_a_cached_file_asks_telegram_for_nothing():
    contents = [b"a" * BLOCK, b"b" * BLOCK]
    client = MultipartClient(contents)
    pool = ClientPool([client])
    await pool.start()
    manager = PreloadManager(
        pool, policy=MediaCachePolicy(disk_max_bytes=0, min_free_bytes=0)
    )
    try:
        assert await response_body(await stream(pool, contents)) == b"".join(contents)
        client.fetches.clear()
        client.reads.clear()
        job = await manager.prepare(
            channel_id=-100,
            message_id=101,
            size=2 * BLOCK,
            parts=build_parts(contents),
        )
        await asyncio.gather(*manager._tasks.values())
        assert manager._jobs[job["id"]]["state"] == "ready"
        assert client.fetches == client.reads == []
    finally:
        await manager.close()
        await pool.stop()


async def test_preview_image_loads_while_a_cold_download_is_running(tmp_path):
    image = b"\xff\xd8\xff" + b"i" * 100 + b"\xff\xd9"
    client = MultipartClient([b"x" * (8 * BLOCK), image])
    pool = ClientPool([client], media_per_bot=3)
    await pool.start()
    started, release = asyncio.Event(), asyncio.Event()

    async def hold_the_download(message_id, _index):
        if message_id == 101:
            started.set()
            await release.wait()

    client.before_chunk = hold_the_download
    parts = build_parts([b"x" * (8 * BLOCK)])

    async def authorize():
        pass

    async def download():
        response = await stream(
            pool, [b"x" * (8 * BLOCK)], parts=parts, download=True, name="big.bin"
        )
        return await response_body(response)

    task = asyncio.create_task(download())
    try:
        async with asyncio.timeout(5):
            await started.wait()
            poster = await load_poster(
                pool=pool,
                channel_id=-100,
                poster={
                    "message_id": 102,
                    "document_id": 9002,
                    "size": len(image),
                    "sha256": hashlib.sha256(image).hexdigest(),
                },
                directory=tmp_path,
                authorize=authorize,
            )
        assert poster is not None and poster.content == image
        assert not task.done()
        release.set()
        assert await asyncio.wait_for(task, 5) == b"x" * (8 * BLOCK)
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await media_cache_for(pool).close()
        await pool.stop()


def test_a_stored_document_never_stands_in_for_a_photo():
    pool = ClientPool([])
    photo = StoredDocument(CHANNEL, 101, 9001, 10)

    class Photo:
        def block_identity(self, _message, _index=0):
            return ((CHANNEL, 101, "photo", 9001, "y", 10, 0), 10)

    assert stored_document(pool, CHANNEL, {"message_id": 1, "size": 1}) is None
    with pytest.raises(TelegramFileNotFound, match="replaced"):
        photo.check(Photo(), object())

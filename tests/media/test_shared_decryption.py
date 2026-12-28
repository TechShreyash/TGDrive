"""Blocks are decrypted once, beside the event loop, and never reach the disk."""

from __future__ import annotations

import asyncio
import dataclasses
import random
import threading
from collections import Counter
from typing import Any, cast

import pytest

from tests.media.test_cache_policy import key
from tests.media.test_media_scheduler import wait_until
from tests.media.test_pooled_media import account
from tests.support.media_fixtures import build_parts
from tgdrive.core import encryption, sizing, workers
from tgdrive.media import media_reader
from tgdrive.media.logical_media import part_ranges, read_logical_range
from tgdrive.media.media_policy import MediaCachePolicy
from tgdrive.media.media_reader import BLOCK, MediaReadCache, stream_pooled_media
from tgdrive.media.ranges import ByteRange
from tgdrive.telegram.client_pool import ClientPool

CHANNEL = -100123


@pytest.fixture(params=[1, 4], ids=["one CPU", "four CPUs"])
def cpus(request, monkeypatch):
    workers.close_worker_pools()
    sizes = dataclasses.replace(sizing.current(), cpu_threads=request.param)
    monkeypatch.setattr(sizing, "_sizes", sizes)
    monkeypatch.setattr(media_reader, "_effective_memory", lambda value: value)
    yield request.param
    workers.close_worker_pools()


@pytest.fixture
def threads(monkeypatch):
    """Several CPUs, however many this machine has."""
    workers.close_worker_pools()
    sizes = dataclasses.replace(sizing.current(), cpu_threads=4)
    monkeypatch.setattr(sizing, "_sizes", sizes)
    monkeypatch.setattr(media_reader, "_effective_memory", lambda value: value)
    yield
    workers.close_worker_pools()


@pytest.fixture
def decryptions(monkeypatch):
    """How often each offset was decrypted."""
    counts: Counter[int] = Counter()
    original = encryption.crypt

    def counted(nonce, offset, data):
        counts[offset] += 1
        return original(nonce, offset, data)

    monkeypatch.setattr(encryption, "crypt", counted)
    return counts


class Document:
    """One encrypted document behind a real client pool and read cache."""

    def __init__(self, directory, size, **policy):
        self.plain = random.Random(size).randbytes(size)
        self.nonce = encryption.new_nonce()
        self.stored = encryption.crypt(self.nonce, 0, self.plain)
        (part,) = build_parts([self.plain])
        self.part = part | {"message_id": 77, "document_id": 1, "nonce": self.nonce}
        self.client = account("bot", self.stored)
        self.pool = ClientPool([self.client], media_cache_dir=directory)
        self.directory = directory
        self.cache = MediaReadCache(
            directory,
            MediaCachePolicy(
                **{
                    "memory_max_bytes": 64 * BLOCK,
                    "disk_max_bytes": 64 * BLOCK,
                    "min_free_bytes": 0,
                    **policy,
                }
            ),
        )

    async def __aenter__(self):
        await self.pool.start()
        return self

    async def __aexit__(self, *_):
        await self.cache.close()
        assert self.cache.scratch.used == self.cache.fill_slots.used == 0
        assert not self.cache.memory.flights
        await self.pool.stop()

    def stream(self, start=0, end=None, **options):
        end = self.part["size"] if end is None else end
        selected = ByteRange(start, end - 1, self.part["size"], is_partial=True)
        return read_logical_range(
            self.pool,
            CHANNEL,
            part_ranges([self.part], selected),
            cache=self.cache,
            **options,
        )

    async def read(self, start=0, end=None, **options):
        return b"".join([chunk async for chunk in self.stream(start, end, **options)])


@pytest.mark.parametrize("memory", [0, 64 * BLOCK])
async def test_every_range_of_an_encrypted_file_is_exact(tmp_path, cpus, memory):
    size = 3 * BLOCK + 12_345
    edges = [0, 1, 15, 16, 17, BLOCK - 1, BLOCK, BLOCK + 1, 2 * BLOCK + 7, size - 1]
    rng = random.Random(7)
    ranges = [(start, end + 1) for start in edges for end in edges if start <= end]
    ranges += [
        (start, rng.randint(start + 1, size))
        for start in (rng.randrange(size) for _ in range(40))
    ]
    async with Document(tmp_path, size, memory_max_bytes=memory) as document:
        # From Telegram, then from the disk or RAM, many at the same time.
        for _ in range(2):
            results = await asyncio.gather(
                *(document.read(start, end) for start, end in ranges)
            )
            for (start, end), data in zip(ranges, results, strict=True):
                assert data == document.plain[start:end], (start, end)
    assert ("cpu" in workers.worker_pools_snapshot()) is (cpus > 1)


async def test_viewers_of_one_block_share_its_decryption(tmp_path, cpus, decryptions):
    async with Document(tmp_path, 4 * BLOCK) as document:
        decryptions.clear()
        pages = await asyncio.gather(*(document.read() for _ in range(12)))
        assert set(pages) == {document.plain}
        assert (
            await document.read(BLOCK + 5, 3 * BLOCK)
            == document.plain[BLOCK + 5 : 3 * BLOCK]
        )
        assert decryptions == dict.fromkeys(range(0, 4 * BLOCK, BLOCK), 1)
        # Without the copy in RAM, the encrypted file on disk is opened again.
        await document.cache.flush()
        for held in list(document.cache.memory.entries):
            document.cache.memory.discard(held)
        requests = dict(document.client.native.requests)
        assert await document.read() == document.plain
        assert document.client.native.requests == requests
        assert decryptions == dict.fromkeys(range(0, 4 * BLOCK, BLOCK), 2)


async def test_only_encrypted_bytes_are_written_to_the_disk(tmp_path, cpus):
    async with Document(tmp_path, 3 * BLOCK) as document:
        assert await document.read() == document.plain
        await document.cache.flush()
        files = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
        blocks = [
            document.stored[start : start + BLOCK]
            for start in range(0, 3 * BLOCK, BLOCK)
        ]
        assert all(any(block in data for data in files) for block in blocks)
        for start in range(0, 3 * BLOCK, BLOCK // 4):
            sample = document.plain[start : start + 64]
            assert not any(sample in data for data in files)


async def test_rows_that_disagree_about_the_nonce_never_share_a_block(tmp_path, cpus):
    cache = MediaReadCache(tmp_path, MediaCachePolicy(min_free_bytes=0))
    stored = bytes(BLOCK)

    async def remote():
        return stored

    async def read(nonce):
        return await cache.get(key(0, BLOCK), BLOCK, remote, nonce=nonce)

    try:
        nonces = ["1" * 32, "2" * 32, None]
        for _ in range(2):
            pages = await asyncio.gather(*(read(nonce) for nonce in nonces))
            assert pages == [encryption.crypt(nonce, 0, stored) for nonce in nonces]
        assert len(cache.memory.entries) == 3
        await cache.clear()
        assert not cache.memory.entries
    finally:
        await cache.close()


class HeldDecryption:
    """Hold decryption of chosen offsets in its worker thread."""

    def __init__(self, monkeypatch, *offsets):
        self.entered, self.release = threading.Event(), threading.Event()
        self.finished: list[int] = []
        original = encryption.crypt

        def crypt(nonce, offset, data):
            if offset in offsets:
                self.entered.set()
                assert self.release.wait(5)
            result = original(nonce, offset, data)
            self.finished.append(offset)
            return result

        monkeypatch.setattr(encryption, "crypt", crypt)


async def test_a_closed_stream_keeps_its_memory_until_decryption_ends(
    tmp_path, monkeypatch, threads
):
    async with Document(tmp_path, 2 * BLOCK, disk_max_bytes=0) as document:
        held = HeldDecryption(monkeypatch, 0)
        reader = asyncio.create_task(document.read(0, BLOCK))
        try:
            await wait_until(held.entered.is_set)
            for _ in range(3):
                reader.cancel()
                await asyncio.sleep(0.01)
            # The thread still holds the block, so its reservation must stay.
            assert not reader.done()
            assert document.cache.scratch.used == document.cache.fill_slots.used == 1
        finally:
            held.release.set()
        with pytest.raises(asyncio.CancelledError):
            await reader
        assert held.finished == [0]
        assert document.cache.scratch.used == document.cache.fill_slots.used == 0
        assert await document.read() == document.plain


async def test_blocks_stay_in_order_when_an_early_one_decrypts_last(
    tmp_path, monkeypatch, threads
):
    async with Document(tmp_path, 6 * BLOCK, disk_max_bytes=0) as document:
        held = HeldDecryption(monkeypatch, BLOCK)
        chunks = []

        async def read():
            async for chunk in document.stream():
                chunks.append(chunk)

        reader = asyncio.create_task(read())
        try:
            await wait_until(lambda: 2 * BLOCK in held.finished)
            assert len(chunks) == 1
        finally:
            held.release.set()
        await reader
        assert b"".join(chunks) == document.plain


async def test_a_slow_reader_limits_how_much_is_decrypted(
    tmp_path, threads, decryptions
):
    async with Document(tmp_path, 32 * BLOCK, scratch_max_bytes=4 * BLOCK) as document:
        decryptions.clear()
        stream = document.stream(transfer="download")
        assert await anext(stream) == document.plain[:BLOCK]
        for _ in range(20):
            await asyncio.sleep(0.005)
        assert document.cache.scratch.used <= document.cache.scratch.limit == 4
        assert sum(decryptions.values()) <= document.cache.scratch.limit
        assert workers.worker_pools_snapshot()["cpu"]["waiting"] == 0
        await stream.aclose()


async def test_access_is_checked_after_a_block_was_decrypted(
    tmp_path, monkeypatch, threads
):
    allowed = True

    async def authorize():
        if not allowed:
            raise PermissionError("Share access denied")

    async with Document(tmp_path, 2 * BLOCK, disk_max_bytes=0) as document:
        held = HeldDecryption(monkeypatch, 0)
        reader = asyncio.create_task(document.read(authorize=authorize))
        try:
            await wait_until(held.entered.is_set)
            allowed = False
        finally:
            held.release.set()
        with pytest.raises(PermissionError):
            await reader


async def test_the_last_block_of_a_damaged_file_is_withheld(tmp_path, cpus):
    async with Document(tmp_path, 2 * BLOCK) as document:
        document.part["sha256"] = "0" * 64
        received = []
        with pytest.raises(OSError, match="checksum"):
            async for chunk in document.stream():
                received.append(chunk)
        assert received == [document.plain[:BLOCK]]


async def test_direct_streams_decrypt_like_pooled_ones(cpus):
    plain = random.Random(1).randbytes(2 * BLOCK + 100)
    nonce = encryption.new_nonce()
    client = account("direct", encryption.crypt(nonce, 0, plain))
    message = await client.get_messages(CHANNEL, message_ids=77)
    stream = stream_pooled_media(
        cast(Any, object()),  # No pooled reads, as in callers that bring one client.
        client,
        message,
        channel=CHANNEL,
        offset=1,
        limit=2,
        nonce=nonce,
    )
    assert b"".join([chunk async for chunk in stream]) == plain[BLOCK:]

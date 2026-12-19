from __future__ import annotations

import asyncio
from typing import cast
from unittest.mock import AsyncMock

import pytest

from tests.media.test_pooled_media import account
from tgdrive.media.file_range import read_range
from tgdrive.media.media_reader import BLOCK
from tgdrive.media.media_scheduler import effective_priority, media_priority
from tgdrive.media.previews import lease_media
from tgdrive.telegram.client_pool import ClientPool


@pytest.mark.asyncio
@pytest.mark.parametrize("background", [False, True])
async def test_cold_file_range_uses_single_account_slot_without_nested_reservation(
    tmp_path, background
):
    payload = b"a" * BLOCK + b"file tail"
    client = account("only-bot", payload)
    metadata = cast(AsyncMock, client.get_messages).side_effect
    priorities = []

    def fetch(*args, **kwargs):
        priorities.append(effective_priority(media_priority.get()))
        return metadata(*args, **kwargs)

    client.get_messages = AsyncMock(side_effect=fetch)
    pool = ClientPool([client], media_per_bot=1, media_cache_dir=tmp_path)
    await pool.start()
    try:
        result = await asyncio.wait_for(
            read_range(
                pool,
                -1000000000123,
                {"message_id": 77, "size": len(payload)},
                11,
                len(payload) - 11,
                AsyncMock(),
                background=background,
            ),
            2,
        )
        assert result == payload[11:]
        assert priorities == ["preload" if background else "demand"]
        assert media_priority.get() == "demand"
        assert client.native.requests and client.native.peak == 1
        assert not pool._origin._waiters and not pool._origin._active
        assert all(row.active_leases == 0 for row in await pool.status())
    finally:
        await pool.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [OSError("metadata failed"), asyncio.CancelledError()]
)
async def test_background_metadata_failure_releases_lease_and_priority(error):
    client = account("only-bot", b"file")

    async def fail(*_args, **_kwargs):
        assert effective_priority(media_priority.get()) == "preload"
        raise error

    client.get_messages = AsyncMock(side_effect=fail)
    pool = ClientPool([client], media_per_bot=1)
    await pool.start()
    try:
        with pytest.raises(type(error)):
            async with lease_media(pool, -1000000000123, 77, background=True):
                pytest.fail("Failed metadata cannot yield a media lease")
        assert media_priority.get() == "demand"
        assert not pool._origin._waiters and not pool._origin._active
        assert all(row.active_leases == 0 for row in await pool.status())
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_background_part_lease_ignores_playback_transfer_priority():
    from tgdrive.media.logical_media import PartLease

    client = account("only-bot", b"file")
    metadata = cast(AsyncMock, client.get_messages).side_effect
    priorities = []

    def fetch(*args, **kwargs):
        priorities.append(effective_priority(media_priority.get()))
        return metadata(*args, **kwargs)

    client.get_messages = AsyncMock(side_effect=fetch)
    pool = ClientPool([client], media_per_bot=1)
    await pool.start()
    try:
        lease = await PartLease(
            pool,
            -1000000000123,
            {"message_id": 77, "size": 4},
            background=True,
            transfer="playback",
        ).open()
        await lease.close()
        assert priorities == ["preload"]
    finally:
        await pool.stop()


@pytest.mark.asyncio
async def test_single_part_range_size_mismatch_raises_conflict_error(tmp_path):
    from tgdrive.media.port import MediaConflictError

    client = account("only-bot", b"short")
    pool = ClientPool([client], media_per_bot=1, media_cache_dir=tmp_path)
    await pool.start()
    try:
        with pytest.raises(MediaConflictError, match="changed"):
            await read_range(
                pool,
                -1000000000123,
                {"message_id": 77, "size": 100},
                0,
                5,
                AsyncMock(),
            )
    finally:
        await pool.stop()

"""Unit tests for the extracted MediaBlockIndex and stream_pipeline seams."""

from __future__ import annotations

import asyncio
import json

import pytest

from tgdrive.media.block_index import MediaBlockIndex, _encode_index
from tgdrive.media.media_cache import DiskMediaCache
from tgdrive.media.media_policy import MediaCachePolicy
from tgdrive.media.media_reader import BLOCK, MediaReadCache


def test_media_block_index_registers_prunes_and_clears(tmp_path):
    disk = DiskMediaCache(tmp_path, max_bytes=16 * BLOCK, ttl=60, min_free_bytes=0)
    index = MediaBlockIndex(tmp_path, disk, min_free_bytes=0)
    file_id = index.register_file(
        channel_id=-1001,
        message_id=42,
        size=2 * BLOCK,
        name="sample.bin",
        purpose="original",
    )
    key0 = (-1001, 42, "doc", 99, 2 * BLOCK, 0)
    key1 = (-1001, 42, "doc", 99, 2 * BLOCK, 1)
    index.register_block(key0, BLOCK)
    index.register_block(key1, BLOCK)
    index.record_download(key0)
    assert index.files[file_id]["last_download"] > 0
    assert set(index.keys_for_file(file_id)) == {key0, key1}

    index.prune({key0})
    assert list(index.blocks) == [key0]

    removed = index.clear_entries(file_id)
    assert removed == [key0]
    assert not index.files
    assert not index.blocks


def test_media_read_cache_exposes_public_stream_interface(tmp_path):
    cache = MediaReadCache(
        tmp_path,
        MediaCachePolicy(memory_max_bytes=4 * BLOCK, min_free_bytes=0),
    )
    assert cache.active_streams == 0
    cache.begin_stream()
    assert cache.active_streams == 1
    cache.end_stream()
    assert cache.active_streams == 0
    assert cache.fill_priority((-1001, 1, "doc", 1, 10, 0)) is None
    cache.refresh_capacity(force=True)
    asyncio.run(cache.close())


@pytest.mark.asyncio
async def test_stream_pipeline_has_no_private_cache_attribute_access():
    import pathlib

    source = pathlib.Path("tgdrive/media/stream_pipeline.py").read_text()
    for forbidden in (
        "active_cache._fill_priorities",
        "active_cache._refresh_capacity",
        "active_cache._active_streams",
    ):
        assert forbidden not in source


@pytest.mark.parametrize("count", [0, 1, 1000, 2500])
def test_a_large_index_is_encoded_in_steps_without_changing_the_file(
    monkeypatch, count
):
    value = {
        "files": [{"name": 'a "quoted" name é'}],
        "blocks": [{"key": [number, 1.5], "size": BLOCK} for number in range(count)],
    }
    expected = json.dumps(value, separators=(",", ":")).encode()
    longest = 0
    dumps = json.dumps

    def counted(rows, **options):
        nonlocal longest
        longest = max(longest, len(rows))
        return dumps(rows, **options)

    monkeypatch.setattr("tgdrive.media.block_index.json.dumps", counted)
    assert _encode_index(value) == expected
    assert longest <= 1000

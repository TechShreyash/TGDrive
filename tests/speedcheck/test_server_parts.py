"""Each server part returns a value, and leaves the drive and disk as they were."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend, new_store
from tgdrive.speedcheck import server_parts
from tgdrive.storage.mongo import MongoBackend

MIB = server_parts.MIB


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(server_parts, "PROCESSOR_SECONDS", 0.005)
    monkeypatch.setattr(server_parts, "CACHE_READ_SECONDS", 0.005)


@pytest.fixture
def halt():
    return threading.Event()


def ids(stages):
    return [stage["id"] for stage in stages]


def compressed_backend(wanted, offered) -> Any:
    backend = cast(Any, FakeMongoBackend())
    backend.client.options = SimpleNamespace(
        pool_options=SimpleNamespace(
            _compression_settings=SimpleNamespace(compressors=wanted)
        )
    )
    backend.client.admin = SimpleNamespace(
        command=lambda request: {
            "compression": [name for name in request["compression"] if name in offered]
        }
    )
    return backend


def test_database_part_saves_only_the_ownership_check(halt, monkeypatch):
    backend = FakeMongoBackend()
    fenced = []
    monkeypatch.setattr(backend, "fence", fenced.append)
    stages = server_parts.measure_database(cast(MongoBackend, backend), halt)
    assert ids(stages) == ["database_answer", "database_change"]
    assert len(fenced) == 10
    assert not backend.db.collections or all(
        not collection.rows for collection in backend.db.collections.values()
    )


@pytest.mark.parametrize(
    ("wanted", "offered", "active"),
    [
        (["zstd", "zlib"], ["zlib"], "zlib"),
        (["zstd", "zlib"], ["zlib", "zstd"], "zstd"),
        (["zstd"], [], None),
        ([], ["zstd"], None),
    ],
)
def test_compression_is_what_both_sides_support(halt, wanted, offered, active):
    backend = compressed_backend(wanted, offered)
    assert server_parts.database_compression(backend) == active
    answer = server_parts.measure_database(backend, halt)[0]
    assert answer["readings"]["compression"] == active


def test_pymongo_still_has_the_compression_settings():
    from pymongo import MongoClient

    with MongoClient(
        "mongodb://synthetic.invalid", connect=False, compressors="zstd"
    ) as client:
        options = client.options.pool_options
        assert options._compression_settings
        assert options._compression_settings.compressors == ["zstd"]


def test_disk_part_removes_its_file_and_respects_the_size(tmp_path, halt):
    stages = server_parts.measure_disk(tmp_path, 2 * MIB, halt)
    assert ids(stages) == ["disk_write", "disk_read", "disk_sync"]
    assert stages[0]["readings"]["test_mib"] == 2
    assert stages[1]["readings"]["test_mib"] == 2
    assert not list(tmp_path.iterdir())


def test_a_cancelled_check_stops_writing(tmp_path, halt):
    halt.set()
    stages = server_parts.measure_disk(tmp_path, 64 * MIB, halt)
    assert stages[0]["readings"]["test_mib"] == 1


def test_disk_part_removes_its_file_after_a_failure(tmp_path, halt, monkeypatch):
    def full(_descriptor, _block):
        raise OSError("synthetic full disk")

    monkeypatch.setattr(server_parts.os, "write", full)
    with pytest.raises(OSError, match="synthetic"):
        server_parts.measure_disk(tmp_path, 2 * MIB, halt)
    assert not list(tmp_path.iterdir())


def test_processor_memory_and_cache_parts(tmp_path, halt):
    assert ids(server_parts.measure_processor(halt)) == ["processor"]
    memory = server_parts.measure_memory(
        {"cache_memory_bytes": 5 * MIB, "telegram_media_per_bot": 3}
    )
    assert memory[0]["readings"]["cache_memory_mib"] == 5
    assert "telegram_media_per_bot" not in str(memory)
    cache = server_parts.measure_cache(tmp_path / "cache", 2 * MIB, halt)
    assert ids(cache) == ["cache_read"]


def test_memory_without_a_reading_is_left_out(monkeypatch):
    monkeypatch.setattr(
        server_parts,
        "memory_snapshot",
        lambda: {"available_bytes": None, "limit_bytes": None, "scope": "unavailable"},
    )
    assert server_parts.measure_memory({}) == []


def test_page_part_reads_the_drive_without_changing_it(halt):
    store = new_store()
    folder = store.create_folder("/", "album")
    store.add_file("/" + folder["id"], "april.txt", 5, 3)
    revision = store.revision
    asked = []
    stages = server_parts.measure_pages(store, lambda: asked.append(1), halt)
    assert ids(stages) == ["page_folder", "page_search", "page_status"]
    assert len(asked) == server_parts.PAGE_RUNS
    assert store.revision == revision


def test_slow_work_is_measured_once(halt):
    runs = server_parts._repeat(lambda: threading.Event().wait(0.02), 5, 0.01, halt)
    assert len(runs) == 1 and runs[0] >= 20

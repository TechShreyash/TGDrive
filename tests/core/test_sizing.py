"""One place chooses all sizes from the server that TGDrive really has."""

import dataclasses
import itertools
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.conftest import detect_server
from tgdrive.core import sizing
from tgdrive.core.sizing import GIB, MIB, Server, choose

SMALL = Server(cores=1, memory_bytes=512 * MIB)
SMALL_WITH_DATABASE = Server(cores=1, memory_bytes=GIB, memory_shared=True)
NORMAL = Server(cores=2, memory_bytes=4 * GIB, memory_shared=True)
MEDIUM = Server(cores=8, memory_bytes=16 * GIB)
LARGE = Server(cores=32, memory_bytes=128 * GIB)
SERVERS = {
    "half a core": Server(cores=0.5, memory_bytes=512 * MIB),
    "small": SMALL,
    "small with a database": SMALL_WITH_DATABASE,
    "normal": NORMAL,
    "normal with a container limit": Server(cores=2, memory_bytes=2 * GIB),
    "medium": MEDIUM,
    "large": LARGE,
    "many cores, little memory": Server(32, 2 * GIB, False, 256),
    "unknown": Server(),
}


@pytest.mark.parametrize("name", SERVERS)
def test_everything_at_once_fits_the_memory_that_tgdrive_may_use(name):
    server = SERVERS[name]
    sizes = choose(server)
    memory = server.memory_bytes or sizing.ASSUMED_MEMORY
    # The smallest server keeps one of everything, which leaves less room.
    share = 0.95 if memory < GIB else 0.9
    if server.memory_shared:
        share = 0.65
    assert sizes.planned_bytes <= memory * share

    threads = sizes.io_threads + sizes.write_threads + sizes.hash_threads
    threads += sizes.cpu_threads
    separate = (
        sizing.APP_BYTES
        + (threads + 3 * sizes.disk_threads) * sizing.THREAD_BYTES
        + sizes.hash_threads * sizing.HASH_BYTES
        + sizes.transfers * sizing.TRANSFER_BYTES
        + min(2 * sizes.transfers, sizes.chunk_receivers) * sizing.CHUNK_BYTES
        + sizes.range_connections * sizing.CONNECTION_BYTES
        + sizes.cache_bytes
        + sizes.stream_bytes * sizing.STREAM_COPIES
        + sizes.image_cache_bytes * 3
        + sizes.block_cache_bytes
        + sizes.listing_cache_bytes
        + sizes.helper_bytes
        + sizes.torrent_bytes
    )
    assert sizes.planned_bytes == int(separate)
    assert all(value > 0 for value in dataclasses.asdict(sizes).values())


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        (
            SMALL,
            {
                "io_threads": 16,
                "hash_threads": 1,
                "cpu_threads": 1,
                "transfers": 2,
                "chunk_receivers": 2,
                "checksums": 1,
                "previews": 1,
                "archive_jobs": 1,
                "preload_jobs": 1,
                "cache_bytes": 8 * MIB,
                "stream_bytes": 16 * MIB,
            },
        ),
        (
            NORMAL,
            # Never less than the fixed numbers that TGDrive had before.
            {
                "io_threads": 32,
                "write_threads": 4,
                "hash_threads": 2,
                "cpu_threads": 2,
                "disk_threads": 4,
                "transfers": 2,
                "checksums": 2,
                "previews": 1,
                "archive_jobs": 2,
                "preload_jobs": 2,
                "background_reads": 2,
                "range_connections": 16,
                "database_connections": 40,
                "media_queue": 256,
                "access_grants": 512,
            },
        ),
        (
            LARGE,
            {
                "io_threads": 96,
                "hash_threads": 16,
                "cpu_threads": 32,
                "transfers": 32,
                "checksums": 16,
                "previews": 16,
                "archive_jobs": 16,
                "preload_jobs": 16,
                "background_reads": 16,
                "range_connections": 128,
                "media_queue": 4096,
            },
        ),
    ],
)
def test_reference_servers(server, expected):
    sizes = choose(server)
    assert {name: getattr(sizes, name) for name in expected} == expected


def test_the_documented_sizes_are_the_chosen_ones():
    guide = Path(__file__).parents[2] / "docs/performance.md"
    section = guide.read_text().split("## Sizes for your server")[1]
    rows = [
        [cell.strip() for cell in line.strip("|\n").split("|")[1:]]
        for line in section.split("\n## ")[0].splitlines()
        if line.startswith("| ")
    ][2:]

    def size(value):
        return f"{value // GIB} GiB" if value >= GIB else f"{value // MIB} MiB"

    servers = [choose(server) for server in (SMALL, NORMAL, LARGE)]
    expected = [
        ["io_threads", "hash_threads", "cpu_threads", "disk_threads"],
        ["database_connections"],
        ["transfers", "chunks", "checksums", "previews", "archive_jobs"],
        ["preload_jobs", "range_connections", "media_queue"],
        ["cache_bytes", "stream_bytes", "helper_bytes", "torrent_bytes"],
    ]
    names = [name for group in expected for name in group]
    assert len(rows) == len(names)
    for name, row in zip(names, rows, strict=True):
        if name == "chunks":
            values = [min(2 * s.transfers, s.chunk_receivers) for s in servers]
        else:
            values = [getattr(s, name) for s in servers]
        shown = size if name.endswith("_bytes") else "{:,}".format
        assert row == [shown(value) for value in values], name


def test_a_normal_server_keeps_at_least_the_memory_it_had():
    sizes = choose(NORMAL)
    assert sizes.cache_bytes >= 256 * MIB
    assert sizes.stream_bytes >= 256 * MIB
    assert sizes.stream_start_bytes == 32 * MIB
    assert sizes.block_cache_bytes >= 24 * MIB


def test_more_of_a_server_never_means_less_work():
    steps = [
        Server(cores, memory * GIB)
        for cores, memory in ((1, 1), (2, 2), (2, 4), (4, 8), (8, 16), (32, 128))
    ]
    for smaller, larger in itertools.pairwise(steps):
        before = dataclasses.asdict(choose(smaller))
        after = dataclasses.asdict(choose(larger))
        assert all(after[name] >= before[name] for name in before)


def test_a_container_limit_below_the_host_decides():
    host = Server(cores=32, memory_bytes=128 * GIB, memory_shared=True)
    limited = dataclasses.replace(host, memory_bytes=2 * GIB, memory_shared=False)
    assert choose(limited).planned_bytes < 2 * GIB
    assert choose(limited).cache_bytes < choose(host).cache_bytes // 10


def test_a_task_limit_leaves_room_for_helper_programs():
    sizes = choose(Server(32, 128 * GIB, max_tasks=256))
    pools = sizes.io_threads + sizes.write_threads + 3 * sizes.disk_threads
    pools += sizes.cpu_threads
    # Every password check starts four threads of its own.
    assert pools + 5 * sizes.hash_threads < 200


def test_the_owners_number_of_transfers_wins():
    automatic = SimpleNamespace(max_concurrent_transfers=None)
    chosen = SimpleNamespace(max_concurrent_transfers=9)
    assert sizing.transfer_slots(automatic) == sizing.current().transfers == 2
    assert sizing.transfer_slots(chosen) == 9
    assert sizing.archive_slots(chosen) == sizing.current().archive_jobs
    assert sizing.chunk_slots(automatic) == 4
    assert sizing.chunk_slots(chosen) == sizing.current().chunk_receivers == 16
    chosen.max_concurrent_transfers = 1
    assert sizing.archive_slots(chosen) == 1


def test_disk_shares_follow_the_disk():
    assert sizing.disk_cache_bytes(0) == 10 * GIB
    assert sizing.disk_cache_bytes(500 * GIB) == 50 * GIB
    assert sizing.disk_cache_bytes(20_000 * GIB) == 100 * GIB
    assert sizing.staging_bytes(0) == 16 * GIB
    assert sizing.staging_bytes(2000 * GIB) == 1000 * GIB
    assert sizing.preview_disk_bytes(0) == 512 * MIB
    assert sizing.preview_disk_bytes(10_000 * GIB) == 8 * GIB


def test_a_changed_limit_is_noticed_once(monkeypatch):
    before = sizing.current()
    assert not sizing.refresh()
    monkeypatch.setattr(sizing, "detect", lambda: MEDIUM)
    assert sizing.refresh()
    assert sizing.current() == choose(MEDIUM) != before
    assert not sizing.refresh()


@pytest.mark.parametrize(
    ("source", "shared"), [("cgroup_v2", False), ("proc_meminfo", True)]
)
def test_detection_knows_whether_the_memory_is_shared(monkeypatch, source, shared):
    memory = {"limit_bytes": 2 * GIB, "limit_source": source}
    monkeypatch.setattr(sizing, "memory_snapshot", lambda: memory)
    monkeypatch.setattr(sizing, "cpu_snapshot", lambda: {"capacity_cores": 0.5})
    monkeypatch.setattr(sizing, "_task_limit", lambda: 256)
    assert detect_server() == Server(0.5, 2 * GIB, shared, 256)


@pytest.mark.parametrize(("text", "expected"), [("256\n", 256), ("max\n", None)])
def test_the_task_limit_comes_from_the_cgroup(tmp_path, monkeypatch, text, expected):
    monkeypatch.setattr(sizing, "cgroup_directories", lambda *_: [tmp_path])
    (tmp_path / "pids.max").write_text(text)
    assert sizing._task_limit(tmp_path, tmp_path) == expected


def test_the_startup_line_and_the_snapshot_name_the_server():
    line = sizing.describe()
    assert "CPU cores: 2" in line
    assert "4.0 GiB shared with other programs" in line
    assert "2 transfers" in line
    report = sizing.snapshot()
    assert report["server"]["memory_bytes"] == 4 * GIB
    assert report["sizes"]["database_connections"] == 40


@pytest.mark.parametrize("name", SERVERS)
def test_one_large_picture_leaves_room_for_the_app_and_viewers(name):
    server = SERVERS[name]
    sizes = choose(server)
    memory = server.memory_bytes or sizing.ASSUMED_MEMORY
    assert sizes.lone_helper_bytes >= sizes.helper_bytes
    assert sizes.lone_helper_bytes + sizing.APP_BYTES + sizes.stream_bytes < memory

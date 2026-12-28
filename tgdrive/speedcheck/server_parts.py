"""Measure MongoDB, the processor, the disk and page answers inside the server.

Every function here blocks, runs in a worker thread, and stops early when ``halt``
is set or its own time is over. None of them changes the drive: the only database
write is the ownership check that starts every catalog change.
"""

from __future__ import annotations

import hashlib
import os
import statistics
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tgdrive.core import encryption
from tgdrive.core.system_resources import cpu_snapshot, memory_snapshot
from tgdrive.media.media_cache import DiskMediaCache
from tgdrive.speedcheck.report import Report, format_value, measured, rounded

if TYPE_CHECKING:
    from tgdrive.storage.mongo import MongoBackend
    from tgdrive.storage.mongo_store import MongoStore

MIB = 1024 * 1024
KIB = 1024
# Slow disks and databases still give a result after this many seconds.
PART_SECONDS = 6.0
PROCESSOR_SECONDS = 0.3
CACHE_READ_SECONDS = 1.0
PAGE_RUNS = 5
PAGE_SECONDS = 4.0


def _repeat(
    work: Callable[[], object], times: int, seconds: float, halt: threading.Event
) -> list[float]:
    """Milliseconds of each run; at least one run, fewer when they are slow."""
    results: list[float] = []
    ends = time.perf_counter() + seconds
    while len(results) < times and not (results and halt.is_set()):
        started = time.perf_counter()
        work()
        finished = time.perf_counter()
        results.append((finished - started) * 1000)
        if finished >= ends:
            break
    return results


def database_compression(backend: MongoBackend) -> str | None:
    """The method that this connection and the server agreed on, if any."""
    options = backend.client.options.pool_options
    settings = getattr(options, "_compression_settings", None)
    wanted = list(getattr(settings, "compressors", None) or ())
    if not wanted:
        return None
    offered = backend.client.admin.command({"hello": 1, "compression": wanted})
    return next((name for name in offered.get("compression") or () if name), None)


def database_version(backend: MongoBackend) -> str | None:
    with suppress(Exception):
        return str(backend.client.server_info()["version"])
    return None


def measure_database(backend: MongoBackend, halt: threading.Event) -> list[Report]:
    backend.ping()  # The first one may open a connection.
    answers = _repeat(backend.ping, 20, PART_SECONDS / 2, halt)
    compression = None
    with suppress(Exception):
        compression = database_compression(backend)
    answer = statistics.median(answers)
    stages = [
        measured(
            "database_answer",
            answer,
            f"Traffic is compressed with {compression}."
            if compression
            else "Traffic is not compressed. A nearby database does not need it.",
            slowest_ms=rounded(max(answers)),
            compression=compression,
        )
    ]
    # The ownership check starts every change of the catalog. It is saved like a
    # real change, and it leaves nothing that would have to be removed.
    changes = _repeat(
        lambda: backend.transaction(backend.fence), 10, PART_SECONDS / 2, halt
    )
    stages.append(
        measured(
            "database_change",
            statistics.median(changes),
            "The time until MongoDB confirmed one saved change.",
            slowest_ms=rounded(max(changes)),
        )
    )
    return stages


def _throughput(work: Callable[[], object], halt: threading.Event) -> float:
    """MiB per second of ``work``, which handles one MiB."""
    count, started = 0, time.perf_counter()
    while True:
        work()
        count += 1
        elapsed = time.perf_counter() - started
        if elapsed >= PROCESSOR_SECONDS or halt.is_set():
            return count / elapsed


def measure_processor(halt: threading.Event) -> list[Report]:
    """The work on every byte of an upload, on one core."""
    import cryptg

    block, nonce = os.urandom(MIB), encryption.new_nonce()
    key, start = os.urandom(32), os.urandom(32)
    encrypted = _throughput(lambda: encryption.crypt(nonce, 0, block), halt)
    checked = _throughput(lambda: hashlib.sha256(block).digest(), halt)
    # Telegram's own protocol encrypts every part once more.
    packed = _throughput(lambda: cryptg.encrypt_ige(block, key, start), halt)
    combined = 1 / (1 / encrypted + 1 / checked + 1 / packed)
    cores = cpu_snapshot()["capacity_cores"]
    return [
        measured(
            "processor",
            combined,
            f"One core can handle {format_value(combined, 'MiB/s')} of uploads. "
            + (
                f"TGDrive may use {cores:g} {'core' if cores == 1 else 'cores'}."
                if cores
                else "The number of usable cores is unknown."
            ),
            file_encryption_mib_per_second=rounded(encrypted),
            checksum_mib_per_second=rounded(checked),
            telegram_encryption_mib_per_second=rounded(packed),
        )
    ]


def measure_memory(tuning: dict[str, Any]) -> list[Report]:
    """The limits as TGDrive sees them, with the budgets it derived from them."""
    memory = memory_snapshot()
    available, limit = memory["available_bytes"], memory["limit_bytes"]
    if available is None:
        return []
    budgets = {
        name.removesuffix("_bytes") + "_mib": round(value / MIB)
        for name, value in tuning.items()
        if name in {"cache_memory_bytes", "cache_disk_bytes", "staging_budget_bytes"}
    }
    return [
        measured(
            "memory",
            available / MIB,
            f"TGDrive may use {format_value(limit / MIB, 'MiB')} of memory in total."
            if limit
            else "",
            limit_mib=round(limit / MIB) if limit else None,
            scope=memory["scope"],
            **budgets,
        )
    ]


def measure_disk(directory: Path, size: int, halt: threading.Event) -> list[Report]:
    """Write, confirm and read back one temporary file of random bytes."""
    path = directory / "disk.bin"
    block = os.urandom(MIB)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        written, started = 0, time.perf_counter()
        while written < size and time.perf_counter() - started < PART_SECONDS:
            os.write(descriptor, block)
            written += MIB
            if halt.is_set():
                break
        os.fsync(descriptor)
        write_seconds = time.perf_counter() - started
        # Read from the disk instead of the memory of the operating system.
        with suppress(OSError, AttributeError):
            os.posix_fadvise(descriptor, 0, 0, os.POSIX_FADV_DONTNEED)
        os.lseek(descriptor, 0, os.SEEK_SET)
        read, started = 0, time.perf_counter()
        while data := os.read(descriptor, MIB):
            read += len(data)
            if halt.is_set() or time.perf_counter() - started >= PART_SECONDS:
                break
        read_seconds = time.perf_counter() - started
        small = block[: 4 * KIB]

        def confirm() -> None:
            os.pwrite(descriptor, small, 0)
            os.fsync(descriptor)

        syncs = _repeat(confirm, 20, 2.0, halt)
    finally:
        os.close(descriptor)
        path.unlink(missing_ok=True)
    return [
        measured(
            "disk_write",
            written / MIB / write_seconds,
            "Uploads wait on this disk until Telegram has them.",
            test_mib=written // MIB,
        ),
        measured("disk_read", read / MIB / read_seconds, test_mib=read // MIB),
        measured(
            "disk_sync",
            statistics.median(syncs),
            "TGDrive waits for this before it calls received bytes safe.",
            slowest_ms=rounded(max(syncs)),
        ),
    ]


def measure_cache(directory: Path, size: int, halt: threading.Event) -> list[Report]:
    """Read checked and decrypted blocks through a separate media cache.

    The drive's own cache is not touched, so no cached file is lost.
    """
    cache = DiskMediaCache(directory, max_bytes=2 * size, ttl=3600)
    nonce, block = encryption.new_nonce(), os.urandom(MIB)
    blocks = 0
    started = time.perf_counter()
    while blocks < size // MIB and time.perf_counter() - started < PART_SECONDS:
        if halt.is_set():
            break
        if not cache.write(("speedcheck", blocks), block):
            raise OSError("The test block could not be saved")
        blocks += 1
    read, started = 0, time.perf_counter()
    while blocks and not (read and halt.is_set()):
        data = cache.read(("speedcheck", read % blocks), MIB)
        if data is None:
            raise OSError("The test block could not be read")
        encryption.crypt(nonce, 0, data)
        read += 1
        if time.perf_counter() - started >= CACHE_READ_SECONDS:
            break
    rate = read / (time.perf_counter() - started)
    return [
        measured(
            "cache_read",
            rate,
            f"Enough for about {max(1, int(rate * 8.388608 / 6)):,} viewers at "
            "6 Mbps, if the connection of the server allows it.",
            test_mib=blocks,
        )
    ]


def measure_pages(
    store: MongoStore, read_status: Callable[[], object], halt: threading.Event
) -> list[Report]:
    """Time the database work and preparation of three common pages."""

    def folder() -> None:
        page = store.list_page("/", limit=100)
        store.mark_shared(page["items"])

    def search() -> None:
        store.mark_shared(store.search_page("a", limit=50)["items"])

    stages = []
    for part, work in (
        ("page_folder", folder),
        ("page_search", search),
        ("page_status", read_status),
    ):
        runs = _repeat(work, PAGE_RUNS, PAGE_SECONDS, halt)
        stages.append(
            measured(part, statistics.median(runs), slowest_ms=rounded(max(runs)))
        )
    return stages

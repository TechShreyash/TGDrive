"""How much work this server can do at once. Every pool, cache and queue asks here.

TGDrive measures the CPU cores and memory it may really use, including container
limits, and derives all sizes from them, so nobody has to tune a drive. A value
that the owner sets still wins. Telegram's own limits are not here: they protect
the accounts and do not depend on the server.

Thread pools, connections and the preview image caches keep their size until the
next start. The governor measures again while TGDrive runs, so the media caches,
helper programs and automatic transfers follow a changed container limit.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tgdrive.core.system_resources import (
    cgroup_directories,
    cpu_snapshot,
    memory_snapshot,
)

logger = logging.getLogger(__name__)
MIB = 1024**2
GIB = 1024**3

# Memory that each kind of work was measured to need, rounded up.
APP_BYTES = 160 * MIB  # The running app with all libraries and an open drive.
THREAD_BYTES = MIB // 4
HASH_BYTES = 64 * MIB  # One Argon2 password check.
CHUNK_BYTES = 10 * MIB  # An 8 MiB upload chunk in a buffer that grows.
TRANSFER_BYTES = 4 * MIB  # The parts that a transfer sends to Telegram.
CONNECTION_BYTES = 2 * MIB  # The receive buffer of an import connection.
HELPER_BYTES = 128 * MIB  # FFmpeg with a 12 megapixel picture.
RENDERER_BYTES = 512 * MIB  # Its own limits let no picture use more.
TORRENT_BYTES = 32 * MIB  # One aria2 program with a small write cache.
# A block in flight also exists for a moment as encrypted and joined copies.
STREAM_COPIES = 1.5

# A container limit is there for TGDrive alone. Without one, the operating system,
# MongoDB and other programs need their part of the server's memory.
OWN_SHARE = 0.9
SHARED_SHARE = 0.65
# Used where a limit cannot be measured.
ASSUMED_CORES = 2.0
ASSUMED_MEMORY = 2 * GIB


@dataclass(frozen=True, slots=True)
class Server:
    """What TGDrive may use, as far as it can be measured."""

    cores: float | None = None
    memory_bytes: int | None = None
    # No container limit: other programs use this memory too.
    memory_shared: bool = False
    # Docker's pids_limit counts every thread and helper program.
    max_tasks: int | None = None


@dataclass(frozen=True, slots=True)
class Sizes:
    # Threads, fixed at startup.
    io_threads: int  # Database reads, small files and other waiting.
    write_threads: int  # Catalog writes; the database takes one at a time.
    hash_threads: int  # Password checks.
    cpu_threads: int  # Decryption and checksums; with one core they need no thread.
    disk_threads: int  # For each of: cached media, staged reads, import writes.
    malloc_arenas: int  # Heaps of the C library; each keeps some freed memory.
    # Work at the same time.
    transfers: int  # URL imports, torrents and uploads.
    chunk_receivers: int  # Most upload chunks that arrive at once; see chunk_slots.
    checksums: int  # Whole files read again to check them.
    previews: int  # Rendered for viewers, and as many in the background.
    archive_jobs: int
    preload_jobs: int
    torrent_peers: int
    background_reads: int  # Media blocks fetched before a viewer asks.
    range_connections: int  # Extra connections of all URL imports together.
    image_loads: int  # Thumbnails fetched from Telegram.
    media_queue: int  # Reads that may wait for a Telegram account.
    access_grants: int  # Remembered checks that a viewer may open a file.
    # Memory.
    cache_bytes: int  # Media kept for the next viewer.
    stream_bytes: int  # Media on its way to viewers.
    image_cache_bytes: int  # For each of: thumbnails, posters, storyboards.
    block_cache_bytes: int  # Blocks shared between downloads of one file.
    listing_cache_bytes: int  # Contents of ZIP files and books.
    helper_bytes: int  # FFmpeg, archive and PDF programs together.
    lone_helper_bytes: int  # One large picture, while no other helper runs.
    torrent_bytes: int  # All aria2 programs together.
    planned_bytes: int  # Everything above at once, plus the app itself.

    @property
    def database_connections(self) -> int:
        """One for each thread that talks to MongoDB, and some for the heartbeat."""
        return self.io_threads + self.write_threads + 4

    @property
    def stream_start_bytes(self) -> int:
        """Stream memory before viewers have shown that they need more."""
        step = 16 * MIB
        grown = self.stream_bytes // 16 // step * step
        return min(self.stream_bytes, max(32 * MIB, grown))

    @property
    def torrent_write_cache(self) -> int:
        """Pieces that one aria2 program collects before it writes them."""
        cache = self.torrent_bytes // (8 * self.transfers)
        return _between(4 * MIB, cache, 128 * MIB)

    @property
    def bytes_for_a_torrent(self) -> int:
        return TORRENT_BYTES + self.torrent_write_cache


def _between(least: int, value: float, most: int) -> int:
    return max(least, min(most, int(value)))


def choose(server: Server) -> Sizes:
    """Derive every size from the measured server. This has no other input."""
    cores = server.cores or ASSUMED_CORES
    memory = server.memory_bytes or ASSUMED_MEMORY
    tasks = server.max_tasks or 1 << 20

    io_threads = _between(
        16, 16 + 8 * cores, min(96, max(16, memory // (32 * MIB)), max(16, tasks // 4))
    )
    write_threads = 4
    # An Argon2 check runs four threads of its own.
    hash_threads = _between(
        1, cores, min(16, max(1, memory // GIB), max(1, tasks // 32))
    )
    cpu_threads = _between(1, cores, min(32, max(1, tasks // 32)))
    disk_threads = _between(4, 2 * cores, min(32, max(4, tasks // 16)))
    transfers = _between(2, cores, 32)
    chunk_receivers = _between(2, memory // (256 * MIB), 128)
    range_connections = _between(4, 8 * cores, min(128, max(4, memory // (128 * MIB))))

    usable = int(memory * (SHARED_SHARE if server.memory_shared else OWN_SHARE))
    app = (
        APP_BYTES
        + (io_threads + write_threads + hash_threads + cpu_threads + 3 * disk_threads)
        * THREAD_BYTES
        + hash_threads * HASH_BYTES
        + transfers * TRANSFER_BYTES
        + min(2 * transfers, chunk_receivers) * CHUNK_BYTES
        + range_connections * CONNECTION_BYTES
    )
    # Every server runs one helper and one torrent. The rest is divided.
    left = max(0, usable - app - HELPER_BYTES - TORRENT_BYTES)

    def share(part: float, least: int = 0, most: int = 1 << 60) -> int:
        return _between(least, left * part, most) // MIB * MIB

    cache = share(3 / 16, 8 * MIB)
    stream = share(3 / 16, 16 * MIB)
    images = share(1 / 64, 2 * MIB, 256 * MIB)
    blocks = share(1 / 64, 4 * MIB, 256 * MIB)
    listings = share(1 / 32, 2 * MIB, 512 * MIB)
    helpers = HELPER_BYTES + share(1 / 4)
    torrents = TORRENT_BYTES + share(1 / 16)
    return Sizes(
        io_threads=io_threads,
        write_threads=write_threads,
        hash_threads=hash_threads,
        cpu_threads=cpu_threads,
        disk_threads=disk_threads,
        malloc_arenas=_between(2, cores, 8),
        transfers=transfers,
        chunk_receivers=chunk_receivers,
        checksums=_between(1, cores, 16),
        previews=_between(1, cores / 2, 16),
        archive_jobs=_between(1, cores, 16),
        preload_jobs=_between(1, cores, 16),
        torrent_peers=_between(55, 16 * cores, 200),
        background_reads=_between(2, cores, 16),
        range_connections=range_connections,
        image_loads=_between(4, 2 * cores, 32),
        media_queue=_between(256, 128 * cores, 4096),
        access_grants=_between(512, 256 * cores, 8192),
        cache_bytes=cache,
        stream_bytes=stream,
        image_cache_bytes=images,
        block_cache_bytes=blocks,
        listing_cache_bytes=listings,
        helper_bytes=helpers,
        # The caches are given back for it, but never the memory of viewers.
        lone_helper_bytes=max(
            helpers,
            _between(0, usable - APP_BYTES - stream * STREAM_COPIES, RENDERER_BYTES)
            // MIB
            * MIB,
        ),
        torrent_bytes=torrents,
        planned_bytes=int(
            app
            + cache
            + stream * STREAM_COPIES
            + 3 * images
            + blocks
            + listings
            + helpers
            + torrents
        ),
    )


def disk_cache_bytes(disk_total: int) -> int:
    """Media kept on disk: a tenth of it, but at least 10 GiB.

    Above 100 GiB the index of cached blocks takes noticeable time to save, so more
    is the owner's choice.
    """
    return _between(10 * GIB, disk_total // 10, 100 * GIB)


def staging_bytes(disk_total: int) -> int:
    """Unfinished uploads and imports, which also limits the largest file."""
    return max(16 * GIB, disk_total // 2)


def preview_disk_bytes(disk_total: int) -> int:
    """Preview images kept on disk; the rest is fetched from Telegram again."""
    return _between(512 * MIB, disk_total // 100, 8 * GIB)


def _task_limit(cgroup: Path = Path("/sys/fs/cgroup"), proc: Path = Path("/proc")):
    limits = []
    for directory in {*cgroup_directories(cgroup, proc), cgroup / "pids"}:
        try:
            limits.append(int((directory / "pids.max").read_text()))
        except OSError, ValueError:  # Not limited here, or "max".
            continue
    return min(limits, default=None)


def detect() -> Server:
    memory = memory_snapshot()
    return Server(
        cores=cpu_snapshot()["capacity_cores"],
        memory_bytes=memory["limit_bytes"],
        memory_shared=memory["limit_source"] == "proc_meminfo",
        max_tasks=_task_limit(),
    )


_server: Server | None = None
_sizes: Sizes | None = None


def refresh() -> bool:
    """Measure the server again. True when the chosen sizes changed."""
    global _server, _sizes
    server = detect()
    if server == _server:
        return False
    previous, _server, _sizes = _sizes, server, choose(server)
    return previous is not None and previous != _sizes


def current() -> Sizes:
    if _sizes is None:
        refresh()
    assert _sizes is not None
    return _sizes


def transfer_slots(settings: Any) -> int:
    """The owner's number of concurrent transfers, or the automatic one."""
    return getattr(settings, "max_concurrent_transfers", None) or current().transfers


def archive_slots(settings: Any) -> int:
    """Archive jobs need a CPU core each, so the server's size limits them too."""
    return min(transfer_slots(settings), current().archive_jobs)


def chunk_slots(settings: Any) -> int:
    """Two for each transfer, so the next chunk arrives while one is saved."""
    return min(2 * transfer_slots(settings), current().chunk_receivers)


def snapshot() -> dict[str, Any]:
    sizes = current()
    assert _server is not None
    return {
        "server": asdict(_server),
        "sizes": asdict(sizes)
        | {
            "database_connections": sizes.database_connections,
            "stream_start_bytes": sizes.stream_start_bytes,
        },
    }


def describe() -> str:
    """One line for the server log."""
    sizes = current()
    assert _server is not None
    cores = f"{_server.cores:g}" if _server.cores else "unknown"
    memory = (
        f"{_server.memory_bytes / GIB:.1f} GiB" if _server.memory_bytes else "unknown"
    )
    shared = " shared with other programs" if _server.memory_shared else ""
    return (
        f"CPU cores: {cores}; memory: {memory}{shared}. Chosen: "
        f"{sizes.io_threads} worker threads, {sizes.transfers} transfers, "
        f"{sizes.previews} previews at a time, "
        f"{sizes.cache_bytes // MIB} MiB media cache, "
        f"{sizes.stream_bytes // MIB} MiB for streams, "
        f"{sizes.helper_bytes // MIB} MiB for helper programs"
    )

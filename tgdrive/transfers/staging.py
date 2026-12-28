"""Shared admission accounting for browser uploads, imports, and archives.

Admissions run synchronously on the server event loop. Reservations live in the
existing receipt/job journals so restart and retries retain their storage claim.
Physical free space already excludes written bytes; subtract only future writes.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from tgdrive.storage.capacity import (
    CapacityUnavailable,
    measure_capacity,
    probe_for_directory,
    require_headroom,
)
from tgdrive.transfers.lifecycle import WorkspaceJob

# Files of the one-shot upload route while their request still arrives. They are in
# the same directory as staged uploads, so they can be renamed into place.
INCOMING_DIRECTORY = "uploads/incoming"
# How long caches may share one reading of the space that transfers still need.
STAGING_READING_SECONDS = 1.0


class StorageUnavailable(ValueError):
    def __init__(self, message: str, status: int = 507):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class _StagedJob:
    active: bool
    size: int
    written: int
    path: str | None
    directory: str | None


@dataclass(frozen=True, slots=True)
class StagingSnapshot:
    reserved: int
    remaining: int
    jobs: tuple[_StagedJob, ...]

    def measure(self) -> tuple[int, int]:
        """Read staging paths without touching live jobs or receipts."""
        reserved, remaining = self.reserved, self.remaining
        for job in self.jobs:
            written = _disk_bytes(job.path) or 0
            if job.directory:
                if _disk_bytes(job.directory) is not None:
                    # A workspace holds its claim until cleanup removes it.
                    written = max(written, job.written)
                    size = max(written, job.size)
                else:
                    written = 0
                    size = job.size if job.active else 0
            else:
                size = max(written, job.size) if job.active else written
            reserved += size
            if job.active:
                remaining += max(0, size - max(written, job.written))
        return reserved, remaining


def _disk_bytes(path: str | None) -> int | None:
    if path is None:
        return None
    try:
        return Path(path).stat().st_size
    except FileNotFoundError, NotADirectoryError:
        return None
    except OSError:
        raise StorageUnavailable(
            "Cannot check temporary storage reservations. Check storage and retry.",
            status=503,
        ) from None


def staging_usage(manager, *, receipts=None, exclude=None) -> tuple[int, int]:
    return capture_staging(manager, receipts=receipts, exclude=exclude).measure()


def remaining_staging(manager) -> int:
    """Bytes that accepted transfers will still write, for caches that leave room.

    A cache asks for every block it saves, and measuring reads the disk once per
    transfer. The number only falls until check_staging admits more, which drops
    the shared reading, so an old one leaves too much room rather than too little.
    Admission itself always measures.
    """
    now = time.monotonic()
    until, remaining = getattr(manager, "_staging_reading", None) or (0.0, 0)
    if now >= until:
        remaining = staging_usage(manager)[1]
        manager._staging_reading = now + STAGING_READING_SECONDS, remaining
    return remaining


def measure_staging_claims(claims: StagingSnapshot) -> tuple[int | None, float]:
    """Measure captured staging claims off the event loop with timestamp."""
    sampled_at = time.time()
    try:
        reserved, _ = claims.measure()
    except StorageUnavailable:
        reserved = None
    return reserved, sampled_at


def staging_and_disk_stats(
    settings: Any,
    claims: StagingSnapshot,
    *,
    disk_capacity: dict[str, Any] | None = None,
    disk_sampled_at: float | None = None,
    measured_staging: tuple[int | None, float] | None = None,
) -> dict[str, Any]:
    """Return staging reservation and upload-disk capacity readings."""
    if measured_staging is None:
        staging_reserved, staging_sampled_at = measure_staging_claims(claims)
    else:
        staging_reserved, staging_sampled_at = measured_staging
    if disk_capacity is None:
        sampled_at = time.time()
        capacity = measure_capacity(
            settings.resolved_cache_dir,
            probe_directory=getattr(settings, "cache_backing_capacity_dir", None),
        )
        filesystem = capacity.filesystem
        free_disk_bytes = filesystem.free if filesystem else None
        capacity_dict = capacity.as_dict(
            reserve_bytes=getattr(settings, "min_free_bytes", 0)
        )
    else:
        sampled_at = disk_sampled_at if disk_sampled_at is not None else time.time()
        filesystem = disk_capacity.get("filesystem") or {}
        free_disk_bytes = (
            filesystem.get("free_bytes") if filesystem.get("available") else None
        )
        capacity_dict = disk_capacity
    return {
        "staging_budget_bytes": settings.staging_budget_bytes,
        "staging_reserved_bytes": staging_reserved,
        "staging_sampled_at": staging_sampled_at,
        "disk_sampled_at": sampled_at,
        "free_disk_bytes": free_disk_bytes,
        "disk_capacity": capacity_dict,
        "reported_at": time.time(),
    }


def capture_staging(manager, *, receipts=None, exclude=None) -> StagingSnapshot:
    """Capture the event-loop claims before doing any staging disk reads."""
    staged = []
    reserved = remaining = 0
    seen = set()
    receipts = receipts or getattr(manager, "uploads", None)
    if receipts is not None:
        for item in receipts.reservations():
            seen.add(item["id"])
            if item["id"] == exclude:
                continue
            reserved += item["total_size"]
            if item["state"] == "receiving":
                remaining += max(0, item["total_size"] - item["offset"])
    registry = getattr(manager, "registry", None)
    jobs = (
        [
            job
            for job in registry.staging_records()
            # Finished jobs stay listed for an hour. Without a claim they must not
            # cost a disk read for every block of every transfer.
            if not getattr(job, "staging_released", False)
            and any(
                job.context.get(key)
                for key in ("staging_size", "local_path", "staging_directory")
            )
        ]
        if registry is not None
        else ()
    )
    lifecycles = {job.id: job.lifecycle for job in jobs}
    owners = {
        job.id
        for job in jobs
        if isinstance((lc := lifecycles[job.id]), WorkspaceJob)
        and lc.workspace_kind in {"torrent", "extract"}
        and lc.parent_id is None
        and lc.staging_directory
    }
    for job in jobs:
        if job.id in seen or job.id == exclude:
            continue
        seen.add(job.id)
        lc = lifecycles[job.id]
        if isinstance(lc, WorkspaceJob) and lc.parent_id in owners:
            continue
        size = lc.staging_size
        path = lc.local_path or None
        directory = lc.staging_directory or None
        if size or path or directory:
            staged.append(
                _StagedJob(
                    active=not job.terminal
                    or (job.task is not None and not job.task.done()),
                    size=size,
                    written=lc.staging_written,
                    path=path,
                    directory=directory,
                )
            )
    for identity, size in getattr(manager, "_pending_staging", {}).items():
        if identity not in seen and identity != exclude:
            reserved += size
            remaining += size
    return StagingSnapshot(reserved, remaining, tuple(staged))


def _kept_for_retry(manager, receipts) -> str | None:
    """Name the space that failed transfers keep; nobody is waiting for it."""
    jobs = capture_staging(manager, receipts=receipts).jobs
    failed = StagingSnapshot(0, 0, tuple(job for job in jobs if not job.active))
    kept, _ = failed.measure()
    if not kept:
        return None
    return (
        f"Failed transfers keep {kept / 2**20:,.0f} MiB for Retry: retry or cancel "
        "them in Transfers"
    )


def check_staging(
    settings, manager, size, *, receipts=None, exclude=None, written=0, directory=None
) -> int:
    # Callers publish an admitted claim in this same event-loop step.
    manager._staging_reading = None
    reserved, remaining = staging_usage(manager, receipts=receipts, exclude=exclude)
    if reserved + size > settings.staging_budget_bytes:
        # Lowering a ceiling blocks new/growing claims, not work admitted before
        # the change. Written bytes still participate in the physical-space guard.
        total, _ = staging_usage(manager, receipts=receipts)
        existing = total - reserved if exclude is not None else 0
        if size > existing:
            raise StorageUnavailable(
                "Temporary upload storage is reserved by other transfers. "
                + (_kept_for_retry(manager, receipts) or "Finish or cancel a transfer")
                + ", or increase the upload budget."
            )
    check_staging_capacity(
        settings,
        settings.resolved_cache_dir if directory is None else directory,
        max(0, size - written),
        outstanding_bytes=remaining,
    )
    return remaining


def reserve_staging(
    settings,
    manager,
    size: int,
    publish: Callable[[int], None],
    *,
    receipts=None,
    exclude=None,
    written: int = 0,
    directory: Path | None = None,
) -> int:
    """Check and publish a staging claim in one synchronous event-loop step."""
    remaining = check_staging(
        settings,
        manager,
        size,
        receipts=receipts,
        exclude=exclude,
        written=written,
        directory=directory,
    )
    publish(size)
    return remaining


@contextlib.contextmanager
def pending_staging_claim(manager, identity: str, size: int) -> Iterator[None]:
    """Hold a new claim until its transfer record takes ownership."""
    pending = manager._pending_staging
    reserve_staging(
        manager.settings, manager, size, partial(pending.__setitem__, identity)
    )
    try:
        yield
    finally:
        pending.pop(identity, None)


def check_staging_capacity(settings, directory, required_bytes, *, outstanding_bytes=0):
    """Check an immutable event-loop reservation snapshot in a disk worker.

    Callers capture outstanding future writes with staging_usage before dispatch;
    this helper never reads live receipt or transfer journals from a worker.
    """
    try:
        require_headroom(
            measure_capacity(
                directory,
                probe_directory=probe_for_directory(settings, directory),
            ),
            required_bytes,
            reserve_bytes=settings.min_free_bytes,
            outstanding_bytes=outstanding_bytes,
        )
    except CapacityUnavailable:
        raise StorageUnavailable(
            "Cannot check free space on the upload drive or its configured backing "
            "storage. Check server storage and retry.",
            status=503,
        ) from None
    except OSError:
        raise StorageUnavailable(
            "Not enough free disk space for this upload after existing reservations "
            "and the free-space reserve. Free space or finish another transfer first."
        ) from None

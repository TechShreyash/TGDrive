"""Concurrent workspace child upload runner bounded by eligible pool capacity."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from tgdrive.transfers.manager import TransferCancelled, TransferError
from tgdrive.transfers.staging import check_staging
from tgdrive.transfers.tasks import TransferRecord, TransferRegistry, TransferStatus

_PROGRESS_PHASES = frozenset({"uploading", "finalizing", "backup_pending"})
_WAIT_SECONDS = 0.5


class WorkspaceRunnerHost(Protocol):
    settings: Any
    pool: Any
    registry: TransferRegistry

    def retry_job(self, job_id: str) -> Awaitable[TransferRecord]: ...


@dataclass(frozen=True, slots=True)
class WorkspaceChildSpec:
    index: int
    size: int
    resolve_child: Callable[[], Awaitable[TransferRecord]]
    before_start: Callable[[TransferRecord], Awaitable[None]] | None = None
    on_complete: (
        Callable[[WorkspaceChildSpec, TransferRecord], Awaitable[None]] | None
    ) = None
    missing_error: str = "A workspace file could not be uploaded"


class WorkspaceChildRunner:
    """Execute workspace child uploads concurrently under the parent's reservation."""

    def __init__(
        self,
        manager: WorkspaceRunnerHost,
        parent: TransferRecord,
        specs: list[WorkspaceChildSpec],
        *,
        completed: list[int],
        initial_completed_bytes: int,
        resume_child: Callable[[TransferRecord], Awaitable[None]],
        directory: Path | None = None,
    ) -> None:
        self._manager = manager
        self._parent = parent
        self._specs = specs
        self._completed = completed
        self._completed_indexes = set(completed)
        self._completed_bytes = initial_completed_bytes
        self._resume_child = resume_child
        self._directory = directory

    async def _target_concurrency(self) -> int:
        pool = getattr(self._manager, "pool", None)
        capacity_fn = getattr(pool, "media_capacity", None)
        if not callable(capacity_fn):
            return 1
        capacity: Any = capacity_fn(allow_users=True)
        if asyncio.iscoroutine(capacity):
            capacity = await capacity
        target = (
            max(1, capacity)
            if isinstance(capacity, int) and not isinstance(capacity, bool)
            else 1
        )
        max_transfers = getattr(
            self._manager.settings, "max_concurrent_transfers", None
        )
        if (
            isinstance(max_transfers, int)
            and not isinstance(max_transfers, bool)
            and max_transfers > 0
        ):
            target = min(target, max_transfers)
        return target

    def _check_headroom(self) -> None:
        staging_size = self._parent.context.get("staging_size", 0)
        if not staging_size or self._directory is None:
            return
        check_staging(
            self._manager.settings,
            self._manager,
            staging_size,
            exclude=self._parent.id,
            written=self._parent.context.get("staging_written", 0),
            directory=self._directory,
        )

    def _in_flight_bytes(
        self,
        active: dict[
            int, tuple[WorkspaceChildSpec, TransferRecord, asyncio.Task[None]]
        ],
    ) -> int:
        total = 0
        for _, child, _ in active.values():
            if child.phase in _PROGRESS_PHASES:
                total += child.current
        return total

    async def _record_completion(
        self, spec: WorkspaceChildSpec, child: TransferRecord
    ) -> None:
        if spec.index not in self._completed_indexes:
            self._completed.append(spec.index)
            self._completed_indexes.add(spec.index)
            self._completed_bytes += spec.size
        if spec.on_complete is not None:
            await spec.on_complete(spec, child)
        else:
            await self._manager.registry.update(
                self._parent.id, current=self._completed_bytes
            )

    async def run(self) -> int:
        pending = deque(
            spec for spec in self._specs if spec.index not in self._completed_indexes
        )
        active: dict[
            int, tuple[WorkspaceChildSpec, TransferRecord, asyncio.Task[None]]
        ] = {}
        first_error: Exception | None = None
        last_reported: int | None = None

        while pending or active:
            if self._parent.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")

            if first_error is None and pending:
                target = await self._target_concurrency()
                while pending and len(active) < target:
                    if self._parent.cancel_event.is_set():
                        raise TransferCancelled("Transfer cancelled")
                    spec = pending.popleft()
                    try:
                        self._check_headroom()
                        child = await spec.resolve_child()
                        if spec.before_start is not None:
                            await spec.before_start(child)
                        if child.status is TransferStatus.ERROR:
                            await self._manager.retry_job(child.id)
                        elif not child.terminal and (
                            child.task is None or child.task.done()
                        ):
                            await self._resume_child(child)
                        if child.status is TransferStatus.COMPLETED:
                            await self._record_completion(spec, child)
                            continue
                        if child.task is not None and not child.task.done():
                            active[spec.index] = (spec, child, child.task)
                            continue
                        raise TransferError(child.error or spec.missing_error)
                    except TransferCancelled:
                        raise
                    except Exception as exc:
                        first_error = exc
                        break

            if not active:
                if first_error is not None:
                    raise first_error
                break

            current = self._completed_bytes + self._in_flight_bytes(active)
            if current != last_reported:
                await self._manager.registry.update(
                    self._parent.id,
                    current=current,
                    checkpoint_progress=False,
                )
                last_reported = current
            done, _ = await asyncio.wait(
                {task for _, _, task in active.values()},
                timeout=_WAIT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if self._parent.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            for index in [idx for idx, (_, _, task) in active.items() if task in done]:
                spec, child, _ = active.pop(index)
                if child.status is not TransferStatus.COMPLETED:
                    if first_error is None:
                        first_error = TransferError(child.error or spec.missing_error)
                    continue
                await self._record_completion(spec, child)

        if first_error is not None:
            raise first_error
        return self._completed_bytes

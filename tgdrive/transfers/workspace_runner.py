"""Concurrent workspace child upload runner bounded by eligible pool capacity."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from tgdrive.core import sizing
from tgdrive.core.concurrency import owned_worker
from tgdrive.transfers.manager import TransferCancelled, TransferError
from tgdrive.transfers.staging import check_staging
from tgdrive.transfers.tasks import TransferRecord, TransferRegistry, TransferStatus

_PROGRESS_PHASES = frozenset({"uploading", "finalizing", "backup_pending"})
_WAIT_SECONDS = 0.5
# Finished files are saved together. The parent row holds the whole file list,
# so saving it after each of thousands of files would be slow.
_SAVE_SECONDS = 5.0
_SAVE_FILES = 25
# One failed file must not hold back the rest, but a row of failures means the
# problem is not the file.
_FAILURES_IN_A_ROW = 5
_CHILD_GROUP = 16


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


def frees_staging(
    context: dict[str, Any],
) -> Callable[[WorkspaceChildSpec, TransferRecord], Awaitable[None]]:
    """Give back the disk space of each uploaded file, which is deleted by then."""

    async def on_complete(spec: WorkspaceChildSpec, _child: TransferRecord) -> None:
        for key in ("staging_written", "staging_size"):
            context[key] = max(0, context.get(key, 0) - spec.size)

    return on_complete


@dataclass(frozen=True, slots=True)
class WorkspaceFile:
    index: int
    folder: str
    name: str
    size: int
    local_path: Path
    context: dict[str, Any] = field(default_factory=dict)


class WorkspaceChildren:
    """Find a workspace's child uploads, creating them a group at a time.

    Each destination folder is looked up once per run. Every upload checks its own
    folder again by identity before it sends anything.
    """

    def __init__(
        self,
        manager: Any,
        parent: TransferRecord,
        kind: str,
        files: Iterable[WorkspaceFile],
        *,
        before_group: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self._manager = manager
        self._parent = parent
        self._kind = kind
        self._files = list(files)
        self._positions = {file.index: at for at, file in enumerate(self._files)}
        self._folders: dict[str, dict[str, str]] = {}
        self._before_group = before_group

    async def get(self, index: int) -> TransferRecord:
        registry = self._manager.registry
        identity = f"{self._parent.id}_{index}"
        try:
            return registry.get(identity)
        except KeyError:
            pass
        start = self._positions[index]
        group = self._files[start : start + _CHILD_GROUP]
        if self._before_group is not None:
            await self._before_group()
        missing = {file.folder for file in group} - self._folders.keys()
        if missing:
            self._folders |= await owned_worker(self._resolve, missing)
        await registry.create_group(
            "queued",
            [
                (
                    f"{self._parent.id}_{file.index}",
                    file.size,
                    {
                        "kind": "upload",
                        f"{self._kind}_parent_id": self._parent.id,
                        f"{self._kind}_file_index": file.index,
                        "local_path": str(file.local_path),
                        "destination": self._folders[file.folder]["path"],
                        "destination_id": self._folders[file.folder]["id"],
                        "name": file.name,
                        "size": file.size,
                        **file.context,
                    },
                )
                for file in group
            ],
        )
        return registry.get(identity)

    def _resolve(self, folders: set[str]) -> dict[str, dict[str, str]]:
        # The stored ID still finds a folder that moved after it was prepared.
        return {
            folder: self._manager.store.upload_destination(
                folder, directory_id=folder.rsplit("/", 1)[-1] or "root"
            )
            for folder in folders
        }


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
        count_in_error: bool = True,
    ) -> None:
        self._manager = manager
        self._parent = parent
        self._specs = specs
        self._completed = completed
        self._completed_indexes = set(completed)
        self._completed_bytes = initial_completed_bytes
        self._unsaved: list[tuple[WorkspaceChildSpec, TransferRecord]] = []
        self._saved_at = time.monotonic()
        self._resume_child = resume_child
        self._directory = directory
        self._count_in_error = count_in_error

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
        return min(target, sizing.transfer_slots(self._manager.settings))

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
        registry = self._manager.registry
        if spec.index not in self._completed_indexes:
            self._completed_indexes.add(spec.index)
            self._completed_bytes += spec.size
            self._unsaved.append((spec, child))
        if (
            len(self._unsaved) >= _SAVE_FILES
            or time.monotonic() - self._saved_at >= _SAVE_SECONDS
        ):
            await self._settle_completed()
            await registry.persist(self._parent)
        await registry.update(
            self._parent.id, current=self._completed_bytes, checkpoint_progress=False
        )

    async def _settle_completed(self) -> None:
        """Move finished files into the parent job. The next save stores them."""
        finished, self._unsaved = self._unsaved, []
        self._saved_at = time.monotonic()
        self._completed.extend(spec.index for spec, _ in finished)
        for spec, child in finished:
            if spec.on_complete is not None:
                await spec.on_complete(spec, child)

    def _pending(self) -> deque[WorkspaceChildSpec]:
        """Files still to upload, with those that failed before at the end."""
        failed = {
            getattr(child.lifecycle, "file_index", None)
            for child in self._manager.registry.list()
            if child.status is TransferStatus.ERROR
            and child.workspace_parent_id == self._parent.id
        }
        return deque(
            sorted(
                (
                    spec
                    for spec in self._specs
                    if spec.index not in self._completed_indexes
                ),
                key=lambda spec: spec.index in failed,
            )
        )

    async def _start(
        self, spec: WorkspaceChildSpec
    ) -> tuple[TransferRecord, str | None]:
        """Start one child upload. Returns why this file alone could not start."""
        self._check_headroom()
        child = await spec.resolve_child()
        if spec.before_start is not None:
            await spec.before_start(child)
        if child.status is TransferStatus.ERROR:
            try:
                await self._manager.retry_job(child.id)
            except ValueError as error:
                return child, str(error)
        elif not child.terminal and (child.task is None or child.task.done()):
            await self._resume_child(child)
        if child.status is TransferStatus.COMPLETED or (
            child.task is not None and not child.task.done()
        ):
            return child, None
        return child, child.error or spec.missing_error

    async def run(self) -> int:
        try:
            return await self._run()
        finally:
            # The parent's next status change saves these with it.
            await self._settle_completed()

    async def _run(self) -> int:
        pending = self._pending()
        active: dict[
            int, tuple[WorkspaceChildSpec, TransferRecord, asyncio.Task[None]]
        ] = {}
        # Stops new files whatever happens to the running ones.
        stop_error: Exception | None = None
        file_error: str | None = None
        failures = 0
        last_reported: int | None = None

        def may_start() -> bool:
            return (
                bool(pending) and stop_error is None and failures < _FAILURES_IN_A_ROW
            )

        while may_start() or active:
            if self._parent.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")

            target = await self._target_concurrency() if may_start() else 0
            while may_start() and len(active) < target:
                if self._parent.cancel_event.is_set():
                    raise TransferCancelled("Transfer cancelled")
                spec = pending.popleft()
                try:
                    child, problem = await self._start(spec)
                    if problem is not None:
                        file_error, failures = problem, failures + 1
                    elif child.status is TransferStatus.COMPLETED:
                        await self._record_completion(spec, child)
                    else:
                        assert child.task is not None
                        active[spec.index] = (spec, child, child.task)
                except TransferCancelled:
                    raise
                except Exception as exc:
                    stop_error = exc

            if not active:
                continue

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
                if child.status is TransferStatus.COMPLETED:
                    failures = 0
                    await self._record_completion(spec, child)
                else:
                    file_error = child.error or spec.missing_error
                    failures += 1

        if stop_error is not None:
            raise stop_error
        if file_error is not None:
            total, saved = len(self._specs), len(self._completed_indexes)
            count = (
                f"{saved} of {total} files were saved."
                if self._count_in_error
                else "Some files were not saved."
            )
            raise TransferError(
                file_error
                if total == 1
                else f"{count} Retry to save the rest. Last problem: {file_error}"
            )
        return self._completed_bytes

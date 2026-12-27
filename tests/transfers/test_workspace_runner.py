"""Tests for WorkspaceChildRunner concurrency, staging headroom, and torrent cleanup."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.transfers.test_transfers import make_manager
from tgdrive.transfers.manager import TransferCancelled, TransferError
from tgdrive.transfers.staging import StorageUnavailable
from tgdrive.transfers.tasks import TransferRecord, TransferRegistry, TransferStatus
from tgdrive.transfers.torrent import lock_torrent_workspace
from tgdrive.transfers.workspace_runner import WorkspaceChildRunner, WorkspaceChildSpec


class _SizedPool:
    def __init__(self, capacity: int) -> None:
        self.capacity = capacity

    async def media_capacity(self, *, allow_users: bool = False) -> int:
        return self.capacity


def _make_stub_manager(tmp_path: Path, capacity: int):
    settings = SimpleNamespace(
        resolved_cache_dir=tmp_path,
        cache_backing_capacity_dir=None,
        staging_budget_bytes=1024 * 1024,
        min_free_bytes=0,
        max_concurrent_transfers=4,
    )
    registry = TransferRegistry()
    pool = _SizedPool(capacity)

    class _StubManager:
        def __init__(self) -> None:
            self.settings = settings
            self.pool = pool
            self.registry = registry
            self.cache_dir = tmp_path
            self._pending_staging: dict[str, int] = {}
            self.resumes: dict[str, asyncio.Task[None]] = {}

        async def retry_job(self, job_id: str) -> TransferRecord:
            record = await self.registry.retry(job_id)
            await self._resume(record)
            return record

        async def _resume(self, record: TransferRecord) -> None:
            raise NotImplementedError

    return _StubManager()


async def test_workspace_child_runner_executes_concurrently_up_to_pool_capacity(
    tmp_path: Path,
) -> None:
    manager = _make_stub_manager(tmp_path, capacity=2)
    parent = await manager.registry.create(
        "uploading",
        total=30,
        context={
            "kind": "extract",
            "source_kind": "extract",
            "staging_directory": str(tmp_path / "archives" / "p1"),
            "staging_size": 30,
            "staging_written": 30,
        },
    )
    await manager.registry.update(parent.id, status=TransferStatus.RUNNING)

    active_now = 0
    peak_active = 0
    started: list[int] = []
    two_running = asyncio.Event()
    release = asyncio.Event()

    async def resume(record: TransferRecord) -> None:
        async def work(rec: TransferRecord) -> None:
            nonlocal active_now, peak_active
            idx = rec.context["archive_file_index"]
            started.append(idx)
            active_now += 1
            peak_active = max(peak_active, active_now)
            if active_now == 2:
                two_running.set()
            try:
                await release.wait()
                await manager.registry.update(
                    rec.id,
                    status=TransferStatus.COMPLETED,
                    phase="completed",
                    current=rec.total,
                )
            finally:
                active_now -= 1

        manager.registry.spawn(record.id, work)

    manager._resume = resume  # type: ignore[method-assign]

    completed: list[int] = []
    specs = []
    for index in range(3):

        async def resolve_child(i: int = index) -> TransferRecord:
            return await manager.registry.create(
                "queued",
                total=10,
                transfer_id=f"{parent.id}_{i}",
                context={
                    "kind": "upload",
                    "archive_parent_id": parent.id,
                    "archive_file_index": i,
                    "size": 10,
                },
            )

        specs.append(
            WorkspaceChildSpec(index=index, size=10, resolve_child=resolve_child)
        )

    (tmp_path / "archives" / "p1").mkdir(parents=True)
    runner = WorkspaceChildRunner(
        manager,
        parent,
        specs,
        completed=completed,
        initial_completed_bytes=0,
        resume_child=resume,
        directory=tmp_path / "archives" / "p1",
    )
    run_task = asyncio.create_task(runner.run())
    try:
        await asyncio.wait_for(two_running.wait(), timeout=2.0)
        assert peak_active == 2
        assert len(started) == 2
    finally:
        release.set()
    await asyncio.wait_for(run_task, timeout=2.0)
    assert peak_active == 2
    assert completed == [0, 1, 2]
    assert parent.current == 30


async def test_workspace_child_runner_drains_successful_siblings_on_failure(
    tmp_path: Path,
) -> None:
    manager = _make_stub_manager(tmp_path, capacity=2)
    parent = await manager.registry.create(
        "torrent_uploading",
        total=20,
        context={
            "kind": "torrent",
            "source_kind": "torrent",
            "staging_size": 20,
            "staging_written": 20,
        },
    )
    await manager.registry.update(parent.id, status=TransferStatus.RUNNING)

    sibling_release = asyncio.Event()

    async def resume(record: TransferRecord) -> None:
        async def work(rec: TransferRecord) -> None:
            idx = rec.context["torrent_file_index"]
            if idx == 0:
                await manager.registry.update(
                    rec.id, status=TransferStatus.ERROR, error="boom"
                )
                return
            await sibling_release.wait()
            await manager.registry.update(
                rec.id,
                status=TransferStatus.COMPLETED,
                phase="completed",
                current=rec.total,
            )

        manager.registry.spawn(record.id, work)

    manager._resume = resume  # type: ignore[method-assign]

    completed: list[int] = []
    specs = []
    for index in range(2):

        async def resolve_child(i: int = index) -> TransferRecord:
            return await manager.registry.create(
                "queued",
                total=10,
                transfer_id=f"{parent.id}_{i}",
                context={
                    "kind": "upload",
                    "torrent_parent_id": parent.id,
                    "torrent_file_index": i,
                    "size": 10,
                },
            )

        specs.append(
            WorkspaceChildSpec(index=index, size=10, resolve_child=resolve_child)
        )

    (tmp_path / "torrents" / parent.id).mkdir(parents=True)
    runner = WorkspaceChildRunner(
        manager,
        parent,
        specs,
        completed=completed,
        initial_completed_bytes=0,
        resume_child=resume,
        directory=tmp_path / "torrents" / parent.id,
    )
    run_task = asyncio.create_task(runner.run())
    await asyncio.sleep(0.05)
    assert not run_task.done()
    sibling_release.set()
    with pytest.raises(TransferError, match="boom"):
        await asyncio.wait_for(run_task, timeout=2.0)
    assert completed == [1]


async def test_workspace_child_runner_checks_headroom_before_admitting_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _make_stub_manager(tmp_path, capacity=1)
    parent = await manager.registry.create(
        "uploading",
        total=10,
        context={
            "kind": "extract",
            "source_kind": "extract",
            "staging_size": 10,
            "staging_written": 10,
        },
    )
    calls: list[dict[str, object]] = []

    def fake_check(settings, mgr, size, *, exclude=None, written=0, directory=None):
        calls.append({"size": size, "exclude": exclude, "written": written})
        raise StorageUnavailable("No headroom after reserve")

    monkeypatch.setattr("tgdrive.transfers.workspace_runner.check_staging", fake_check)

    resolved = False

    async def resolve_child() -> TransferRecord:
        nonlocal resolved
        resolved = True
        raise AssertionError("child should not be created when headroom check fails")

    runner = WorkspaceChildRunner(
        manager,
        parent,
        [WorkspaceChildSpec(index=0, size=10, resolve_child=resolve_child)],
        completed=[],
        initial_completed_bytes=0,
        resume_child=manager._resume,
        directory=tmp_path / "archives" / parent.id,
    )
    with pytest.raises(StorageUnavailable, match="No headroom"):
        await runner.run()
    assert not resolved
    assert calls == [{"size": 10, "exclude": parent.id, "written": 10}]


async def test_workspace_child_runner_raises_cancelled_when_parent_cancelled(
    tmp_path: Path,
) -> None:
    manager = _make_stub_manager(tmp_path, capacity=1)
    parent = await manager.registry.create(
        "uploading",
        total=10,
        context={"kind": "extract", "source_kind": "extract"},
    )
    parent.cancel_event.set()

    def fail_resolve() -> Any:
        raise AssertionError("unreachable")

    runner = WorkspaceChildRunner(
        manager,
        parent,
        [
            WorkspaceChildSpec(
                index=0,
                size=10,
                resolve_child=fail_resolve,
            )
        ],
        completed=[],
        initial_completed_bytes=0,
        resume_child=manager._resume,
    )
    with pytest.raises(TransferCancelled):
        await runner.run()


async def test_torrent_stage_cleanup_runs_off_loop_and_respects_workspace_lock(
    tmp_path: Path,
) -> None:
    manager, store, _telegram, _pool = await make_manager(tmp_path)
    try:
        parent = await manager.registry.create(
            "cancelled",
            context={"kind": "torrent", "source_kind": "torrent"},
        )
        await manager.registry.update(parent.id, status=TransferStatus.CANCELLED)
        stage_dir = manager.cache_dir / "torrents" / parent.id
        stage_dir.mkdir(parents=True)
        (stage_dir / "payload.bin").write_bytes(b"abc")

        # While another owner holds the exclusive workspace lock, cleanup must
        # NOT delete the directory.
        with lock_torrent_workspace(stage_dir):
            await manager._discard_torrent_stage_async(parent)
            assert stage_dir.exists()

        # Once unlocked, cleanup removes the directory asynchronously via thread.
        await manager._discard_torrent_stage_async(parent)
        assert not stage_dir.exists()
    finally:
        await manager.close()
        store.close()


async def test_workspace_child_runner_clamps_concurrency_and_ignores_bool(
    tmp_path: Path,
) -> None:
    manager = _make_stub_manager(tmp_path, capacity=True)  # type: ignore[arg-type]
    manager.settings.max_concurrent_transfers = 1
    parent = await manager.registry.create(
        "uploading",
        total=10,
        context={"kind": "extract", "source_kind": "extract"},
    )

    async def noop_resume(_record: TransferRecord) -> None:
        pass

    runner = WorkspaceChildRunner(
        manager,
        parent,
        [],
        completed=[],
        initial_completed_bytes=0,
        resume_child=noop_resume,
    )
    assert await runner._target_concurrency() == 1
    manager.pool.capacity = 8
    manager.settings.max_concurrent_transfers = 3
    assert await runner._target_concurrency() == 3


async def _run_files(tmp_path: Path, failing: set[int], count: int):
    """Run ``count`` child uploads where the chosen ones fail on every try."""
    manager = _make_stub_manager(tmp_path, capacity=1)
    parent = await manager.registry.create(
        "uploading", total=count, context={"kind": "extract", "source_kind": "extract"}
    )
    started: list[int] = []

    async def resume(record: TransferRecord) -> None:
        index = record.context["archive_file_index"]

        async def work(rec: TransferRecord) -> None:
            started.append(index)
            failed = index in failing
            await manager.registry.update(
                rec.id,
                status=TransferStatus.ERROR if failed else TransferStatus.COMPLETED,
                error=f"file {index} was refused" if failed else None,
            )

        manager.registry.spawn(record.id, work)

    manager._resume = resume  # type: ignore[method-assign]
    completed: list[int] = []

    def runner() -> WorkspaceChildRunner:
        def spec(index: int) -> WorkspaceChildSpec:
            async def resolve_child() -> TransferRecord:
                return await manager.registry.create(
                    "queued",
                    total=1,
                    transfer_id=f"{parent.id}_{index}",
                    context={
                        "kind": "upload",
                        "archive_parent_id": parent.id,
                        "archive_file_index": index,
                        "size": 1,
                    },
                )

            return WorkspaceChildSpec(index=index, size=1, resolve_child=resolve_child)

        return WorkspaceChildRunner(
            manager,
            parent,
            [spec(index) for index in range(count)],
            completed=completed,
            initial_completed_bytes=len(completed),
            resume_child=resume,
        )

    return runner, started, completed


async def test_a_failed_file_does_not_hold_back_the_files_after_it(tmp_path: Path):
    runner, started, completed = await _run_files(tmp_path, {1}, 4)
    with pytest.raises(TransferError, match=r"3 of 4 files were saved.*file 1 was"):
        await runner().run()
    assert started == [0, 1, 2, 3]
    assert completed == [0, 2, 3]


async def test_a_row_of_failures_stops_new_files_and_retry_puts_them_last(
    tmp_path: Path,
):
    failing = set(range(5))
    runner, started, completed = await _run_files(tmp_path, failing, 8)
    with pytest.raises(TransferError, match="0 of 8 files were saved"):
        await runner().run()
    assert started == [0, 1, 2, 3, 4]
    started.clear()
    failing.clear()
    assert await runner().run() == 8
    assert started == [5, 6, 7, 0, 1, 2, 3, 4]
    assert sorted(completed) == list(range(8))

from __future__ import annotations

import asyncio
import errno
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.mongo_fixtures import register_test_backend
from tests.transfers.test_resumable_uploads import make
from tgdrive.transfers import staging
from tgdrive.transfers.lifecycle import lifecycle_from_dict
from tgdrive.transfers.staging import remaining_staging, staging_usage
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.uploads import UploadError


def test_governor_keeps_allocated_torrent_bytes_in_total_budget(tmp_path, monkeypatch):
    from dataclasses import replace

    from tgdrive.core.governor import CONCURRENCY, GIB, decide
    from tgdrive.transfers.staging import StorageUnavailable, check_staging

    context = {
        "kind": "torrent",
        "staging_size": 6 * GIB,
        "staging_written": 0,
        "staging_directory": str(tmp_path),
    }
    job = SimpleNamespace(
        id="torrent",
        terminal=False,
        task=None,
        context=context,
        lifecycle=lifecycle_from_dict(context),
    )
    manager = SimpleNamespace(registry=SimpleNamespace(staging_records=lambda: [job]))
    settings = SimpleNamespace(resolved_cache_dir=tmp_path)
    sample = dict(
        disk_total=100 * GIB,
        disk_free=14 * GIB,
        memory_available=GIB,
        cpus=1,
    )
    previous = dict(values=dict.fromkeys(CONCURRENCY, 1))
    free = sample["disk_free"]
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=1024**5, used=0, free=free),
    )
    for written in (0, 4 * GIB, 6 * GIB):
        job.context["staging_written"] = written
        job.lifecycle = replace(job.lifecycle, staging_written=written)
        reserved, remaining = staging_usage(manager)
        free = sample["disk_free"] - written
        previous = decide(
            sample
            | {"disk_free": free, "staging_allocated_bytes": reserved - remaining},
            previous,
        )
        settings.staging_budget_bytes = previous["values"]["staging_budget_bytes"]
        settings.min_free_bytes = previous["values"]["min_free_bytes"]
        assert settings.staging_budget_bytes == 9 * GIB
        check_staging(settings, manager, 6 * GIB, exclude=job.id, written=written)
    # Other disk users can still exhaust space, including after payload completion.
    free = 4 * GIB
    with pytest.raises(StorageUnavailable, match="free disk space"):
        check_staging(settings, manager, 6 * GIB, exclude=job.id, written=6 * GIB)


@pytest.mark.parametrize("failed", [True, False])
def test_a_refusal_names_the_space_that_failed_transfers_keep(tmp_path, failed):
    context = {
        "kind": "torrent",
        "staging_size": 300 * 2**20,
        "staging_written": 300 * 2**20,
        "staging_directory": str(tmp_path),
    }
    job = SimpleNamespace(
        id="torrent",
        terminal=failed,
        task=None,
        context=context,
        lifecycle=lifecycle_from_dict(context),
    )
    manager = SimpleNamespace(registry=SimpleNamespace(staging_records=lambda: [job]))
    settings = SimpleNamespace(
        resolved_cache_dir=tmp_path, staging_budget_bytes=400 * 2**20
    )
    with pytest.raises(staging.StorageUnavailable) as refused:
        staging.check_staging(settings, manager, 200 * 2**20)
    hint = "Failed transfers keep 300 MiB for Retry: retry or cancel them in Transfers"
    assert (hint in str(refused.value)) is failed
    assert ("Finish or cancel a transfer" in str(refused.value)) is not failed


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, tmp_path / "data")


async def test_upload_reservations_prevent_overbooking_and_release_after_cancel(
    tmp_path, monkeypatch
):
    uploads, _manager = make(
        tmp_path, min_free_bytes=20, upload_limit=100, staging_budget_bytes=1000
    )
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda path: SimpleNamespace(total=1024**5, used=0, free=150),
    )

    async def admit(name):
        return uploads.create(name, "/", 80)

    results = await asyncio.gather(admit("a"), admit("b"), return_exceptions=True)
    assert sum(isinstance(item, dict) for item in results) == 1
    failure = next(item for item in results if isinstance(item, UploadError))
    assert failure.status == 507 and "free disk space" in str(failure)
    item = next(item for item in results if isinstance(item, dict))
    assert uploads.path(item["id"]).stat().st_size == 0
    await uploads.cancel(item["id"])
    assert uploads.create("c", "/", 80)["offset"] == 0


async def test_browser_admission_includes_url_reservations_and_retained_bytes(
    tmp_path, monkeypatch
):
    uploads, manager = make(
        tmp_path, upload_limit=1000, staging_budget_bytes=1000, min_free_bytes=10
    )
    manager.uploads = uploads
    job = await manager.registry.create("downloading", total=100)
    job.context.update(staging_size=100, staging_written=40)
    (await manager.registry.update(job.id, status=TransferStatus.RUNNING))
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda path: SimpleNamespace(total=1024**5, used=0, free=150),
    )
    with pytest.raises(UploadError) as error:
        uploads.create("b", "/", 90)
    assert error.value.status == 507
    assert staging_usage(manager) == (100, 60)
    # Terminal failure releases future claims; retained bytes still count.
    path = tmp_path / "retained"
    path.write_bytes(b"x" * 40)
    job.context["local_path"] = str(path)
    (await manager.registry.update(job.id, status=TransferStatus.ERROR))
    assert staging_usage(manager) == (40, 0)


def test_large_declared_upload_can_exceed_16_gib_without_allocating_file(
    tmp_path, monkeypatch
):
    size = 20 * 1024**3
    uploads, _ = make(
        tmp_path,
        upload_limit=32 * 1024**3,
        staging_budget_bytes=64 * 1024**3,
        min_free_bytes=1024**3,
    )
    seen = []

    def disk(path):
        seen.append(path)
        return SimpleNamespace(total=1024**5, used=0, free=100 * 1024**3)

    monkeypatch.setattr("tgdrive.storage.capacity.shutil.disk_usage", disk)
    item = uploads.create("large.bin", "/", size)
    assert item["total_size"] == size
    assert uploads.path(item["id"]).stat().st_size == 0
    assert seen == [uploads.settings.resolved_cache_dir, uploads.root]


async def test_receipt_handoff_preserves_one_staging_reservation(tmp_path, monkeypatch):
    uploads, manager = make(
        tmp_path, staging_budget_bytes=200, upload_limit=100, min_free_bytes=10
    )
    manager.uploads = uploads
    item = uploads.create("a", "/", 80)
    assert staging_usage(manager) == (80, 80)
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda path: SimpleNamespace(total=1024**5, used=0, free=150),
    )
    with pytest.raises(UploadError):
        uploads.create("b", "/", 80)
    await uploads.append(item["id"], 0, b"x" * 80)
    await uploads.complete(item["id"])
    assert staging_usage(manager) == (80, 0)


async def test_disk_quota_error_keeps_receipt_acknowledgement_for_resume(
    tmp_path, monkeypatch
):
    uploads, _ = make(tmp_path)
    item = uploads.create("a", "/", 3)
    original = uploads.path(item["id"]).open

    class FullFile:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def truncate(self, offset):
            pass

        def seek(self, offset):
            pass

        def write(self, body):
            raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(
        type(uploads.root),
        "open",
        lambda self, *args, **kwargs: (
            FullFile() if self.name.endswith(".part") else original(*args, **kwargs)
        ),
    )
    with pytest.raises(UploadError) as error:
        await uploads.append(item["id"], 0, b"abc")
    assert error.value.status == 507
    assert uploads.get(item["id"])["offset"] == 0


def test_unavailable_disk_fails_before_creating_receipt(tmp_path, monkeypatch):
    uploads, _ = make(tmp_path)

    def missing(path):
        raise OSError("drive offline")

    monkeypatch.setattr("tgdrive.storage.capacity.shutil.disk_usage", missing)
    with pytest.raises(UploadError) as error:
        uploads.create("a", "/", 3)
    assert error.value.status == 503
    assert not list(uploads.root.glob("*.part"))


async def test_url_waits_for_pending_browser_receipt_then_reuses_released_space(
    tmp_path, monkeypatch
):
    from tests.transfers.test_remote import (
        PUBLIC_DNS,
        FakeResolver,
        FakeResponse,
        FakeSession,
    )
    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.remote import RemoteClient

    manager, store, _, pool = await make_manager(tmp_path, max_size=100)
    manager.settings.staging_budget_bytes = 80
    manager.settings.min_free_bytes = 0
    uploads, _ = make(tmp_path, manager=manager, staging_budget_bytes=80)
    manager.uploads = uploads
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=10000, used=0, free=10000),
    )
    response = FakeResponse(200, headers={"Content-Length": "80"}, chunks=[b"x" * 80])
    manager.remote = RemoteClient(
        max_bytes=100,
        session=FakeSession([response]),
        resolver=FakeResolver(PUBLIC_DNS),
    )
    entered, release = threading.Event(), threading.Event()
    publishing, finish_publish = asyncio.Event(), asyncio.Event()
    update = manager.registry.update

    async def hold_publication(identity, **kwargs):
        if kwargs.get("phase") == "downloading" and kwargs.get("current") == 0:
            publishing.set()
            await finish_publish.wait()
        return await update(identity, **kwargs)

    monkeypatch.setattr(manager.registry, "update", hold_publication)

    def fail_receipt(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        raise OSError("Synthetic failure before receipt persistence")

    monkeypatch.setattr(uploads, "_open_receipt", fail_receipt)
    create = asyncio.create_task(uploads.create_async("browser.txt", "/", 80))
    record = None
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        waiting = asyncio.Event()
        cancelable = manager.remote._cancelable

        async def observe_wait(operation, event, **kwargs):
            if (
                record is not None
                and record.context.get("download_mode") == "waiting_storage"
            ):
                waiting.set()
            return await cancelable(operation, event, **kwargs)

        monkeypatch.setattr(manager.remote, "_cancelable", observe_wait)
        record = await manager.start_remote(
            url="https://files.example/a", destination="/", filename=None
        )
        await asyncio.wait_for(waiting.wait(), 3)
        assert list(response.content.chunks) == [b"x" * 80]
        assert staging_usage(manager) == (80, 80)

        release.set()
        with pytest.raises(OSError, match="before receipt persistence"):
            await create
        await asyncio.wait_for(publishing.wait(), 5)
        assert staging_usage(manager) == (80, 80)
        with pytest.raises(UploadError, match="reserved by other transfers") as exc:
            await uploads.create_async("second-browser.txt", "/", 80)
        assert exc.value.status == 507
        finish_publish.set()
        assert record.task is not None
        await asyncio.wait_for(record.task, 5)
        assert record.status == TransferStatus.COMPLETED, record.error
        assert staging_usage(manager) == (0, 0)
    finally:
        release.set()
        finish_publish.set()
        await asyncio.gather(create, return_exceptions=True)
        if record is not None and record.task is not None and not record.task.done():
            record.cancel_event.set()
            await record.task
        await manager.close()
        await pool.stop()
        store.close()


@pytest.mark.parametrize("known", [True, False])
@pytest.mark.parametrize("reserved", [True, False])
async def test_url_import_checks_shared_space_before_reading_body(
    tmp_path, monkeypatch, known, reserved
):
    from tests.transfers.test_remote import (
        PUBLIC_DNS,
        FakeResolver,
        FakeResponse,
        FakeSession,
    )
    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.remote import RemoteClient

    manager, store, _, pool = await make_manager(tmp_path, max_size=100)
    manager.settings.min_free_bytes = 10
    response = FakeResponse(
        200, headers={"Content-Length": "80"} if known else {}, chunks=[b"x" * 80]
    )
    manager.remote = RemoteClient(
        max_bytes=100,
        session=FakeSession([response]),
        resolver=FakeResolver(PUBLIC_DNS),
    )
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda path: SimpleNamespace(total=1024**5, used=0, free=50),
    )
    record = await manager.start_remote(
        url="https://files.example/a", destination="/", filename=None
    )
    if reserved:
        # A restarted import must recheck admission even if its old reservation
        # has the same size as this source response.
        record.context.update(staging_size=80 if known else 100, staging_written=40)
        (await manager.registry.persist(record))
    import asyncio

    waiting = asyncio.Event()
    original_cancelable = manager.remote._cancelable

    async def observe_wait(operation, event, **kwargs):
        if record.context.get("download_mode") == "waiting_storage":
            waiting.set()
        return await original_cancelable(operation, event, **kwargs)

    monkeypatch.setattr(manager.remote, "_cancelable", observe_wait)
    await asyncio.wait_for(waiting.wait(), 3)
    assert record.task is not None
    assert not record.task.done()
    assert list(response.content.chunks) == [b"x" * 80]
    record.cancel_event.set()
    await record.task
    assert record.status == TransferStatus.CANCELLED
    assert not list((tmp_path / "cache" / "remote" / record.id).glob("*.part"))
    await manager.remote.close()
    await pool.stop()
    store.close()


@pytest.mark.parametrize("known", [True, False])
async def test_url_reserves_once_and_reports_live_written_bytes(
    tmp_path, monkeypatch, known, mongo_backend
):
    from tests.transfers.test_remote import (
        PUBLIC_DNS,
        FakeResolver,
        FakeResponse,
        FakeSession,
    )
    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.remote import RemoteClient
    from tgdrive.transfers.staging import check_staging
    from tgdrive.transfers.tasks import TransferRegistry

    manager, store, _, pool = await make_manager(tmp_path, max_size=100)
    manager.registry = TransferRegistry(
        mongo=mongo_backend.db.jobs, mongo_backend=mongo_backend
    )
    manager.settings.min_free_bytes = 0
    response = FakeResponse(
        200,
        headers={"Content-Length": "64"} if known else {},
        chunks=[b"x"] * 64,
    )
    manager.remote = RemoteClient(
        max_bytes=100,
        session=FakeSession([response]),
        resolver=FakeResolver(PUBLIC_DNS),
    )
    admissions = []
    written = []

    def admit(*args, **kwargs):
        admissions.append(args[2])
        return check_staging(*args, **kwargs)

    monkeypatch.setattr("tgdrive.transfers.staging.check_staging", admit)
    original_progress = manager.remote._report_progress

    async def observe(callback, current, total):
        await original_progress(callback, current, total)
        written.append(current)
        expected = 64 if known else 100
        assert staging_usage(manager) == (expected, expected - current)
        assert manager.registry._durable[record.id]["current"] == 0
        assert (
            manager.registry._durable[record.id]["lifecycle"].get("staging_written", 0)
            == 0
        )

    monkeypatch.setattr(manager.remote, "_report_progress", observe)
    record = await manager.start_remote(
        url="https://files.example/a", destination="/", filename=None
    )
    try:
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.COMPLETED, record.error
        assert admissions == [64 if known else 100]
        assert written == list(range(65))
    finally:
        await manager.close()
        await pool.stop()
        store.close()


async def test_waiting_url_reserves_a_window_instead_of_the_whole_file(
    tmp_path, monkeypatch
):
    import asyncio

    from tests.transfers.test_remote import (
        PUBLIC_DNS,
        FakeResolver,
        FakeResponse,
        FakeSession,
    )
    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.remote import RemoteClient

    manager, store, _, pool = await make_manager(tmp_path, max_size=100)
    manager.settings.staging_budget_bytes = 64
    manager.settings.min_free_bytes = 0
    monkeypatch.setattr("tgdrive.transfers.remote_scheduler.WARM_STAGING_WINDOW", 8)
    first_read, warm_read = asyncio.Event(), asyncio.Event()
    first = FakeResponse(200, headers={"Content-Length": "48"}, chunks=[b"x" * 48])
    second = FakeResponse(200, headers={"Content-Length": "48"}, chunks=[b"y" * 48])

    async def held_read(size):
        first_read.set()
        return await asyncio.Future[bytes]()

    original_read = second.content.read

    async def observe_read(size):
        warm_read.set()
        return await original_read(size)

    first.content.read = held_read
    second.content.read = observe_read
    manager.remote = RemoteClient(
        max_bytes=100,
        chunk_size=4,
        download_concurrency=1,
        session=FakeSession([first, second]),
        resolver=FakeResolver(PUBLIC_DNS),
    )
    records = []
    try:
        records.append(
            await manager.start_remote(
                url="https://files.example/first", destination="/", filename=None
            )
        )
        await asyncio.wait_for(first_read.wait(), 3)
        records.append(
            await manager.start_remote(
                url="https://files.example/second", destination="/", filename=None
            )
        )
        await asyncio.wait_for(warm_read.wait(), 3)
        assert records[0].context["staging_size"] == 48
        assert records[1].context["staging_size"] == 8
        assert records[1].context["download_mode"] == "warm"
        assert staging_usage(manager)[0] == 56
    finally:
        for record in records:
            record.cancel_event.set()
        await asyncio.gather(*(record.task for record in records))
        await manager.close()
        await pool.stop()
        store.close()


@pytest.mark.parametrize("kind", ["pending", "receipt", "url", "torrent", "extract"])
def test_lower_cap_preserves_only_existing_claim_and_keeps_free_space_guard(
    tmp_path, monkeypatch, kind
):
    from tgdrive.transfers.staging import StorageUnavailable, check_staging

    manager = SimpleNamespace(_pending_staging={"other": 10})
    if kind == "pending":
        manager._pending_staging["admitted"] = 80
    elif kind == "receipt":
        manager.uploads = SimpleNamespace(
            reservations=lambda: [
                {
                    "id": "admitted",
                    "state": "receiving",
                    "total_size": 80,
                    "offset": 0,
                }
            ]
        )
    else:
        from tgdrive.transfers.lifecycle import lifecycle_from_dict

        context = {
            "kind": kind,
            "staging_size": 80,
            "staging_written": 0,
            "staging_directory": str(tmp_path),
        }
        job = SimpleNamespace(
            id="admitted",
            terminal=False,
            task=None,
            context=context,
            lifecycle=lifecycle_from_dict(context),
        )
        manager.registry = SimpleNamespace(staging_records=lambda: [job])
    settings = SimpleNamespace(
        staging_budget_bytes=50, min_free_bytes=10, resolved_cache_dir=tmp_path
    )
    free = 200
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=1024**5, used=0, free=free),
    )
    check_staging(settings, manager, 80, exclude="admitted")
    check_staging(settings, manager, 70, exclude="admitted")
    for size, identity in [(81, "admitted"), (1, "new")]:
        with pytest.raises(StorageUnavailable, match="reserved"):
            check_staging(settings, manager, size, exclude=identity)
    free = 99
    with pytest.raises(StorageUnavailable, match="free disk space"):
        check_staging(settings, manager, 80, exclude="admitted")


@pytest.mark.parametrize("probe_state", ["limited", "unavailable"])
def test_backing_capacity_limits_staging_without_guest_fallback(
    tmp_path, monkeypatch, probe_state
):
    from tgdrive.transfers.staging import StorageUnavailable, check_staging

    target = tmp_path / "cache"
    target.mkdir()
    probe = tmp_path / "backing"
    probe.mkdir()
    if probe_state == "unavailable":
        (probe / "unexpected").write_bytes(b"x")
    settings = SimpleNamespace(
        resolved_cache_dir=target,
        cache_backing_capacity_dir=probe,
        staging_budget_bytes=1000,
        min_free_bytes=10,
    )
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda path: SimpleNamespace(
            total=1000, used=0, free=1000 if Path(path) == target else 29
        ),
    )
    with pytest.raises(StorageUnavailable) as caught:
        check_staging(settings, SimpleNamespace(), 20)
    assert caught.value.status == (503 if probe_state == "unavailable" else 507)


def test_staging_physical_guard_subtracts_only_future_other_reservations(
    tmp_path, monkeypatch
):
    from tgdrive.transfers.lifecycle import lifecycle_from_dict
    from tgdrive.transfers.staging import check_staging

    own_context = {"staging_size": 80, "staging_written": 60}
    other_context = {"staging_size": 40, "staging_written": 30}
    own = SimpleNamespace(
        id="own",
        terminal=False,
        task=None,
        context=own_context,
        lifecycle=lifecycle_from_dict(own_context),
    )
    other = SimpleNamespace(
        id="other",
        terminal=False,
        task=None,
        context=other_context,
        lifecycle=lifecycle_from_dict(other_context),
    )
    manager = SimpleNamespace(
        registry=SimpleNamespace(staging_records=lambda: [own, other])
    )
    settings = SimpleNamespace(
        resolved_cache_dir=tmp_path,
        staging_budget_bytes=200,
        min_free_bytes=10,
    )
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=1000, used=960, free=40),
    )
    # 20 own future bytes + 10 other future bytes + 10 reserve, exactly.
    check_staging(settings, manager, 80, exclude="own", written=60)


async def test_admitted_url_waits_cancellably_if_capacity_disappears_before_write(
    tmp_path, monkeypatch
):
    from tests.transfers.test_remote import (
        PUBLIC_DNS,
        FakeResolver,
        FakeResponse,
        FakeSession,
    )
    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.remote import RemoteClient

    manager, store, _, pool = await make_manager(tmp_path, max_size=100)
    manager.settings.min_free_bytes = 10
    response = FakeResponse(200, headers={"Content-Length": "80"}, chunks=[b"x" * 80])
    manager.remote = RemoteClient(
        max_bytes=100,
        session=FakeSession([response]),
        resolver=FakeResolver(PUBLIC_DNS),
    )
    free = 10000
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=10000, used=10000 - free, free=free),
    )
    read = response.content.read

    async def consume_available_space(size):
        nonlocal free
        chunk = await read(size)
        free = 50
        return chunk

    monkeypatch.setattr(response.content, "read", consume_available_space)
    record = await manager.start_remote(
        url="https://files.example/a", destination="/", filename=None
    )
    waiting = asyncio.Event()
    cancelable = manager.remote._cancelable

    async def observe_wait(operation, event, **kwargs):
        if record.context.get("download_mode") == "waiting_storage":
            waiting.set()
        return await cancelable(operation, event, **kwargs)

    monkeypatch.setattr(manager.remote, "_cancelable", observe_wait)
    try:
        await asyncio.wait_for(waiting.wait(), 3)
        assert record.task is not None and not record.task.done()
        # One admitted chunk is bounded in memory; none reached staging.
        assert list(response.content.chunks) == []
        parts = list((tmp_path / "cache" / "remote" / record.id).glob("*.part"))
        assert len(parts) == 1 and parts[0].stat().st_size == 0
        record.cancel_event.set()
        await record.task
        assert record.status == TransferStatus.CANCELLED
        assert not list((tmp_path / "cache" / "remote" / record.id).glob("*.part"))
    finally:
        record.cancel_event.set()
        if record.task is not None:
            await record.task
        await manager.remote.close()
        await pool.stop()
        store.close()


async def test_caches_share_one_reading_of_the_space_that_uploads_need(
    tmp_path, monkeypatch
):
    uploads, manager = make(tmp_path, upload_limit=1000, staging_budget_bytes=1000)
    manager.uploads = uploads
    now = [100.0]
    monkeypatch.setattr(staging.time, "monotonic", lambda: now[0])
    measured = []
    usage = staging.staging_usage

    def counted(*args, **options):
        measured.append(now[0])
        return usage(*args, **options)

    monkeypatch.setattr(staging, "staging_usage", counted)
    assert [remaining_staging(manager) for _ in range(100)] == [0] * 100
    assert len(measured) == 1
    # An accepted upload is never missing from the next answer.
    item = uploads.create("a", "/", 80)
    measured.clear()
    assert [remaining_staging(manager) for _ in range(100)] == [80] * 100
    assert len(measured) == 1
    # A released claim is noticed later; until then caches leave too much room.
    await uploads.cancel(item["id"])
    assert remaining_staging(manager) == 80
    now[0] += staging.STAGING_READING_SECONDS
    assert remaining_staging(manager) == 0


async def test_uploads_and_streams_that_start_together_never_overbook_the_disk(
    tmp_path, monkeypatch
):
    uploads, manager = make(
        tmp_path, upload_limit=100, staging_budget_bytes=10_000, min_free_bytes=20
    )
    manager.uploads = uploads
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda path: SimpleNamespace(total=1024**5, used=0, free=20 + 3 * 80 + 79),
    )
    leaves_room_for = []

    async def stream():
        for _ in range(20):
            leaves_room_for.append(
                (remaining_staging(manager), staging_usage(manager)[1])
            )
            await asyncio.sleep(0)

    async def upload(index):
        await asyncio.sleep(0)
        return uploads.create(f"{index}", "/", 80)

    results = await asyncio.gather(
        *(stream() for _ in range(20)),
        *(upload(index) for index in range(30)),
        return_exceptions=True,
    )
    accepted = [item for item in results if isinstance(item, dict)]
    refused = [item for item in results if isinstance(item, UploadError)]
    assert (len(accepted), len(refused)) == (3, 27)
    assert all(error.status == 507 for error in refused)
    assert all(shared >= exact for shared, exact in leaves_room_for)
    assert leaves_room_for[-1] == (240, 240)

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock, call

import pytest
from telethon.errors import FloodWaitError

import tgdrive.core.runtime as runtime_module
from tests.support.mongo_fixtures import Collection, new_store
from tgdrive import __version__
from tgdrive.core.config import Settings
from tgdrive.core.runtime import Runtime
from tgdrive.recovery.mongo_backup import MongoProtection
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.remote import RemoteClient


def settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "API_ID": 12345,
        "API_HASH": "a" * 32,
        "BOT_TOKENS": "123456:" + "x" * 30,
        "STORAGE_CHANNEL": -1001234567890,
        "ADMIN_PASSWORD": "correct horse battery staple",
        "SESSION_SECRET": "s" * 48,
        "ENCRYPTION_KEY": "e" * 64,
        "DATA_DIR": tmp_path / "data",
        "CACHE_DIR": tmp_path / "cache",
        "COOKIE_SECURE": False,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture(autouse=True)
def mongo_backend(monkeypatch):
    """Exercise lifecycle orchestration against an explicit database adapter."""
    backend = MagicMock()
    backend.transaction.side_effect = lambda callback: callback(None)
    from tgdrive.core import encryption

    # A current drive always carries its key check; other settings are absent.
    backend.db.settings.find_one.side_effect = lambda query, **_: (
        encryption.key_record("e" * 64) if query.get("_id") == "encryption" else None
    )
    # The backup journal needs real document storage to round-trip its state.
    for name in ("replica_state", "replica_chunks", "replica_copies", "nodes"):
        setattr(backend.db, name, Collection())
    for name in ("jobs", "receipts", "bot_folders"):
        getattr(backend.db, name).find.return_value = []
    monkeypatch.setattr("tgdrive.storage.mongo.for_settings", lambda _: backend)
    monkeypatch.setattr("tgdrive.storage.mongo.initialize_if_empty", lambda *_: False)
    monkeypatch.setattr("tgdrive.storage.mongo.database_is_empty", lambda *_: False)
    monkeypatch.setattr(
        "tgdrive.replication.replica_activation.apply_activation", lambda *_: None
    )
    return backend


class FakePool:
    pace_send: Callable[[int], Awaitable[None]]
    defer_channel: Callable[[float], Awaitable[None]]

    def __init__(self, *, fail_start: bool = False) -> None:
        self.fail_start = fail_start
        self.started = False
        self.stopped = False

    async def set_uploads_per_bot(self, value: int) -> None:
        self.uploads_per_bot = value

    async def start(self) -> None:
        if self.fail_start:
            raise RuntimeError("bad credentials")
        self.started = True

    async def stop(self, *, drain_timeout: float | None = None):
        assert drain_timeout in {runtime_module.POOL_DRAIN_SECONDS, 10}
        self.stopped = True
        return ()


class FakeRemote:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class FakeBackup:
    def __init__(self, store: MongoStore) -> None:
        self.store = store
        self.backups = 0
        self.started = False
        self.stopped = False
        self.stop_requested = False

    def request_stop(self) -> None:
        self.stop_requested = True

    async def restore(self) -> MongoStore:
        return self.store

    async def backup(self, store: MongoStore) -> bool:
        self.backups += 1
        store.export()
        return True

    def start(self, _store: MongoStore) -> None:
        self.started = True

    async def stop(self, _store: MongoStore) -> None:
        self.stopped = True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "writer_running"),
    [("torrent", False), ("extract", False), ("torrent", True)],
)
async def test_startup_tunes_restored_staging_before_transfer_or_bot_admission(
    tmp_path, monkeypatch, mongo_backend, kind, writer_running
):
    from tgdrive.core import governor
    from tgdrive.transfers.manager import TransferManager
    from tgdrive.transfers.staging import check_staging, staging_usage
    from tgdrive.transfers.torrent import lock_torrent_workspace

    gib = governor.GIB
    config = settings(tmp_path, PRELOAD_MAX_JOBS=8)
    job_id = "r" * 24
    area = "torrents" if kind == "torrent" else "archives"
    directory = config.resolved_cache_dir / area / job_id
    reserved = 6 * gib if writer_running else 0
    expected_budget = 3 * gib + reserved
    directory.mkdir(parents=True)
    mongo_backend.db.jobs = Collection()
    mongo_backend.db.jobs.insert_one(
        {
            "_id": job_id,
            "data": {
                "id": job_id,
                "phase": "downloading",
                "status": "queued",
                "current": 4 * gib,
                "total": 6 * gib,
                "created_at": 1.0,
                "updated_at": 1.0,
                "context": {
                    "kind": kind,
                    "source_kind": kind,
                    "staging_directory": str(directory),
                    "staging_size": 6 * gib,
                    "staging_written": 4 * gib,
                },
            },
        }
    )
    mongo_backend.db.receipts = Collection()
    mongo_backend.db.receipts.insert_one(
        {
            "_id": "b" * 32,
            "data": {
                "id": "b" * 32,
                "state": "receiving",
                "total_size": 4 * gib,
                "offset": 3 * gib,
                "expires_at": 1e12,
            },
        }
    )
    runtime = Runtime(config, pool=cast(ClientPool, FakePool()))
    runtime.backup = cast(
        MongoProtection, FakeBackup(new_store(tmp_path / "drive.json"))
    )
    runtime.remote = cast(RemoteClient, FakeRemote())
    admissions = []

    def measure(path, media_path):
        assert path == config.resolved_cache_dir
        assert media_path == config.resolved_data_dir / "media-cache"
        return {
            "memory_limit": None,
            "memory_available": None,
            "cpus": 1,
            "disk_total": 100 * gib,
            "disk_free": 8 * gib,
        }

    async def recover(manager):
        assert manager is runtime.transfers
        job = manager.registry.get(job_id)
        assert job.status == "error" and job.phase == "interrupted"
        assert directory.exists() == bool(reserved)
        assert staging_usage(manager) == (reserved, 0)
        assert config.staging_budget_bytes == config.max_file_size == expected_budget
        assert manager.registry.get("b" * 32).status == "error"
        assert config.min_free_bytes == 5 * gib
        assert config.preload_max_jobs == 4
        check_staging(config, manager, 0)
        assert (
            runtime.governor.snapshot()["measurements"]["staging_allocated_bytes"]
            == reserved
        )
        admissions.append("recover")

    def bot_client(_settings):
        assert admissions == ["recover"]
        assert config.staging_budget_bytes == expected_budget
        admissions.append("bot")

    monkeypatch.setattr(governor, "measure", measure)
    monkeypatch.setattr(governor.Governor, "start", lambda _: None)
    monkeypatch.setattr(TransferManager, "recover", recover)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", bot_client)
    monkeypatch.setattr(
        "tgdrive.storage.capacity.shutil.disk_usage",
        lambda _: SimpleNamespace(total=100 * gib, used=92 * gib, free=8 * gib),
    )
    try:
        with lock_torrent_workspace(directory) if writer_running else nullcontext():
            await runtime.start()
            assert runtime.ready
            assert admissions == ["recover", "bot"]
        if writer_running:
            assert directory.exists()
            await runtime.governor.tick()
            manager = runtime.transfers
            assert manager is not None
            failed = manager.registry.get(job_id)
            assert failed.status == "error" and failed.task is None
            assert not directory.exists()
            assert staging_usage(manager) == (0, 0)
            assert config.staging_budget_bytes == 3 * gib
            assert admissions == ["recover", "bot"]
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_failed_receipt_restore_preserves_error_and_closes_started_resources(
    tmp_path, monkeypatch
):
    store = new_store(tmp_path / "drive.json")
    store.close = Mock(wraps=store.close)
    pool = FakePool()
    remote = FakeRemote()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime.backup = cast(MongoProtection, FakeBackup(store))
    runtime.remote = cast(RemoteClient, remote)

    def fail(*_):
        raise RuntimeError("receipt catalog unavailable")

    monkeypatch.setattr("tgdrive.transfers.uploads.ResumableUploads", fail)
    with pytest.raises(RuntimeError, match="receipt catalog unavailable"):
        await runtime.start()
    assert remote.closed and pool.stopped
    store.close.assert_called_once_with()
    assert runtime._owner_lock is None
    assert not runtime._mongo_acquired


@pytest.mark.asyncio
async def test_runtime_starts_once_and_stops_components(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = new_store(tmp_path / "drive.json")
    pool = FakePool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    backup = FakeBackup(store)
    remote = FakeRemote()
    runtime.backup = cast(MongoProtection, backup)
    runtime.remote = cast(RemoteClient, remote)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    discover = AsyncMock()
    initialize = Mock()
    monkeypatch.setattr(
        "tgdrive.replication.replica.ChannelReplica.discover_backup", discover
    )
    monkeypatch.setattr("tgdrive.storage.mongo.initialize_if_empty", initialize)
    # A process that was killed left a half received and a staged upload.
    staged = runtime.settings.resolved_cache_dir / "uploads"
    (staged / "incoming").mkdir(parents=True)
    (staged / "incoming" / "half.part").write_bytes(b"x")
    (staged / "job.upload").write_bytes(b"y")

    await runtime.start()
    await runtime.start()
    assert [path.name for path in staged.iterdir()] == ["job.upload"]
    names = {task.get_name() for task in asyncio.all_tasks()}
    assert "transfer-maintenance" in names
    discover.assert_not_awaited()
    initialize.assert_not_called()

    assert runtime.ready
    assert runtime.store is store
    assert runtime.transfers is not None
    assert backup.backups == 1
    assert backup.started
    assert pool.started

    await runtime.stop()
    names = {task.get_name() for task in asyncio.all_tasks()}
    assert "transfer-maintenance" not in names
    assert not runtime.ready
    assert backup.stopped
    assert remote.closed
    assert pool.stopped


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", [False, True])
async def test_runtime_persists_recovery_key_before_workers_without_blocking_browsing(
    tmp_path,
    monkeypatch,
    conflict,
):
    import threading

    from tgdrive.replication.replica import ChannelReplica
    from tgdrive.settings.managed_settings import SettingsProblem

    store = new_store(tmp_path / "drive.json")
    pool = FakePool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    backup = FakeBackup(store)
    runtime.backup = cast(MongoProtection, backup)
    runtime.remote = cast(RemoteClient, FakeRemote())
    caller = threading.get_ident()
    calls = []

    def persist(replica):
        assert replica.runtime.store is store
        assert not backup.started and not pool.started
        assert threading.get_ident() != caller
        calls.append(True)
        if conflict:
            raise SettingsProblem(
                "Recovery key conflict", code="RECOVERY_KEY_CONFLICT", status=409
            )
        return "a1" * 32

    monkeypatch.setattr(ChannelReplica, "key", persist)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    try:
        await runtime.start()
        assert calls == [True]
        assert runtime.ready and backup.started and pool.started
        assert runtime.store is not None
        assert runtime.store.list_directory("/") == {}
        if conflict:
            assert runtime.replica.status()["error"]["code"] == "RECOVERY_KEY_CONFLICT"
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_telegram_outage_keeps_local_metadata_available(tmp_path: Path) -> None:
    pool = FakePool(fail_start=True)
    config = settings(tmp_path)
    config.resolved_data_dir.mkdir(parents=True)
    store = new_store(config.resolved_data_dir / "drive")
    runtime = Runtime(config, pool=cast(ClientPool, pool))
    runtime.backup = cast(MongoProtection, FakeBackup(store))
    remote = FakeRemote()
    runtime.remote = cast(RemoteClient, remote)
    await runtime.start()
    assert runtime.ready
    assert runtime.store is not None
    assert runtime.store.list_directory("/") == {}
    await runtime.stop()
    assert pool.stopped
    assert remote.closed
    assert not runtime.ready


@pytest.mark.parametrize("failure", ["ping", "acquire", "transaction"])
async def test_mongodb_failure_rejects_startup_even_with_recovery_state(
    tmp_path, mongo_backend, failure, caplog
):
    from tgdrive.replication.replica_activation import ActivationError

    getattr(mongo_backend, failure).side_effect = DatabaseUnavailable(
        "Synthetic MongoDB failure"
    )
    pool = FakePool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime._activation_unavailable = ActivationError("Pending recovery activation")
    restore = AsyncMock()
    runtime.backup = Mock(restore=restore)

    with pytest.raises(DatabaseUnavailable, match="MongoDB failure"):
        await runtime.start()

    assert not runtime.ready
    assert not hasattr(runtime, "replica")
    restore.assert_not_awaited()
    assert pool.stopped
    assert not pool.started
    assert runtime._owner_lock is None
    assert "startup rejected" in caplog.text
    assert "restart the deployment" in caplog.text


async def test_activation_resource_error_survives_web_setup_and_recovery_startup(
    tmp_path, monkeypatch
):
    import threading

    from tgdrive.replication.replica import ChannelReplica
    from tgdrive.replication.replica_activation import MANIFEST, ActivationError
    from tgdrive.web.app import create_app

    config = settings(tmp_path)
    path = config.resolved_data_dir / MANIFEST
    path.parent.mkdir(parents=True)
    with path.open("wb") as record:
        record.write(b"preserve pending activation")
        record.truncate(64 * 1024**2 + 1)
    path.chmod(0o600)
    pool = FakePool()
    runtime = Runtime(config, pool=cast(ClientPool, pool))
    runtime.remote = cast(RemoteClient, FakeRemote())
    caller, failures = threading.get_ident(), []
    original = ChannelReplica._record_failure

    def record_failure(replica, error):
        assert threading.get_ident() != caller
        failures.append(error)
        return original(replica, error)

    monkeypatch.setattr(ChannelReplica, "_record_failure", record_failure)
    monkeypatch.setattr(ChannelReplica, "start", lambda _self: None)
    app = create_app(config, runtime=runtime)
    preserved = runtime._activation_unavailable
    assert isinstance(preserved, ActivationError)
    assert preserved.code == "ACTIVATION_RESOURCE_LIMIT"
    try:
        await runtime.start()
        assert len(failures) == 1
        assert failures[0].code == preserved.code
        assert str(failures[0]) == str(preserved)
        assert runtime.recovery_only and runtime.store is None
        assert runtime.transfers is None and not pool.started
        status = await asyncio.to_thread(runtime.replica.status)
        assert status["error"]["code"] == preserved.code
        assert status["error"]["detail"] == str(preserved)
        assert "64 MiB" in status["error"]["detail"]
        from tgdrive.settings.managed_settings import SettingsProblem

        for action in ("retry", "resume", "disable"):
            with pytest.raises(SettingsProblem) as failure:
                await runtime.replica.action(action)
            assert failure.value.code == "ACTIVATION_RESOURCE_LIMIT"
            assert failure.value.status == 409
            after = await asyncio.to_thread(runtime.replica.status)
            assert after["error"] == status["error"]
        assert path.stat().st_size == 64 * 1024**2 + 1
        assert not (path.parent / "recovery-archive").exists()
    finally:
        app.state.sessions.close()
        await runtime.stop()


@pytest.mark.parametrize("key", ["candidate", "job", "config", "status"])
async def test_oversize_legacy_journal_stops_startup_without_redecoding_or_erasure(
    tmp_path, monkeypatch, mongo_backend, key
):
    import copy
    import json
    import threading

    from tgdrive.replication.replica import ChannelReplica

    config = settings(tmp_path)
    monkeypatch.setattr("tgdrive.recovery.staged_snapshot.MAX_VALUE_ITEMS", 65_536)
    raw = json.dumps([{}] * 65_537)
    mongo_backend.db.replica_state.insert_one({"_id": key, "length": len(raw)})
    mongo_backend.db.replica_chunks.insert_one(
        {"_id": key + "\x000", "key": key, "index": 0, "data": raw}
    )
    preserved = copy.deepcopy(
        (mongo_backend.db.replica_state.rows, mongo_backend.db.replica_chunks.rows)
    )
    find = mongo_backend.db.replica_chunks.find
    caller, reads = threading.get_ident(), []

    def counted_read(query, *args, **kwargs):
        if query.get("key") == key:
            assert threading.get_ident() != caller
            reads.append(query)
        return find(query, *args, **kwargs)

    monkeypatch.setattr(mongo_backend.db.replica_chunks, "find", counted_read)
    initialize = Mock(side_effect=AssertionError("Must preserve pending recovery"))
    monkeypatch.setattr("tgdrive.storage.mongo.initialize_if_empty", initialize)
    monkeypatch.setattr(ChannelReplica, "start", lambda _self: None)
    pool = FakePool()
    runtime = Runtime(config, pool=cast(ClientPool, pool))
    runtime.remote = cast(RemoteClient, FakeRemote())
    try:
        await runtime.start()
        assert runtime.recovery_only and runtime.store is None
        assert runtime.transfers is None and not pool.started
        for _ in range(2):
            status = await asyncio.to_thread(runtime.replica.status)
            assert status["error"]["code"] == "ACTIVATION_RESOURCE_LIMIT"
            assert "preserv" in status["error"]["action"].lower()
        assert len(reads) == 1
        assert preserved == (
            mongo_backend.db.replica_state.rows,
            mongo_backend.db.replica_chunks.rows,
        )
        initialize.assert_not_called()
    finally:
        await runtime.stop()


@pytest.mark.parametrize("pinned", ["drive.json", "v2.1-main", "v2.1-backup"])
async def test_known_legacy_pin_stops_fresh_initialization(
    tmp_path, monkeypatch, mongo_backend, pinned
):
    from telethon.tl.types import DocumentAttributeFilename

    from tgdrive.replication.replica import ChannelReplica
    from tgdrive.replication.replica_transport import ReplicaTransport

    class LegacyPin:
        async def start(self):
            pass

        async def close(self):
            pass

        async def inspect(self, *_args, **_kwargs):
            return {}

        async def pinned_message(self, _channel, **_kwargs):
            return 77

        async def download(self, _channel, _message, destination, **_kwargs):
            if pinned != "drive.json":
                samples = Path(__file__).parents[1] / "fixtures" / "recovery"
                shutil.copy(samples / f"{pinned}-channel.tgdb", destination)
                return
            ReplicaTransport._capsule(
                SimpleNamespace(
                    size=123, attributes=[DocumentAttributeFilename(pinned)]
                )
            )
            raise AssertionError("A file list must not be imported")

    initialize = Mock(side_effect=AssertionError("Must preserve the legacy drive"))
    monkeypatch.setattr("tgdrive.storage.mongo.initialize_if_empty", initialize)
    monkeypatch.setattr("tgdrive.storage.mongo.database_is_empty", lambda *_: True)
    monkeypatch.setattr("tgdrive.storage.upgrade.upgrade", lambda *_: None)
    constructor = ChannelReplica.__init__

    def replica_with_legacy_transport(self, *args, **kwargs):
        constructor(self, *args, **kwargs, transport_factory=lambda *_: LegacyPin())

    monkeypatch.setattr(ChannelReplica, "__init__", replica_with_legacy_transport)
    monkeypatch.setattr(ChannelReplica, "start", lambda _self: None)
    pool = FakePool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime.remote = cast(RemoteClient, FakeRemote())
    try:
        await runtime.start()
        assert runtime.recovery_only and runtime.store is None
        assert runtime.transfers is None and not pool.started
        status = await asyncio.to_thread(runtime.replica.status)
        assert status["error"]["code"] == "LEGACY_BACKUP_REQUIRES_UPGRADE"
        initialize.assert_not_called()
    finally:
        await runtime.stop()


def test_runtime_rejects_dangerous_cache_root(tmp_path: Path) -> None:
    root = Path(tmp_path.anchor)
    runtime = Runtime(
        settings(tmp_path, CACHE_DIR=root), pool=cast(ClientPool, FakePool())
    )

    with pytest.raises(ValueError, match="CACHE_DIR"):
        runtime._prepare_runtime_directories()


@pytest.mark.parametrize("nested", ["data-in-cache", "cache-in-data", "equal"])
def test_runtime_rejects_overlapping_storage_before_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nested: str
) -> None:
    cache = tmp_path / "cache"
    data = cache / "uploads" / "metadata"
    if nested == "cache-in-data":
        cache, data = data, cache
    elif nested == "equal":
        data = cache
    removed: list[Path] = []
    monkeypatch.setattr(shutil, "rmtree", lambda path, **_: removed.append(path))
    runtime = Runtime(
        settings(tmp_path, CACHE_DIR=cache, DATA_DIR=data),
        pool=cast(ClientPool, FakePool()),
    )

    with pytest.raises(ValueError, match="overlap"):
        runtime._prepare_runtime_directories()

    assert removed == []
    assert not cache.exists()
    assert not data.exists()


def test_runtime_rejects_cleanup_symlink_outside_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = tmp_path / "cache"
    outside = tmp_path / "outside"
    cache.mkdir()
    outside.mkdir()
    (cache / "uploads").symlink_to(outside, target_is_directory=True)
    removed: list[Path] = []
    monkeypatch.setattr(shutil, "rmtree", lambda path, **_: removed.append(path))
    runtime = Runtime(
        settings(tmp_path, CACHE_DIR=cache), pool=cast(ClientPool, FakePool())
    )

    with pytest.raises(ValueError, match="cleanup paths"):
        runtime._prepare_runtime_directories()

    assert removed == []
    assert outside.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("reconnecting", [False, True])
async def test_bot_mode_shares_channel_send_pacing_and_flood_cooldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reconnecting: bool
) -> None:
    store = new_store(tmp_path / "drive.json")

    class PacedPool(FakePool):
        async def pace_send(self, channel: int) -> None:
            pass

        async def defer_channel(self, deadline: float) -> None:
            pass

    class BoundClient:
        gate = None
        defer = None

        def bind_send_gate(self, gate, defer):
            self.gate, self.defer = gate, defer

    class Bot:
        def __init__(self, *, client, **_):
            self.client = client

        async def start(self):
            assert self.client.gate == pool.pace_send
            assert self.client.defer == pool.defer_channel

        async def stop(self):
            pass

        def close(self):
            pass

    pool = PacedPool()
    client = BoundClient()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime.backup = cast(MongoProtection, FakeBackup(store))
    runtime.remote = cast(RemoteClient, FakeRemote())
    monkeypatch.setattr(runtime_module, "BotMode", Bot)
    monkeypatch.setattr(
        runtime_module,
        "build_bot_mode_client",
        lambda _: None if reconnecting else client,
    )
    try:
        await runtime.start()
        if reconnecting:
            monkeypatch.setattr(
                runtime_module,
                "build_bot_mode_client",
                lambda _: client,
            )
            await runtime._reconnect()
        assert runtime.bot_mode is not None
        assert runtime.bot_mode.client is client
        assert client.gate == pool.pace_send
        assert client.defer == pool.defer_channel
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_bot_reconnect_retries_failed_start_without_registering_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = FakePool()
    pool.pace_send = AsyncMock()
    pool.defer_channel = AsyncMock()
    client = Mock(
        start=AsyncMock(side_effect=[ConnectionError("temporary outage"), None]),
        storage_channel_problem=AsyncMock(return_value=None),
    )
    factory = Mock(return_value=client)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    store = new_store(tmp_path / "drive")
    runtime.store = store
    runtime.ready = True
    runtime.backup = Mock(backup=AsyncMock())
    runtime._verify_storage_channel = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", factory)
    monkeypatch.setattr(runtime_module.asyncio, "sleep", sleep)

    try:
        await runtime._reconnect()

        assert runtime.bot_mode is not None
        assert runtime.bot_mode._started
        assert client.start.await_count == 2
        client.register_bot.assert_called_once_with(runtime.bot_mode)
        factory.assert_called_once_with(runtime.settings)
        sleep.assert_awaited_once_with(30)
    finally:
        runtime.ready = False
        await runtime.remote.close()
        runtime.registry.close()
        store.close()


@pytest.mark.asyncio
async def test_initial_bot_failure_keeps_drive_ready_and_retries_bot_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = FakePool()
    pool.pace_send = AsyncMock()
    pool.defer_channel = AsyncMock()
    store = new_store(tmp_path / "drive")
    retry_entered, release = asyncio.Event(), asyncio.Event()

    async def connect_bot():
        if client.start.await_count == 1:
            raise ConnectionError("temporary outage")
        retry_entered.set()
        await release.wait()

    client = Mock(
        start=AsyncMock(side_effect=connect_bot),
        stop=AsyncMock(),
        storage_channel_problem=AsyncMock(return_value=None),
    )
    factory = Mock(return_value=client)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    backup = FakeBackup(store)
    runtime.backup = cast(MongoProtection, backup)
    runtime.remote = cast(RemoteClient, FakeRemote())
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", factory)
    try:
        await runtime.start()
        await asyncio.wait_for(retry_entered.wait(), timeout=3)
        assert runtime.ready
        assert runtime.store is store
        assert runtime._reconnector is not None
        release.set()
        await asyncio.wait_for(runtime._reconnector, timeout=3)
        assert runtime.bot_mode is not None and runtime.bot_mode._started
        client.register_bot.assert_called_once_with(runtime.bot_mode)
        factory.assert_called_once_with(runtime.settings)
        assert backup.backups == 1
    finally:
        release.set()
        await runtime.stop()


@pytest.mark.asyncio
async def test_retry_skips_the_wait_but_never_interrupts_storage_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    waits: list[float] = []
    waiting = asyncio.Event()

    async def wait(delay: float) -> None:
        waits.append(delay)
        waiting.set()
        await asyncio.Event().wait()

    limited = FloodWaitError(request=None, capture=900)
    runtime.main_bot = Mock(start=AsyncMock(side_effect=limited))
    monkeypatch.setattr(runtime_module, "asyncio", Mock(wraps=asyncio, sleep=wait))
    runtime.retry_connections()
    assert runtime._reconnector is None  # Startup has not finished.
    runtime.store = Mock()
    runtime.ready = runtime.telegram_ready = True
    try:
        runtime.retry_connections()
        first = runtime._reconnector
        await asyncio.wait_for(waiting.wait(), 2)
        assert waits == [900]  # Telegram's own limit wins over the usual pause.
        runtime.retry_connections()
        assert runtime._reconnector is first
        runtime.telegram_ready = False
        runtime.retry_connections(now=True)
        assert runtime._reconnector is first
        runtime.telegram_ready = True
        waiting.clear()
        runtime.retry_connections(now=True)
        await asyncio.wait_for(waiting.wait(), 2)
        assert first is not None and first.cancelled()
        assert runtime.main_bot.start.await_count == 2
    finally:
        assert runtime._reconnector is not None
        runtime._reconnector.cancel()
        await asyncio.gather(runtime._reconnector, return_exceptions=True)
        await runtime.remote.close()
        runtime.registry.close()


@pytest.mark.asyncio
async def test_empty_database_with_pinned_backup_opens_restore_not_a_new_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tgdrive.replication.replica import ChannelReplica

    monkeypatch.setattr("tgdrive.storage.mongo.database_is_empty", lambda *_: True)
    created = []
    monkeypatch.setattr(
        "tgdrive.storage.mongo.initialize_if_empty", lambda *_: created.append(1)
    )

    async def found(self):
        return True

    monkeypatch.setattr(ChannelReplica, "discover_backup", found)
    monkeypatch.setattr(ChannelReplica, "start", lambda self: None)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    try:
        await runtime.start()
        assert runtime.recovery_only and runtime.store is None
        assert created == []
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_empty_database_with_verified_clean_channel_creates_a_new_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tgdrive.replication.replica import ChannelReplica

    events = []
    monkeypatch.setattr("tgdrive.storage.mongo.database_is_empty", lambda *_: True)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)

    async def no_pin(self):
        events.append("checked channel")
        return False

    initialize = Mock(side_effect=lambda *_: events.append("initialized") or True)
    monkeypatch.setattr("tgdrive.storage.mongo.initialize_if_empty", initialize)
    monkeypatch.setattr(ChannelReplica, "discover_backup", no_pin)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    store = new_store(tmp_path / "drive.json")
    runtime.backup = cast(MongoProtection, FakeBackup(store))
    try:
        await runtime.start()
        assert events == ["checked channel", "initialized"]
        assert runtime.ready and not runtime.recovery_only and runtime.store is store
        initialize.assert_called_once_with(runtime.settings, runtime.mongo)
    finally:
        await runtime.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "boundary",
    [
        "acquire",
        "transaction",
        "receipts",
        "activation",
        "key",
        "binding",
        "discovery",
        "catalog",
    ],
)
async def test_cancelled_startup_drains_worker_before_releasing_ownership(
    tmp_path, monkeypatch, mongo_backend, boundary
):
    import threading

    entered, release, finished = (threading.Event() for _ in range(3))
    events = []
    receipts = SimpleNamespace(close=lambda: events.append("receipts_closed"))
    cleanup_started = asyncio.Event()

    def held(*_args):
        entered.set()
        assert release.wait(5), "The event loop did not release the startup worker"
        if boundary == "binding":
            original_bind(*_args)
        events.append("worker_finished")
        finished.set()
        if boundary in {"activation", "key", "discovery"}:
            raise ValueError("Synthetic startup worker failure")
        return receipts if boundary == "receipts" else None

    store = new_store(tmp_path / "drive.json")
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    if boundary == "binding":
        runtime.backup.restore = AsyncMock(return_value=store)
    else:
        runtime.backup = cast(MongoProtection, FakeBackup(store))
    runtime.remote = cast(RemoteClient, FakeRemote())
    original_cleanup = runtime._cleanup_failed_start

    async def cleanup():
        cleanup_started.set()
        await original_cleanup()

    monkeypatch.setattr(runtime, "_cleanup_failed_start", cleanup)
    if boundary == "catalog":

        async def restore():
            await asyncio.to_thread(held)
            return store

        runtime.backup.restore = restore
    elif boundary == "receipts":
        monkeypatch.setattr("tgdrive.transfers.uploads.ResumableUploads", held)
    elif boundary == "activation":
        monkeypatch.setattr(
            "tgdrive.replication.replica_activation.apply_activation", held
        )
    elif boundary == "key":
        monkeypatch.setattr("tgdrive.replication.replica.ChannelReplica.key", held)
    elif boundary == "binding":
        original_bind = store.bind_storage_channel
        monkeypatch.setattr(store, "bind_storage_channel", held)
    elif boundary == "discovery":
        from tgdrive.core.concurrency import owned_worker

        async def discover(_replica):
            return await owned_worker(held)

        monkeypatch.setattr("tgdrive.storage.mongo.database_is_empty", lambda *_: True)
        monkeypatch.setattr(
            "tgdrive.replication.replica.ChannelReplica.discover_backup", discover
        )
    else:
        getattr(mongo_backend, boundary).side_effect = held
    mongo_backend.release.side_effect = lambda: events.append("ownership_released")
    task = asyncio.create_task(runtime.start())
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert runtime._owner_lock is not None
        assert not cleanup_started.is_set()
        mongo_backend.release.assert_not_called()
        release.set()
        expected = (
            ValueError
            if boundary in {"activation", "key", "discovery"}
            else asyncio.CancelledError
        )
        with pytest.raises(expected):
            await task
        assert runtime._owner_lock is None
        assert not runtime._mongo_acquired and not runtime.ready
        mongo_backend.release.assert_called_once_with()
        assert events.index("worker_finished") < events.index("ownership_released")
        if boundary == "receipts":
            assert events.index("receipts_closed") < events.index("ownership_released")
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        if entered.is_set():
            assert await asyncio.to_thread(finished.wait, 3)
        if runtime._owner_lock is not None:
            runtime._mongo_acquired = True
            await runtime._cleanup_failed_start()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_cleanup_drains_transfers_before_pool_even_when_replica_close_fails(
    tmp_path, mongo_backend, partial, cancel
):
    from tgdrive.replication.replica import ChannelReplica
    from tgdrive.transfers.manager import TransferManager

    events = []
    entered, release = asyncio.Event(), asyncio.Event()
    pool = FakePool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime._prepare_runtime_directories()
    runtime._owner_lock = (runtime.settings.resolved_data_dir / ".instance.lock").open(
        "a"
    )
    runtime._mongo_acquired = True
    store = new_store(tmp_path / "drive.json")
    runtime.store = store
    runtime.backup = cast(MongoProtection, FakeBackup(store))
    mongo_backend.release.side_effect = lambda: events.append("owner_released")

    async def close_transfers():
        entered.set()
        await release.wait()
        events.append("transfers_closed")

    async def stop_pool(**_kwargs):
        # Telegram session files stay protected until their clients have stopped.
        assert runtime._owner_lock is not None
        events.append("pool_stopped")
        return ()

    async def stop_bot():
        events.append("bot_stopped")

    runtime.bot_mode = cast(
        runtime_module.BotMode, SimpleNamespace(stop=stop_bot, close=lambda: None)
    )

    async def close_replica():
        raise RuntimeError("Synthetic replica cleanup failure")

    runtime.transfers = cast(TransferManager, SimpleNamespace(close=close_transfers))
    runtime.replica = cast(
        ChannelReplica,
        SimpleNamespace(close=close_replica, request_stop=lambda: None),
    )
    pool.stop = stop_pool
    cleanup = runtime._cleanup_failed_start if partial else runtime.stop
    task = asyncio.create_task(cleanup())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        if cancel:
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
        assert not task.done()
        assert "pool_stopped" not in events
        assert "bot_stopped" not in events
        assert "owner_released" not in events
        release.set()
        if partial or cancel:
            with pytest.raises(RuntimeError if partial else asyncio.CancelledError):
                await task
        else:
            failures = await task
            assert failures is not None and len(failures) == 1
            assert str(failures[0]) == "Synthetic replica cleanup failure"
        # A normal stop hands the database over once its last writer has stopped.
        last = ["pool_stopped", "owner_released"]
        assert events == [
            "transfers_closed",
            "bot_stopped",
            *(last if partial else reversed(last)),
        ]
        assert runtime._owner_lock is None and not runtime._mongo_acquired
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        store.close()


@pytest.mark.parametrize("torrent_status", ["running", "error"])
async def test_startup_logs_fresh_submission_guidance_for_interrupted_transfers(
    tmp_path, mongo_backend, torrent_status
):
    torrent_id = "c" * 24
    jobs = {
        "a" * 24: {"kind": "upload", "source_kind": "remote", "name": "source.bin"},
        "b" * 24: {"kind": "upload", "name": "device.bin"},
        torrent_id: {"kind": "torrent", "name": "Torrent job"},
        "e" * 24: {"kind": "archive", "name": "private.zip"},
        f"{torrent_id}_0": {
            "kind": "upload",
            "torrent_parent_id": torrent_id,
            "torrent_file_index": 0,
            "name": "torrent-child.bin",
        },
    }
    already_settled_id = "d" * 24
    mongo_backend.db.jobs = Collection()
    loaded = jobs | {
        already_settled_id: {
            "kind": "torrent",
            "name": "Previously settled torrent",
            "interrupted_upload_recovery": "start_again",
            "interrupted_import_cleanup_pending": True,
        }
    }
    for identity, context in loaded.items():
        mongo_backend.db.jobs.insert_one(
            {
                "_id": identity,
                "data": {
                    "id": identity,
                    "phase": "interrupted"
                    if identity == already_settled_id
                    else "uploading",
                    "status": {
                        torrent_id: torrent_status,
                        already_settled_id: "error",
                    }.get(identity, "running"),
                    "current": 0,
                    "total": 5,
                    "created_at": 1.0,
                    "updated_at": 2.0,
                    "context": context,
                },
            }
        )
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    runtime.backup = cast(
        MongoProtection, FakeBackup(new_store(tmp_path / "drive.json"))
    )
    runtime.remote = cast(RemoteClient, FakeRemote())
    try:
        await runtime.start()
        await runtime.owner_logs.flush()
        recorded = runtime.owner_logs.read()["events"]
        events = [event for event in recorded if event.area != "System"]
        started, tuned = [
            event
            for event in reversed(recorded)
            if event.code in {"APP_START", "AUTOMATIC_TUNING"}
        ]
        assert started.describe() == (f"TGDrive {__version__} started.", None)
        assert started.details is not None and started.details.seconds is not None
        assert tuned.details is not None and tuned.details.uploads
        assert len(events) == len(jobs)
        assert all(event.outcome == "Failed" for event in events)
        assert {
            event.filename: (event.area, event.code, event.next_step)
            for event in events
        } == {
            "source.bin": (
                "URL imports",
                "IMPORT_INTERRUPTED",
                "Start a new URL import.",
            ),
            "device.bin": ("Uploads", "UPLOAD_INTERRUPTED", "Start a new upload."),
            "private.zip": (
                "Archives",
                "ARCHIVE_INTERRUPTED",
                "Create the ZIP again.",
            ),
            "Torrent job": (
                "Torrents",
                "IMPORT_INTERRUPTED",
                "Start a new torrent import.",
            ),
            "torrent-child.bin": (
                "Torrents",
                "IMPORT_INTERRUPTED",
                "Start a new torrent import.",
            ),
        }
        archive = next(event for event in events if event.area == "Archives")
        support_details = archive.format_support_details()
        assert "Start the archive or PDF password operation again." in support_details
        assert "private.zip" not in support_details
    finally:
        await runtime.stop()
    assert runtime.owner_logs.read()["events"][0].code == "APP_STOP"


async def test_logs_count_failed_starts_and_name_a_new_owner(tmp_path, monkeypatch):
    runtimes = [
        Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool())) for _ in range(2)
    ]
    for runtime in runtimes:
        monkeypatch.setattr(
            runtime.mongo, "ping", Mock(side_effect=ValueError("private address"))
        )
        with pytest.raises(ValueError, match="private address"):
            await runtime.start()
    runtime = runtimes[-1]
    [event] = runtime.owner_logs.read()["events"]
    assert event.describe()[0] == f"TGDrive {__version__} could not start 2 times."
    assert event.details is not None and event.details.error == "ValueError"
    assert "private address" not in runtime.owner_logs.path.read_text()

    # MongoBackend reports the new owner from one of its own threads.
    runtime._loop = asyncio.get_running_loop()
    runtime.stop_process = Mock()
    await asyncio.to_thread(runtime.ownership_lost)
    await asyncio.sleep(0)
    await runtime.owner_logs.flush()
    runtime.stop_process.assert_called_once_with()
    assert runtime.owner_logs.read()["events"][0].describe()[0] == (
        "Another TGDrive took over the database, so this one stopped."
    )


@pytest.mark.parametrize("failed_start", [False, True])
async def test_logs_drain_under_directory_ownership_before_cleanup(
    tmp_path, mongo_backend, monkeypatch, failed_start
):
    import threading

    pool = FakePool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    logs = runtime.owner_logs
    prune_entered, finish_prune = threading.Event(), threading.Event()
    write_entered, finish_write = threading.Event(), threading.Event()
    prune_finished, write_finished = threading.Event(), threading.Event()
    finish_open, pool_stopped = asyncio.Event(), asyncio.Event()
    read, write = logs.read, logs._write_events

    def hold_prune(*args, **kwargs):
        prune_entered.set()
        assert finish_prune.wait(5)
        try:
            return read(*args, **kwargs)
        finally:
            prune_finished.set()

    def hold_write(events):
        write_entered.set()
        assert finish_write.wait(5)
        try:
            write(events)
        finally:
            write_finished.set()

    async def open_catalog():
        await finish_open.wait()
        if failed_start:
            raise RuntimeError("Synthetic catalog startup failure")
        return False

    async def stop_pool(**_kwargs):
        pool_stopped.set()
        return ()

    monkeypatch.setattr(logs, "read", hold_prune)
    monkeypatch.setattr(logs, "_write_events", hold_write)
    monkeypatch.setattr(runtime, "_open_catalog", open_catalog)
    pool.stop = stop_pool

    def release_ownership():
        # The directory lock protects the logs; a normal stop frees MongoDB sooner.
        assert runtime._owner_lock is not None
        if failed_start:
            assert prune_finished.is_set()
            assert write_finished.is_set()

    mongo_backend.release.side_effect = release_ownership
    start = asyncio.create_task(runtime.start())
    closing = start
    try:
        assert await asyncio.to_thread(prune_entered.wait, 2)
        assert runtime._owner_lock is not None
        logs.record(area="Uploads", outcome="Completed", name="saved.txt")
        assert await asyncio.to_thread(write_entered.wait, 2)
        finish_open.set()
        if not failed_start:
            await start
            closing = asyncio.create_task(runtime.stop())
        await asyncio.wait_for(pool_stopped.wait(), 2)
        assert not closing.done()
        assert mongo_backend.release.called is not failed_start
        finish_prune.set()
        assert await asyncio.to_thread(prune_finished.wait, 2)
        assert not closing.done()
        assert runtime._owner_lock is not None
        finish_write.set()
        if failed_start:
            with pytest.raises(RuntimeError, match="Synthetic catalog startup failure"):
                await closing
        else:
            await closing
        assert runtime._owner_lock is None
        mongo_backend.release.assert_called_once()
    finally:
        finish_open.set()
        finish_prune.set()
        finish_write.set()
        await asyncio.gather(start, closing, return_exceptions=True)
        if runtime._owner_lock is not None:
            await runtime._cleanup_failed_start()


async def test_rejected_directory_owner_does_not_start_log_maintenance(
    tmp_path, monkeypatch
):
    import fcntl

    monkeypatch.setattr(runtime_module, "OWNERSHIP_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(runtime_module, "OWNERSHIP_RETRY_INTERVAL", 0.01)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    runtime._prepare_runtime_directories()
    start_logs = Mock()
    monkeypatch.setattr(runtime.owner_logs, "start", start_logs, raising=False)
    with (runtime.settings.resolved_data_dir / ".instance.lock").open("a") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(RuntimeError, match="Another TGDrive instance"):
            await runtime.start()
    start_logs.assert_not_called()


@pytest.mark.parametrize("temporary", [True, False])
async def test_startup_warns_when_an_update_would_delete_the_data(
    tmp_path, monkeypatch, caplog, temporary
):
    monkeypatch.setattr(runtime_module, "temporary_storage", lambda _path: temporary)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    runtime.backup = cast(
        MongoProtection, FakeBackup(new_store(tmp_path / "drive.json"))
    )
    runtime.remote = cast(RemoteClient, FakeRemote())
    await runtime.start()
    try:
        assert runtime.temporary_data is temporary
        assert ("not on a mounted volume" in caplog.text) is temporary
        # The database double answers at once, like one on the same server.
        assert runtime.database_round_trip is not None
        assert "MongoDB takes" not in caplog.text
    finally:
        await runtime.stop()


def test_only_the_running_drive_sets_the_encryption_key(tmp_path):
    from tgdrive.core import encryption

    configured = settings(tmp_path)
    other = Settings(
        **configured.model_dump(by_alias=True) | {"ENCRYPTION_KEY": "a" * 64},
        _env_file=None,
    )
    nonce, plain = encryption.new_nonce(), b"stored file bytes"
    Runtime(configured, pool=cast(ClientPool, FakePool()))
    stored = encryption.crypt(nonce, 0, plain)
    # Another settings object, as a tool or a check may build, changes nothing.
    Settings(
        **configured.model_dump(by_alias=True) | {"ENCRYPTION_KEY": "a" * 64},
        _env_file=None,
    )
    assert encryption.crypt(nonce, 0, stored) == plain
    Runtime(other, pool=cast(ClientPool, FakePool()))
    assert encryption.crypt(nonce, 0, stored) != plain


async def test_startup_waits_for_the_previous_directory_owner(
    tmp_path, monkeypatch, caplog
):
    import fcntl

    monkeypatch.setattr(runtime_module, "OWNERSHIP_RETRY_INTERVAL", 0.01)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    runtime.backup = cast(
        MongoProtection, FakeBackup(new_store(tmp_path / "drive.json"))
    )
    runtime.remote = cast(RemoteClient, FakeRemote())
    runtime._prepare_runtime_directories()
    refused = asyncio.Event()
    flock = fcntl.flock

    def observed(handle, operation):
        try:
            flock(handle, operation)
        except BlockingIOError:
            asyncio.get_running_loop().call_soon(refused.set)
            raise

    monkeypatch.setattr(runtime_module.fcntl, "flock", observed)
    with caplog.at_level("INFO", logger="tgdrive.core.runtime"):
        with (runtime.settings.resolved_data_dir / ".instance.lock").open("a") as old:
            flock(old, fcntl.LOCK_EX | fcntl.LOCK_NB)
            start = asyncio.create_task(runtime.start())
            await asyncio.wait_for(refused.wait(), 5)
            assert "using the data directory" in caplog.text
            assert not start.done() and not runtime._mongo_acquired
        await asyncio.wait_for(start, 5)
    try:
        assert runtime.ready
    finally:
        await runtime.stop()


@pytest.mark.parametrize("answers", ["never", "late"])
async def test_main_bot_start_never_holds_up_the_drive(tmp_path, monkeypatch, answers):
    pool = FakePool()
    pool.pace_send = AsyncMock()
    pool.defer_channel = AsyncMock()
    entered, release = asyncio.Event(), asyncio.Event()

    async def connect():
        entered.set()
        await release.wait()

    client = Mock(
        start=AsyncMock(side_effect=connect),
        stop=AsyncMock(),
        storage_channel_problem=AsyncMock(return_value=None),
    )
    client.is_connected = False
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime.backup = cast(MongoProtection, FakeBackup(new_store(tmp_path / "drive")))
    runtime.remote = cast(RemoteClient, FakeRemote())
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _: client)
    intake_started = Mock()
    monkeypatch.setattr(
        "tgdrive.telegram.bot_intake.BotIntake.start", lambda _: intake_started()
    )
    try:
        await asyncio.wait_for(runtime.start(), 5)
        assert runtime.ready
        await asyncio.wait_for(entered.wait(), 5)
        assert runtime.bot_mode is not None and not runtime.bot_mode._started
        intake_started.assert_not_called()  # Imports wait for the bot.
        if answers == "late":
            release.set()
            assert runtime._reconnector is not None
            await asyncio.wait_for(runtime._reconnector, 5)
            assert runtime.bot_mode._started
            intake_started.assert_called_once_with()
    finally:
        await asyncio.wait_for(runtime.stop(), 5)
    assert client.stop.await_count == (answers == "late")


async def test_slow_telegram_login_opens_the_drive_and_finishes_in_background(
    tmp_path, monkeypatch, caplog
):
    from tgdrive.transfers.manager import TransferManager

    monkeypatch.setattr(runtime_module, "TELEGRAM_START_SECONDS", 0.01)
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    release, recovered = asyncio.Event(), asyncio.Event()

    class SlowPool(FakePool):
        starts = 0

        async def start(self):
            self.starts += 1
            await release.wait()
            await super().start()

    async def recover(_manager):
        recovered.set()

    monkeypatch.setattr(TransferManager, "recover", recover)
    pool = SlowPool()
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    backup = FakeBackup(new_store(tmp_path / "drive.json"))
    runtime.backup = cast(MongoProtection, backup)
    runtime.remote = cast(RemoteClient, FakeRemote())
    try:
        await asyncio.wait_for(runtime.start(), 5)
        assert runtime.ready and runtime.store is not None
        assert runtime.store.list_directory("/") == {}
        assert not pool.started and not recovered.is_set()
        assert "Telegram is slow to connect" in caplog.text
        release.set()
        await asyncio.wait_for(recovered.wait(), 5)
        assert pool.started and backup.backups >= 1
    finally:
        release.set()
        await asyncio.wait_for(runtime.stop(), 5)


async def test_stop_while_telegram_never_connects(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime_module, "TELEGRAM_START_SECONDS", 0.01)
    cancelled = asyncio.Event()
    pool = FakePool()

    async def never():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    pool.start = never
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime.backup = cast(
        MongoProtection, FakeBackup(new_store(tmp_path / "drive.json"))
    )
    runtime.remote = cast(RemoteClient, FakeRemote())
    await asyncio.wait_for(runtime.start(), 5)
    await asyncio.wait_for(runtime.stop(), 5)
    assert cancelled.is_set() and pool.stopped
    assert runtime._connecting is None and runtime._reconnector is None


async def test_unfinished_writer_keeps_ownership_until_telegram_has_stopped(
    tmp_path, mongo_backend
):
    events = []
    pool = FakePool()

    async def stop_pool(**_kwargs):
        events.append("pool_stopped")
        return ()

    pool.stop = stop_pool
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    runtime._mongo_acquired = True
    mongo_backend.release.side_effect = lambda: events.append("owner_released")

    def busy():
        raise RuntimeError("Drain transfer tasks before closing the journal")

    runtime.registry.close = busy
    failures = await runtime.stop()
    assert events == ["pool_stopped", "owner_released"]
    assert failures is not None and len(failures) == 1


@pytest.mark.parametrize("launcher", [True, False])
async def test_lost_ownership_stops_the_process_from_any_thread(
    tmp_path, mongo_backend, monkeypatch, caplog, launcher
):
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    runtime.backup = cast(
        MongoProtection, FakeBackup(new_store(tmp_path / "drive.json"))
    )
    runtime.remote = cast(RemoteClient, FakeRemote())
    stopped = asyncio.Event()
    if launcher:
        runtime.stop_process = stopped.set
    await runtime.start()
    try:
        # MongoBackend calls this hook from its renewal or a writing thread.
        await asyncio.to_thread(mongo_backend.on_ownership_lost)
        assert "Another TGDrive instance took over" in caplog.text
        if launcher:
            await asyncio.wait_for(stopped.wait(), 2)
        else:
            assert not stopped.is_set() and "until this one restarts" in caplog.text
    finally:
        await runtime.stop()


async def test_bot_upload_guard_runs_blocking_admission_off_loop():
    import threading

    loop = asyncio.get_running_loop()
    event_loop_thread = threading.get_ident()
    entered = asyncio.Event()
    release = threading.Event()

    def check():
        assert threading.get_ident() != event_loop_thread
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)

    verify = AsyncMock()
    runtime = SimpleNamespace(
        _check_upload_allowed=check, _verify_storage_channel=verify
    )
    admission = asyncio.create_task(
        Runtime._check_bot_upload_allowed(cast(Runtime, runtime))
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert not admission.done()
        verify.assert_not_awaited()
    finally:
        release.set()
        await admission
    verify.assert_awaited_once()


def test_check_upload_allowed_enforces_drive_mode_precedence(tmp_path, mongo_backend):
    from tgdrive.recovery.backup import RecoveryConflict
    from tgdrive.settings.managed_settings import SettingsProblem

    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    runtime.replica = cast(Any, SimpleNamespace(blocked=True))
    with pytest.raises(SettingsProblem, match="channel recovery") as paused:
        runtime._check_upload_allowed()
    assert paused.value.status == 409

    runtime.backup.recovery_required = True
    with pytest.raises(RecoveryConflict):
        runtime._check_upload_allowed()

    runtime.backup.recovery_required = False
    runtime.recovery_only = True
    with pytest.raises(RecoveryConflict):
        runtime._check_upload_allowed()

    runtime.archive_restore_restart_required = True
    with pytest.raises(SettingsProblem) as restart:
        runtime._check_upload_allowed()
    assert restart.value.code == "DATABASE_RESTORE_RESTART_REQUIRED"
    assert restart.value.status == 409


@pytest.mark.asyncio
async def test_runtime_start_delegates_activation_and_avoids_verify_lineage_monkeypatch(
    tmp_path: Path, monkeypatch
) -> None:
    from tgdrive.replication.replica import ChannelReplica

    config = settings(tmp_path)
    config.resolved_data_dir.mkdir(parents=True)
    store = new_store(config.resolved_data_dir / "drive")
    pool = FakePool()
    runtime = Runtime(config, pool=cast(ClientPool, pool))
    runtime.remote = cast(RemoteClient, FakeRemote())
    monkeypatch.setattr(runtime.backup, "restore", AsyncMock(return_value=store))
    monkeypatch.setattr(runtime.backup, "start", lambda _store: None)
    monkeypatch.setattr(runtime.backup, "stop", AsyncMock())
    completed: list[bool] = []
    monkeypatch.setattr(
        ChannelReplica,
        "complete_activation",
        lambda self: completed.append(True),
        raising=False,
    )
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    try:
        await runtime.start()
        assert completed == [True]
        assert (
            getattr(runtime.backup.verify_lineage, "__func__", None)
            is MongoProtection.verify_lineage
        )
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_mongo_protection_verify_lineage_enforces_replica_block_and_channel(
    tmp_path: Path, mongo_backend
) -> None:
    from tgdrive.settings.managed_settings import SettingsProblem

    config = settings(tmp_path)
    store = new_store(config.resolved_data_dir / "drive")
    verify_channel = AsyncMock()
    protection = MongoProtection(
        config,
        cast(ClientPool, FakePool()),
        mongo_backend,
        verify_channel=verify_channel,
    )
    calls: list[str] = []
    protection.check_upload_allowed = lambda store: calls.append("check_upload_allowed")
    protection.replica = cast(Any, SimpleNamespace(blocked=True))

    with pytest.raises(SettingsProblem, match="paused Telegram changes") as paused:
        await protection.verify_lineage(store)
    assert paused.value.status == 409
    verify_channel.assert_not_awaited()
    assert calls == []

    protection.replica = cast(Any, SimpleNamespace(blocked=False))
    await protection.verify_lineage(store)
    verify_channel.assert_awaited_once()
    assert calls == ["check_upload_allowed"]


@pytest.mark.asyncio
async def test_startup_waits_for_mongodb_ownership_handoff(
    tmp_path: Path, mongo_backend, monkeypatch, caplog
) -> None:
    from tgdrive.core import runtime as runtime_mod
    from tgdrive.storage.mongo import OwnershipHeld

    monkeypatch.setattr(runtime_mod, "OWNERSHIP_WAIT_SECONDS", 2.0)
    monkeypatch.setattr(runtime_mod, "OWNERSHIP_RETRY_INTERVAL", 0.01)
    attempts = 0

    def acquire():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OwnershipHeld("Another TGDrive installation owns this database.")

    mongo_backend.acquire.side_effect = acquire
    config = settings(tmp_path)
    config.resolved_data_dir.mkdir(parents=True)
    store = new_store(config.resolved_data_dir / "drive")
    app_runtime = Runtime(config, pool=cast(ClientPool, FakePool()))
    app_runtime.remote = cast(RemoteClient, FakeRemote())
    monkeypatch.setattr(app_runtime.backup, "restore", AsyncMock(return_value=store))
    monkeypatch.setattr(app_runtime.backup, "start", lambda _store: None)
    monkeypatch.setattr(app_runtime.backup, "stop", AsyncMock())
    monkeypatch.setattr(runtime_module, "build_bot_mode_client", lambda _settings: None)
    with caplog.at_level("INFO", logger="tgdrive.core.runtime"):
        await app_runtime.start()
    try:
        assert attempts == 3
        assert app_runtime.ready
        assert app_runtime._mongo_acquired
        assert "waiting up to 2s for handoff" in caplog.text
    finally:
        await app_runtime.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", ["ended-process", ""])
async def test_startup_after_a_crash_shortens_the_wait_once(
    tmp_path: Path, mongo_backend, monkeypatch, saved: str
) -> None:
    from tgdrive.core import runtime as runtime_mod
    from tgdrive.storage.mongo import OwnershipHeld

    monkeypatch.setattr(runtime_mod, "OWNERSHIP_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(runtime_mod, "OWNERSHIP_RETRY_INTERVAL", 0.01)
    mongo_backend.acquire.side_effect = OwnershipHeld("Another process owns it.")
    config = settings(tmp_path)
    config.resolved_data_dir.mkdir(parents=True)
    lock = config.resolved_data_dir / ".instance.lock"
    lock.write_text(saved)
    with pytest.raises(DatabaseUnavailable, match="Another process"):
        await Runtime(config, pool=cast(ClientPool, FakePool())).start()
    assert mongo_backend.acquire.call_count >= 2
    assert mongo_backend.shorten_lease.mock_calls == ([call(saved)] if saved else [])
    assert lock.read_text() == saved

    # The new owner takes the place of the old one in the same file.
    mongo_backend.token = "new-owner"
    owner = Runtime(config, pool=cast(ClientPool, FakePool()))
    await owner._lock_data_directory()
    owner._remember_owner()
    assert owner._ended_owner() == lock.read_text() == "new-owner"
    owner._release_owner_lock()


@pytest.mark.asyncio
async def test_startup_rejects_after_ownership_wait_expires(
    tmp_path: Path, mongo_backend, monkeypatch
) -> None:
    from tgdrive.core import runtime as runtime_mod
    from tgdrive.storage.mongo import OwnershipHeld

    monkeypatch.setattr(runtime_mod, "OWNERSHIP_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(runtime_mod, "OWNERSHIP_RETRY_INTERVAL", 0.01)
    mongo_backend.acquire.side_effect = OwnershipHeld(
        "Another TGDrive installation owns this database."
    )
    app_runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    with pytest.raises(DatabaseUnavailable, match="Another TGDrive installation"):
        await app_runtime.start()
    assert not app_runtime.ready
    assert not app_runtime._mongo_acquired
    assert mongo_backend.acquire.call_count >= 2


@pytest.mark.asyncio
async def test_startup_waits_longer_for_a_change_of_a_killed_process(
    tmp_path: Path, mongo_backend, monkeypatch
) -> None:
    from tgdrive.core import runtime as runtime_mod
    from tgdrive.storage.mongo import OwnershipBusy

    monkeypatch.setattr(runtime_mod, "OWNERSHIP_WAIT_SECONDS", 0.0)
    monkeypatch.setattr(runtime_mod, "OWNERSHIP_BUSY_SECONDS", 0.05)
    monkeypatch.setattr(runtime_mod, "OWNERSHIP_RETRY_INTERVAL", 0.01)
    mongo_backend.acquire.side_effect = OwnershipBusy("The record is locked.")
    with pytest.raises(DatabaseUnavailable, match="record is locked"):
        await Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool())).start()
    assert mongo_backend.acquire.call_count >= 3


@pytest.mark.asyncio
async def test_startup_cancels_cleanly_while_waiting_for_ownership(
    tmp_path: Path, mongo_backend, monkeypatch
) -> None:
    from tgdrive.core import runtime as runtime_mod
    from tgdrive.storage.mongo import OwnershipHeld

    monkeypatch.setattr(runtime_mod, "OWNERSHIP_WAIT_SECONDS", 60.0)
    monkeypatch.setattr(runtime_mod, "OWNERSHIP_RETRY_INTERVAL", 5.0)
    waiting = asyncio.Event()

    def acquire():
        waiting.set()
        raise OwnershipHeld("Another TGDrive installation owns this database.")

    mongo_backend.acquire.side_effect = acquire
    app_runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, FakePool()))
    task = asyncio.create_task(app_runtime.start())
    await asyncio.wait_for(waiting.wait(), 2)
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert not app_runtime.ready
    assert not app_runtime._mongo_acquired

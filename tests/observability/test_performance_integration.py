from __future__ import annotations

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from tests.core.test_runtime import FakePool
from tests.observability.test_performance_preferences import (
    mongo_backend as mongo_backend,
)
from tests.observability.test_performance_preferences import (
    runtime as performance_runtime,
)
from tests.support.app_fixtures import FakeRuntime, login, make_settings
from tests.support.mongo_fixtures import new_store
from tgdrive.core.runtime import Runtime
from tgdrive.media.preloading import PreloadManager
from tgdrive.observability.performance_api import database_snapshot, system_snapshot
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.settings.performance_preferences import PerformanceSettings
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.web.app import create_app

pytestmark = pytest.mark.usefixtures("mongo_backend")


@pytest.mark.asyncio
async def test_failed_live_policy_apply_restores_saved_policy_and_revision(
    tmp_path, mongo_backend
):
    settings = make_settings(tmp_path)
    runtime = performance_runtime(mongo_backend)
    service = PerformanceSettings(settings, runtime)
    before = await service.snapshot()
    media_applies = runtime.pool.set_media_per_bot.await_count
    reconfigure = AsyncMock(side_effect=[OSError("temporary"), None])
    runtime.preloads.reconfigure = reconfigure
    try:
        with pytest.raises(SettingsProblem) as failed:
            await service.save({"timezone": "UTC", "auto_preload": False})
        assert failed.value.status == 503
        assert "restored" in str(failed.value).lower()
        assert (await service.snapshot())["revision"] == before["revision"]
        assert settings.timezone == before["timezone"]
        assert settings.auto_preload == before["auto_preload"]
        saved = mongo_backend.db.settings.find_one({"_id": "performance-preferences"})[
            "document"
        ]
        assert saved["timezone"] == before["timezone"]
        assert runtime.preloads.cache.policy.auto_preload == before["auto_preload"]
        assert reconfigure.await_count == 2
        assert reconfigure.await_args_list[0].args[0].auto_preload is False
        assert (
            reconfigure.await_args_list[1].args[0].auto_preload
            == before["auto_preload"]
        )
        assert runtime.pool.set_media_per_bot.await_count == media_applies
    finally:
        await runtime.preloads.close()


@pytest.mark.asyncio
async def test_existing_manager_applies_cache_policy_only_once(tmp_path, mongo_backend):
    runtime = performance_runtime(mongo_backend)
    service = PerformanceSettings(make_settings(tmp_path), runtime)
    await service.initialize()
    cache = runtime.preloads.cache
    reconfigure = AsyncMock(wraps=cache.reconfigure)
    cache.reconfigure = reconfigure
    try:
        await service.save({"auto_preload": False})
        assert reconfigure.await_count == 1
    finally:
        await runtime.preloads.close()


@pytest.mark.asyncio
async def test_zero_tier_settings_initialize_and_report_disabled_cache(
    tmp_path, mongo_backend
):
    settings = make_settings(tmp_path)
    settings.cache_memory_bytes = settings.cache_disk_bytes = 0
    runtime = performance_runtime(mongo_backend)
    service = PerformanceSettings(settings, runtime)
    try:
        await service.initialize()
        snapshot = await runtime.preloads.snapshot()
        assert snapshot["cache"]["memory"]["bytes"] == 0
        assert snapshot["cache"]["memory"]["effective_max_bytes"] == 0
        assert snapshot["cache"]["disk"]["max_bytes"] == 0
        assert snapshot["cache"]["files"] == []
    finally:
        if hasattr(runtime, "preloads"):
            await runtime.preloads.close()


def test_lazy_resource_api_without_telegram_runtime_is_controlled(
    tmp_path, mongo_backend
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "drive", backend=mongo_backend)
    runtime = FakeRuntime(store)
    app = create_app(settings, runtime=runtime)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            login(client)
            assert client.get("/api/v1/settings/performance").status_code == 200
            performance = client.get("/api/v1/performance")
            assert performance.status_code == 200
            assert performance.json()["cache"]["disk"]["available"] is False
            assert performance.json()["cache"]["files"] == []
            management_stats = performance.json()["management_stats"]
            assert management_stats["staging_budget_bytes"] >= 0
            assert "staging_reserved_bytes" in management_stats
            assert "disk_capacity" in management_stats
            summary = performance.json()["resource_summary"]
            assert summary["sampled_at"] > 0
            assert set(summary["storage"]) == {"data", "cache"}
            assert "capacity_cores" in summary["cpu"]
            assert "available_bytes" in summary["memory"]
            assert "total_bytes" in summary["storage"]["data"]["effective"]
            assert performance.json()["server"]["stale_after_seconds"] == 15
            assert client.get("/api/v1/preloads").status_code == 503
            assert client.post("/api/v1/preloads/clear", json={}).status_code == 503
            [event] = client.get("/api/v1/logs").json()["events"]
            assert (event["area"], event["outcome"]) == ("Maintenance", "Failed")
            assert event["summary"] == "Cached preload data could not be cleared."
    finally:
        runtime.transfers.registry.close()
        store.close()


def test_resource_snapshot_survives_unavailable_data_directory(tmp_path):
    settings = make_settings(tmp_path)
    state = system_snapshot(settings)
    assert state["disk"]["available"] is False
    assert state["disk"]["free_bytes"] == 0
    assert "memory" in state and "load_average" in state


@pytest.mark.asyncio
async def test_media_cleanup_failure_still_stops_pool_and_releases_owner(tmp_path):
    pool = FakePool()
    runtime = Runtime(make_settings(tmp_path), pool=cast(ClientPool, pool))
    preloads = SimpleNamespace(close=AsyncMock(side_effect=OSError("cache failed")))
    runtime.preloads = cast(PreloadManager, preloads)
    owner = Mock(close=Mock())
    runtime._owner_lock = owner
    await runtime.stop()
    assert pool.stopped
    owner.close.assert_called_once()
    assert runtime._owner_lock is None
    preloads.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_manager_owns_cache_close_without_double_close(tmp_path):
    runtime = Runtime(make_settings(tmp_path), pool=cast(ClientPool, FakePool()))
    cache = SimpleNamespace(close=AsyncMock())
    runtime.pool._media_read_cache = cache
    preloads = SimpleNamespace(close=AsyncMock(side_effect=cache.close))
    runtime.preloads = cast(PreloadManager, preloads)
    await runtime.stop()
    preloads.close.assert_awaited_once()
    cache.close.assert_awaited_once()


def test_prepare_rejects_catalog_generation_change_before_origin_work(
    tmp_path, monkeypatch, mongo_backend
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "drive", backend=mongo_backend)
    file_id = store.add_file("/", "movie.mp4", 77, 1024)["id"]
    runtime = FakeRuntime(store)
    runtime.pool = performance_runtime().pool
    app = create_app(settings, runtime=runtime)
    original = store.get_file
    calls = 0

    def changed(*args, **kwargs):
        nonlocal calls
        calls += 1
        value = original(*args, **kwargs)
        return value if calls == 1 else value | {"message_id": 88}

    monkeypatch.setattr(store, "get_file", changed)
    try:
        with TestClient(app, base_url="https://testserver") as client:
            login(client)
            result = client.post("/api/v1/preloads", json={"path": "/" + file_id})
            assert result.status_code == 409
            assert "changed" in result.json()["detail"].lower()
            assert not runtime.preloads._jobs
    finally:
        runtime.transfers.registry.close()
        store.close()


def test_database_snapshot_reports_size_and_tolerates_failures():
    stats = {"totalSize": 300, "indexSize": 100, "objects": 7, "fsTotalSize": 900}
    runtime = SimpleNamespace(mongo=SimpleNamespace(db=Mock()))
    runtime.mongo.db.command.return_value = stats
    assert database_snapshot(runtime) == {
        "used_bytes": 300,
        "index_bytes": 100,
        "objects": 7,
        "volume_total_bytes": 900,
    }
    runtime.mongo.db.command.return_value = {
        "storageSize": 200,
        "indexSize": 100,
        "objects": 7,
    }
    assert database_snapshot(runtime) == {
        "used_bytes": 300,
        "index_bytes": 100,
        "objects": 7,
        "volume_total_bytes": 0,
    }
    runtime.mongo.db.command.return_value = {"indexSize": 100}
    assert database_snapshot(runtime) is None
    runtime.mongo.db.command.side_effect = RuntimeError("not authorized")
    assert database_snapshot(runtime) is None


async def test_failed_owner_ceiling_apply_restores_saved_and_effective_policy(
    tmp_path, mongo_backend
):
    state = performance_runtime(mongo_backend)
    service = PerformanceSettings(make_settings(tmp_path), state)
    before = await service.snapshot()
    previous = service.value
    original = state.preloads.reconfigure
    attempts = 0

    async def reconfigure(policy):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("temporary cache failure")
        await original(policy)

    state.preloads.reconfigure = reconfigure
    try:
        with pytest.raises(SettingsProblem, match="restored"):
            await service.save(
                {
                    "cache_disk_limit_bytes": 0,
                    "cache_memory_limit_bytes": 0,
                    "staging_limit_bytes": 1234,
                }
            )
        assert service.value == previous
        assert service.settings.cache_disk_bytes == previous.cache_disk_bytes
        assert service.settings.staging_budget_bytes == previous.staging_budget_bytes
        assert await service.snapshot() == before
        row = mongo_backend.db.settings.find_one({"_id": "performance-preferences"})
        assert row["document"]["cache_disk_limit_bytes"] is None
    finally:
        await state.preloads.close()

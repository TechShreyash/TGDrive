from pathlib import Path
from types import SimpleNamespace

import pytest

from tgdrive.observability.performance_api import system_snapshot
from tgdrive.settings.management import ConnectionManager
from tgdrive.transfers.staging import StagingSnapshot


@pytest.mark.parametrize("probe_available", [True, False])
def test_system_snapshot_keeps_guest_totals_and_reports_backing_scope(
    tmp_path, monkeypatch, probe_available
):
    probe = tmp_path / "data-probe"
    cache_directory = tmp_path / "cache"
    cache_probe = tmp_path / "cache-probe"
    cache_directory.mkdir()
    cache_probe.mkdir()
    if probe_available:
        probe.mkdir()

    def usage(path):
        total, free = {
            tmp_path: (1000, 900),
            probe: (100, 20),
            cache_directory: (500, 400),
            cache_probe: (60, 30),
        }[Path(path)]
        return SimpleNamespace(total=total, used=total - free, free=free)

    monkeypatch.setattr("tgdrive.storage.capacity.shutil.disk_usage", usage)
    settings = SimpleNamespace(
        resolved_data_dir=tmp_path,
        resolved_cache_dir=cache_directory,
        data_backing_capacity_dir=probe,
        cache_backing_capacity_dir=cache_probe,
        cache_min_free_bytes=5,
        min_free_bytes=11,
        staging_budget_bytes=100,
    )
    snapshot = system_snapshot(settings)
    disk = snapshot["disk"]
    storage = snapshot["resource_summary"]["storage"]
    assert storage["data"] == disk["capacity"]
    assert storage["cache"]["effective"] == {
        "available": True,
        "total_bytes": 60,
        "free_bytes": 30,
        "headroom_bytes": 19,
    }
    assert disk["available"] is True
    assert disk["total_bytes"] == 1000
    assert disk["free_bytes"] == 900
    assert disk["capacity"]["backing"]["configured"] is True
    effective = disk["capacity"]["effective"]
    assert effective["available"] is probe_available
    assert effective["free_bytes"] == (20 if probe_available else None)
    assert effective["headroom_bytes"] == (15 if probe_available else None)


@pytest.mark.parametrize("probe_available", [True, False])
def test_connection_stats_keep_guest_free_separate_from_backing_headroom(
    tmp_path, monkeypatch, probe_available
):
    probe = tmp_path / "staging-probe"
    if probe_available:
        probe.mkdir()

    def usage(path):
        total, free = (60, 30) if Path(path) == probe else (500, 400)
        return SimpleNamespace(total=total, used=total - free, free=free)

    monkeypatch.setattr("tgdrive.storage.capacity.shutil.disk_usage", usage)
    manager = object.__new__(ConnectionManager)
    manager.settings = SimpleNamespace(
        resolved_cache_dir=tmp_path,
        cache_backing_capacity_dir=probe,
        cache_min_free_bytes=5,
        min_free_bytes=11,
        staging_budget_bytes=100,
    )
    manager.runtime = SimpleNamespace()
    stats = manager._stats((100, StagingSnapshot(35, 0, ())))
    assert stats["staging_reserved_bytes"] == 35
    assert stats["free_disk_bytes"] == 400
    assert stats["disk_capacity"]["effective"] == {
        "available": probe_available,
        "total_bytes": 60 if probe_available else None,
        "free_bytes": 30 if probe_available else None,
        "headroom_bytes": 19 if probe_available else None,
    }

"""Backups written by released versions must stay restorable.

Add one encrypted sample for each release that changes a backup's content. The
key, tokens and channels in them are synthetic.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import cast

import pytest

from tests.support.mongo_fixtures import register_test_backend
from tests.support.recovery_fixtures import settings
from tgdrive.core.encryption import backup_key
from tgdrive.replication.replica_activation import (
    apply_activation,
    prepare_activation,
)
from tgdrive.replication.replica_state import ReplicaJournal
from tgdrive.replication.staged_snapshot_store import StagedSnapshotStore
from tgdrive.storage.mongo import MongoBackend
from tgdrive.storage.mongo_store import MongoStore

SAMPLES = sorted((Path(__file__).parents[1] / "fixtures" / "recovery").glob("*.tgdb"))


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda path: path.stem)
def test_released_backup_restores_into_an_empty_database(tmp_path, monkeypatch, sample):
    configured = settings(tmp_path)
    configured.resolved_data_dir.mkdir(parents=True, exist_ok=True)
    backend = cast(MongoBackend, register_test_backend(monkeypatch, configured))
    journal = ReplicaJournal(configured.resolved_data_dir, backend)
    staging = StagedSnapshotStore(
        configured, configured.resolved_data_dir, lambda: journal
    )
    archive = tmp_path / sample.name
    shutil.copy(sample, archive)

    bundle = staging.read_bundle(archive, backup_key())
    staged = staging.open(bundle)
    assert bundle["replica_catalog"] is not None
    assert {source for source, _ in staged.copied()} == {77, 78}
    assert list(staged.missing()) == []

    prepare_activation(
        configured,
        {
            "catalog": bundle["catalog"],
            "credentials": bundle["credentials"],
            "staged": bundle["staged"],
            "token": bundle["recovery_token"],
            "key": backup_key(),
            "complete": True,
        },
    )
    assert apply_activation(configured, backend)
    store = MongoStore(backend)
    try:
        [folder] = store.list_directory("/").values()
        [file] = store.list_directory("/" + folder["id"]).values()
        assert folder["name"] == "Important"
        assert file["name"] == "split.bin"
        assert file["size"] == 7
    finally:
        store.close()
        journal.close()


def test_a_sample_exists():
    assert SAMPLES

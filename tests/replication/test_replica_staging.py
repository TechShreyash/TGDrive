"""Staged capture, index lifecycle, resource limits, and unreadable-state guards."""

from __future__ import annotations

import asyncio

import pytest

from tests.replication._replica_helpers import (
    BACKUP,
    REPLACEMENT,
    dispose,
    enable_staged_capture,
    journal_record,
    setup,
)
from tests.replication._replica_helpers import replica_backend as replica_backend
from tgdrive.recovery.recovery_file import (
    decode_recovery_file as decode_bundle,
)
from tgdrive.recovery.recovery_file import (
    encode_recovery_file as encode_bundle,
)
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import parts_in
from tgdrive.replication.replica_transport import ReplicaTransportError

pytestmark = pytest.mark.usefixtures("replica_backend")


@pytest.mark.asyncio
async def test_staged_replica_crosses_old_limits_without_catalog_materialization(
    tmp_path, monkeypatch
):
    from tgdrive.replication import replica as replica_module

    configured, store, remote, replica, config = setup(tmp_path)
    enable_staged_capture(replica, store, large=True)
    original_export = store.export
    before = original_export()

    def reject_materialization(*_args, **_kwargs):
        raise AssertionError("The staged path must not materialize a full catalog")

    monkeypatch.setattr(store, "export", reject_materialization)
    assert not hasattr(replica_module, "decode_bundle")
    assert not hasattr(replica_module, "encode_bundle")
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        remote.lose_response = True
        with pytest.raises(ReplicaTransportError, match="Response lost"):
            await replica._sync(config)
        job = replica.journal.get("job")
        assert isinstance(job, dict)
        assert "staged" in job and "database" not in job
        assert len(str(job)) < 10_000
        index = replica._open_staged(job).path
        assert index.stat().st_size > 16 * 1024**2
        await replica._sync(config)
        assert not index.exists()
        copies = [call for call in remote.calls if call[0] == "copy"]
        assert len(copies) == 2 and copies[0][-1] == copies[1][-1]
        await replica.inspect_file(replica.backup_file(), replica.key(), source=BACKUP)
        candidate = replica.journal.get("candidate")
        assert isinstance(candidate, dict)
        assert "staged" in candidate and "database" not in candidate
        assert "root" not in candidate["catalog"]
        assert len(str(candidate)) < 10_000
        await replica.recover_to(REPLACEMENT, "345678:" + "z" * 30, str(REPLACEMENT))
        await replica._recover_copy(replica.journal.get("recovery"))
        recovered = replica.journal.get("candidate")
        assert isinstance(recovered, dict)
        assert recovered["complete"] and "staged" in recovered
        assert recovered["catalog"]["storage_channel_id"] == REPLACEMENT
        staged = replica._open_staged(recovered)
        for node in staged.nodes():
            if node["kind"] != "file":
                continue
            for part in parts_in(node):
                identity = (
                    f"{store.drive_id}:{REPLACEMENT}:{BACKUP}:"
                    f"{part['message_id']}:{part['size']}"
                )
                assert replica.journal.intent(identity, part["size"])[
                    1
                ] == staged.mapping(part["message_id"])
        replica.activate()
        assert replica.status()["phase"] == "restart_required"
        assert original_export() == before
        assert not list(configured.resolved_data_dir.glob(".replica-mapping-*"))
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_cancelled_staged_worker_drains_and_removes_unadmitted_index(tmp_path):
    import threading

    _configured, store, _remote, replica, config = setup(tmp_path)
    entered, release = threading.Event(), threading.Event()
    try:
        await replica._sync(config)
        bundle = await asyncio.to_thread(
            replica._read_bundle, replica.backup_file(), replica.key()
        )
        index = replica._open_staged(bundle).path

        def stage():
            entered.set()
            release.wait()
            return bundle

        operation = asyncio.create_task(replica._staged_worker(stage))
        await asyncio.to_thread(entered.wait)
        operation.cancel()
        await asyncio.sleep(0)
        assert not operation.done()
        assert index.exists()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert not index.exists()
    finally:
        release.set()
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_cancelled_mapping_creation_drains_and_closes_created_index(
    tmp_path, monkeypatch
):
    import threading

    from tgdrive.replication import replica as replica_module

    configured, store, remote, replica, config = setup(tmp_path)
    enable_staged_capture(replica, store)
    entered, release = threading.Event(), threading.Event()
    operation = None
    allocate = replica_module._CopyMapping

    def delayed_mapping(*args, **kwargs):
        mapping = allocate(*args, **kwargs)
        entered.set()
        release.wait()
        return mapping

    monkeypatch.setattr(replica_module, "_CopyMapping", delayed_mapping)
    try:
        operation = asyncio.create_task(replica._sync(config))
        assert await asyncio.to_thread(entered.wait, 5)
        operation.cancel()
        await asyncio.sleep(0)
        operation.cancel()
        await asyncio.sleep(0)
        assert not operation.done()
        assert list(configured.resolved_data_dir.glob(".replica-mapping-*"))
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert not list(configured.resolved_data_dir.glob(".replica-mapping-*"))
        assert not remote.calls
        assert journal_record(replica.journal, "job")["staged"]
    finally:
        release.set()
        if operation is not None:
            await asyncio.gather(operation, return_exceptions=True)
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_missing_normal_job_index_recaptures_without_losing_confirmed_state(
    tmp_path, monkeypatch
):
    configured, store, remote, replica, config = setup(tmp_path)
    enable_staged_capture(replica, store)
    try:
        await replica._sync(config)
        confirmed = replica.journal.get("restore_point")
        assert isinstance(confirmed, dict)
        protected = replica.status()["protected_revision"]
        job = await asyncio.to_thread(replica._capture)
        replica.journal.set("job", job)
        replica._open_staged(job).path.unlink()
        random_id, _ = replica.journal.intent("pending-original-part", 3)
        capture = replica._capture
        captured = []

        def recapture(**kwargs):
            assert replica.journal.get("restore_point") == confirmed
            assert replica.status()["protected_revision"] == protected
            assert replica.journal.intent("pending-original-part", 3) == (
                random_id,
                None,
            )
            captured.append(True)
            return capture(**kwargs)

        monkeypatch.setattr(replica, "_capture", recapture)
        replica._requests += 1
        await replica._sync(config)
        assert captured == [True]
        assert replica.journal.get("job") is None
        assert replica.status()["phase"] == "protected"
        assert replica.journal.intent("pending-original-part", 3) == (random_id, None)
        assert len([call for call in remote.calls if call[0] == "copy"]) == 1
        assert not list(configured.resolved_data_dir.glob(".replica-mapping-*"))
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("protected_key", ["candidate", "recovery", "activation"])
async def test_missing_job_cannot_discard_recovery_or_activation(
    tmp_path, protected_key
):
    from tgdrive.settings.managed_settings import SettingsProblem

    _configured, store, _remote, replica, _config = setup(tmp_path)
    enable_staged_capture(replica, store)
    try:
        job = await asyncio.to_thread(replica._capture)
        replica.journal.set("job", job)
        replica._open_staged(job).path.unlink()
        preserved = {"preserve": protected_key}
        replica.journal.set(protected_key, preserved)
        with pytest.raises(SettingsProblem, match="Preserve recovery state"):
            await asyncio.to_thread(replica._restart_missing_job, job)
        assert replica.journal.get("job") == job
        assert replica.journal.get(protected_key) == preserved
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_resource_rejection_status_and_controls_preserve_unreadable_state(
    tmp_path, monkeypatch
):
    from tgdrive.settings.managed_settings import SettingsProblem

    _configured, store, remote, replica, _config = setup(tmp_path)
    problem = {
        "key": "candidate",
        "code": "ACTIVATION_RESOURCE_LIMIT",
        "detail": "Preserve the saved recovery state and original archive.",
    }
    get = replica.journal.get
    reads = []

    def reject_saved_values(key, default=None):
        reads.append(key)
        assert key == "backup_file", "Rejected state must not be decoded again"
        return get(key, default)

    def reject_writes(*_args, **_kwargs):
        raise AssertionError("Resource rejection must not overwrite saved state")

    monkeypatch.setattr(replica.journal, "resource_error", lambda: problem)
    monkeypatch.setattr(replica.journal, "get", reject_saved_values)
    monkeypatch.setattr(replica.journal, "set_many", reject_writes)
    try:
        for _ in range(2):
            state = replica.status()
            assert state["phase"] == "error"
            assert state["error"]["code"] == problem["code"]
            assert state["error"]["detail"] == problem["detail"]
            assert "preserve" in state["error"]["action"]
            assert state["error"]["retry_at"] == 0
            assert not state["file_restore_allowed"]
        for action in ("disable", "retry"):
            with pytest.raises(SettingsProblem) as error:
                await replica.action(action)
            assert error.value.status == 409
            assert error.value.code == problem["code"]
        assert replica.blocked is True
        failure = OSError("Synthetic secondary failure")
        assert replica._record_failure(failure) is failure
        await replica._loop()
        assert reads == ["backup_file", "backup_file"]
        assert not remote.instances
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_manifest_resource_error_survives_controls_and_keeps_safe_download(
    tmp_path, monkeypatch
):
    from tgdrive.replication.replica_activation import ActivationError, _resource_error

    configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        archive = replica.backup_file()
        assert archive is not None
        content = archive.read_bytes()
        before = replica.journal.get_many({"config": None, "status": None})
        error = _resource_error(
            "Pending activation exceeds provisional decoding limits"
        )
        replica.runtime._activation_unavailable = error
        get = replica.journal.get
        reads = []

        def bounded_selection_only(key, default=None):
            reads.append(key)
            assert key == "backup_file"
            return get(key, default)

        monkeypatch.setattr(replica.journal, "get", bounded_selection_only)
        for _ in range(2):
            state = replica.status()
            assert state["error"]["code"] == "ACTIVATION_RESOURCE_LIMIT"
            assert "preserve" in state["error"]["action"]
            assert state["backup_file_available"]
        path, source = replica.open_recovery_file()
        with source:
            assert path == archive and source.read() == content
        for action in ("retry", "resume", "disable"):
            with pytest.raises(ActivationError) as refused:
                await replica.action(action)
            assert refused.value.code == "ACTIVATION_RESOURCE_LIMIT"
        assert replica.blocked is True
        await replica._loop()
        assert reads == ["backup_file"] * 3
        monkeypatch.setattr(replica.journal, "get", get)
        assert replica.journal.get_many({"config": None, "status": None}) == before
        assert archive.read_bytes() == content
        assert configured.storage_channel == store.storage_channel_id
        assert len(remote.instances) == 1
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("apply_first", [False, True])
async def test_manifest_without_journal_flag_keeps_staged_index_across_disable(
    tmp_path, monkeypatch, apply_first
):
    from tgdrive.replication.replica_activation import _load, apply_activation

    configured, store, remote, replica, config = setup(tmp_path)
    enable_staged_capture(replica, store)
    monkeypatch.setattr(replica, "start", lambda: None)
    try:
        await replica._sync(config)
        await replica.inspect_file(replica.backup_file(), replica.key(), source=BACKUP)
        await replica.recover_to(REPLACEMENT, "345678:" + "z" * 30, str(REPLACEMENT))
        await replica._recover_copy(replica.journal.get("recovery"))
        candidate = replica.journal.get("candidate")
        assert isinstance(candidate, dict)
        index = replica._open_staged(candidate).path
        set_value = replica.journal.set

        def lose_activation_flag(key, value):
            if key == "activation":
                raise OSError("Injected activation flag transaction failure")
            return set_value(key, value)

        with monkeypatch.context() as context:
            context.setattr(replica.journal, "set", lose_activation_flag)
            with pytest.raises(OSError, match="flag transaction failure"):
                await asyncio.to_thread(replica.activate)
        assert replica.journal.get("activation") is None
        manifest = _load(configured)
        assert manifest is not None
        assert manifest["phase"] == "prepared"
        if apply_first:
            assert await asyncio.to_thread(
                apply_activation, configured, replica.runtime.mongo
            )
            runtime = replica.runtime
            await replica.close()
            replica = ChannelReplica(
                configured, runtime, transport_factory=remote.factory
            )
            monkeypatch.setattr(replica, "start", lambda: None)
        await replica.action("disable")
        assert replica.journal.get("candidate") is None
        assert replica.journal.get("recovery") is None
        assert index.exists()
        await asyncio.to_thread(replica._discard_staged, candidate)
        assert index.exists()
        manifest = _load(configured)
        assert manifest is not None
        assert manifest["candidate"]["staged"] == candidate["staged"]
        if not apply_first:
            assert await asyncio.to_thread(
                apply_activation, configured, replica.runtime.mongo
            )
        manifest = _load(configured)
        assert manifest is not None and manifest["phase"] == "applied"
        await asyncio.to_thread(replica._discard_staged, candidate)
        assert index.exists()
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", [b"not JSON", b"[" + b"{}," * 65_537 + b"{}]"])
async def test_unreadable_active_manifest_prevents_staged_cleanup(tmp_path, unreadable):
    from tgdrive.replication.replica_activation import MANIFEST

    configured, store, _remote, replica, _config = setup(tmp_path)
    enable_staged_capture(replica, store)
    try:
        job = await asyncio.to_thread(replica._capture)
        index = replica._open_staged(job).path
        manifest = configured.resolved_data_dir / MANIFEST
        manifest.write_bytes(unreadable)
        manifest.chmod(0o600)
        await asyncio.to_thread(replica._discard_staged, job)
        assert index.exists()
        assert manifest.read_bytes() == unreadable
        manifest.unlink()
        await asyncio.to_thread(replica._discard_staged, job)
        assert not index.exists()
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("guard_first", [False, True])
async def test_first_resource_rejection_blocks_mutations_and_keeps_status_readable(
    tmp_path, monkeypatch, guard_first
):
    import json

    _configured, store, _remote, replica, _config = setup(tmp_path)
    assert replica.journal.backend is not None
    database = replica.journal.backend.db
    monkeypatch.setattr("tgdrive.recovery.staged_snapshot.MAX_VALUE_ITEMS", 65_536)
    raw = json.dumps([{}] * 65_537)
    database.replica_state.insert_one({"_id": "candidate", "length": len(raw)})
    database.replica_chunks.insert_one(
        {"_id": "candidate\x000", "key": "candidate", "index": 0, "data": raw}
    )
    find, reads = database.replica_chunks.find, []

    def counted_read(query, *args, **kwargs):
        if query.get("key") == "candidate":
            reads.append(query)
        return find(query, *args, **kwargs)

    monkeypatch.setattr(database.replica_chunks, "find", counted_read)
    try:
        if guard_first:
            assert replica.blocked is True
        for _ in range(2):
            state = replica.status()
            assert state["phase"] == "error"
            assert state["error"]["code"] == "ACTIVATION_RESOURCE_LIMIT"
            assert "preserve" in state["error"]["action"]
        assert replica.blocked is True
        assert len(reads) == 1
        chunk = database.replica_chunks.find_one({"key": "candidate"})
        assert chunk is not None and chunk["data"] == raw
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_blocked_check_skips_replica_chunks_when_candidate_is_present(
    tmp_path, monkeypatch
):
    _configured, store, _remote, replica, _config = setup(tmp_path)
    assert replica.journal.backend is not None
    database = replica.journal.backend.db
    replica.journal.set_many(
        {
            "config": {"enabled": True, "channel": -1002234567890},
            "status": {"phase": "idle", "protected_revision": 1},
            "candidate": {"complete": True, "catalog": {"revision": 1}},
            "recovery": None,
            "activation": None,
        }
    )

    def forbid_chunks(*_args, **_kwargs):
        raise AssertionError("blocked check must not read replica_chunks")

    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(database.replica_chunks, "find", forbid_chunks)
            assert replica.blocked is False
        replica.journal.set("recovery", {"target": -1002234567890})
        with monkeypatch.context() as scoped:
            scoped.setattr(database.replica_chunks, "find", forbid_chunks)
            assert replica.blocked is True
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_blocked_check_skips_replica_chunks_after_lazy_backfill(
    tmp_path, monkeypatch
):
    import json

    _configured, store, _remote, replica, _config = setup(tmp_path)
    assert replica.journal.backend is not None
    database = replica.journal.backend.db
    replica.journal._write_state(
        {
            "config": json.dumps({"enabled": True, "channel": -1002234567890}),
            "status": json.dumps({"phase": "idle", "protected_revision": 1}),
            "candidate": json.dumps({"complete": True, "catalog": {"revision": 1}}),
            "recovery": "null",
            "activation": "null",
        },
        None,
    )

    def forbid_chunks(*_args, **_kwargs):
        raise AssertionError("blocked check must not read replica_chunks")

    try:
        # First check lazily backfills missing metadata on pre-refactor rows.
        assert replica.blocked is False
        with monkeypatch.context() as scoped:
            scoped.setattr(database.replica_chunks, "find", forbid_chunks)
            assert replica.blocked is False
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["publish", "pause"])
async def test_staged_resume_preserves_acknowledgements_and_publication_identity(
    tmp_path, fault
):
    configured, store, remote, replica, config = setup(tmp_path)
    enable_staged_capture(replica, store)
    try:
        if fault == "publish":
            remote.lose_publish_response_channel = BACKUP
            with pytest.raises(ReplicaTransportError, match="response lost"):
                await replica._sync(config)
        else:
            remote.after_copy = lambda: replica.update(phase="paused")
            await replica._sync(config)
            assert not remote.pins
        job = replica.journal.get("job")
        assert isinstance(job, dict)
        index = replica._open_staged(job).path
        await replica.close()
        replica = ChannelReplica(
            configured, replica.runtime, transport_factory=remote.factory
        )
        replica.update(phase="syncing")
        await replica._sync(config)
        copies = [call for call in remote.calls if call[0] == "copy"]
        assert len(copies) == 1
        publications = [
            call for call in remote.calls if call[:2] == ("publish", BACKUP)
        ]
        if fault == "publish":
            assert len(publications) == 2
            assert publications[0][-1] == publications[1][-1]
        assert replica.status()["protected_revision"] == store.revision
        assert replica.journal.get("job") is None
        assert not index.exists()
        assert not list(configured.resolved_data_dir.glob(".replica-mapping-*"))
    finally:
        await dispose(replica, store)


@pytest.mark.asyncio
async def test_staged_inspection_preserves_file_key_refusal_before_remote_probes(
    tmp_path,
):
    from tgdrive.core.encryption import key_record
    from tgdrive.replication.replica_activation import ActivationError

    _configured, store, remote, replica, config = setup(tmp_path)
    try:
        await replica._sync(config)
        archive = replica.backup_file()
        assert archive is not None
        payload = decode_bundle(archive.read_bytes(), replica.key())
        payload["database"]["settings"] = [key_record("f" * 64)]
        path = tmp_path / "different-file-key.tgdb"
        path.write_bytes(encode_bundle(payload, replica.key()))
        path.chmod(0o600)
        calls = len(remote.instances)
        with pytest.raises(ActivationError, match="ENCRYPTION_KEY") as error:
            await replica.inspect_file(path, replica.key())
        assert error.value.status == 409
        assert len(remote.instances) == calls
        assert replica.journal.get("candidate") is None
    finally:
        await dispose(replica, store)

"""URL import recovery and staging ownership across retries and restarts."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from tests.support.mongo_fixtures import reopen_store
from tests.transfers.test_multipart_transfers import (
    Account,
    dispose,
    manager_for,
    registry_for,
)
from tests.transfers.test_multipart_transfers import mongo_backend as mongo_backend
from tests.transfers.test_remote import (
    PUBLIC_DNS,
    FakeResolver,
    FakeResponse,
    FakeSession,
)
from tests.transfers.test_upload_destinations import folder
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient, RemoteDestinationExists
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus


def remote(content):
    return RemoteClient(
        max_bytes=100,
        session=FakeSession(
            [
                FakeResponse(
                    200,
                    headers={"Content-Length": str(len(content))},
                    chunks=[content],
                )
            ]
        ),
        resolver=FakeResolver(PUBLIC_DNS),
    )


@pytest.mark.parametrize("mode", ["retry", "restart_retry"])
async def test_url_retry_replaces_only_own_unpublished_stage_after_publication_crash(
    tmp_path, monkeypatch, mode
):
    manager, ledger = await manager_for(tmp_path)
    old, new = b"old bytes", b"new verified bytes"
    client = remote(old)
    manager.remote = client
    original = client._publish_temp

    def crash_after_publication(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("synthetic crash after durable local publication")

    monkeypatch.setattr(client, "_publish_temp", crash_after_publication)
    target = folder(manager.store, "Target")
    record = await manager.start_remote(
        url="https://files.example/source.bin", destination=target, filename=None
    )
    assert record.task is not None
    await record.task
    assert record.status == TransferStatus.ERROR
    assert record.context["kind"] == "remote"
    own_stage = manager.cache_dir / "remote" / record.id / "source.bin"
    assert own_stage.read_bytes() == old
    assert ledger.messages == {}
    unrelated = manager.cache_dir / "remote" / "unrelated.bin"
    unrelated.write_bytes(b"keep this file")
    fresh = remote(new)
    manager.store.move(target, folder(manager.store, "Other"))
    expected_destination = manager.store.resolve_id(target[1:])
    if mode != "retry":
        settings = manager.settings
        await dispose(manager)
        pool = ClientPool([Account("bot-one", ledger), Account("bot-two", ledger)])
        await pool.start()
        manager = TransferManager(
            settings=settings,
            pool=pool,
            store=reopen_store(tmp_path / "drive"),
            registry=registry_for(tmp_path),
            remote=fresh,
        )
    else:
        await client.close()
        manager.remote = fresh
    try:
        if mode == "restart_retry":
            await manager.recover()
            assert manager.registry.get(record.id).task is None
        retried = await manager.retry_job(record.id)
        assert retried.task is not None
        await retried.task
        assert retried.status == TransferStatus.COMPLETED
        assert retried.context["destination"] == expected_destination
        items = manager.store.list_directory(expected_destination)
        item = manager.store.get_file(expected_destination + "/" + next(iter(items)))
        actual = b"".join(
            ledger.messages[p["message_id"]].content for p in item["parts"]
        )
        assert actual == new
        assert item["sha256"] == hashlib.sha256(new).hexdigest()
        assert unrelated.read_bytes() == b"keep this file"
        assert not own_stage.exists()
    finally:
        await dispose(manager)


async def test_upload_error_after_a_url_download_repeats_only_the_upload(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("tgdrive.transfers.tasks.UPLOAD_RETRY_DELAYS", (0.0,))
    manager, ledger = await manager_for(tmp_path)
    # The fake session has one response, so a second download would fail.
    manager.remote = remote(b"data")
    ledger.lose_once = True
    try:
        record = await manager.start_remote(
            url="https://files.example/source.bin", destination="/", filename=None
        )
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED, record.error
        assert len(ledger.calls) == 2 and len(ledger.messages) == 1
        assert not (manager.cache_dir / "remote" / record.id).exists()
    finally:
        await dispose(manager)


async def test_remote_default_still_refuses_existing_arbitrary_destination(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"existing caller data")
    client = remote(b"replacement")
    try:
        with pytest.raises(RemoteDestinationExists):
            await client.download("https://files.example/source.bin", tmp_path)
        assert source.read_bytes() == b"existing caller data"
    finally:
        await client.close()


async def test_url_destination_move_while_retrieval_waits_preserves_folder_identity(
    tmp_path,
):
    manager, ledger = await manager_for(tmp_path)
    target = folder(manager.store, "Target")
    entered, release = asyncio.Event(), asyncio.Event()
    response = FakeResponse(200, headers={"Content-Length": "3"}, chunks=[b"one"])
    original = response.content.read

    async def blocked(size):
        entered.set()
        await release.wait()
        return await original(size)

    response.content.read = blocked
    manager.remote = RemoteClient(
        max_bytes=100,
        session=FakeSession([response]),
        resolver=FakeResolver(PUBLIC_DNS),
    )
    record = await manager.start_remote(
        url="https://files.example/source.bin", destination=target, filename=None
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        manager.store.move(target, folder(manager.store, "Other"))
        expected = manager.store.resolve_id(target[1:])
        release.set()
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.COMPLETED
        assert record.context["destination"] == expected
        items = manager.store.list_directory(expected)
        assert len(items) == 1
        assert next(iter(ledger.messages.values())).content == b"one"
    finally:
        release.set()
        await dispose(manager)


@pytest.mark.parametrize("status", [TransferStatus.QUEUED, TransferStatus.RUNNING])
async def test_restart_fails_unfinished_url_import_and_requires_fresh_submission(
    tmp_path, monkeypatch, status
):
    manager, ledger = await manager_for(tmp_path)
    url = "https://files.example/source.bin"
    manager.remote = remote(b"saved")
    saved = await manager.start_remote(url=url, destination="/", filename=None)
    assert saved.task is not None
    await saved.task
    assert saved.status is TransferStatus.COMPLETED
    saved_snapshot = saved.as_dict()

    # Journal the last state of an accepted job when the process was stopped.
    job = await manager.registry.create(
        "checking_source",
        context={
            "kind": "remote",
            "source_kind": "remote",
            "url": url,
            "destination": "/",
            "name": "source.bin",
            "staging_size": 3,
        },
    )
    stage = manager.cache_dir / "remote" / job.id
    stage.mkdir(parents=True)
    (stage / "source.tmp").write_bytes(b"old")
    unrelated = manager.cache_dir / "keep.bin"
    unrelated.write_bytes(b"keep")
    (stage / "symlink").symlink_to(unrelated)
    job.context["local_path"] = str(unrelated)
    await manager.registry.update(job.id, status=status)
    settings = manager.settings
    await dispose(manager)

    async def unexpected_delete(*_args, **_kwargs):
        pytest.fail("Startup must not delete Telegram messages")

    monkeypatch.setattr(Account, "delete_messages", unexpected_delete)
    pool = ClientPool([Account("bot-one", ledger), Account("bot-two", ledger)])
    await pool.start()
    manager = TransferManager(
        settings=settings,
        pool=pool,
        store=reopen_store(tmp_path / "drive"),
        registry=registry_for(tmp_path),
        remote=remote(b"fresh"),
    )
    messages = dict(ledger.messages)
    calls = list(ledger.calls)
    try:
        await manager.recover()
        failed = manager.registry.get(job.id)
        assert failed.status is TransferStatus.ERROR
        assert failed.task is None
        assert failed.as_dict()["interrupted_upload_recovery"] == "start_again"
        assert failed.error is not None
        assert "new URL import" in failed.error
        with pytest.raises(ValueError, match="new URL import"):
            await manager.retry_job(job.id)
        assert (await manager.cancel_job(job.id)).status is TransferStatus.ERROR
        assert manager.registry.get(saved.id).as_dict() == saved_snapshot
        assert ledger.calls == calls and ledger.messages == messages
        assert not stage.exists()
        assert unrelated.read_bytes() == b"keep"
        assert staging_usage(manager) == (0, 0)

        fresh = await manager.start_remote(url=url, destination="/", filename=None)
        assert fresh.id != job.id
        assert fresh.task is not None
        await fresh.task
        assert fresh.status is TransferStatus.COMPLETED
        assert {
            item["name"] for item in manager.store.list_directory("/").values()
        } == {"source.bin", "source (1).bin"}
        assert all(ledger.messages[key] == value for key, value in messages.items())
    finally:
        await dispose(manager)


async def test_restart_cleanup_retries_without_following_staging_root_symlink(tmp_path):
    manager, _ = await manager_for(tmp_path)
    job = await manager.registry.create(
        "checking_source",
        context={
            "kind": "remote",
            "source_kind": "remote",
            "name": "source.bin",
            "url": "https://files.example/source.bin",
            "destination": "/",
            "staging_size": 4,
        },
    )
    unrelated = manager.cache_dir / "unrelated" / job.id
    unrelated.mkdir(parents=True)
    untouched = unrelated / "source.bin"
    untouched.write_bytes(b"keep")
    stage_root = manager.cache_dir / "remote"
    stage_root.symlink_to(unrelated.parent, target_is_directory=True)
    manager.registry = registry_for(tmp_path)
    try:
        await manager.recover()
        failed = manager.registry.get(job.id)
        assert failed.status is TransferStatus.ERROR
        assert untouched.read_bytes() == b"keep"
        assert stage_root.is_symlink()
        assert staging_usage(manager) == (4, 0)

        stage_root.unlink()
        actual_stage = stage_root / job.id
        actual_stage.mkdir(parents=True)
        (actual_stage / "partial").write_bytes(b"data")
        manager.registry = registry_for(tmp_path)
        await manager.recover()
        assert manager.registry.get(job.id).as_dict() == failed.as_dict()
        assert untouched.read_bytes() == b"keep"
        assert not actual_stage.exists()
        assert staging_usage(manager) == (0, 0)
    finally:
        await dispose(manager)


async def test_a_new_import_reaches_its_source_without_more_database_work(
    tmp_path, monkeypatch
):
    manager, _ledger = await manager_for(tmp_path)
    manager.remote = client = remote(b"data")
    work: list[str] = []
    find, write = manager.store.upload_destination, manager.registry._write
    download = client.download

    def destination(*args, **kwargs):
        work.append("destination")
        return find(*args, **kwargs)

    async def save(operation, *args, **kwargs):
        work.append(operation)
        return await write(operation, *args, **kwargs)

    async def contact(*args, **kwargs):
        work.append("source")
        return await download(*args, **kwargs)

    monkeypatch.setattr(manager.store, "upload_destination", destination)
    monkeypatch.setattr(manager.registry, "_write", save)
    manager.registry._history_store._write = save
    monkeypatch.setattr(client, "download", contact)
    try:
        record = await manager.start_remote(
            url="https://files.example/source.bin", destination="/", filename=None
        )
        assert record.task is not None
        await record.task
        assert record.status is TransferStatus.COMPLETED, record.error
        # One look at the folder and one save, both before the owner's answer.
        assert work[:3] == ["destination", "replace_one", "source"]
    finally:
        await dispose(manager)

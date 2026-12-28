"""A finished transfer becomes one event with its measurements and destination."""

from __future__ import annotations

import time

import pytest

from tests.support.mongo_fixtures import new_store
from tgdrive.observability.owner_logs import OwnerLogs
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus


@pytest.fixture
def registry(tmp_path):
    return TransferRegistry(owner_logs=OwnerLogs(tmp_path))


async def finish(registry, status=TransferStatus.COMPLETED, *, total=2048, **context):
    job = await registry.create("uploading", total=total, context=context)
    await registry.update(job.id, status=TransferStatus.RUNNING)
    job.started_at -= 4
    await registry.update(job.id, status=status)
    return job


async def events(registry):
    await registry.owner_logs.flush()
    return registry.owner_logs.read()["events"]


async def test_a_finished_upload_says_how_much_where_and_how_long(registry):
    registry.folder_name = {"folder-id": "Holiday"}.get
    job = await finish(
        registry,
        kind="upload",
        name="a.jpg",
        destination="/parent/folder-id",
        sender="storage-bot-1",
        retry_attempt=1,
    )
    [event] = await events(registry)
    assert event.describe() == ("The file was uploaded.", None)
    assert event.filename == "a.jpg"
    details = event.details
    assert (details.size, details.destination) == (2048, "Holiday")
    assert (details.job, details.account) == (job.id, "storage-bot-1")
    assert details.attempt == 2
    assert 4 <= details.seconds < 60
    assert details.error is None


async def test_a_folder_upload_is_one_event_with_the_folder_name(registry):
    folder = {
        "id": "f" * 32,
        "name": "Holiday",
        "root_path": "/x",
        "created_at": time.time(),
    }
    for index in range(3):
        await finish(registry, kind="upload", name=f"{index}.jpg", folder_upload=folder)
    [event] = await events(registry)
    assert event.describe()[0] == "3 files were uploaded."
    assert (event.details.size, event.details.destination) == (3 * 2048, "Holiday")


async def test_the_torrent_reports_its_files(registry):
    manifest = {
        "name": "Show",
        "is_folder": True,
        "files": [{"path": f"Show/{i}", "size": 1} for i in range(3)],
    }
    parent = await registry.create(
        "torrent_uploading",
        total=3,
        context={
            "kind": "torrent",
            "source_kind": "torrent",
            "name": "Show",
            "torrent_manifest": manifest,
        },
    )
    child = {"source_kind": "torrent", "torrent_parent_id": parent.id}
    await finish(registry, name="0", torrent_index=0, **child)
    await finish(registry, TransferStatus.CANCELLED, name="1", **child)
    for name in ("2", "3"):
        await finish(registry, TransferStatus.ERROR, name=name, **child)
    await registry.update(parent.id, status=TransferStatus.COMPLETED)
    done, failed = await events(registry)
    assert (done.area, done.filename, done.details.items) == ("Torrents", "Show", 3)
    # Its files report only their failures, together.
    assert failed.describe()[0] == "2 files of a torrent could not be imported."
    assert failed.details.examples == ["2", "3"]


async def test_emptying_the_trash_is_one_event(registry, monkeypatch):
    from tgdrive.observability import transfer_events

    monkeypatch.setattr(transfer_events, "_TRASH_SECONDS", 10**12)
    for name in ("a.bin", "b.bin"):
        await finish(registry, kind="delete", name=name, total=7)
    [event] = await events(registry)
    assert event.describe()[0] == "2 items were deleted permanently."
    # The total of a deletion counts Telegram messages, not bytes.
    assert event.details.size is None


@pytest.mark.parametrize(
    ("error", "code", "summary"),
    [
        (
            "tgdrive.telegram.client_pool:NoClientAvailable",
            "TELEGRAM_NOT_CONNECTED",
            "The upload failed. No Telegram account was connected.",
        ),
        (
            "tgdrive.transfers.staging:StorageUnavailable",
            "STAGING_FULL",
            "The upload failed. There was not enough temporary storage.",
        ),
        (
            "tgdrive.core.errors:NotFoundError",
            "DESTINATION_MISSING",
            "The upload failed. The destination folder or the source item no longer "
            "exists.",
        ),
        (
            "tgdrive.transfers.manager:TransferEmptyFile",
            "EMPTY_FILE",
            "The upload failed. The file is empty, and Telegram does not store empty "
            "files.",
        ),
    ],
)
async def test_a_failure_says_why_in_plain_words(registry, error, code, summary):
    from importlib import import_module

    module, _, name = error.partition(":")
    problem = getattr(import_module(module), name)("private words")
    job = await registry.create("uploading", context={"kind": "upload", "name": "a"})

    async def fail(_job):
        raise problem

    await registry.spawn(job.id, fail)
    [event] = await events(registry)
    assert (event.code, event.describe()[0]) == (code, summary)
    assert event.details.error == name
    assert "private words" not in registry.owner_logs.path.read_text()


def test_the_store_remembers_recent_destinations_without_growing(tmp_path, monkeypatch):
    from tgdrive.storage import catalog_tree

    monkeypatch.setattr(catalog_tree, "_FOLDER_NAMES", 2)
    store = new_store(tmp_path / "drive.json")
    folders = [store.create_folder("/", name) for name in ("One", "Two", "Three")]
    for folder in folders:
        store.upload_destination("/" + folder["id"])
    names = [store.recent_folder_name(folder["id"]) for folder in folders]
    assert names == [None, "Two", "Three"]
    assert store.recent_folder_name("") == "My Files"

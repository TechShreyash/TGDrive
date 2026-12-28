"""Old history and the Telegram parts of ended uploads go away by themselves."""

import asyncio
import hashlib
import time
from typing import Any, cast

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend, register_test_backend
from tests.transfers.test_multipart_transfers import (
    Account,
    dispose,
    manager_for,
    registry_for,
)
from tgdrive.transfers import history_store, maintenance
from tgdrive.transfers.history_store import TransferHistoryStore
from tgdrive.transfers.maintenance import LEFTOVER_GRACE_SECONDS, TransferMaintenance
from tgdrive.transfers.task_history import HistoryQuery
from tgdrive.transfers.task_history_index import HISTORY_INDEX, TaskHistoryIndex
from tgdrive.transfers.tasks import TransferStatus

DAY = 86400


@pytest.fixture(autouse=True)
def mongo_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "PART_PAUSE_SECONDS", 0)
    monkeypatch.setattr(history_store, "_EXPIRY_PAUSE_SECONDS", 0)
    return register_test_backend(monkeypatch, tmp_path)


async def send_part(manager, client, index, tmp_path):
    """Publish one message like an upload does and return its journal entry."""
    source = tmp_path / "part.bin"
    source.write_bytes(b"abcd")

    async def nothing(*_args):
        return None

    checksum = hashlib.sha256(b"abcd").hexdigest()
    message = await client.send_staged(
        manager.settings.storage_channel,
        source,
        file_name="part",
        random_id=1000 + index,
        progress=nothing,
        offset=0,
        size=4,
        expected_sha256=checksum,
        before_dispatch=nothing,
    )
    return {
        "index": index,
        "offset": index * 4,
        "size": 4,
        "sha256": checksum,
        "random_id": 1000 + index,
        "sender": client.name,
        "send_started": True,
        "message_id": message.id,
        "document_id": message.native.document.id,
        "confirmed": True,
    }


@pytest.fixture
async def uploads(tmp_path):
    manager, ledger = await manager_for(tmp_path)
    client = Account("bot-one", ledger)

    async def interrupted(identity, *, end=True, **context):
        """An upload that sent two of its three parts when TGDrive stopped."""
        parts = [
            await send_part(manager, client, index, tmp_path) for index in range(2)
        ]
        ledger.requests.clear()
        waiting = dict(parts[0], index=2, offset=8, random_id=1002)
        waiting |= {"message_id": None, "sender": None, "send_started": False}
        waiting["confirmed"] = False
        waiting.pop("document_id")
        record = await manager.registry.create(
            "uploading",
            total=12,
            transfer_id=identity,
            context={
                "kind": "upload",
                "name": "film.mkv",
                "size": 12,
                "local_path": str(tmp_path / "gone.upload"),
                "send_started": True,
                "multipart_plan": {
                    "version": 1,
                    "kind": "bot",
                    "parts": [*parts, waiting],
                },
                **context,
            },
        )
        if end:
            await manager.registry.fail_interrupted_upload(identity)
        return record, {part["message_id"] for part in parts}

    yield manager, ledger, interrupted
    await dispose(manager)


async def clean(manager, *, later=LEFTOVER_GRACE_SECONDS + 1):
    """Run one pass as if this many seconds had gone by since the uploads ended."""
    for record in manager.registry.list():
        record.updated_at -= later
        record.created_at -= later
    await TransferMaintenance(manager).remove_leftover_parts()


@pytest.mark.asyncio
async def test_parts_of_an_ended_upload_are_removed_also_after_a_restart(
    uploads, tmp_path
):
    manager, ledger, interrupted = uploads
    record, sent = await interrupted("ended-upload-0001")
    assert record.requires_new_upload
    _, others = await interrupted("other-upload-0001", end=False)

    await clean(manager, later=0)
    assert sent | others <= set(ledger.messages), "The owner had no time to notice"
    # The record is the only place that knows the messages, so it stays.
    assert manager.registry._retained(record)

    manager.registry = registry_for(tmp_path)
    record = manager.registry.get(record.id)
    await clean(manager)
    assert set(ledger.messages) == others
    assert not manager.registry._retained(record)
    assert (record.status, record.phase) == (TransferStatus.ERROR, "interrupted")
    saved = registry_for(tmp_path).get(record.id)
    assert saved.requires_new_upload
    assert manager.registry.leftover_parts(saved) == []


@pytest.mark.asyncio
async def test_messages_that_something_may_still_use_are_kept(uploads, tmp_path):
    manager, ledger, interrupted = uploads
    kept: set[int] = set()

    # Saved in the catalog, although the job never heard of it.
    saved, sent = await interrupted("saved-upload-0001")
    first = min(sent)
    manager.store.add_file("/", "film.mkv", first, 4, operation_id=saved.id)
    kept |= sent

    retryable, sent = await interrupted("failed-upload-001", end=False)
    await manager.registry.update(retryable.id, status=TransferStatus.ERROR, error="x")
    kept |= sent

    tried, sent = await interrupted("tried-upload-0001", catalog_started=True)
    assert tried.requires_new_upload
    kept |= sent

    old, sent = await interrupted("ancient-upload-01")
    old.created_at -= 7 * DAY  # Its operation record can be gone by now.
    kept |= sent

    replaced, sent = await interrupted("changed-upload-01")
    replaced.context["multipart_plan"]["parts"][0]["document_id"] = 1
    changed = min(sent)
    kept.add(changed)

    await clean(manager)
    assert set(ledger.messages) == kept
    assert saved.context["leftover_parts_kept"]
    assert manager.registry.leftover_parts(saved) == []


@pytest.mark.asyncio
async def test_a_child_waits_until_its_parent_cannot_be_retried(uploads):
    manager, ledger, interrupted = uploads
    parent = await manager.registry.create(
        "extracting", context={"kind": "extract", "source_kind": "extract"}
    )
    child, sent = await interrupted(
        "extracted-file-01", archive_parent_id=parent.id, archive_file_index=0
    )
    child.context["interrupted_upload_recovery"] = "start_again"
    child.status = TransferStatus.ERROR
    await manager.registry.persist(child)
    await clean(manager)
    assert sent <= set(ledger.messages)
    parent.status = TransferStatus.CANCELLED
    await clean(manager, later=0)
    assert not sent & set(ledger.messages)


@pytest.mark.asyncio
async def test_a_failing_deletion_is_tried_again_and_other_uploads_continue(uploads):
    manager, ledger, interrupted = uploads
    _, sent = await interrupted("ended-upload-0001")
    ledger.fail_cleanup = True
    await clean(manager)
    assert sent <= set(ledger.messages)
    ledger.fail_cleanup = False
    ledger.flood_cleanup = True
    await clean(manager, later=0)
    assert not ledger.messages


# --------------------------------------------------------------------- history


def history_row(identity, days, *, folder=None, changed=None, status="completed"):
    at = time.time() - days * DAY
    summary = {
        "id": identity,
        "kind": "upload",
        "name": identity,
        "status": status,
        "created_at": at,
        "updated_at": at if changed is None else time.time() - changed * DAY,
    }
    if folder:
        summary["folder_upload"] = {"id": folder, "name": folder, "created_at": at}
    return {
        "_id": identity,
        "archived": True,
        "created_at": at,
        "status": status,
        "summary": summary,
    }


@pytest.fixture
def history():
    backend = FakeMongoBackend()
    store = TransferHistoryStore(
        mongo=backend.db.jobs, mongo_backend=backend, write=cast(Any, None)
    )
    index = store._index = TaskHistoryIndex(backend, backend.db.jobs)
    backend.db.runtime.insert_one(
        {"_id": HISTORY_INDEX, "generation": "g", "ready": True, "total_tasks": 0}
    )

    def left():
        page = cast(Any, index.numbered([], HistoryQuery(limit=200)))
        rows = {row["_id"] for row in backend.db.jobs.rows if row.get("archived")}
        # The counter, the list and the rows still agree with each other.
        assert {job["id"] for job in page["jobs"]} == rows
        assert page["total_tasks"] == len(backend.db.transfer_tasks.rows)
        return rows

    def archive(*rows):
        backend.db.jobs.insert_many([{"_id": row["_id"], "data": {}} for row in rows])
        index.archive(rows)

    return backend, store, archive, left


@pytest.mark.asyncio
async def test_old_history_expires_in_small_steps(history, monkeypatch):
    from tgdrive.transfers import task_history_index

    backend, store, archive, left = history
    monkeypatch.setattr(task_history_index, "_BATCH", 3)
    archive(
        *(history_row(f"old-{n}", 100 + n) for n in range(5)),
        *(history_row(f"photo-{n}", 95, folder="Photos") for n in range(7)),
        history_row("long-1", 95, folder="Long"),
        history_row("long-2", 95, folder="Long", changed=1),
        history_row("live-1", 95, folder="Live"),
        history_row("retried", 200, changed=2),
        history_row("new", 80, status="error"),
    )
    backend.db.jobs.insert_one({"_id": "active", "data": {"id": "active"}})
    deleted: list[int] = []
    delete = backend.db.jobs.delete_many

    def counted(query, **options):
        deleted.append(len(query["_id"]["$in"]))
        return delete(query, **options)

    backend.db.jobs.delete_many = counted

    class LiveRecord:
        history_folder = "Live"

    removed = await store.expire(lambda: cast(Any, [LiveRecord()]))
    assert removed == 12
    assert left() == {"long-1", "long-2", "live-1", "retried", "new"}
    assert backend.db.jobs.find_one({"_id": "active"})
    assert max(deleted) <= 3
    assert await store.expire(lambda: []) == 1  # The folder has ended meanwhile.


@pytest.mark.asyncio
async def test_a_full_history_loses_its_oldest_entries_first(history, monkeypatch):
    _backend, store, archive, left = history
    monkeypatch.setattr(history_store, "HISTORY_ROWS", 4)
    archive(
        *(history_row(f"month-{n}", 30 + n) for n in range(3)),
        *(history_row(f"today-{n}", 0) for n in range(3)),
    )
    await store.expire(lambda: [])
    assert left() == {"month-0", "today-0", "today-1", "today-2"}
    archive(*(history_row(f"more-{n}", 1) for n in range(5)))
    await store.expire(lambda: [])
    # Nobody loses an entry of the last week, however many there are.
    assert len(left()) == 8


@pytest.mark.asyncio
async def test_expiry_builds_the_index_of_a_drive_that_never_opened_history(history):
    backend, store, _archive, left = history
    backend.db.runtime.delete_one({"_id": HISTORY_INDEX})
    backend.db.jobs.insert_many([history_row("old", 100), history_row("new", 1)])
    assert await store.expire(lambda: []) == 1
    assert left() == {"new"}
    await store.shutdown()
    assert not [task for task in asyncio.all_tasks() if "history" in task.get_name()]

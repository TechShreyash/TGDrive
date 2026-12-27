"""Update TGDrive with work in progress, and go back to the previous version.

``unfinished_work_previous_version.json`` holds the rows that the version before
these changes really stored: five accepted uploads that stopped at different points,
an upload that was still receiving, three imports and a permanent delete.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import cast

from tests.support.mongo_fixtures import new_store
from tests.transfers.test_restart_points import (
    Moment,
    Process,
    RecordingBackend,
    StoppingTelegram,
    accepted,
    assert_exact,
    finish,
    restart_from,
)
from tgdrive.transfers import uploads as uploads_module
from tgdrive.transfers.tasks import TransferStatus

PREVIOUS = (
    Path(__file__).parents[1] / "fixtures" / "unfinished_work_previous_version.json"
)
# The previous version refuses to start with any other field in a saved job.
JOB_FIELDS = {
    "id",
    "phase",
    "status",
    "current",
    "total",
    "error",
    "created_at",
    "updated_at",
    "started_at",
    "finished_at",
    "progress_updated_at",
    "lifecycle",
}
JOB_TYPES = {
    "bot_intake",
    "deletion_intent",
    "device_upload",
    "url_import",
    "workspace_job",
}
RECEIPT_FIELDS = {
    "id",
    "name",
    "parent_id",
    "parent_node_id",
    "total_size",
    "offset",
    "checksums",
    "chunk_size",
    "state",
    "created_at",
    "expires_at",
}

__all__ = ["accepted"]  # The fixture of the restart tests.


def previous_work():
    saved = json.loads(PREVIOUS.read_text())
    decode = base64.b64decode
    messages: dict[int, object] = {
        int(identity): SimpleNamespace(
            id=int(identity),
            document=SimpleNamespace(
                file_size=len(decode(content)), content=decode(content)
            ),
        )
        for identity, content in saved["messages"].items()
    }
    return (
        Moment(
            "previous version",
            saved["rows"],
            {int(key): messages[value] for key, value in saved["sent"].items()},
            messages,
            {name: decode(content) for name, content in saved["staged"].items()},
        ),
        {name: decode(content) for name, content in saved["contents"].items()},
    )


async def test_update_finishes_or_reports_the_work_of_the_previous_version(
    tmp_path, monkeypatch
):
    moment, contents = previous_work()
    # Update, then stop at every saved change of the first start.
    moments = [moment]
    for index in range(100):
        if index == len(moments):
            break
        backend = RecordingBackend()
        process = await restart_from(
            monkeypatch,
            tmp_path / str(index),
            moments[index],
            backend=backend,
            telegram=StoppingTelegram(),
        )
        try:
            await finish(process)
            names = [file["name"] for file in process.files()]
            assert sorted(names) == sorted(contents)
            # The message of the deleted file stays in Telegram as well.
            assert process.telegram.deleted == []
            process.telegram.messages.pop(900)
            assert_exact(process, contents)
            jobs = {
                job.context.get("name"): job
                for job in process.manager.registry.list()
                if job.context.get("kind") != "delete"
            }
            for name in contents:
                assert jobs[name].status is TransferStatus.COMPLETED
            for name in ("receiving.bin", "url.bin", "in.zip", "bot.bin"):
                assert jobs[name].status is TransferStatus.ERROR
                assert "TGDrive stopped before" in (jobs[name].error or "")
            assert process.manager.store.pending_deletions() == []
            assert process.manager.store.list_trash() == {}
        finally:
            backend.telegram = None
            await process.close()
        if index == 0:
            moments += backend.moments
    assert len(moments) > 12


async def test_update_continues_an_upload_that_was_still_arriving(
    tmp_path, monkeypatch
):
    moment, contents = previous_work()
    monkeypatch.setattr(uploads_module, "CHUNK_SIZE", 10)
    content = b"0123456789abcdefghijABCDEFGHIJ"
    # The previous version saved each position after the disk had its bytes.
    [data] = [
        row["data"]
        for row in moment.rows["receipts"]
        if row["data"]["name"] == "receiving.bin"
    ]
    assert data["state"] == "receiving" and data["total_size"] == len(content)
    first = {
        "offset": 0,
        "size": 10,
        "sha256": hashlib.sha256(content[:10]).hexdigest(),
    }
    data.update(offset=10, checksums=[first], expires_at=time.time() + 60)
    moment.staged[data["id"] + ".part"] = content[:15]
    process = await restart_from(
        monkeypatch, tmp_path / "updated", moment, telegram=StoppingTelegram()
    )
    try:
        assert (await process.uploads.inspect(data["id"]))["offset"] == 10
        for offset in (10, 20):
            await process.uploads.append(
                data["id"], offset, content[offset : offset + 10]
            )
        await process.uploads.complete(data["id"])
        await finish(process)
        process.telegram.messages.pop(900)
        assert_exact(process, contents | {"receiving.bin": content})
    finally:
        await process.close()


async def test_previous_version_can_read_every_saved_state(
    accepted,
    tmp_path,
    monkeypatch,
):
    unfinished, _ = await accepted(["waiting", "dispatched", "second part", "sent"])
    backend, telegram = RecordingBackend(), StoppingTelegram()
    process = Process(
        monkeypatch,
        tmp_path / "flow",
        backend,
        telegram,
        store=new_store(backend=backend),
    )
    await process.start()
    backend.telegram, backend.staging = telegram, process.staging
    manager, uploads = process.manager, process.uploads
    vars(manager.settings)["bot_upload_limit"] = 10
    for name, content in (("one.bin", b"small"), ("two.bin", b"two whole parts")):
        item = await uploads.create_async(name, "/", len(content))
        await uploads.append(item["id"], 0, content)
        await (await uploads.complete(item["id"])).task
    folder = await asyncio.to_thread(manager.store.create_folder, "/", "Old")
    path = "/" + folder["id"]
    await asyncio.to_thread(manager.store.add_file, path, "gone.bin", 900, 1)
    await asyncio.to_thread(manager.store.set_trashed, path, True)
    [deletion] = await manager.start_deletions([path])
    assert deletion.task is not None
    await deletion.task
    await manager.registry.create_group(
        "queued", [("child", 1, {"kind": "upload", "archive_parent_id": "parent"})]
    )
    await manager.registry.prune(now=time.time() + 7200)
    backend.record("after the finished jobs moved to history")
    backend.telegram = None
    await process.close()

    archived = 0
    for moment in [unfinished, *backend.moments]:
        for row in moment.rows.get("jobs", []):
            if row.get("archived"):
                archived += 1
                assert isinstance(row["summary"], dict)
                assert {"_id", "archived", "created_at", "status"} <= row.keys()
                continue
            if "data" not in row:
                continue  # Totals of the archive.
            assert set(row["data"]) == JOB_FIELDS
            assert row["data"]["id"] == row["_id"]
            assert row["data"]["status"] in {str(status) for status in TransferStatus}
            assert type(row["data"]["current"]) is type(row["data"]["total"]) is int
            assert row["data"]["lifecycle"]["lifecycle_type"] in JOB_TYPES
        for row in moment.rows.get("receipts", []):
            assert row["data"].keys() == RECEIPT_FIELDS
            assert row["data"]["state"] in {
                "receiving",
                "finished",
                "cancelled",
                "failed",
            }
    assert archived


async def test_restored_backup_still_opens_a_file_deleted_after_it(
    tmp_path, monkeypatch
):
    backend, telegram = RecordingBackend(), StoppingTelegram()
    process = Process(
        monkeypatch,
        tmp_path / "drive",
        backend,
        telegram,
        store=new_store(backend=backend),
    )
    await process.start()
    backend.telegram, backend.staging = telegram, process.staging
    item = await process.uploads.create_async("kept.bin", "/", 5)
    await process.uploads.append(item["id"], 0, b"bytes")
    await (await process.uploads.complete(item["id"])).task
    store = process.manager.store
    [identity] = store.list_directory("/")
    before_trash = backend.moment()
    store.set_trashed("/" + identity, True)
    in_trash = backend.moment()
    [deletion] = await process.manager.start_deletions(["/" + identity])
    assert deletion.task is not None
    await deletion.task
    assert deletion.status is TransferStatus.COMPLETED
    assert store.list_trash() == {}
    channel = dict(telegram.messages)
    backend.telegram = None
    await process.close()

    for name, backup in (("listed", before_trash), ("trashed", in_trash)):
        # A restore brings the rows back. The channel is as it is now.
        backup.messages = channel
        process = await restart_from(
            monkeypatch, tmp_path / name, backup, telegram=StoppingTelegram()
        )
        try:
            await finish(process)
            store = process.manager.store
            listed = store.list_directory("/") if name == "listed" else {}
            assert list(listed or store.list_trash()) == [identity]
            [file] = [
                row for row in process.backend.db.nodes.rows if row["kind"] == "file"
            ]
            telegram = cast(StoppingTelegram, process.telegram)
            assert telegram.content(file) == b"bytes"
            assert store.pending_deletions() == []
            assert process.telegram.deleted == []
        finally:
            await process.close()

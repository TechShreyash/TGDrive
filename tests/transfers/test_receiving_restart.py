"""Stop TGDrive while a browser is still sending a file, and continue the upload.

A killed process leaves every written byte. A power loss leaves only the bytes that
the disk confirmed, and anything may follow them. Each upload must end with exactly
the bytes of its file, or report that it has to start again.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import os
from dataclasses import replace
from pathlib import Path

import pytest
from pymongo.errors import ConnectionFailure

import tgdrive.transfers.uploads as module
from tests.support.mongo_fixtures import new_store
from tests.transfers.test_restart_points import (
    Moment,
    Process,
    RecordingBackend,
    StoppingTelegram,
    assert_exact,
    restart_from,
)
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.uploads import UploadError

CHUNK = 4
CONTENT = bytes(range(1, 40))  # Nine full chunks and a short one.
SIZE = len(CONTENT)


class Computer:
    """TGDrive over a database and a disk that can both be copied at any moment."""

    def __init__(self, monkeypatch, root):
        self.monkeypatch, self.root = monkeypatch, root
        self.backend, self.telegram = RecordingBackend(), StoppingTelegram()
        # Bytes of each staged file that the disk has confirmed.
        self.synced: dict[str, bytes] = {}
        self.points: list[tuple[Moment, dict[str, bytes]]] = []
        self.sync_error: OSError | None = None
        self.sync, self.runs = os.fsync, 0
        self.process: Process

    def record(self, label):
        if self.backend.telegram is None:
            return  # The test is over.
        self.points.append((self.backend.moment(label), dict(self.synced)))

    def fsync(self, descriptor):
        path = Path(os.readlink(f"/proc/self/fd/{descriptor}"))
        if path.suffix != ".part":
            return self.sync(descriptor)
        if self.sync_error is not None:
            raise self.sync_error
        self.record("before sync")
        self.synced[path.name] = path.read_bytes()
        self.record("after sync")

    async def start(self):
        self.process = Process(
            self.monkeypatch,
            self.root / "first",
            self.backend,
            self.telegram,
            store=new_store(backend=self.backend),
        )
        await self.process.start()
        self.backend.telegram = self.telegram
        self.backend.staging = self.process.staging
        self.monkeypatch.setattr(self.backend, "record", self.record)
        return self.process

    def killed(self) -> Moment:
        return self.backend.moment("killed")

    async def restart(self, moment: Moment) -> Process:
        self.runs += 1
        return await restart_from(
            self.monkeypatch,
            self.root / f"run-{self.runs}",
            moment,
            telegram=StoppingTelegram(),
        )


@pytest.fixture
async def computer(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "CHUNK_SIZE", CHUNK)
    monkeypatch.setattr(module, "_SMALL_UPLOAD_BYTES", 2 * CHUNK)
    monkeypatch.setattr(module, "_SYNC_BYTES", 2 * CHUNK)
    monkeypatch.setattr(module, "_SAVE_SECONDS", 0.0)
    machine = Computer(monkeypatch, tmp_path)
    monkeypatch.setattr(module.os, "fsync", machine.fsync)
    process = await machine.start()
    yield machine
    machine.backend.telegram = None
    await process.close()


async def send(uploads, upload_id, *, until=SIZE, content=CONTENT):
    """What the browser does: read the position, compare the bytes, go on."""
    item = await uploads.inspect(upload_id)
    offset = item["offset"]
    assert [chunk["sha256"] for chunk in item["checksums"]] == [
        hashlib.sha256(content[start : start + CHUNK]).hexdigest()
        for start in range(0, offset, CHUNK)
    ]
    while offset < until:
        item = await uploads.append(upload_id, offset, content[offset : offset + CHUNK])
        offset = item["offset"]
    return offset


async def finish(process, upload_id):
    if (await process.uploads.inspect(upload_id))["state"] == "receiving":
        await send(process.uploads, upload_id)
        await process.uploads.complete(upload_id)
    job = process.manager.registry.get(upload_id)
    if job.task is not None:
        await job.task
    assert job.status is TransferStatus.COMPLETED


def saved(process, upload_id):
    row = process.backend.db.receipts.find_one({"_id": upload_id})
    assert row is not None
    return row["data"]


async def assert_ended(process, upload_id):
    """The browser hears that this upload is over and sends the file again."""
    await process.manager.reclaim_interrupted_upload_staging()
    for request in (process.uploads.inspect, process.uploads.complete):
        with pytest.raises(UploadError, match="Start a new upload") as ended:
            await request(upload_id)
        assert (ended.value.status, ended.value.code) == (410, "UPLOAD_INTERRUPTED")
    job = process.manager.registry.get(upload_id)
    assert job.status is TransferStatus.ERROR and job.requires_new_upload
    assert process.uploads.reservations() == []
    assert not os.path.lexists(process.staging / (upload_id + ".part"))
    again = await process.uploads.create_async("two.bin", "/", SIZE)
    await finish(process, again["id"])
    assert_exact(process, {"two.bin": CONTENT})


LOSSES = {
    "killed": lambda written, synced: written,
    "power": lambda written, synced: synced,
    "power, zeros": lambda written, synced: synced.ljust(len(written), b"\0"),
}


@pytest.mark.parametrize("loss", LOSSES)
async def test_upload_continues_wherever_tgdrive_stopped(computer, loss):
    process = computer.process
    item = await process.uploads.create_async("one.bin", "/", SIZE)
    for offset in range(0, SIZE, CHUNK):
        await process.uploads.append(
            item["id"], offset, CONTENT[offset : offset + CHUNK]
        )
        computer.record("chunk")
    job = await process.uploads.complete(item["id"])
    await job.task

    positions = set()
    for moment, synced in computer.points:
        staged = {
            name: LOSSES[loss](written, synced.get(name, b""))
            for name, written in moment.staged.items()
        }
        [row] = moment.rows["receipts"]
        following = await computer.restart(replace(moment, staged=staged))
        try:
            uploads = following.uploads
            position = await uploads.inspect(item["id"])
            if position["state"] == "receiving":
                offset = position["offset"]
                positions.add(offset)
                # It never claims more than the disk had confirmed.
                assert offset == row["data"]["offset"]
                assert offset <= len(synced.get(item["id"] + ".part", b""))
                assert uploads.path(item["id"]).read_bytes() == CONTENT[:offset]
                # The browser may know a later position, or repeat an earlier one.
                for wrong in {0, offset + CHUNK} - {offset}:
                    with pytest.raises(UploadError) as conflict:
                        await uploads.append(item["id"], wrong, b"else")
                    assert conflict.value.code == "UPLOAD_OFFSET_CHANGED"
            await finish(following, item["id"])
            assert_exact(following, {"one.bin": CONTENT})
            assert list(following.staging.glob("*.part")) == []
            assert uploads.reservations() == []
        finally:
            await following.close()
    assert positions == set(range(0, SIZE, CHUNK))


async def test_planned_stop_keeps_every_received_byte(computer, monkeypatch):
    monkeypatch.setattr(module, "_SAVE_SECONDS", 3600.0)
    uploads = computer.process.uploads
    contents, positions = {}, {}
    for index, until in enumerate((0, 1, 2, 9)):
        contents[f"{index}.bin"] = CONTENT
        item = await uploads.create_async(f"{index}.bin", "/", SIZE)
        positions[item["id"]] = await send(uploads, item["id"], until=until * CHUNK)
        assert saved(computer.process, item["id"])["offset"] == 0
    # Small uploads are kept as well: their bytes can be slow to send again.
    contents["small.bin"] = small = CONTENT[: CHUNK + 1]
    item = await uploads.create_async("small.bin", "/", len(small))
    positions[item["id"]] = await send(uploads, item["id"], until=CHUNK, content=small)

    writes = computer.backend.commits
    await computer.process.manager.close()
    assert computer.backend.commits == writes + 4  # Nothing arrived for the first.
    moment = computer.killed()
    for _ in range(2):  # Another restart changes nothing.
        following = await computer.restart(moment)
        for upload_id, offset in positions.items():
            assert (await following.uploads.inspect(upload_id))["offset"] == offset
        await following.close()
        assert following.backend.db.receipts.rows == moment.rows["receipts"]
    following = await computer.restart(moment)
    try:
        for upload_id, name in zip(positions, contents, strict=True):
            await send(
                following.uploads,
                upload_id,
                until=len(contents[name]),
                content=contents[name],
            )
            await (await following.uploads.complete(upload_id)).task
        assert_exact(following, contents)
    finally:
        await following.close()


async def test_upload_survives_a_crash_after_every_chunk(computer):
    item = await computer.process.uploads.create_async("one.bin", "/", SIZE)
    moment, offsets = computer.killed(), []
    for _ in range(SIZE // CHUNK - 1):
        process = await computer.restart(moment)
        start = (await process.uploads.inspect(item["id"]))["offset"]
        offsets.append(await send(process.uploads, item["id"], until=start + CHUNK))
        moment = replace(
            computer.killed(),
            rows={
                name: list(collection.rows)
                for name, collection in process.backend.db.collections.items()
            },
            staged={p.name: p.read_bytes() for p in process.staging.glob("*.part")},
        )
        await process.close()
    assert offsets == list(range(CHUNK, SIZE - CHUNK, CHUNK))
    process = await computer.restart(moment)
    try:
        await finish(process, item["id"])
        assert_exact(process, {"one.bin": CONTENT})
    finally:
        await process.close()


async def stopped_halfway(computer, **options):
    uploads = computer.process.uploads
    item = await uploads.create_async("one.bin", "/", SIZE, **options)
    await send(uploads, item["id"], until=4 * CHUNK)
    assert saved(computer.process, item["id"])["offset"] == 4 * CHUNK
    return item, item["id"] + ".part"


async def test_longer_staged_file_is_cut_to_the_saved_position(computer):
    item, name = await stopped_halfway(computer)
    kept = CONTENT[: 4 * CHUNK]
    moment = replace(computer.killed(), staged={name: kept + b"unconfirmed"})
    process = await computer.restart(moment)
    try:
        assert (process.staging / name).read_bytes() == kept
        await finish(process, item["id"])
        assert_exact(process, {"one.bin": CONTENT})
    finally:
        await process.close()


@pytest.mark.parametrize("damage", ["shorter", "missing", "other bytes", "expired"])
async def test_upload_starts_again_when_its_bytes_are_gone(
    computer, monkeypatch, damage
):
    item, name = await stopped_halfway(computer, request_key="a" * 64)
    kept = CONTENT[: 4 * CHUNK]
    staged = {
        "shorter": {name: kept[:-1]},
        "missing": {},
        "other bytes": {name: b"?" + kept[1:]},
        "expired": {name: kept},
    }[damage]
    moment = replace(computer.killed(), staged=staged)
    if damage == "expired":
        for row in moment.rows["receipts"]:
            row["data"]["expires_at"] = 1.0
    process = await computer.restart(moment)
    try:
        if damage == "other bytes":
            # No byte is added to a file that is not the one received before.
            with pytest.raises(UploadError) as ended:
                await process.uploads.append(item["id"], 4 * CHUNK, b"more")
            assert ended.value.code == "UPLOAD_INTERRUPTED"
            # Its space is free at once, because the browser sends the file again.
            assert process.uploads.reservations() == []
            assert not (process.staging / name).exists()
        # The same creation request must not return the ended receipt.
        fresh = await process.uploads.create_async(
            "one.bin", "/", SIZE, request_key="a" * 64
        )
        assert fresh["id"] != item["id"] and fresh["offset"] == 0
        await process.uploads.cancel(fresh["id"])
        await assert_ended(process, item["id"])
    finally:
        await process.close()


async def test_link_in_place_of_a_staged_file_is_never_followed(computer, tmp_path):
    item, name = await stopped_halfway(computer)
    process = await computer.restart(computer.killed())
    outside = tmp_path / "outside.bin"
    outside.write_bytes(CONTENT)
    (process.staging / name).unlink()
    (process.staging / name).symlink_to(outside)
    try:
        uploads = module.ResumableUploads(process.uploads.settings, process.manager)
        with pytest.raises(UploadError) as ended:
            await uploads.inspect(item["id"])
        assert ended.value.code == "UPLOAD_INTERRUPTED"
        assert outside.read_bytes() == CONTENT
    finally:
        await process.close()


async def test_continued_upload_keeps_its_space_and_its_request_id(computer):
    item, _ = await stopped_halfway(computer, request_key="a" * 64)
    process = await computer.restart(computer.killed())
    try:
        uploads = process.uploads
        # Its space is counted before any request can take it.
        assert uploads.reservations() == [
            {
                "id": item["id"],
                "state": "receiving",
                "total_size": SIZE,
                "offset": 4 * CHUNK,
            }
        ]
        uploads.settings.staging_budget_bytes = 2 * SIZE - 1
        with pytest.raises(UploadError, match="reserved by other transfers"):
            await uploads.create_async("two.bin", "/", SIZE)
        again = await uploads.create_async("one.bin", "/", SIZE, request_key="a" * 64)
        assert (again["id"], again["offset"]) == (item["id"], 4 * CHUNK)
        assert (await uploads.cancel(item["id"]))["state"] == "cancelled"
        assert uploads.reservations() == []
        assert list(process.staging.glob("*.part")) == []
    finally:
        await process.close()


async def test_kept_bytes_are_read_once_however_often_the_browser_asks(
    computer, monkeypatch
):
    item, _ = await stopped_halfway(computer)
    process = await computer.restart(computer.killed())
    checks = []
    check = process.uploads._check_chunks

    def counted(*args):
        checks.append(1)
        return check(*args)

    monkeypatch.setattr(process.uploads, "_check_chunks", counted)
    try:
        waiting = [
            asyncio.create_task(process.uploads.inspect(item["id"])) for _ in range(5)
        ]
        await asyncio.sleep(0)
        waiting[0].cancel()  # This browser stopped waiting; the check goes on.
        with pytest.raises(asyncio.CancelledError):
            await waiting[0]
        rows = await asyncio.gather(*waiting[1:])
        assert [row["offset"] for row in rows] == [4 * CHUNK] * 4
        assert len(checks) == 1
    finally:
        await process.close()


@pytest.mark.parametrize(("number", "status"), [(errno.EIO, None), (errno.ENOSPC, 507)])
async def test_bytes_that_the_disk_refused_are_sent_again(
    computer, monkeypatch, number, status
):
    monkeypatch.setattr(module, "_SAVE_SECONDS", 3600.0)
    uploads = computer.process.uploads
    item = await uploads.create_async("one.bin", "/", SIZE)
    await send(uploads, item["id"], until=3 * CHUNK)  # Two chunks are confirmed.
    computer.sync_error = OSError(number, "Synthetic disk failure")
    with pytest.raises(OSError if status is None else UploadError) as failure:
        await uploads.append(item["id"], 3 * CHUNK, CONTENT[3 * CHUNK : 4 * CHUNK])
    assert getattr(failure.value, "status", None) == status
    computer.sync_error = None
    # The third chunk may be lost too, although its write reported no error.
    assert (await uploads.inspect(item["id"]))["offset"] == 2 * CHUNK
    await finish(computer.process, item["id"])
    assert_exact(computer.process, {"one.bin": CONTENT})


async def test_planned_stop_without_a_database_does_not_wait_for_each_upload(
    computer, monkeypatch, caplog
):
    monkeypatch.setattr(module, "_SAVE_SECONDS", 3600.0)
    uploads, backend = computer.process.uploads, computer.backend
    items = [
        await uploads.create_async(f"{index}.bin", "/", SIZE) for index in range(3)
    ]
    for item in items:
        await send(uploads, item["id"], until=CHUNK)
    attempts, write = [], backend.write

    def refuse(*args, **kwargs):
        attempts.append(1)
        raise ConnectionFailure("synthetic outage")

    monkeypatch.setattr(backend, "write", refuse)
    await computer.process.manager.close()
    assert len(attempts) == 1
    assert "earlier position" in caplog.text
    monkeypatch.setattr(backend, "write", write)


async def test_planned_stop_does_not_wait_for_a_receipt_in_use(computer, monkeypatch):
    monkeypatch.setattr(module, "_SAVE_SECONDS", 3600.0)
    monkeypatch.setattr(module, "_STOP_SECONDS", 0.05)
    uploads = computer.process.uploads
    busy = await uploads.create_async("busy.bin", "/", SIZE)
    idle = await uploads.create_async("idle.bin", "/", SIZE)
    for item in (busy, idle):
        await send(uploads, item["id"], until=3 * CHUNK)
    async with uploads.locks.setdefault(busy["id"], asyncio.Lock()):
        await uploads.save_progress()
    assert saved(computer.process, busy["id"])["offset"] == 0
    assert saved(computer.process, idle["id"])["offset"] == 3 * CHUNK

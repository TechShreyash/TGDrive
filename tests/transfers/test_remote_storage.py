"""Storage claims of URL imports: unknown sizes, kept bytes and shared space."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from tests.transfers.test_remote import (
    PUBLIC_DNS,
    FakeResolver,
    FakeResponse,
    FakeSession,
)
from tests.transfers.test_transfers import make_manager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.staging import staging_usage
from tgdrive.transfers.tasks import TransferStatus

ETAG = {"ETag": '"version-1"'}


async def finish(records):
    tasks = [record.task for record in records if record.task is not None]
    await asyncio.wait_for(asyncio.gather(*tasks), 15)


@asynccontextmanager
async def importing(tmp_path, monkeypatch, responses, *, budget=100, **options):
    monkeypatch.setattr("tgdrive.transfers.remote_scheduler.WARM_STAGING_WINDOW", 8)
    monkeypatch.setattr("tgdrive.transfers.remote_pipeline.STAGING_STEP", 32)
    manager, store, _, pool = await make_manager(tmp_path, max_size=100)
    manager.settings.staging_budget_bytes = budget
    manager.settings.min_free_bytes = 0
    manager.remote = RemoteClient(
        max_bytes=100,
        chunk_size=4,
        session=FakeSession(responses),
        resolver=FakeResolver(PUBLIC_DNS),
        **options,
    )
    records = []

    async def start(name="a"):
        record = await manager.start_remote(
            url=f"https://files.example/{name}", destination="/", filename=name
        )
        records.append(record)
        return record

    try:
        yield manager, start
    finally:
        for record in records:
            record.cancel_event.set()
        await finish(records)
        await manager.close()
        await pool.stop()
        store.close()


def record_claims(manager, monkeypatch):
    claims = []
    report = manager.remote._report_progress

    async def observe(callback, current, total):
        await report(callback, current, total)
        claims.append((current, staging_usage(manager)[0]))

    monkeypatch.setattr(manager.remote, "_report_progress", observe)
    return claims


def record_upload_claim(manager, monkeypatch):
    claims = []
    upload = manager._upload_path

    async def observe(record, *args, **kwargs):
        claims.append(staging_usage(manager))
        return await upload(record, *args, **kwargs)

    monkeypatch.setattr(manager, "_upload_path", observe)
    return claims


async def test_source_without_a_size_claims_storage_in_steps(tmp_path, monkeypatch):
    response = FakeResponse(200, chunks=[b"x" * 40])
    async with importing(tmp_path, monkeypatch, [response]) as (manager, start):
        claims = record_claims(manager, monkeypatch)
        at_upload = record_upload_claim(manager, monkeypatch)
        record = await start()
        await finish([record])
        assert record.status is TransferStatus.COMPLETED, record.error
        assert claims[0] == (0, 32) and claims[-1] == (40, 64)
        assert all(claim - written < 36 for written, claim in claims)
        # The upload holds the real size, not the last step.
        assert at_upload == [(40, 0)]


async def test_source_without_a_size_runs_at_full_speed_beside_another_claim(
    tmp_path, monkeypatch
):
    response = FakeResponse(200, chunks=[b"x" * 20])
    async with importing(tmp_path, monkeypatch, [response]) as (manager, start):
        # A full step no longer fits, but a small one does.
        manager._pending_staging["other"] = 76
        claims = record_claims(manager, monkeypatch)
        record = await start()
        await finish([record])
        assert record.status is TransferStatus.COMPLETED, record.error
        assert record.context["download_mode"] == "full"
        assert max(claim for _, claim in claims) == 76 + 24


async def test_growing_downloads_do_not_wait_for_each_other_forever(
    tmp_path, monkeypatch
):
    monkeypatch.setattr("tgdrive.transfers.remote_pipeline.STUCK_SECONDS", 0)
    responses = [FakeResponse(200, chunks=[b"x" * 60]) for _ in range(2)]
    async with importing(tmp_path, monkeypatch, responses, budget=64) as (_, start):
        records = [await start(name) for name in ("a", "b")]
        await finish(records)
        states = sorted(row.status for row in records)
        assert states == [TransferStatus.COMPLETED, TransferStatus.ERROR]
        failed = next(row for row in records if row.status is TransferStatus.ERROR)
        assert "Temporary storage stayed full" in (failed.error or "")


@pytest.mark.parametrize("strong", [True, False])
async def test_retry_keeps_the_claim_only_with_the_received_bytes(
    tmp_path, monkeypatch, strong
):
    headers = {"Content-Length": "40", **(ETAG if strong else {})}
    full = FakeResponse(200, headers=headers, chunks=[b"x" * 40])
    rest = FakeResponse(
        206,
        headers={"Content-Range": "bytes 12-39/40", **ETAG},
        chunks=[b"x" * 28],
    )
    first = FakeResponse(200, headers=headers, chunks=[b"x" * 12])
    async with importing(tmp_path, monkeypatch, [first, rest if strong else full]) as (
        manager,
        start,
    ):
        waits = []

        async def waiting(_delay, _cancel_event):
            row = record.as_dict()
            waits.append((staging_usage(manager), row["current"], row["total"]))
            assert row["phase"] == "source_retry_wait"

        monkeypatch.setattr(manager.remote, "_wait_for_retry", waiting)
        record = await start()
        await finish([record])
        assert record.status is TransferStatus.COMPLETED, record.error
        assert waits == [((40, 28), 12, 40) if strong else ((0, 0), 0, 0)]


async def test_file_name_survives_a_continued_download(tmp_path, monkeypatch):
    first = FakeResponse(
        200,
        headers={
            "Content-Length": "8",
            "Content-Disposition": 'attachment; filename="report.pdf"',
            **ETAG,
        },
        chunks=[b"1234"],
    )
    rest = FakeResponse(
        206, headers={"Content-Range": "bytes 4-7/8", **ETAG}, chunks=[b"5678"]
    )
    client = RemoteClient(
        session=FakeSession([first, rest]), resolver=FakeResolver(PUBLIC_DNS)
    )
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    result = await client.download("https://files.example/a", tmp_path)
    assert (result.filename, result.path.read_bytes()) == ("report.pdf", b"12345678")

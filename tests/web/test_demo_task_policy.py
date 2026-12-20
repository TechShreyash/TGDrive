"""Restricted demo jobs retain their write policy when recovered or resumed."""

from __future__ import annotations

import asyncio

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.storage.demo_files import restricted_writes, write_policy
from tgdrive.transfers.tasks import TransferRegistry


@pytest.mark.parametrize("enabled", [False, True])
async def test_durable_demo_job_restores_policy_using_current_deployment(enabled):
    backend = FakeMongoBackend()
    registry = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, demo_mode=True
    )
    try:
        with write_policy(True):
            record = await registry.create("queued")
        identity = record.id
        saved = backend.db.jobs.find_one({"_id": identity})["data"]
        assert saved["lifecycle"]["demo_read_only"] is True
        assert "context" not in saved
    finally:
        registry.close()

    recovered = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, demo_mode=enabled
    )
    observed = []

    async def work(_record):
        observed.append(restricted_writes.get())
        observed.append(await asyncio.to_thread(restricted_writes.get))

    try:
        assert restricted_writes.get() is False
        await recovered.spawn(identity, work)
        assert observed == [enabled, enabled]
        assert restricted_writes.get() is False
    finally:
        recovered.close()


async def test_trusted_job_does_not_inherit_an_unrelated_visitor_policy():
    registry = TransferRegistry(demo_mode=True)
    record = await registry.create("queued")
    observed = []

    async def work(_record):
        observed.append(restricted_writes.get())

    with write_policy(True):
        await registry.spawn(record.id, work)
        assert restricted_writes.get() is True
    assert observed == [False]
    assert "demo_read_only" not in record.context


async def test_disabled_demo_mode_does_not_mark_new_jobs():
    registry = TransferRegistry(demo_mode=False)
    with write_policy(True):
        record = await registry.create("queued")
    assert "demo_read_only" not in record.context


async def test_rejected_retry_does_not_mutate_or_persist_demo_read_only(
    tmp_path, monkeypatch
):
    from typing import Any, cast

    import httpx2 as httpx

    from tests.support.app_fixtures import FakeRuntime, make_settings
    from tests.support.mongo_fixtures import new_store, register_test_backend
    from tests.transfers.test_transfers import FakeRemote
    from tgdrive.transfers.manager import TransferManager
    from tgdrive.transfers.tasks import TransferStatus
    from tgdrive.web.app import create_app

    settings = make_settings(tmp_path)
    settings.demo_mode = True
    store = new_store()
    runtime = FakeRuntime(store)
    backend = register_test_backend(monkeypatch, settings, runtime.mongo)
    registry = TransferRegistry(
        mongo=backend.db.jobs, mongo_backend=backend, demo_mode=True
    )
    cast(Any, runtime).transfers = TransferManager(
        settings=settings,
        pool=cast(Any, runtime.pool),
        store=store,
        remote=cast(Any, FakeRemote()),
        registry=registry,
    )
    record = await registry.create(
        "interrupted",
        context={
            "kind": "upload",
            "name": "stopped.bin",
            "destination": "/",
            "interrupted_upload_recovery": "start_again",
            "demo_read_only": True,
        },
    )
    await registry.update(record.id, status=TransferStatus.ERROR)
    app = create_app(settings, runtime=runtime)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://testserver"
            ) as client,
        ):
            login = await client.post(
                "/api/checkPassword", json={"pass": "correct horse battery staple"}
            )
            assert login.status_code == 200
            response = await client.post(f"/api/v1/jobs/{record.id}/retry")
            assert response.status_code == 409
            assert record.context.get("demo_read_only") is True
            row = backend.db.jobs.find_one({"_id": record.id})
            assert row is not None
            saved = row["data"]["lifecycle"]
            assert saved.get("demo_read_only") is True
    finally:
        await registry.shutdown()
        registry.close()
        store.close()

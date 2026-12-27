"""Upload requests that a browser may repeat, replace or cancel together."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tests.web.test_jobs_api import on_loop
from tgdrive.storage.demo_files import DemoFilesReadOnly
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.web import api_v1_transfers


def test_a_repeated_creation_answers_with_the_same_receipt(app_client):
    client, _store, _runtime, _ = app_client
    login(client)
    payload = {
        "name": "one.bin",
        "parent_id": "/",
        "total_size": 3,
        "client_request_id": "device-upload-0001",
    }
    first = client.post("/api/v1/uploads", json=payload)
    assert first.status_code == 201
    assert "request" not in first.json()
    assert client.post("/api/v1/uploads", json=payload).json() == first.json()

    conflict = client.post("/api/v1/uploads", json=payload | {"total_size": 4})
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "UPLOAD_REQUEST_CONFLICT"
    invalid = client.post("/api/v1/uploads", json=payload | {"client_request_id": "x"})
    assert invalid.status_code == 422

    # The same ID from another sign-in is another request.
    client.cookies.clear()
    login(client)
    other = client.post("/api/v1/uploads", json=payload)
    assert other.status_code == 201
    assert other.json()["id"] != first.json()["id"]
    unnamed = {k: v for k, v in payload.items() if k != "client_request_id"}
    ids = {client.post("/api/v1/uploads", json=unnamed).json()["id"] for _ in range(2)}
    assert len(ids) == 2


def test_many_transfers_are_cancelled_in_one_request(app_client):
    client, _store, runtime, _ = app_client
    registry = runtime.transfers.registry
    assert client.post("/api/v1/jobs/cancel", json={"ids": ["a"]}).status_code == 401
    login(client)

    async def create_jobs():
        running = await registry.create("queued", context={"kind": "upload"})
        finished = await registry.create("queued", context={"kind": "upload"})
        await registry.update(finished.id, status=TransferStatus.COMPLETED)
        deletion = await registry.create(
            "deleting", context={"kind": "delete", "deletion_id": "one"}
        )
        return running.id, finished.id, deletion.id

    running, finished, deletion = on_loop(client, create_jobs)
    receipt = client.post(
        "/api/v1/uploads", json={"name": "one.bin", "parent_id": "/", "total_size": 3}
    ).json()["id"]
    ids = [running, finished, deletion, receipt, "unknown", running]
    reply = client.post("/api/v1/jobs/cancel", json={"ids": ids})
    assert reply.status_code == 200
    results = {row["id"]: row for row in reply.json()["results"]}
    assert len(reply.json()["results"]) == len(results) == 5
    assert results[running]["job"]["status"] == "cancelled"
    assert results[finished]["job"]["status"] == "completed"
    assert results[receipt] == {"id": receipt, "status": 200, "job": None}
    assert results["unknown"]["status"] == 404
    refused = results[deletion]
    assert (refused["status"], refused["code"]) == (409, "CANCELLATION_REFUSED")
    assert "cannot be cancelled" in refused["error"]
    assert registry.get(running).cancel_event.is_set()
    assert runtime.transfers.uploads.get_unchecked(receipt)["state"] == "cancelled"

    for ids in ([], ["a"] * 1001, ["../escape"]):
        assert client.post("/api/v1/jobs/cancel", json={"ids": ids}).status_code == 422


def test_an_outage_ends_a_group_cancellation_early(app_client, monkeypatch):
    client, _store, runtime, _ = app_client
    registry = runtime.transfers.registry
    login(client)

    async def create_jobs():
        return [(await registry.create("queued")).id for _ in range(20)]

    ids = on_loop(client, create_jobs)
    cancel = AsyncMock(side_effect=DatabaseUnavailable("Synthetic outage"))
    monkeypatch.setattr(runtime.transfers, "cancel_job", cancel)
    results = client.post("/api/v1/jobs/cancel", json={"ids": ids}).json()["results"]
    assert {row["code"] for row in results} == {"DATABASE_UNAVAILABLE"}
    assert len(results) == 20
    assert cancel.await_count <= 8


def test_a_busy_upload_does_not_hold_up_a_group_cancellation(app_client, monkeypatch):
    client, _store, runtime, _ = app_client
    login(client)
    monkeypatch.setattr(api_v1_transfers, "_CANCELLATION_SECONDS", 0.05)
    payload = {"name": "one.bin", "parent_id": "/", "total_size": 3}
    busy, idle = (
        client.post("/api/v1/uploads", json=payload).json()["id"] for _ in range(2)
    )
    uploads = runtime.transfers.uploads
    lock = asyncio.Lock()
    uploads.locks[busy] = lock
    on_loop(client, lock.acquire)
    results = client.post("/api/v1/jobs/cancel", json={"ids": [busy, idle]}).json()
    assert [row["status"] for row in results["results"]] == [503, 200]
    assert results["results"][0]["code"] == "CANCELLATION_PENDING"
    assert uploads.get_unchecked(busy)["state"] == "receiving"


def test_demo_visitors_cannot_cancel_protected_transfers_in_a_group(
    app_client, monkeypatch
):
    client, _store, _runtime, _ = app_client
    login(client)
    payload = {"name": "one.bin", "parent_id": "/", "total_size": 3}
    receipt = client.post("/api/v1/uploads", json=payload).json()["id"]

    async def refuse(*_args):
        raise DemoFilesReadOnly

    monkeypatch.setattr(api_v1_transfers, "check_writable", refuse)
    [result] = client.post("/api/v1/jobs/cancel", json={"ids": [receipt]}).json()[
        "results"
    ]
    assert (result["status"], result["code"]) == (403, "DEMO_FILES_READ_ONLY")

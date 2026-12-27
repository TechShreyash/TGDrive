"""The live job list: batched folder lookups, changes only, and clear limits."""

from __future__ import annotations

import asyncio

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tgdrive.transfers.tasks import TransferStatus


def on_loop(client, work):
    assert client.portal is not None
    return client.portal.call(work)


def finished_job(client, runtime, **context):
    async def create():
        record = await runtime.transfers.registry.create("queued", context=context)
        await runtime.transfers.registry.update(
            record.id, status=TransferStatus.COMPLETED
        )
        return record

    return on_loop(client, create)


def test_folders_of_listed_jobs_are_read_together_away_from_the_loop(
    app_client, monkeypatch
):
    client, store, runtime, _ = app_client
    folder = store.create_folder("/", "Extracted")
    path = "/" + folder["id"]
    login(client)
    for name in ("one", "two", "three"):
        finished_job(client, runtime, kind="extract", name=name, destination=path)
    finished_job(client, runtime, kind="upload", name="four", destination="/")
    reads = []
    locations = store.transfer_locations

    def read(jobs):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            reads.append(len(jobs))
        else:
            raise AssertionError("The catalog was read on the event loop")
        return locations(jobs)

    monkeypatch.setattr(store, "transfer_locations", read)
    rows = client.get("/api/v1/jobs").json()["jobs"]
    assert reads == [3]
    assert {row["name"]: "location" in row for row in rows} == {
        "one": True,
        "two": True,
        "three": True,
        "four": False,
    }
    assert rows[1]["location"]["folder_label"] == "My Files / Extracted"
    one = client.get(f"/api/v1/jobs/{rows[1]['id']}").json()
    assert one["location"] == rows[1]["location"]
    assert reads == [3, 1]


def test_client_can_ask_only_for_jobs_that_changed(app_client):
    client, store, runtime, _ = app_client
    registry = runtime.transfers.registry
    login(client)
    folder = store.create_folder("/", "Before")
    path = "/" + folder["id"]
    old = finished_job(client, runtime, kind="upload", name="old.bin")
    zipped = finished_job(
        client, runtime, kind="extract", name="photos", destination=path
    )

    async def start():
        return await registry.create("queued", context={"kind": "upload"})

    active = on_loop(client, start)
    first = client.get("/api/v1/jobs").json()
    assert first["complete"] is True
    assert {row["id"] for row in first["jobs"]} == {old.id, zipped.id, active.id}

    def poll(revision):
        answer = client.get("/api/v1/jobs", params={"since": revision}).json()
        return answer, {row["id"] for row in answer["jobs"]}

    second, changed = poll(first["revision"])
    # Unfinished jobs are always listed: their speed and queue place keep moving.
    assert second["complete"] is False
    assert changed == {active.id} and second["removed"] == []

    async def finish():
        await registry.update(active.id, status=TransferStatus.COMPLETED)

    on_loop(client, finish)
    third, changed = poll(second["revision"])
    assert changed == {active.id}
    assert third["jobs"][0]["status"] == "completed"
    assert poll(third["revision"])[1] == set()

    # A renamed folder changes what the finished extraction shows.
    store.rename(path, "After")
    fourth, changed = poll(third["revision"])
    assert changed == {zipped.id}
    assert fourth["jobs"][0]["location"]["folder_label"] == "My Files / After"

    async def expire():
        await registry._archive([old])

    on_loop(client, expire)
    fifth, changed = poll(fourth["revision"])
    assert fifth["removed"] == [old.id] and changed == set()
    for unknown in ("", "nonsense", "0-0.1", f"{registry._epoch}-99999.1"):
        answer, everything = poll(unknown)
        assert answer["complete"] is True
        assert everything == {zipped.id, active.id}


def test_too_many_transfers_is_a_clear_temporary_answer(app_client):
    client, _store, runtime, _ = app_client
    registry = runtime.transfers.registry
    registry._max_entries = 1
    login(client)

    async def start():
        return await registry.create("queued", context={"kind": "upload"})

    active = on_loop(client, start)
    payload = {"name": "one.bin", "parent_id": "/", "total_size": 3}
    refused = client.post("/api/v1/uploads", json=payload)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0
    assert refused.json()["code"] == "TRANSFER_LIMIT_REACHED"
    assert "too many active transfers" in refused.json()["detail"]

    async def fail():
        await registry.update(active.id, status=TransferStatus.ERROR, error="offline")

    on_loop(client, fail)
    assert client.post("/api/v1/uploads", json=payload).status_code == 201


def test_demo_write_checks_read_the_catalog_in_a_worker(app_client, monkeypatch):
    from tgdrive.storage.demo_files import check_path, write_policy
    from tgdrive.web.transfer_api import check_writable

    _client, store, _runtime, _ = app_client
    folder = store.create_folder("/", "Mine")
    resolve, reads = store.resolve_id, []

    def read(identity):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            reads.append(identity)
        else:
            raise AssertionError("The catalog was read on the event loop")
        return resolve(identity)

    monkeypatch.setattr(store, "resolve_id", read)

    async def check():
        await check_writable(check_path, store, "/" + folder["id"])
        assert reads == []
        with write_policy(True):
            await check_writable(check_path, store, "/" + folder["id"])

    asyncio.run(check())
    assert reads == [folder["id"]]


def test_a_finished_job_is_sent_again_when_its_task_has_ended(app_client):
    client, _store, runtime, _ = app_client
    registry = runtime.transfers.registry
    login(client)
    saved, end = asyncio.Event(), asyncio.Event()

    async def work(record):
        await registry.update(record.id, status=TransferStatus.ERROR, error="failed")
        saved.set()
        await end.wait()

    async def start():
        record = await registry.create("queued", context={"kind": "upload"})
        registry.spawn(record.id, work)
        await saved.wait()
        return record

    record = on_loop(client, start)
    first = client.get("/api/v1/jobs").json()

    async def finish():
        end.set()
        await record.task

    on_loop(client, finish)
    second = client.get("/api/v1/jobs", params={"since": first["revision"]}).json()
    assert [row["id"] for row in second["jobs"]] == [record.id]
    third = client.get("/api/v1/jobs", params={"since": second["revision"]}).json()
    assert third["jobs"] == []

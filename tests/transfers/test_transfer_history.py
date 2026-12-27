from __future__ import annotations

import asyncio
import copy
import json
import time
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pymongo import DeleteOne, ReplaceOne

from tests.support.app_fixtures import FakeRuntime, login, make_settings
from tests.support.mongo_fixtures import (
    FakeMongoBackend,
    new_store,
    register_test_backend,
)
from tgdrive.storage.mongo import for_directory
from tgdrive.transfers.task_history import HistoryQuery
from tgdrive.transfers.task_history_index import HISTORY_INDEX, TaskHistoryIndex
from tgdrive.transfers.tasks import TransferNotFound, TransferRegistry, TransferStatus
from tgdrive.web.app import create_app

pytestmark = pytest.mark.usefixtures("mongo_backend")


@pytest.fixture
def mongo_backend(tmp_path, monkeypatch):
    backend = register_test_backend(monkeypatch, tmp_path)
    register_test_backend(monkeypatch, tmp_path / "data", backend)
    return backend


def registry_for(path, **kwargs):
    if path is None:
        return TransferRegistry(**kwargs)
    backend = for_directory(path.parent)
    assert backend is not None
    return TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend, **kwargs)


async def add(
    registry,
    name,
    status,
    *,
    created=1000,
    identity=None,
    kind="upload",
    folder_upload=None,
):
    record = await registry.create("uploading", total=100, transfer_id=identity)
    record.context.update(
        name=name,
        destination="/",
        kind=kind,
        local_path="/private/staged-file",
        source_url="https://private/?token=secret",
    )
    if folder_upload is not None:
        record.context["folder_upload"] = copy.deepcopy(folder_upload)
    record.created_at = created
    (
        await registry.update(
            record.id,
            status=status,
            current=100 if status is TransferStatus.COMPLETED else 20,
        )
    )
    return record


@pytest.mark.asyncio
async def test_history_survives_prune_and_reopen_without_private_context(tmp_path):
    path = tmp_path / "jobs"
    registry = registry_for(path, ttl_seconds=60)
    record = await add(registry, "kept.bin", TransferStatus.COMPLETED)
    (await registry.prune(now=time.time() + 61))
    with pytest.raises(TransferNotFound):
        registry.get(record.id)
    assert registry.list() == []
    page = await registry.history(status="completed")
    assert page["jobs"][0]["name"] == "kept.bin"
    assert page["jobs"][0]["retained"] is False
    assert "secret" not in json.dumps(page)
    assert "context" not in json.dumps(page)
    assert "staged-file" not in json.dumps(page)
    registry.close()
    reopened = registry_for(path)
    assert reopened.list() == []
    assert (await reopened.history())["jobs"][0]["id"] == record.id
    reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("name", [None, ""])
async def test_new_transfer_archives_expired_unnamed_url_job(
    tmp_path, persistent, name
):
    registry = registry_for(tmp_path / "jobs" if persistent else None, ttl_seconds=1)
    try:
        previous = await registry.create(
            "checking_source", context={"kind": "remote", "name": name}
        )
        await registry.update(previous.id, status=TransferStatus.CANCELLED)
        previous.updated_at = time.time() - 2
        await registry.persist(previous)

        current = await registry.create(
            "torrent_metadata", context={"kind": "torrent", "name": "Torrent import"}
        )

        assert registry.get(current.id) is current
        for _ in range(1000):  # The archive pass runs in the background.
            if previous not in registry.list():
                break
            await asyncio.sleep(0.001)
        with pytest.raises(TransferNotFound):
            registry.get(previous.id)
        archived = await registry.history(status="cancelled")
        assert archived["jobs"][0]["name"] == "Transfer"
        assert archived["jobs"][0]["id"] == previous.id
        assert archived["jobs"][0]["retained"] is False
    finally:
        registry.close()


@pytest.mark.asyncio
async def test_name_search_filters_before_cursor_pagination_across_archives(tmp_path):
    registry = registry_for(tmp_path / "search", ttl_seconds=1)
    for index in range(75):
        (
            await add(
                registry,
                f"other-{index}.bin",
                TransferStatus.COMPLETED,
                created=2000 + index,
            )
        )
    for index in range(3):
        (
            await add(
                registry,
                f"Résumé [.*] {index}.txt",
                TransferStatus.COMPLETED,
                created=1000 + index,
                identity=f"match-{index}",
            )
        )
    (await registry.prune(now=time.time() + 2))
    first = await registry.history(status="finished", query="RÉSUMÉ [.*]", limit=2)
    assert [row["id"] for row in first["jobs"]] == ["match-2", "match-1"]
    assert first["has_more"] is True
    second = await registry.history(
        status="finished",
        query="résumé [.*]",
        limit=2,
        before=(first["next_before"], first["next_before_id"]),
    )
    assert [row["id"] for row in second["jobs"]] == ["match-0"]
    assert not second["has_more"]
    assert (await registry.history(query="never present"))["jobs"] == []
    registry.close()


@pytest.mark.asyncio
async def test_history_cursor_filters_and_deletions_are_independent_of_live_eviction(
    tmp_path,
):
    registry = registry_for(tmp_path / "jobs", ttl_seconds=1)
    for index in range(5):
        (
            await add(
                registry,
                str(index),
                TransferStatus.COMPLETED,
                created=1000 + index,
                identity="history-" + str(index),
            )
        )
    (await add(registry, "not-a-transfer", TransferStatus.COMPLETED, kind="delete"))
    (await registry.prune(now=time.time() + 2))
    queued = await add(registry, "queued", TransferStatus.QUEUED, created=1006)
    (await add(registry, "running", TransferStatus.RUNNING, created=1007))
    (await add(registry, "failed", TransferStatus.ERROR, created=1008))
    first = await registry.history(limit=3)
    assert [job["name"] for job in first["jobs"]] == ["failed", "running", "queued"]
    assert first["has_more"] is True
    second = await registry.history(
        limit=3, before=(first["next_before"], first["next_before_id"])
    )
    assert [job["name"] for job in second["jobs"]] == ["4", "3", "2"]
    assert second["has_more"] is True
    third = await registry.history(
        limit=3, before=(second["next_before"], second["next_before_id"])
    )
    assert [job["name"] for job in third["jobs"]] == ["1", "0"]
    assert not third["has_more"]
    assert (await registry.history(status="queued"))["jobs"][0]["id"] == queued.id
    assert len((await registry.history(status="completed"))["jobs"]) == 5
    assert (await registry.history(status="running"))["jobs"][0]["name"] == "running"
    (await registry.retry((await registry.history(status="error"))["jobs"][0]["id"]))
    assert (await registry.history(status="error"))["jobs"] == []
    registry.close()


async def test_history_http_owner_boundary_and_validation(tmp_path, mongo_backend):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "catalog", backend=mongo_backend)
    runtime = FakeRuntime(store)
    record = await add(
        runtime.transfers.registry, "owner-only.bin", TransferStatus.COMPLETED
    )
    try:
        with TestClient(
            create_app(settings, runtime=runtime), base_url="https://testserver"
        ) as client:
            route = "/api/v1/transfers/history"
            assert client.get(route).status_code == 401
            login(client)
            response = client.get(route, params={"status": "completed", "limit": 1})
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.json()["jobs"][0]["id"] == record.id
            assert (
                client.get(route, params={"status": "finished"}).json()["jobs"][0]["id"]
                == record.id
            )
            assert client.get(route, params={"limit": 201}).status_code == 422
            assert client.get(route, params={"status": "unknown"}).status_code == 422
            assert client.get(route, params={"before": 1000}).status_code == 400
            assert (
                client.get(
                    route, params={"before": "nan", "before_id": "safe"}
                ).status_code
                == 422
            )
    finally:
        runtime.transfers.registry.close()
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_finished_history_pages_mix_terminal_outcomes_without_active_jobs(
    tmp_path, persistent
):
    registry = registry_for(
        tmp_path / "jobs" if persistent else None,
        ttl_seconds=1,
    )
    try:
        (await add(registry, "success", TransferStatus.COMPLETED, created=1000))
        (await add(registry, "cancelled", TransferStatus.CANCELLED, created=1001))
        (await registry.prune(now=time.time() + 2))
        (await add(registry, "failed", TransferStatus.ERROR, created=1002))
        (await add(registry, "running", TransferStatus.RUNNING, created=1003))
        (await add(registry, "queued", TransferStatus.QUEUED, created=1004))
        first = await registry.history(status="finished", limit=2)
        assert [job["name"] for job in first["jobs"]] == ["failed", "cancelled"]
        assert first["has_more"] is True
        second = await registry.history(
            status="finished",
            limit=2,
            before=(first["next_before"], first["next_before_id"]),
        )
        assert [job["name"] for job in second["jobs"]] == ["success"]
        assert not second["has_more"]
        (await registry.retry(first["jobs"][0]["id"]))
        assert [
            job["name"] for job in (await registry.history(status="finished"))["jobs"]
        ] == ["cancelled", "success"]
    finally:
        registry.close()


@pytest.mark.asyncio
async def test_history_search_reads_can_overlap_archive_writes_without_connection_races(
    tmp_path,
):
    import asyncio

    registry = registry_for(tmp_path / "concurrent", ttl_seconds=1)
    done = asyncio.Event()
    reads = 0

    async def reader():
        nonlocal reads
        while not done.is_set():
            page = await registry.history(status="finished", query="résumé", limit=200)
            assert all("Résumé" in item["name"] for item in page["jobs"])
            reads += 1

    workers = [asyncio.create_task(reader()) for _ in range(8)]
    try:
        for index in range(100):
            (
                await add(
                    registry,
                    f"Résumé {index}",
                    TransferStatus.COMPLETED,
                    created=1000 + index,
                )
            )
            (await registry.prune(now=time.time() + 2))
            await asyncio.sleep(0)
        done.set()
        await asyncio.gather(*workers)
        assert reads >= 8
        assert (
            len(
                (await registry.history(status="finished", query="RÉSUMÉ", limit=200))[
                    "jobs"
                ]
            )
            == 100
        )
    finally:
        done.set()
        await asyncio.gather(*workers)
        registry.close()


class HistoryCursor:
    def __init__(self, rows):
        self.rows = rows

    def __iter__(self):
        return iter(self.rows)

    def batch_size(self, _size):
        return self

    def close(self):
        pass

    def sort(self, fields):
        for key, direction in reversed(fields):
            self.rows.sort(key=lambda row: row.get(key), reverse=direction < 0)
        return self

    def limit(self, count):
        return HistoryCursor(self.rows[:count])


def finished_row(identity, *, folder=None, created_at=1.0):
    summary = {
        "id": identity,
        "kind": "upload",
        "name": identity,
        "status": "completed",
        "created_at": created_at,
    }
    if folder is not None:
        summary["folder_upload"] = {"id": folder, "name": folder, "created_at": 1.0}
    return {"_id": identity, "archived": True, "summary": summary}


def test_new_job_reads_history_once_and_only_an_old_row_needs_a_transaction():
    backend = FakeMongoBackend()
    index = TaskHistoryIndex(backend, backend.db.jobs)
    backend.db.runtime.insert_one(
        {"_id": HISTORY_INDEX, "generation": "g", "ready": True, "total_tasks": 0}
    )
    for identity in ("old", "kept"):
        backend.db.jobs.insert_one({"_id": identity, "data": {"id": identity}})
    index.archive([finished_row("old"), finished_row("kept")])
    backend.transaction = transaction = Mock(wraps=backend.transaction)
    index.save_new_live({"_id": "new", "data": {"id": "new"}})
    assert transaction.call_count == 0
    assert backend.db.jobs.find_one({"_id": "new"})["data"] == {"id": "new"}

    index.save_new_live({"_id": "old", "data": {"id": "old"}})
    assert transaction.call_count == 1
    assert "archived" not in backend.db.jobs.find_one({"_id": "old"})
    assert {row["task_id"] for row in backend.db.transfer_tasks.rows} == {"job:kept"}
    assert backend.db.runtime.find_one({"_id": HISTORY_INDEX})["total_tasks"] == 1


def interrupted_row(identity, folder=None):
    row = finished_row(identity, folder=folder)
    row["status"] = "error"
    row["summary"] |= {
        "status": "error",
        "phase": "interrupted",
        "kind": "upload",
        "name": "one.bin",
        "total": 3,
        "destination": "/old-parent/target",
        "error": "Start again",
        "interrupted_upload_recovery": "start_again",
    }
    return row


def test_an_archived_interrupted_upload_is_marked_when_it_is_sent_again():
    backend = FakeMongoBackend()
    index = TaskHistoryIndex(backend, backend.db.jobs)
    backend.db.runtime.insert_one(
        {"_id": HISTORY_INDEX, "generation": "g", "ready": True, "total_tasks": 0}
    )
    rows = [
        interrupted_row("single"),
        interrupted_row("member", folder="Photos"),
        finished_row("done", folder="Photos"),
    ]
    for row in rows:
        backend.db.jobs.insert_one({"_id": row["_id"], "data": {}})
    index.archive(rows)

    def job(**changes):
        return rows[0]["summary"] | {"id": "new", "status": "queued"} | changes

    def page(status):
        found = cast(Any, index.numbered([], HistoryQuery(status=status)))
        return found["total_tasks"], [row["id"] for row in found["jobs"]]

    for other in (job(name="two.bin"), job(total=4), job(destination="/other")):
        assert not index.mark_replaced("single", other)
    assert not index.mark_replaced("member", job())  # Not part of this folder.
    assert not index.mark_replaced("done", job())
    assert not index.mark_replaced("missing", job())
    assert page("error")[0] == 2

    # The folder that receives the file can have moved in the meantime.
    assert index.mark_replaced("single", job(destination="/new-parent/target"))
    summary = backend.db.jobs.find_one({"_id": "single"})["summary"]
    assert (summary["status"], summary["phase"]) == ("cancelled", "replaced")
    assert summary["replaced_by"] == "new"
    assert "interrupted_upload_recovery" not in summary
    assert page("cancelled") == (1, ["single"])

    folder = rows[1]["summary"]["folder_upload"]
    assert index.mark_replaced("member", job(folder_upload=folder))
    assert page("error") == (0, [])
    assert page("completed") == (1, ["done"])
    assert page("all")[0] == 2
    assert not index.mark_replaced("single", job())


def test_finished_history_uses_the_saved_total():
    backend = FakeMongoBackend()
    index = TaskHistoryIndex(backend, backend.db.jobs)
    backend.db.runtime.insert_one(
        {"_id": HISTORY_INDEX, "generation": "g", "ready": True, "total_tasks": 0}
    )
    index.archive(
        [finished_row(f"{i}", created_at=float(i)) for i in range(5)]
        + [finished_row(f"photo-{i}", folder="Photos") for i in range(3)]
    )
    counts = []
    count = backend.db.transfer_tasks.count_documents

    def bounded_count(query, **kwargs):
        assert set(query) == {"_id"}, "The whole archive was counted again"
        counts.append(query)
        return count(query, **kwargs)

    backend.db.transfer_tasks.count_documents = bounded_count
    for status in ("all", "finished"):
        page = cast(Any, index.numbered([], HistoryQuery(status=status, limit=2)))
        assert page["total_tasks"] == 6
    assert counts == []
    query = HistoryQuery(status="finished", limit=2, exclude_folders=("Photos", "gone"))
    assert cast(Any, index.numbered([], query))["total_tasks"] == 5
    assert len(counts) == 1


class HistoryMongo:
    """The archive operations used by task pages, without a MongoDB service."""

    def __init__(self):
        self.rows = {}

    def find(self, query, projection=None):
        rows = list(self.rows.values())
        if query.get("archived") is True:
            rows = [row for row in rows if row.get("archived") is True]
            if "$or" in query:
                folders = query["$or"][0]["summary.folder_upload.id"]["$in"]
                identities = query["$or"][1]["_id"]["$in"]
                rows = [
                    row
                    for row in rows
                    if row["_id"] in identities
                    or row["summary"].get("folder_upload", {}).get("id") in folders
                ]
        else:
            rows = [row for row in rows if row.get("archived") is not True]
        return HistoryCursor(copy.deepcopy(rows))

    def replace_one(self, query, document, **_kwargs):
        self.rows[query["_id"]] = copy.deepcopy(document)

    def bulk_write(self, requests):
        for request in requests:
            if isinstance(request, ReplaceOne):
                self.replace_one(request._filter, request._doc)
            else:
                assert isinstance(request, DeleteOne)
                self.rows.pop(request._filter["_id"], None)

    def delete_many(self, query):
        kinds = query["$or"][0]["summary.kind"]["$nin"]
        folders = query["$or"][1]["summary.folder_upload.id"]["$nin"]
        removed = [
            identity
            for identity, row in self.rows.items()
            if row.get("archived") is True
            and row["status"] in query["status"]["$in"]
            and (
                row["summary"]["kind"] not in kinds
                or row["summary"].get("folder_upload", {}).get("id") not in folders
            )
        ]
        for identity in removed:
            del self.rows[identity]
        return SimpleNamespace(deleted_count=len(removed))

    def update_many(self, query, update):
        for identity in query["_id"]["$in"]:
            self.rows[identity]["data"].setdefault("lifecycle", {})[
                "history_cleared"
            ] = update["$set"]["data.lifecycle.history_cleared"]


@pytest.fixture(params=["memory", "mongo"])
def task_registry(request, tmp_path):
    registry = TransferRegistry(
        mongo=HistoryMongo() if request.param == "mongo" else None,
        ttl_seconds=1,
    )
    try:
        yield registry
    finally:
        registry.close()


def folder_metadata(
    identity="folder-session-0001", name="Holiday photos", created=1000
):
    return {
        "id": identity,
        "name": name,
        "root_path": "/prepared-folder",
        "created_at": created,
    }


async def test_clear_history_preserves_active_folders_and_recovery(task_registry):
    registry = task_registry
    active_folder = folder_metadata()
    browser_folder = folder_metadata("browser-folder-0001")
    for status in (
        TransferStatus.COMPLETED,
        TransferStatus.ERROR,
        TransferStatus.CANCELLED,
    ):
        (await add(registry, "archived-" + status, status, kind="legacy"))
    (
        await add(
            registry,
            "active-child",
            TransferStatus.COMPLETED,
            folder_upload=active_folder,
        )
    )
    (
        await add(
            registry,
            "browser-child",
            TransferStatus.COMPLETED,
            folder_upload=browser_folder,
        )
    )
    running = await add(
        registry, "running", TransferStatus.RUNNING, folder_upload=active_folder
    )
    (await registry.prune(now=time.time() + 2))
    for status in (TransferStatus.COMPLETED, TransferStatus.CANCELLED):
        (await add(registry, "live-" + status, status))
    failed = await add(registry, "retryable", TransferStatus.ERROR)
    queued = await add(registry, "queued", TransferStatus.QUEUED)
    deletion = await add(registry, "deletion", TransferStatus.COMPLETED, kind="delete")

    assert (await registry.clear_history(exclude_folders=[browser_folder["id"]])) == 6
    assert (await registry.clear_history(exclude_folders=[browser_folder["id"]])) == 0
    names = {row["name"] for row in (await registry.history())["jobs"]}
    assert names == {"active-child", "browser-child", "running", "queued"}
    assert registry.get(failed.id).context["source_url"].endswith("token=secret")
    assert registry.get(failed.id).history_hidden
    assert not registry.get(running.id).history_hidden
    assert not registry.get(queued.id).history_hidden
    assert not registry.get(deletion.id).history_hidden
    assert (await registry.task_history(status="finished"))["total_tasks"] == 1

    (await registry.retry(failed.id))
    assert not registry.get(failed.id).history_hidden
    assert failed.id in {row["id"] for row in (await registry.history())["jobs"]}
    (await registry.prune(now=time.time() + 2))
    assert not any(
        row["name"].startswith(("archived-", "live-"))
        for row in (await registry.history())["jobs"]
    )


async def test_cleared_history_stays_cleared_after_restart_and_pruning(tmp_path):
    path = tmp_path / "clear-history"
    registry = registry_for(path, ttl_seconds=1)
    completed = await add(registry, "completed", TransferStatus.COMPLETED)
    failed = await add(registry, "failed", TransferStatus.ERROR)
    assert (await registry.clear_history()) == 2
    registry.close()
    reopened = registry_for(path, ttl_seconds=1)
    try:
        assert reopened.get(failed.id).history_hidden
        assert (await reopened.history())["jobs"] == []
        (await reopened.prune(now=time.time() + 2))
        assert (await reopened.task_history())["total_tasks"] == 0
        with pytest.raises(TransferNotFound):
            reopened.get(completed.id)
    finally:
        reopened.close()


async def test_clear_history_api_requires_login_and_keeps_live_jobs(
    tmp_path, mongo_backend
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "clear-api", backend=mongo_backend)
    runtime = FakeRuntime(store)
    finished = await add(
        runtime.transfers.registry, "finished", TransferStatus.COMPLETED
    )
    queued = await add(runtime.transfers.registry, "queued", TransferStatus.QUEUED)
    try:
        with TestClient(
            create_app(settings, runtime=runtime), base_url="https://testserver"
        ) as client:
            route = "/api/v1/transfers/history"
            assert client.request("DELETE", route, json={}).status_code == 401
            login(client)
            response = client.request("DELETE", route, json={"exclude_folders": []})
            assert response.status_code == 200
            assert response.json() == {"cleared": 1}
            assert response.headers["cache-control"] == "no-store"
            jobs = {row["id"]: row for row in client.get("/api/v1/jobs").json()["jobs"]}
            assert jobs[finished.id]["history_cleared"] is True
            assert jobs[queued.id]["history_cleared"] is False
            assert client.get(route).json()["jobs"][0]["id"] == queued.id
            # Existing receipt/job polling still works after its display row is cleared.
            assert client.get("/api/v1/jobs/" + finished.id).status_code == 200
            assert client.request("DELETE", route, json={}).json() == {"cleared": 0}
    finally:
        runtime.transfers.registry.close()
        store.close()


@pytest.mark.parametrize("queue_mode", ["batch", "single", "unavailable"])
async def test_history_routes_share_one_queue_observation(
    tmp_path, queue_mode, mongo_backend
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "queue-history", backend=mongo_backend)
    runtime = FakeRuntime(store)
    records = [
        await add(runtime.transfers.registry, name, TransferStatus.QUEUED)
        for name in ["first", "second"]
    ]
    calls = []

    def single(identity):
        calls.append([identity])
        return {"position": 1}

    def batch(identities):
        identities = list(identities)
        calls.append(identities)
        return {identity: {"position": 1} for identity in identities}

    runtime.pool = SimpleNamespace()
    if queue_mode != "unavailable":
        runtime.pool.queue_estimate = single
    if queue_mode == "batch":
        runtime.pool.queue_estimates = batch
    try:
        with TestClient(
            create_app(settings, runtime=runtime), base_url="https://testserver"
        ) as client:
            login(client)
            for method, route, kwargs in [
                ("GET", "/api/v1/transfers/history", {}),
                ("POST", "/api/v1/transfers/history/tasks", {"json": {}}),
            ]:
                calls.clear()
                response = client.request(method, route, **kwargs)
                assert response.status_code == 200
                jobs = response.json()["jobs"]
                identities = [row["id"] for row in jobs]
                assert set(identities) == {record.id for record in records}
                assert calls == (
                    [identities]
                    if queue_mode == "batch"
                    else [[identity] for identity in identities]
                    if queue_mode == "single"
                    else []
                )
                if queue_mode != "unavailable":
                    assert all(row["queue"] == {"position": 1} for row in jobs)
    finally:
        runtime.transfers.registry.close()
        store.close()


async def test_numbered_pages_count_folders_once_and_keep_every_member(task_registry):
    registry = task_registry
    folder = folder_metadata()
    children = [
        (
            await add(
                registry,
                f"image-{index}.jpg",
                TransferStatus.COMPLETED,
                identity=f"image-{index}",
                created=1000 + index,
                folder_upload=folder,
            )
        ).id
        for index in range(72)
    ]
    (await registry.prune(now=time.time() + 2))
    for index in range(21):
        (
            await add(
                registry,
                f"separate-{index}.bin",
                TransferStatus.COMPLETED,
                created=2000 + index,
                kind="remote" if index % 2 else "upload",
            )
        )
    first = await registry.task_history(status="finished", page=1, limit=20)
    assert first["total_tasks"] == 22
    assert first["total_pages"] == 2
    assert len(first["jobs"]) == 20
    assert first["has_more"] is True
    second = await registry.task_history(status="finished", page=2, limit=20)
    assert len(second["jobs"]) == 73
    assert {row["id"] for row in second["jobs"] if row.get("folder_upload")} == set(
        children
    )
    assert not second["has_more"]
    assert second["page"] == 2
    assert (await registry.task_history(page=99, limit=20))["page"] == 2


@pytest.mark.parametrize("state", ["empty", "live", "archived", "mixed-folder"])
async def test_numbered_history_reads_archive_details_only_when_needed(
    tmp_path, monkeypatch, state
):
    registry = registry_for(tmp_path / "task-history", ttl_seconds=1)
    try:
        folder = folder_metadata() if state == "mixed-folder" else None
        if state != "empty":
            await add(
                registry,
                "first.bin",
                TransferStatus.COMPLETED,
                folder_upload=folder,
                identity="first",
            )
        if state in {"archived", "mixed-folder"}:
            await registry.prune(now=time.time() + 2)
        if state == "mixed-folder":
            await add(
                registry,
                "live.bin",
                TransferStatus.RUNNING,
                folder_upload=folder,
                identity="live",
            )
        assert registry._mongo is not None
        find, calls = registry._mongo.find, []

        def observed(query=None, projection=None, **kwargs):
            if query and query.get("archived") is True:
                calls.append((query, projection))
            return find(query, projection, **kwargs)

        monkeypatch.setattr(registry._mongo, "find", observed)
        page = await registry.task_history(limit=20)
        assert len(calls) == (2 if state in {"archived", "mixed-folder"} else 1)
        assert "summary.folder_upload.name" in calls[0][1]
        assert "summary.error" not in calls[0][1]
        assert (
            len(page["jobs"])
            == {"empty": 0, "live": 1, "archived": 1, "mixed-folder": 2}[state]
        )
    finally:
        registry.close()


async def test_task_status_and_search_apply_before_pagination_across_live_archive(
    task_registry,
):
    registry = task_registry
    folder = folder_metadata(name="Résumé [.*] album")
    for index in range(3):
        (
            await add(
                registry,
                f"photo-{index}.jpg",
                TransferStatus.COMPLETED,
                folder_upload=folder,
            )
        )
    (await registry.prune(now=time.time() + 2))
    running = await add(
        registry,
        "special-child.jpg",
        TransferStatus.RUNNING,
        created=1100,
        folder_upload=folder,
    )
    (await add(registry, "standalone.bin", TransferStatus.COMPLETED, created=1200))
    finished = await registry.task_history(status="finished", limit=1)
    assert finished["total_tasks"] == 1
    assert [row["name"] for row in finished["jobs"]] == ["standalone.bin"]
    for term in ["RÉSUMÉ [.*]", "special-child"]:
        matching = await registry.task_history(status="running", query=term, limit=1)
        assert matching["total_tasks"] == 1
        assert len(matching["jobs"]) == 4
    (await registry.update(running.id, status=TransferStatus.COMPLETED))
    assert (await registry.task_history(status="running"))["jobs"] == []
    assert (await registry.task_history(status="finished"))["total_tasks"] == 2


async def test_history_http_cursor_and_numbered_pages_keep_each_task_together(
    tmp_path, mongo_backend
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "cursor-catalog", backend=mongo_backend)
    runtime = FakeRuntime(store)
    registry = runtime.transfers.registry = registry_for(
        tmp_path / "jobs", ttl_seconds=1
    )
    folder = folder_metadata(name="Café [.*]", created=3000)
    await add(
        registry,
        "Archived photo",
        TransferStatus.COMPLETED,
        identity="archived-child",
        created=3100,
        folder_upload=folder,
    )
    await add(
        registry,
        "CAFÉ [.*].txt",
        TransferStatus.COMPLETED,
        identity="archived-file",
        created=2000,
    )
    await registry.prune(now=time.time() + 2)
    await add(
        registry,
        "Unmatched photo",
        TransferStatus.RUNNING,
        identity="active-child",
        created=3200,
        folder_upload=folder,
    )
    await add(
        registry,
        "Standalone pivot",
        TransferStatus.COMPLETED,
        identity="pivot",
        created=3050,
    )
    await add(
        registry,
        "Cafe\u0301 [.*].zip",
        TransferStatus.COMPLETED,
        identity="live-file",
        created=2000,
    )

    route = "/api/v1/transfers/history"
    try:
        with TestClient(
            create_app(settings, runtime=runtime), base_url="https://testserver"
        ) as client:
            login(client)
            # Old cursors point to jobs in descending job timestamp and ID order,
            # even when the anchor belongs to a folder.
            legacy = client.get(
                route, params={"limit": 1, "before": 3200, "before_id": "active-child"}
            )
            assert legacy.status_code == 200
            assert [row["id"] for row in legacy.json()["jobs"]] == ["archived-child"]
            assert legacy.json()["next_before_id"] == "archived-child"
            continued = client.get(
                route,
                params={
                    "limit": 1,
                    "before": legacy.json()["next_before"],
                    "before_id": legacy.json()["next_before_id"],
                },
            )
            assert [row["id"] for row in continued.json()["jobs"]] == ["pivot"]
            assert continued.json()["next_before_id"] == "pivot"
            continued = client.get(
                route, params={"limit": 1, "before": 3050, "before_id": "pivot"}
            )
            assert [row["id"] for row in continued.json()["jobs"]] == ["live-file"]
            continued = client.get(
                route, params={"limit": 1, "before": 2000, "before_id": "live-file"}
            )
            assert [row["id"] for row in continued.json()["jobs"]] == ["archived-file"]
            assert not continued.json()["has_more"]

            params = {"limit": 1, "q": "  CAFE\u0301 [.*]  "}
            for status, expected in (
                (
                    "all",
                    [
                        ["archived-child", "active-child"],
                        ["live-file"],
                        ["archived-file"],
                    ],
                ),
                ("finished", [["live-file"], ["archived-file"]]),
                ("running", [["archived-child", "active-child"]]),
            ):
                cursor = {}
                for page, identities in enumerate(expected, start=1):
                    numbered = client.get(
                        route, params=params | {"status": status, "page": page}
                    )
                    continued = client.get(
                        route, params=params | {"status": status} | cursor
                    )
                    assert numbered.status_code == continued.status_code == 200
                    result = continued.json()
                    assert [row["id"] for row in result["jobs"]] == identities
                    assert [row["id"] for row in numbered.json()["jobs"]] == identities
                    assert result["has_more"] == (page < len(expected))
                    if result["has_more"]:
                        assert result["next_before_id"].startswith(("job:", "folder:"))
                    cursor = {
                        "before": result["next_before"],
                        "before_id": result["next_before_id"],
                    }
    finally:
        registry.close()
        store.close()


async def test_folder_task_metadata_survives_mongo_history_reopen(tmp_path):
    path = tmp_path / "folder-history"
    registry = registry_for(path, ttl_seconds=1)
    folder = folder_metadata()
    for index in range(3):
        (
            await add(
                registry,
                f"child-{index}",
                TransferStatus.COMPLETED,
                folder_upload=folder,
            )
        )
    (await registry.prune(now=time.time() + 2))
    registry.close()
    reopened = registry_for(path)
    try:
        page = await reopened.task_history(limit=1)
        assert page["total_tasks"] == 1
        assert len(page["jobs"]) == 3
        assert all(row["folder_upload"] == folder for row in page["jobs"])
        assert all(not row["retained"] for row in page["jobs"])
    finally:
        reopened.close()


async def test_task_history_http_bounds_owner_boundary_and_current_folder_metadata(
    tmp_path, mongo_backend
):
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "task-catalog", backend=mongo_backend)
    runtime = FakeRuntime(store)
    registry = runtime.transfers.registry
    folder = folder_metadata()
    children = [
        (
            await add(
                registry, str(index), TransferStatus.COMPLETED, folder_upload=folder
            )
        ).id
        for index in range(3)
    ]
    route = "/api/v1/transfers/history/tasks"
    payload = {
        "status": "finished",
        "page": 1,
        "limit": 1,
    }
    try:
        with TestClient(
            create_app(settings, runtime=runtime), base_url="https://testserver"
        ) as client:
            assert client.post(route, json=payload).status_code == 401
            login(client)
            response = client.post(route, json=payload)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            assert response.json()["total_tasks"] == 1
            assert len(response.json()["jobs"]) == 3
            assert (
                client.get("/api/v1/transfers/history", params={"page": 1}).json()[
                    "total_tasks"
                ]
                == 1
            )
            assert client.post(route, json=payload | {"offset": -1}).status_code == 422
            assert client.post(route, json=payload | {"page": 0}).status_code == 422
            unsupported = payload | {
                "folders": [{"folder_upload": folder, "transfer_ids": children}]
            }
            assert client.post(route, json=unsupported).status_code == 422
            excluded = client.post(
                route, json=payload | {"exclude_folders": [folder["id"]]}
            )
            assert excluded.json()["jobs"] == []
            assert excluded.json()["total_tasks"] == 0
            # Owner requests retain a body cap before JSON decoding.
            response = client.post(route, content=b"x" * (256 * 1024 + 1))
            assert response.status_code == 413
            assert client.post(route, content=b"{").status_code == 422
            assert (
                client.get(
                    "/api/v1/transfers/history",
                    params={"page": 1, "before": 1000, "before_id": "safe"},
                ).status_code
                == 400
            )
    finally:
        registry.close()
        store.close()

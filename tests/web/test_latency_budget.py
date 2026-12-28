"""Limit how many MongoDB commands one request may send.

Each command waits for a full trip to the database. With 60 ms of distance, ten extra
commands make a page 600 ms slower. Tests next to the database cannot notice that, so
this file counts commands instead of measuring time.

The limits are the counts at the time of writing, not a goal. To lower one, read
several documents in one query, reuse a value the request already has, or skip a
transaction for a single write. Then set the limit to the new count in the same change.
A failure prints every command. Raise a limit only on purpose.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from threading import Lock, current_thread
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from pymongo import monitoring

from tests.storage.test_mongodb import isolated_backend, pytestmark
from tests.support.app_fixtures import FakeRuntime, login, make_settings
from tests.support.mongo_fixtures import register_test_backend
from tests.transfers.test_multipart_transfers import Account, Ledger
from tgdrive.recovery.mongo_backup import MongoProtection
from tgdrive.replication.replica import ChannelReplica
from tgdrive.settings.management import ConnectionManager
from tgdrive.storage import mongo
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferRegistry, TransferStatus
from tgdrive.transfers.uploads import ResumableUploads
from tgdrive.web.app import create_app

__all__ = ["pytestmark"]


class SentCommands(monitoring.CommandListener):
    """Record command names, including the commits that go to the admin database."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self._lock = Lock()

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if current_thread().name == "mongodb-owner":
            return  # The ownership renewal every 15 seconds belongs to no request.
        with self._lock:
            self.names.append(event.command_name)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


class Drive:
    def __init__(
        self,
        client: TestClient,
        store: MongoStore,
        manager: TransferManager,
        commands: SentCommands,
    ) -> None:
        self.client, self.store, self.manager = client, store, manager
        self.commands = commands

    def file(self, name: str) -> str:
        return "/" + self.store.add_file("/", name, 100 + len(name), 3)["id"]

    def folder(self, name: str) -> str:
        return "/" + self.store.create_folder("/", name)["id"]

    def assert_within(self, limit: int, action: Callable[[], object]) -> None:
        self.commands.names.clear()
        action()
        sent = list(self.commands.names)
        assert len(sent) <= limit, f"{len(sent)} commands, limit {limit}: {sent}"
        assert sent or not limit, "No command was recorded"


@pytest.fixture
def drive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Drive]:
    commands = SentCommands()
    mongo_client = mongo.MongoClient

    def monitored_client(*args: Any, **kwargs: Any) -> Any:
        return mongo_client(*args, event_listeners=[commands], **kwargs)

    monkeypatch.setattr(mongo, "MongoClient", monitored_client)
    settings = make_settings(tmp_path).model_copy(update={"min_free_bytes": 0})
    with (
        isolated_backend(settings.resolved_data_dir) as backend,
        closing(
            MongoStore.create(backend, storage_channel=settings.storage_channel)
        ) as store,
    ):
        register_test_backend(monkeypatch, settings, backend)
        account = Account("budget-bot", Ledger())
        runtime: Any = FakeRuntime(store)
        runtime.mongo = backend
        runtime.pool = ClientPool([account])
        runtime.transfers = manager = TransferManager(
            settings=settings,
            pool=runtime.pool,
            store=store,
            registry=TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend),
            remote=RemoteClient(),
        )
        manager.uploads = ResumableUploads(settings, manager)
        history = manager.registry._history_index
        assert history is not None
        history.ensure_indexes()
        while not history.rebuild_step():
            pass
        runtime.connection_manager = ConnectionManager(settings, runtime)
        runtime.replica = ChannelReplica(settings, runtime)
        runtime.backup = MongoProtection(settings, runtime.pool, backend)
        runtime.backup.replica = runtime.replica
        app = create_app(settings, runtime=runtime)
        with TestClient(app, base_url="https://testserver") as client:
            login(client)
            assert client.portal is not None
            client.portal.call(runtime.pool.start)
            try:
                yield Drive(client, store, manager, commands)
            finally:
                client.portal.call(manager.close)
                client.portal.call(runtime.pool.stop)


def expect(response: Response, status: int = 200) -> Response:
    assert response.status_code == status, response.text
    return response


@pytest.mark.parametrize(
    ("path", "limit"),
    [
        ("/healthz", 0),
        ("/api/v1/nodes?limit=200", 0),  # Opened before, and nothing changed.
        ("/api/v1/recent", 1),
        ("/api/v1/status", 0),
        ("/api/v1/transfers/history", 2),
        ("/api/v1/settings", 2),
        ("/api/v1/replica", 0),
        ("/api/v1/performance", 1),
    ],
)
def test_page_requests_stay_within_their_database_budget(
    drive: Drive, path: str, limit: int
) -> None:
    drive.file("notes.txt")
    expect(drive.client.get(path))  # Fill the caches first.
    drive.assert_within(limit, lambda: expect(drive.client.get(path)))


def test_a_folder_after_a_change_needs_one_command(drive: Drive) -> None:
    def listing() -> Response:
        return expect(drive.client.get("/api/v1/nodes?limit=200"))

    drive.file("notes.txt")
    listing()
    drive.file("new.txt")
    drive.assert_within(1, listing)


def test_changes_stay_within_their_database_budget(drive: Drive) -> None:
    item, other = drive.file("notes.txt"), drive.file("other.txt")
    folder = drive.folder("Papers")

    def post(route: str, body: dict[str, object]) -> Callable[[], object]:
        return lambda: expect(drive.client.post("/api/v1/" + route, json=body))

    post("nodes/rename", {"path": other, "name": "renamed.txt"})()  # Fill the caches.

    drive.assert_within(4, post("folders", {"path": "/", "name": "Pictures"}))
    drive.assert_within(5, post("nodes/rename", {"path": item, "name": "new.txt"}))
    drive.assert_within(7, post("nodes/move", {"paths": [item], "destination": folder}))
    drive.assert_within(9, post("nodes/copy", {"paths": [item], "destination": "/"}))
    moved = folder + item
    drive.assert_within(4, post("nodes/bulk", {"paths": [moved], "action": "trash"}))
    drive.assert_within(7, post("nodes/bulk", {"paths": [moved], "action": "restore"}))


def test_links_stay_within_their_database_budget(drive: Drive) -> None:
    folder, item = drive.folder("Shared"), drive.file("notes.txt")
    inner = "/" + drive.store.create_folder(folder, "Inner")["id"]
    drive.store.add_file(inner, "notes in here.txt", 900, 3)
    params = {"auth": drive.store.create_share(folder), "q": "notes"}

    def search() -> None:
        found = expect(drive.client.get("/api/v1/shared/search", params=params))
        assert found.json()["total"] == 1

    def link() -> None:
        expect(drive.client.get("/api/v1/download-links", params={"path": item}))

    def count() -> None:
        body = {"paths": [folder]}
        found = expect(drive.client.post("/api/v1/nodes/active-links", json=body))
        assert found.json() == {"active_links": 1}

    for action in (search, link, count):
        action()  # Fill the caches.
    # The link, each level of folders, how common the word is, and the matches.
    drive.assert_within(5, search)
    drive.assert_within(1, link)
    drive.assert_within(1, count)


def test_small_upload_stays_within_its_database_budget(drive: Drive) -> None:
    def upload(name: str) -> None:
        content = name.encode().ljust(20 * 1024, b".")
        created = expect(
            drive.client.post(
                "/api/v1/uploads",
                json={"name": name, "parent_id": "/", "total_size": len(content)},
            ),
            201,
        )
        target = f"/api/v1/uploads/{created.json()['id']}"
        expect(
            drive.client.patch(
                target,
                content=content,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Upload-Offset": "0",
                },
            ),
            204,
        )
        job_id = expect(drive.client.post(target + "/complete"), 202).json()["id"]
        job = drive.manager.registry.get(job_id)
        assert job is not None and job.task is not None

        async def finish() -> None:
            assert job.task is not None
            await job.task

        assert drive.client.portal is not None
        drive.client.portal.call(finish)
        assert job.status is TransferStatus.COMPLETED, job.as_dict()

    upload("first.bin")  # Fill the caches.
    # One more than usual, because progress is also saved on a timer.
    drive.assert_within(12, lambda: upload("second.bin"))


def test_webdav_stays_within_its_database_budget(drive: Drive) -> None:
    settings = "/api/v1/settings/webdav"
    expect(drive.client.patch(settings, json={"enabled": True}))
    created = expect(
        drive.client.post(settings + "/passwords", json={"name": "Laptop"}), 201
    )
    auth = ("tgdrive", created.json()["password"])
    drive.store.add_file(drive.folder("Papers"), "notes.txt", 100, 3)

    def look(path: str, depth: str) -> Callable[[], object]:
        return lambda: expect(
            drive.client.request(
                "PROPFIND", "/dav/" + path, headers={"Depth": depth}, auth=auth
            ),
            207,
        )

    def upload(name: str) -> None:
        content = name.encode().ljust(20 * 1024, b".")
        expect(drive.client.put("/dav/Papers/" + name, content=content, auth=auth), 201)

        async def finish() -> None:
            for job in drive.manager.registry.list():
                if job.task is not None:
                    await job.task
                assert job.status is TransferStatus.COMPLETED, job.as_dict()

        assert drive.client.portal is not None
        drive.client.portal.call(finish)

    look("Papers/notes.txt", "0")()  # Fill the caches.
    drive.assert_within(1, look("Papers/notes.txt", "0"))
    drive.assert_within(1, look("Papers/", "1"))
    upload("first.bin")
    # An upload from the website, and two looks at what has the name now.
    drive.assert_within(14, lambda: upload("second.bin"))

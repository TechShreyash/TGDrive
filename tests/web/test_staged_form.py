"""The one-shot upload route receives a file in staging and never copies it."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated

import pytest
from fastapi import FastAPI, File, UploadFile
from starlette.formparsers import MultiPartException

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tests.transfers.test_transfers import FakeTelegramClient
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.staging import INCOMING_DIRECTORY
from tgdrive.transfers.tasks import TransferRegistry
from tgdrive.web import staged_form


@pytest.fixture
def server(app_client):
    client, store, runtime, settings = app_client
    assert client.portal is not None
    pool = ClientPool([FakeTelegramClient()])
    client.portal.call(pool.start)
    manager = TransferManager(
        settings=settings,
        pool=pool,
        store=store,
        remote=SimpleNamespace(close=None),  # type: ignore[arg-type]
        registry=TransferRegistry(),
    )
    runtime.transfers = manager
    login(client)
    incoming = manager.cache_dir / INCOMING_DIRECTORY
    yield SimpleNamespace(
        client=client, manager=manager, incoming=incoming, store=store
    )


def send(server, content=b"a" * 3_000_000, **form):
    return server.client.post(
        "/api/upload",
        data={"path": "/", **form},
        files={"file": ("film.bin", content)},
    )


def test_the_received_file_becomes_the_staged_file(server, monkeypatch):
    received: list[int] = []
    staged: list[tuple[int, bytes, Path]] = []
    move = staged_form.IncomingFile.move_to

    def moved(self, target):
        assert self._path.parent == server.incoming
        received.append(self._path.stat().st_ino)
        return move(self, target)

    async def upload(record, path, destination, name, size):
        staged.append((path.stat().st_ino, path.read_bytes(), path))
        assert record.context["sha256"]

    def no_copy(*_args, **_kwargs):
        raise AssertionError("The body was spooled outside staging")

    monkeypatch.setattr(staged_form.IncomingFile, "move_to", moved)
    monkeypatch.setattr(server.manager, "_upload_path", upload)
    monkeypatch.setattr("tempfile.SpooledTemporaryFile.rollover", no_copy)
    content = os.urandom(3_000_000)
    response = send(server, content)
    assert response.status_code == 200, response.text
    record = server.manager.registry.get(response.json()["id"])
    server.client.portal.call(lambda: record.task)
    [(inode, saved, path)] = staged
    assert inode == received[0] and saved == content
    assert path.name == f"{record.id}.upload"
    assert not list(server.incoming.iterdir())


def test_refused_and_repeated_uploads_leave_no_file(server):
    empty = send(server, b"")
    assert empty.status_code == 422
    assert empty.json()["detail"] == "Empty files cannot be uploaded to Telegram"

    request_id = "one-shot-request-0001"
    first = send(server, b"abc", client_request_id=request_id)
    second = send(server, b"abc", client_request_id=request_id)
    assert first.json()["id"] == second.json()["id"]
    assert len(server.manager.registry.list()) == 1

    # The same answers as before for forms that do not fit.
    missing = server.client.post("/api/upload", data={"path": "/"})
    assert missing.status_code == 422
    no_path = server.client.post("/api/upload", files={"file": ("a", b"abc")})
    assert no_path.status_code == 422
    broken = server.client.post(
        "/api/upload",
        content=b"--test\r\nContent-Disposition: form-data\r\n\r\nx",
        headers={"Content-Type": "multipart/form-data; boundary=test"},
    )
    assert broken.status_code == 400
    assert not server.incoming.exists() or not list(server.incoming.iterdir())


async def test_a_body_that_grows_too_large_leaves_no_file(tmp_path):
    incoming = tmp_path / INCOMING_DIRECTORY
    app = FastAPI()

    async def receive_upload(file: Annotated[UploadFile, File()]):
        pytest.fail("A refused body reached the route")

    app.router.add_api_route(
        "/upload",
        receive_upload,
        methods=["POST"],
        route_class_override=staged_form.staged_upload_route(tmp_path),
    )
    part = (
        b'--test\r\nContent-Disposition: form-data; name="file"; '
        b'filename="large.bin"\r\n\r\n'
    )
    chunks = [part, b"x" * 1_000_000]
    sent: list[dict] = []

    async def receive():
        if chunks:
            return {"type": "http.request", "body": chunks.pop(0), "more_body": True}
        [arrived] = incoming.iterdir()
        assert arrived.stat().st_size
        raise MultiPartException("Upload body is too large")  # Like the guard.

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/upload",
        "query_string": b"",
        "headers": [(b"content-type", b"multipart/form-data; boundary=test")],
    }
    await app(scope, receive, send)
    assert sent[0]["status"] == 400
    assert b"Upload body is too large" in sent[1]["body"]
    assert not list(incoming.iterdir())


def test_space_is_counted_once_for_a_file_that_already_arrived(server, monkeypatch):
    needed: list[int] = []

    def check(_settings, _directory, required, **_options):
        needed.append(required)

    monkeypatch.setattr("tgdrive.transfers.staging.check_staging_capacity", check)
    assert send(server).status_code == 200
    assert needed and set(needed) == {0}

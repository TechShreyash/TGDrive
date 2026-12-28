"""The requests of the suite fit the real application, not only the fake drive."""

from __future__ import annotations

import asyncio
import random
import time
from collections import Counter

import pytest

from scripts.benchmark.client import Answer, Target
from scripts.benchmark.measure import environment
from scripts.benchmark.scenarios import Options, Run, catalog, changes, people
from scripts.benchmark.transfers import Workspace, upload
from tests.support.app_fixtures import app_client as app_client
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.uploads import ResumableUploads


class AppConnection:
    """Sends the requests of the suite to the test client of the application."""

    def __init__(self, target, client):
        self.target, self.client = target, client

    async def request(
        self, method, path, body=None, *, headers=None, seconds=30, sink=None
    ):
        fields = {"Origin": "https://testserver", "Cookie": self.target.cookie}
        content = {"json": body} if isinstance(body, dict) else {"content": body}
        started = time.perf_counter()
        answer = await asyncio.to_thread(
            self.client.request,
            method,
            path,
            headers=fields | (headers or {}),
            **content,
        )
        elapsed = time.perf_counter() - started
        found = {name.lower(): value for name, value in answer.headers.items()}
        size = len(answer.content)
        return Answer(answer.status_code, found, answer.content, size, elapsed, elapsed)

    def close(self):
        pass


@pytest.fixture
async def target(app_client, monkeypatch):
    client, _, runtime, _ = app_client
    runtime.pool = None  # No Telegram accounts.
    monkeypatch.setattr(
        Target, "connect", lambda self: AppConnection(self, client), raising=True
    )
    target = Target("https://testserver")
    await target.login("correct horse battery staple")
    client.cookies.clear()
    return target


async def test_the_real_app_answers_every_reading_request(
    target, app_client, monkeypatch
):
    # Nobody waits between two clicks, so that every kind of request is sent.
    monkeypatch.setattr(random, "random", lambda: 0.0)
    monkeypatch.setattr(random, "uniform", lambda _low, _high: 0.0)
    _, store, _, _ = app_client
    store.create_folder("/", "films")
    options = Options(seconds=0.5, people=[4], repeats=1)
    run = Run(target, options, Workspace(target))
    await catalog(run)
    await people(run)
    # The suite counts every refused or unknown request here.
    assert [row["errors"] for row in run.results] == [{}] * len(run.results)
    assert run.results[-1]["requests"] >= 20


async def test_the_real_app_takes_folders_uploads_and_removal(
    target, app_client, monkeypatch
):
    _, store, runtime, _ = app_client
    registry = runtime.transfers.registry
    delete = runtime.transfers.start_deletions
    received = []

    async def complete(self, upload_id):
        received.append(self.get_unchecked(upload_id)["offset"])
        return await registry.create("queued", context={"kind": "upload"})

    async def start_deletions(paths):
        records = await delete(paths)
        for record in records:
            await registry.update(record.id, status=TransferStatus.COMPLETED)
        return records

    monkeypatch.setattr(ResumableUploads, "complete", complete)
    runtime.transfers.start_deletions = start_deletions
    async with Workspace(target) as space:
        run = Run(target, Options(repeats=2), space)
        await changes(run)
        assert [row["requests"] for row in run.results] == [2] * 4
        assert [row["errors"] for row in run.results] == [{}] * 4
        assert store.list_page("/", limit=10)["items"][0]["name"] == space.name
        folder = await space.folder(space.path, "small files")
        sent = await upload(target.connect(), folder, "a.bin", 300_000, Counter())
        assert received == [300_000]
        assert registry.get(sent.job)
    assert store.list_page("/", limit=10)["items"] == []


async def test_the_real_app_describes_its_hardware(target):
    found = await environment(target)
    assert found["cpu_cores"] and found["memory_mib"]
    assert found["accounts"] == 0

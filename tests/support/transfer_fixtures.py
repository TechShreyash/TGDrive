"""In-process transfer fixtures with an isolated catalog and synthetic Telegram."""

from __future__ import annotations

import asyncio
import hashlib
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from tests.support.mongo_fixtures import new_store, register_test_backend
from tgdrive.core.config import Settings
from tgdrive.storage.mongo import for_directory
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferRegistry


@pytest.fixture
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, tmp_path)


def registry_for(path, **kwargs):
    backend = for_directory(path.parent)
    assert backend is not None
    return TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend, **kwargs)


class Telegram:
    def __init__(self):
        self.name = "stable-test-account"
        self.is_connected = False
        self.messages = {}
        self.random_ids = {}
        self.calls = []
        self.deleted = []
        self.lose_response = False
        self.block = False
        self.started = asyncio.Event()
        self.fail_delete_call = 0
        self.delete_calls = 0

    async def start(self):
        self.is_connected = True

    async def stop(self):
        self.is_connected = False

    async def send_staged(
        self,
        _channel,
        path,
        *,
        random_id,
        file_name,
        progress,
        offset=0,
        size=None,
        expected_sha256=None,
        before_dispatch=None,
        nonce=None,
    ):
        end = offset + size if size is not None else None
        content = path.read_bytes()[offset:end]
        if expected_sha256 is not None:
            assert hashlib.sha256(content).hexdigest() == expected_sha256
        if before_dispatch is not None:
            (await before_dispatch())
        self.calls.append(random_id)
        if random_id not in self.random_ids:
            message_id = 101 + len(self.random_ids)
            message = SimpleNamespace(
                id=message_id, document=SimpleNamespace(file_size=len(content))
            )
            self.random_ids[random_id] = message
            self.messages[message_id] = message
        self.started.set()
        if self.block:
            await asyncio.Event().wait()
        if self.lose_response:
            self.lose_response = False
            raise TimeoutError("accepted message response was lost")
        return self.random_ids[random_id]

    async def get_messages(self, _channel, *, message_ids):
        if isinstance(message_ids, list):
            return [self.messages.get(message_id) for message_id in message_ids]
        return self.messages.get(message_ids)

    async def delete_messages(self, _channel, message_ids):
        self.delete_calls += 1
        if self.fail_delete_call == self.delete_calls:
            raise TimeoutError("delete response lost")
        for message_id in (
            message_ids if isinstance(message_ids, list) else [message_ids]
        ):
            self.messages.pop(message_id, None)
            self.deleted.append(message_id)


def manager_for(tmp_path, pool, *, store=None, registry=None):
    settings = SimpleNamespace(
        resolved_cache_dir=tmp_path / "cache",
        max_concurrent_transfers=1,
        storage_channel=-100123,
        bot_upload_limit=2_000_000_000,
        upload_limit=4_000_000_000,
    )
    return TransferManager(
        settings=cast(Settings, settings),
        pool=pool,
        store=store or new_store(tmp_path / "drive"),
        registry=registry or registry_for(tmp_path / "jobs"),
        remote=cast(RemoteClient, SimpleNamespace(close=AsyncMock())),
    )

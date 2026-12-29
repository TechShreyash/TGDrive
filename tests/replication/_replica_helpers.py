"""Shared synthetic Telegram channel helpers and fixtures for replica tests."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import shutil
from collections.abc import Callable
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.support.mongo_fixtures import (
    FakeMongoBackend,
    new_store,
    register_test_backend,
)
from tests.support.recovery_fixtures import settings
from tgdrive.recovery.mongo_backup import COLLECTIONS
from tgdrive.recovery.recovery_file import (
    decode_recovery_file as decode_bundle,
)
from tgdrive.replication.replica import ChannelReplica
from tgdrive.replication.replica_state import ReplicaJournal
from tgdrive.replication.replica_transport import ReplicaTransportError
from tgdrive.storage.mongo import MongoBackend, for_directory
from tgdrive.storage.mongo_store import MongoStore

BACKUP = -1002234567890
REPLACEMENT = -1003234567890
TOKEN = "234567:" + "b" * 24


@pytest.fixture
def replica_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, settings(tmp_path))


class Telegram:
    """Independent message names, with provider-side operation-ID deduplication."""

    def __init__(self):
        self.messages = {}
        self.pins = {}
        self.receipts = {}
        self.calls = []
        self.instances = []
        self.next_id = 1001
        self.lose_response = False
        self.copy_error: ReplicaTransportError | None = None
        self.publish_error_channel: int | None = None
        self.lose_publish_response_channel: int | None = None
        self.after_copy: Callable[[], object] | None = None
        self.unavailable = set()

    def factory(self, configured, token):
        result = Transport(self, configured, token)
        self.instances.append(result)
        return result

    def new_message(self, channel, body):
        identity = self.next_id
        self.next_id += 1
        self.messages[channel, identity] = body
        return identity


class Transport:
    def __init__(self, remote, configured, token):
        self.remote, self.settings, self.token = remote, configured, token
        self.closed = False

    async def start(self):
        # Exercise the same Settings property used by real transport startup.
        assert self.token.split(":")[0] not in {
            token.split(":")[0] for token in self.settings.bot_tokens
        }

    async def close(self):
        self.closed = True

    async def inspect(self, channel, *, writable=True):
        if channel in self.remote.unavailable:
            raise ReplicaTransportError("Channel access was lost.", "REPLICA_ACCESS")
        return {"id": channel, "title": "Dedicated private channel", "private": True}

    async def copy_many(
        self, source, destination, requests, outcome, *, stopped=lambda: False
    ):
        await self.inspect(source)
        await self.inspect(destination)
        outcome.unavailable |= self._lost(
            source, [(row.message_id, row.size) for row in requests]
        )
        for request in requests:
            if stopped():
                break
            if request.message_id not in outcome.unavailable:
                sent = await self._copy(source, destination, request)
                outcome.sent[request.message_id] = sent
        outcome.verified |= set(outcome.sent)

    async def _copy(self, source, destination, request):
        self.remote.calls.append(
            ("copy", source, request.message_id, destination, request.random_id)
        )
        if self.remote.copy_error:
            raise self.remote.copy_error
        await self.inspect(destination)
        identity = (self.token.split(":")[0], destination, request.random_id)
        if identity not in self.remote.receipts:
            self.remote.receipts[identity] = self.remote.new_message(
                destination, self.remote.messages[source, request.message_id]
            )
        result = self.remote.receipts[identity]
        if self.remote.after_copy:
            hook, self.remote.after_copy = self.remote.after_copy, None
            value = hook()
            if inspect.isawaitable(value):
                await value
        if self.remote.lose_response:
            self.remote.lose_response = False
            raise ReplicaTransportError(
                "Response lost.", "REPLICA_UNAVAILABLE", retryable=True
            )
        return result

    def _lost(self, channel, documents):
        reasons = {}
        for message, size in documents:
            content = self.remote.messages.get((channel, message))
            if content is None:
                reasons[message] = "missing"
            elif len(content) != size:
                reasons[message] = "changed"
        return reasons

    async def unusable_documents(self, channel, documents):
        await self.inspect(channel, writable=False)
        self.remote.calls.append(("check", channel, [row[0] for row in documents]))
        return self._lost(channel, documents)

    async def confirmed_copies(self, source, destination, copies):
        return {
            original
            for original, sent, _ in copies
            if (content := self.remote.messages.get((source, original))) is not None
            and self.remote.messages.get((destination, sent)) == content
        }

    async def publish(
        self,
        channel,
        path,
        *,
        random_id,
        caption,
        pin,
        expected_size,
        expected_sha256,
        can_pin=None,
    ):
        self.remote.calls.append(("publish", channel, random_id))
        if channel == self.remote.publish_error_channel:
            raise ReplicaTransportError("Primary unavailable.", "REPLICA_ACCESS")
        await self.inspect(channel)
        identity = (self.token.split(":")[0], channel, random_id)
        if identity not in self.remote.receipts:
            self.remote.receipts[identity] = self.remote.new_message(
                channel, path.read_bytes()
            )
        result = self.remote.receipts[identity]
        await self._verify_archive(channel, result, expected_size, expected_sha256)
        if pin:
            if can_pin is not None and not await can_pin():
                return None
            self.remote.pins[channel] = result
        if self.remote.lose_publish_response_channel == channel:
            self.remote.lose_publish_response_channel = None
            raise ReplicaTransportError(
                "Publication response lost.", "REPLICA_UNAVAILABLE", retryable=True
            )
        return result

    async def pinned_message(self, channel, *, writable_if_unpinned=False):
        pinned = self.remote.pins.get(channel)
        await self.inspect(channel, writable=writable_if_unpinned and pinned is None)
        return pinned

    async def verify(self, channel, message_id, expected_size):
        await self.inspect(channel)
        self.remote.calls.append(("verify", channel, message_id))
        content = self.remote.messages.get((channel, message_id))
        if content is None or len(content) != expected_size:
            raise ReplicaTransportError(
                "Remote verification failed.", "REPLICA_VERIFY_FAILED"
            )

    async def pin(self, channel, message_id):
        await self.inspect(channel)
        self.remote.pins[channel] = message_id

    async def verify_capsule(self, channel, message_id, size, digest):
        if (channel, message_id) not in self.remote.messages:
            raise ReplicaTransportError("It is gone.", "REPLICA_MESSAGE_MISSING")
        await self.verify(channel, message_id, size)
        await self._verify_archive(channel, message_id, size, digest)

    async def _verify_archive(self, channel, message_id, size, digest):
        content = self.remote.messages[channel, message_id]
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise ReplicaTransportError(
                "The remote recovery archive checksum did not match.",
                "REPLICA_VERIFY_FAILED",
            )

    async def download(self, channel, message_id, destination, *, outstanding_bytes=0):
        identity = message_id or self.remote.pins[channel]
        # A message without content stands for one that TGDrive did not send.
        content = self.remote.messages.get((channel, identity), b"{")
        if content.startswith(b"{"):
            raise ReplicaTransportError("Different filename.", "REPLICA_DOCUMENT_TYPE")
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(0o600)
        return identity


class DiscoveryTransport(Transport):
    async def start(self):
        """The storage bot itself reads the pin; the backup-bot guard is skipped."""


def setup(tmp_path, *, multipart=False, empty=False):
    from tgdrive.core.encryption import key_record

    configured = settings(tmp_path)
    configured.resolved_data_dir.mkdir(parents=True, exist_ok=True)
    backend = for_directory(configured.resolved_data_dir)
    if backend is None:
        backend = FakeMongoBackend()
    cast(Any, backend).client = SimpleNamespace(
        start_session=lambda **_: nullcontext(object())
    )
    store = new_store(configured.resolved_data_dir / "catalog", backend=backend)
    backend.db.settings.replace_one(
        {"_id": "encryption"},
        key_record(configured.encryption_key),
        upsert=True,
    )
    store.bind_storage_channel(configured.storage_channel)
    remote = Telegram()
    if not empty:
        folder = store.create_folder("/", "Important")
        folder_path = "/" + folder["id"]
        store.set_starred(folder_path, True)
        if multipart:
            parts = [
                {
                    "index": 0,
                    "offset": 0,
                    "size": 3,
                    "message_id": 77,
                    "sha256": "a" * 64,
                    "document_id": 7001,
                },
                {
                    "index": 1,
                    "offset": 3,
                    "size": 4,
                    "message_id": 78,
                    "sha256": "b" * 64,
                    "document_id": 7002,
                },
            ]
            node = store.add_file(
                folder_path,
                "split.bin",
                77,
                7,
                parts=parts,
                sha256="c" * 64,
                operation_id="old-upload",
            )
            remote.messages[configured.storage_channel, 77] = b"abc"
            remote.messages[configured.storage_channel, 78] = b"defg"
        else:
            node = store.add_file(folder_path, "record.bin", 77, 3)
            remote.messages[configured.storage_channel, 77] = b"abc"
        path = folder_path + "/" + node["id"]
        store.set_starred(path, True)
        store.create_share(path, label="Research team")
    runtime = SimpleNamespace(store=store, mongo=backend)
    replica = ChannelReplica(configured, runtime, transport_factory=remote.factory)
    config = {"channel": BACKUP, "token": TOKEN, "enabled": True}
    replica.journal.set("config", config)
    return configured, store, remote, replica, config


async def dispose(replica, store):
    await replica.close()
    store.close()


def journal_record(journal: ReplicaJournal, key: str):
    record = journal.get(key)
    assert isinstance(record, dict)
    return record


def remote_bundle(remote, replica, channel=BACKUP):
    return decode_bundle(remote.messages[channel, remote.pins[channel]], replica.key())


def enable_staged_capture(replica, store, *, large=False):
    """Ensure large-catalog identity stress rows exist when requested."""
    if not large:
        return
    backend = replica.runtime.mongo
    assert backend is not None
    # Exceed both prior catalog-count and expanded-metadata ceilings without
    # requiring thousands of synthetic Telegram side effects.
    backend.db.identities.insert_many(
        {"_id": f"identity-{index}", "name": "x" * 2000} for index in range(10_001)
    )


def new_server(replica, remote, *, keep_database=True):
    """Start again with an empty DATA_DIR, and optionally an empty database."""
    shutil.rmtree(replica.directory)
    if not keep_database:
        for name in (*COLLECTIONS, "replica_state", "replica_chunks", "replica_copies"):
            replica.runtime.mongo.db[name].delete_many({})
    return ChannelReplica(
        replica.settings,
        SimpleNamespace(store=None, mongo=replica.runtime.mongo, recovery_only=True),
        transport_factory=lambda settings, token: DiscoveryTransport(
            remote, settings, token
        ),
    )


async def wait_for_phase(replica, phase):
    for _ in range(500):
        if replica.status()["phase"] == phase:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(replica.status())


def open_store(replica):
    return MongoStore(cast(MongoBackend, replica.runtime.mongo))

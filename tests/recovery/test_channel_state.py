"""Telegram configuration changes are checked again after initial setup."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from telethon import functions, types

from tests.core.test_runtime import FakeBackup, FakePool, FakeRemote, settings
from tests.core.test_runtime import mongo_backend as mongo_backend_fixture
from tests.support.mongo_fixtures import new_store
from tgdrive.core.runtime import Runtime
from tgdrive.recovery.mongo_backup import MongoProtection
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.channel_state import (
    fetch_channel_state,
    storage_bot_rights_problem,
    storage_channel_problem,
)
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.clients import Client
from tgdrive.telegram.telethon_client import MediaTelegramClient
from tgdrive.transfers.remote import RemoteClient

mongo_backend = mongo_backend_fixture

CHANNEL = -1001234567890


@pytest.mark.parametrize("require_pin", [False, True])
async def test_live_adapter_checks_channel_privacy_retention_and_required_rights(
    require_pin,
):
    chat = types.Channel(
        id=1234567890,
        title="Storage",
        photo=types.ChatPhotoEmpty(),
        date=None,
        broadcast=True,
        admin_rights=types.ChatAdminRights(
            post_messages=True, delete_messages=True, edit_messages=require_pin
        ),
    )
    full_chat = SimpleNamespace(ttl_period=None)

    class Native:
        def __init__(self):
            self.requests = []

        async def get_input_entity(self, channel):
            assert channel == CHANNEL
            return types.InputPeerChannel(channel_id=chat.id, access_hash=123)

        async def __call__(self, request):
            self.requests.append(request)
            assert isinstance(request, functions.channels.GetFullChannelRequest)
            return SimpleNamespace(chats=[chat], full_chat=full_chat)

    client = Client.__new__(Client)
    native = Native()
    client.native = cast(MediaTelegramClient, native)
    assert (
        await client.storage_channel_problem(CHANNEL, require_pin=require_pin)
    ) is None
    full_chat.ttl_period = 86400
    problem = await client.storage_channel_problem(CHANNEL, require_pin=require_pin)
    assert problem is not None and problem[0] == "CHANNEL_AUTO_DELETE"
    full_chat.ttl_period = None
    chat.username = "public_storage"
    problem = await client.storage_channel_problem(CHANNEL, require_pin=require_pin)
    assert problem is not None and problem[0] == "CHANNEL_PUBLIC"
    chat.username = None
    assert chat.admin_rights is not None
    chat.admin_rights.delete_messages = False
    problem = await client.storage_channel_problem(CHANNEL, require_pin=require_pin)
    assert problem is not None and problem[0] == "CHANNEL_RIGHTS"
    assert len(native.requests) == 4


@pytest.mark.parametrize("right", ["post_messages", "delete_messages", "edit_messages"])
def test_bot_rights_match_checkpoint_mode(right):
    rights = SimpleNamespace(
        post_messages=True, delete_messages=True, edit_messages=True
    )
    setattr(rights, right, False)
    chat = SimpleNamespace(admin_rights=rights)
    problem = storage_bot_rights_problem(chat, require_pin=True)
    assert problem is not None and problem[0] == "CHANNEL_RIGHTS"
    assert bool(storage_bot_rights_problem(chat, require_pin=False)) == (
        right != "edit_messages"
    )
    creator = SimpleNamespace(creator=True, admin_rights=None)
    assert storage_bot_rights_problem(creator, require_pin=True) is None


async def test_shared_channel_state_helper_checks_protection_membership_and_fetches():
    chat = types.Channel(
        id=1234567890,
        title="Storage",
        photo=types.ChatPhotoEmpty(),
        date=None,
        broadcast=True,
        restricted=True,
    )
    full_chat = SimpleNamespace(ttl_period=None, noforwards=False)

    class Native:
        async def get_input_entity(self, channel):
            assert channel == CHANNEL
            return types.InputPeerChannel(channel_id=chat.id, access_hash=123)

        async def __call__(self, request):
            assert isinstance(request, functions.channels.GetFullChannelRequest)
            return SimpleNamespace(chats=[chat], full_chat=full_chat)

    fetched_chat, fetched_full = await fetch_channel_state(Native(), CHANNEL)
    assert fetched_chat is chat and fetched_full is full_chat
    assert storage_channel_problem(fetched_chat, fetched_full) is None
    protected = storage_channel_problem(
        fetched_chat, fetched_full, check_forwarding=True
    )
    assert protected is not None and protected[0] == "CHANNEL_PROTECTED"
    chat.restricted = False
    chat.left = True
    left = storage_channel_problem(fetched_chat, fetched_full, check_membership=True)
    assert left is not None and left[0] == "CHANNEL_LEFT"


@pytest.mark.asyncio
async def test_fetch_channel_state_rejects_non_channel_peer_with_value_error(
    monkeypatch,
):
    from telethon import utils

    from tgdrive.telegram.channel_state import fetch_channel_state

    monkeypatch.setattr(utils, "get_input_channel", lambda _peer: None)
    with pytest.raises(ValueError, match="Telegram peer is not a channel"):
        await fetch_channel_state(
            None,
            CHANNEL,
            get_peer=AsyncMock(return_value=SimpleNamespace()),
            call=AsyncMock(),
        )


class ChannelPool(FakePool):
    def __init__(self, *problems):
        super().__init__()
        self.clients = {
            f"storage-{index}": SimpleNamespace(
                storage_channel_problem=AsyncMock(return_value=problem)
            )
            for index, problem in enumerate(problems)
        }
        self.unhealthy = {}

    async def status(self):
        return [
            SimpleNamespace(
                name=name, kind="bot", healthy=client not in self.unhealthy.values()
            )
            for name, client in self.clients.items()
        ]

    async def mark_unhealthy(self, client, error):
        self.unhealthy[error.code] = client

    @asynccontextmanager
    async def lease(self, *, client_name):
        yield self.clients[client_name]


async def test_failed_check_of_the_only_bot_stops_writes_and_allows_immediate_retry(
    tmp_path,
):
    pool = ChannelPool(("CHANNEL_RIGHTS", "Restore Delete Messages permission."))
    probe = pool.clients["storage-0"].storage_channel_problem
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    with pytest.raises(SettingsProblem, match="Delete Messages") as error:
        await runtime._verify_storage_channel()
    assert error.value.code == "CHANNEL_RIGHTS"
    assert runtime.storage_channel_error == "Restore Delete Messages permission."
    assert not pool.unhealthy  # It can still read the stored files.
    probe.return_value = None
    await runtime._verify_storage_channel()
    assert runtime.storage_channel_error is None
    probe.assert_awaited_with(CHANNEL, require_pin=False)
    await runtime._verify_storage_channel()
    assert probe.await_count == 2


async def test_channel_probe_network_error_is_safe_and_retryable(tmp_path):
    pool = ChannelPool(None)
    probe = pool.clients["storage-0"].storage_channel_problem
    probe.side_effect = TimeoutError("sensitive request details")
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    with pytest.raises(ConnectionError, match="could not be verified") as error:
        await runtime._verify_storage_channel()
    assert "sensitive" not in str(error.value)
    probe.side_effect = None
    await runtime._verify_storage_channel()
    assert runtime.storage_channel_error is None


async def test_unsafe_channel_preserves_metadata_and_pauses_startup_recovery(
    tmp_path, monkeypatch
):
    store = new_store(tmp_path / "drive")
    store.create_folder("/", "Preserve")
    pool = ChannelPool(("CHANNEL_AUTO_DELETE", "Turn auto-delete off."))
    runtime = Runtime(settings(tmp_path), pool=cast(ClientPool, pool))
    backup = FakeBackup(store)
    runtime.backup = cast(MongoProtection, backup)
    runtime.remote = cast(RemoteClient, FakeRemote())
    monkeypatch.setattr("tgdrive.core.runtime.build_bot_mode_client", lambda _: None)
    try:
        await runtime.start()
        assert runtime.ready
        assert runtime.store is not None
        assert runtime.store.list_directory("/")
        assert backup.backups == 0
        assert runtime.storage_channel_error == "Turn auto-delete off."
    finally:
        await runtime.stop()

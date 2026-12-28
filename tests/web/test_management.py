from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pymongo.errors import ConnectionFailure
from telethon import types
from telethon.crypto import AuthKey
from telethon.sessions import StringSession

import tgdrive.settings.management as management_module
from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import register_test_backend
from tgdrive.core.config import Settings
from tgdrive.settings.managed_settings import (
    ManagedClient,
    ManagedDocument,
    ManagedMainBot,
    SettingsProblem,
    read_document,
    save_document,
)
from tgdrive.settings.management import (
    ConnectionManager,
    SettingsChange,
    verify_connection,
)
from tgdrive.storage.mongo import DatabaseUnavailable, MongoBackend
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_identity import IdentityCache
from tgdrive.transfers.tasks import TransferStatus
from tgdrive.transfers.uploads import ResumableUploads
from tgdrive.web.app import create_app

TOKEN = "123456:" + "x" * 30
SECOND_TOKEN = "654321:" + "y" * 30
RENEWED_TOKEN = "123456:" + "n" * 30


@pytest.fixture
def managed(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    settings.resolved_cache_dir.mkdir(parents=True)
    backend = register_test_backend(monkeypatch, settings)
    store = MongoStore.create(cast(MongoBackend, backend))
    runtime = FakeRuntime(store)
    runtime.mongo = backend

    async def verifier(
        _api_id,
        _api_hash,
        row,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        return (
            "storage-bot-" + row.credential.get_secret_value().split(":", 1)[0]
            if row.kind == "bot"
            else "premium-user-987654"
        )

    manager = ConnectionManager(settings, runtime, verifier=verifier)
    runtime.connection_manager = manager
    yield manager, runtime, settings, store
    runtime.transfers.registry.close()
    store.close()


@pytest.mark.asyncio
async def test_atomic_private_save_cas_and_secret_safe_snapshot(managed):
    from tgdrive.telegram.client_pool import ClientPool

    manager, runtime, settings, _ = managed
    runtime.pool = ClientPool()  # Reconfigure lazy entries without starting Telegram.
    snapshot = await manager.snapshot()
    client = snapshot["clients"][0]
    result = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "api_id": 99999,
                "api_hash": "b" * 32,
                "clients": [
                    {
                        "id": client["id"],
                        "label": "Main bot",
                        "kind": "bot",
                        "enabled": True,
                    }
                ],
            }
        )
    )
    assert result["revision"] == 1
    assert result["api_id"] == 99999
    assert settings.api_id == 99999  # Applied live; no restart.
    assert settings.managed_revision == 1
    assert result["applied_revision"] == 1
    assert result["active_clients"][0]["label"] == "Main bot"
    text = json.dumps(result)
    for secret in (TOKEN, "b" * 32, settings.session_secret.get_secret_value()):
        assert secret not in text
    assert runtime.mongo.db.settings.find_one({"_id": "telegram"})["revision"] == 1
    document = read_document(settings.resolved_data_dir)
    assert document is not None
    assert document.api_hash.get_secret_value() == "b" * 32
    assert document.clients[0].credential.get_secret_value() == TOKEN
    with pytest.raises(SettingsProblem) as conflict:
        await manager.save(SettingsChange(expected_revision=0, api_id=1000))
    assert conflict.value.code == "SETTINGS_CONFLICT"
    saved_document = read_document(settings.resolved_data_dir)
    assert saved_document is not None and saved_document.revision == 1


@pytest.mark.asyncio
async def test_failed_verification_preserves_previous_configuration(managed):
    manager, _, settings, _ = managed
    manager.verifier = AsyncMock(side_effect=RuntimeError(TOKEN))
    with pytest.raises(SettingsProblem) as captured:
        await manager.save(SettingsChange(expected_revision=0, api_id=12))
    assert captured.value.code == "SETTINGS_PREFLIGHT_FAILED"
    assert TOKEN not in str(captured.value)
    assert read_document(settings.resolved_data_dir) is None


@pytest.mark.asyncio
async def test_no_enabled_bot_no_duplicate_accounts_no_unknown_identity(managed):
    manager, _, settings, _ = managed
    row = (await manager.snapshot())["clients"][0]
    for clients in (
        [{"id": row["id"], "label": "Bot", "kind": "bot", "enabled": False}],
        [
            {"label": "One", "kind": "bot", "credential": TOKEN},
            {"label": "Two", "kind": "bot", "credential": TOKEN},
        ],
        [{"id": "not-saved", "label": "One", "kind": "bot", "credential": TOKEN}],
    ):
        with pytest.raises(SettingsProblem):
            await manager.save(
                SettingsChange.model_validate(
                    {"expected_revision": 0, "clients": clients}
                )
            )
    assert read_document(settings.resolved_data_dir) is None


@pytest.mark.asyncio
async def test_premium_private_import_preserves_existing_client_ids(managed):
    manager, _, settings, _ = managed
    initial = (await manager.snapshot())["clients"][0]["id"]
    result = await manager.add_authenticated_session(0, "Premium", "synthetic-session")
    assert [row["kind"] for row in result["clients"]] == ["bot", "user"]
    assert result["clients"][0]["id"] == initial
    assert "synthetic-session" not in json.dumps(result)
    saved_document = read_document(settings.resolved_data_dir)
    assert saved_document is not None
    assert (
        saved_document.clients[1].credential.get_secret_value() == "synthetic-session"
    )
    api_id, api_hash, revision = manager.login_api()
    assert api_id == 12345 and api_hash.get_secret_value() == "a" * 32 and revision == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("same_account", [True, False])
async def test_pending_upload_allows_only_same_account_credential_repair(
    managed, same_account
):
    manager, runtime, settings, _ = managed
    row = (await manager.snapshot())["clients"][0]
    record = await runtime.transfers.registry.create("failed")
    record.status = TransferStatus.ERROR
    record.context.update(sender="storage-bot-123456", random_id=123, send_started=True)
    token = "123456:" + "z" * 30 if same_account else SECOND_TOKEN
    change = SettingsChange.model_validate(
        {
            "expected_revision": 0,
            "clients": [
                {
                    "id": row["id"],
                    "label": row["label"],
                    "kind": "bot",
                    "credential": token,
                }
            ],
        }
    )
    if same_account:
        result = await manager.save(change)
        assert result["revision"] == 1
        assert token not in json.dumps(result)
        saved_document = read_document(settings.resolved_data_dir)
        assert saved_document is not None
        saved = saved_document.clients[0]
        assert saved.runtime_name == record.context["sender"]
        assert saved.credential.get_secret_value() == token
    else:
        with pytest.raises(SettingsProblem, match="same Telegram account"):
            await manager.save(change)
        assert read_document(settings.resolved_data_dir) is None
    assert record.context["random_id"] == 123
    assert record.context["send_started"]


@pytest.mark.asyncio
async def test_refresh_restores_verified_live_channel_access(managed):
    from telethon.errors import ChannelPrivateError

    from tests.telegram.test_client_pool import FakeClient
    from tgdrive.telegram.client_pool import ClientPool
    from tgdrive.telegram.clients import client_entries

    manager, runtime, settings, _ = managed
    client = FakeClient("storage-bot-123456")
    bots, _ = client_entries(settings)
    key, name, _ = bots[0]
    runtime.pool = ClientPool([(key, name, client)])
    await runtime.pool.start()
    try:
        await runtime.pool.report_failure(client, ChannelPrivateError(request=None))
        before = await manager.snapshot()
        assert before["clients"][0]["error_code"] == "TELEGRAM_CHANNEL_ACCESS"
        await manager.refresh_connections()
        await asyncio.gather(*manager._check_tasks)
        after = await manager.snapshot()
        assert after["clients"][0]["healthy"]
        assert after["clients"][0]["error"] is None
    finally:
        await manager.close()
        await runtime.pool.stop()


@pytest.mark.asyncio
async def test_delayed_verification_cannot_clear_replacement_channel_error(managed):
    from telethon.errors import ChannelPrivateError

    from tests.telegram.test_client_pool import FakeClient
    from tgdrive.telegram.client_pool import ClientPool
    from tgdrive.telegram.clients import client_entries

    manager, runtime, settings, _ = managed
    bots, _ = client_entries(settings)
    key, name, _ = bots[0]
    original = FakeClient(name)
    replacement = FakeClient(name)
    pool = runtime.pool = ClientPool([(key, name, original)])
    verifying = asyncio.Event()
    release = asyncio.Event()

    async def verifier(
        _api_id,
        _api_hash,
        _row,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        verifying.set()
        await release.wait()
        return name

    manager.verifier = verifier
    await pool.start()
    try:
        await manager.refresh_connections()
        await asyncio.wait_for(verifying.wait(), 2)
        checks = tuple(manager._check_tasks)
        await pool.reconfigure([("replacement-key", name, replacement)])
        async with asyncio.timeout(2), pool.lease(client_name=name) as live:
            assert live is replacement
        await pool.report_failure(replacement, ChannelPrivateError(request=None))
        release.set()
        await asyncio.wait_for(asyncio.gather(*checks), 2)
        observed = (await pool.status())[0]
        assert observed.error_code == "TELEGRAM_CHANNEL_ACCESS"
        assert not observed.healthy
    finally:
        await manager.close()
        await pool.stop()


@pytest.mark.asyncio
async def test_busy_rechecked_after_network_verification(managed):
    manager, runtime, settings, _ = managed
    entered = asyncio.Event()
    resume = asyncio.Event()
    original = manager.verifier

    async def verifier(
        *arguments,
        identity_cache=None,
        require_pin=True,
    ):
        entered.set()
        await resume.wait()
        return await original(
            *arguments,
            identity_cache=identity_cache,
            require_pin=require_pin,
        )

    manager.verifier = verifier
    task = asyncio.create_task(
        manager.save(SettingsChange(expected_revision=0, api_id=123))
    )
    await entered.wait()
    await runtime.transfers.registry.create("uploading")
    resume.set()
    with pytest.raises(SettingsProblem) as captured:
        await task
    assert captured.value.code == "SETTINGS_BUSY"
    assert read_document(settings.resolved_data_dir) is None


@pytest.mark.asyncio
async def test_failed_ambiguous_job_also_blocks_removing_its_sender(managed):
    manager, runtime, _, _ = managed
    job = await runtime.transfers.registry.create("uploading")
    job.status = TransferStatus.ERROR
    job.context.update(sender="storage-bot-123456", send_started=True)
    with pytest.raises(SettingsProblem) as captured:
        await manager.save(SettingsChange(expected_revision=0, api_id=1))
    assert captured.value.code == "SETTINGS_BUSY"


@pytest.mark.asyncio
async def test_catalog_stats_include_inherited_trash_and_live_client_health(managed):
    manager, runtime, _, store = managed
    folder = store.create_folder("/", "Folder")
    store.add_file("/", "visible.bin", 101, 7)
    folder_path = "/" + folder["id"]
    store.add_file(folder_path, "trashed.bin", 102, 13)
    store.set_trashed(folder_path, True)
    runtime.pool = SimpleNamespace(
        status=AsyncMock(
            return_value=(
                SimpleNamespace(
                    name="storage-bot-123456",
                    started=True,
                    connected=True,
                    healthy=True,
                    active_leases=2,
                    last_error_type=None,
                ),
            )
        )
    )
    snapshot = await manager.snapshot()
    assert snapshot["stats"] | {} == {
        **snapshot["stats"],
        "files": 1,
        "folders": 0,
        "total_bytes": 7,
        "trashed_files": 1,
        "trashed_bytes": 13,
    }
    assert snapshot["clients"][0]["connected"] is True
    assert snapshot["clients"][0]["active_leases"] == 2
    assert snapshot["clients"][0]["premium"] is False


def document(revision=1):
    return ManagedDocument(
        revision=revision,
        api_id=333,
        api_hash=SecretStr("b" * 32),
        clients=[
            ManagedClient(
                id="saved-bot",
                label="Saved bot",
                kind="bot",
                credential=SecretStr(SECOND_TOKEN),
            )
        ],
    )


def test_restart_loads_managed_overrides_before_invalid_environment(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "private"
    register_test_backend(monkeypatch, data)
    save_document(data, document(), 0)
    monkeypatch.setenv("MONGODB_URI", "mongodb://synthetic.invalid")
    monkeypatch.setenv("ENCRYPTION_KEY", "e" * 64)
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("API_ID", "invalid-old-env")
    monkeypatch.setenv("API_HASH", "invalid-old-hash")
    monkeypatch.setenv("BOT_TOKENS", "invalid-old-token")
    monkeypatch.setenv("STORAGE_CHANNEL", "-1001234567890")
    monkeypatch.setenv("ADMIN_PASSWORD", "correct horse battery staple")
    monkeypatch.setenv("SESSION_SECRET", "s" * 48)
    settings = Settings(_env_file=None)
    assert settings.api_id == 333 and settings.bot_tokens == (SECOND_TOKEN,)
    assert settings.managed_revision == 1
    assert settings.managed_client_ids == ("saved-bot",)
    assert settings.managed_client_labels == ("Saved bot",)


@pytest.mark.parametrize("saved_main_state", [None, "disabled", "removed", "rotated"])
def test_main_token_seeds_only_before_connections_are_managed(
    tmp_path, monkeypatch, saved_main_state
):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "private"
    register_test_backend(monkeypatch, data)
    expected_token = TOKEN
    if saved_main_state is not None:
        saved = document()
        expected_token = SECOND_TOKEN
        if saved_main_state == "disabled":
            saved.clients.append(
                ManagedClient(
                    id="main-bot",
                    label="Main bot",
                    kind="bot",
                    enabled=False,
                    credential=SecretStr(TOKEN),
                )
            )
        elif saved_main_state == "rotated":
            expected_token = "123456:" + "z" * 30
            saved.clients[0].id = "main-bot"
            saved.clients[0].credential = SecretStr(expected_token)
        save_document(data, saved, 0)
    monkeypatch.delenv("BOT_TOKENS", raising=False)
    for name, value in {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "DATA_DIR": str(data),
        "API_ID": "12345",
        "API_HASH": "a" * 32,
        "MAIN_BOT_TOKEN": TOKEN,
        "TELEGRAM_ADMIN_IDS": "123",
        "STORAGE_CHANNEL": "-1001234567890",
        "ADMIN_PASSWORD": "correct horse battery staple",
        "SESSION_SECRET": "s" * 48,
        "ENCRYPTION_KEY": "e" * 64,
    }.items():
        monkeypatch.setenv(name, value)

    applied = Settings(_env_file=None)
    assert applied.bot_tokens == (expected_token,)
    assert applied.bot_tokens_csv.get_secret_value() == expected_token
    assert applied.main_bot_token_value == TOKEN
    assert applied.managed_revision == (0 if saved_main_state is None else 1)


def test_a_saved_main_bot_token_wins_over_the_environment(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "private"
    backend = register_test_backend(monkeypatch, data)
    saved = document()
    # Records from earlier versions have no Main Bot and must keep their exact form.
    earlier = json.loads(saved.private_bytes())
    assert "main_bot" not in earlier
    saved.main_bot = ManagedMainBot(credential=SecretStr(RENEWED_TOKEN))
    save_document(data, saved, 0)
    # An earlier version refuses unknown fields inside the document it reads.
    row = backend.db.settings.find_one({"_id": "telegram"})
    assert row["document"] == earlier
    assert row["main_bot"]["credential"] == RENEWED_TOKEN
    for name, value in {
        "MONGODB_URI": "mongodb://synthetic.invalid",
        "DATA_DIR": str(data),
        "MAIN_BOT_TOKEN": TOKEN,
        "STORAGE_CHANNEL": "-1001234567890",
        "ADMIN_PASSWORD": "correct horse battery staple",
        "SESSION_SECRET": "s" * 48,
        "ENCRYPTION_KEY": "e" * 64,
    }.items():
        monkeypatch.setenv(name, value)
    applied = Settings(_env_file=None)
    assert applied.main_bot_token_value == RENEWED_TOKEN
    assert applied.bot_tokens == (SECOND_TOKEN,)


@pytest.mark.parametrize("damage", ["document", "unavailable"])
def test_invalid_or_unavailable_mongo_settings_never_fall_back_to_environment(
    tmp_path, monkeypatch, damage
):
    data = tmp_path / "data"
    backend = register_test_backend(monkeypatch, data)
    save_document(data, document(), 0)
    backend._settings_cached = False
    collection = backend.db.settings
    if damage == "document":
        collection.replace_one(
            {"_id": "telegram"},
            {
                "_id": "telegram",
                "revision": 1,
                "document": {"api_hash": "synthetic-secret"},
            },
        )
    else:

        def unavailable(_query):
            raise ConnectionFailure("synthetic-secret")

        monkeypatch.setattr(collection, "find_one", unavailable)
    expected = SettingsProblem if damage == "document" else DatabaseUnavailable
    with pytest.raises(expected) as captured:
        read_document(data)
    assert "synthetic-secret" not in str(captured.value)
    assert collection.rows  # Rejected configuration is preserved.


def test_store_cas_atomic_write_and_no_catalog_secret_export(managed):
    _, _, settings, store = managed
    save_document(settings.resolved_data_dir, document(), 0)
    with pytest.raises(SettingsProblem):
        save_document(settings.resolved_data_dir, document(2), 0)
    saved_document = read_document(settings.resolved_data_dir)
    assert saved_document is not None and saved_document.revision == 1
    assert SECOND_TOKEN not in json.dumps(store.export())


def test_owner_only_api_omits_secret_inputs_and_preserves_unsaved_on_invalid(managed):
    _, runtime, settings, _ = managed
    app = create_app(settings, runtime=runtime)
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/api/v1/settings").status_code == 401
        assert (
            client.patch("/api/v1/settings", json={"expected_revision": 0}).status_code
            == 401
        )
        assert (
            client.post(
                "/api/checkPassword", json={"pass": "correct horse battery staple"}
            ).status_code
            == 200
        )
        result = client.get("/api/v1/settings")
        assert result.status_code == 200 and TOKEN not in result.text
        bad = client.patch(
            "/api/v1/settings",
            json={
                "expected_revision": 0,
                "api_hash": "wrong-secret",
                "storage_channel": -1009,
            },
        )
        assert bad.status_code == 422 and "wrong-secret" not in bad.text
        result = client.patch(
            "/api/v1/settings", json={"expected_revision": 0, "api_id": 67890}
        )
        assert result.status_code == 200 and result.json()["api_id"] == 67890
        assert TOKEN not in result.text
        assert settings.api_id == 67890


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unprotected", "conflict", "receipt"])
async def test_pending_work_and_recovery_conflict_block_settings(managed, case):
    manager, runtime, settings, store = managed
    protection = {
        "state": "protected",
        "metadata_revision": store.revision,
        "protected_revision": store.revision,
    }
    runtime.backup = SimpleNamespace(protection_status=lambda _: protection)
    uploads = None
    if case == "unprotected":
        protection.update(state="pending", protected_revision=0)
    elif case == "conflict":
        protection.update(state="error", recovery_required=True)
    else:
        uploads = ResumableUploads(settings, runtime.transfers)
        uploads.create("pending.bin", "/", 3)
    try:
        with pytest.raises(SettingsProblem) as captured:
            await manager.save(SettingsChange(expected_revision=0, api_id=1))
        assert captured.value.code == "SETTINGS_BUSY"
        assert read_document(settings.resolved_data_dir) is None
    finally:
        if uploads is not None:
            uploads.close()


@pytest.mark.asyncio
async def test_clean_confirmed_watermark_can_repair_broken_old_credentials(managed):
    manager, runtime, _, store = managed
    runtime.backup = SimpleNamespace(
        protection_status=lambda _: {
            "state": "error",
            "metadata_revision": store.revision,
            "protected_revision": store.revision,
            "error": "Old connection unavailable",
        }
    )
    result = await manager.save(SettingsChange(expected_revision=0, api_id=123))
    assert result["api_id"] == 123
    assert result["recovery"]["state"] == "error"  # No false protection claim.


@pytest.mark.asyncio
@pytest.mark.parametrize("remove_first", [False, True], ids=["reorder", "remove"])
async def test_held_status_read_uses_the_new_applied_connections(managed, remove_first):
    manager, runtime, _, _ = managed
    first = (await manager.snapshot())["clients"][0]
    settings = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {"id": first["id"], "label": "First bot", "kind": "bot"},
                    {"label": "Second bot", "kind": "bot", "credential": SECOND_TOKEN},
                ],
            }
        )
    )
    first, second = settings["clients"]
    statuses = {
        "storage-bot-123456": SimpleNamespace(
            name="storage-bot-123456", connected=False, healthy=False, active_leases=1
        ),
        "storage-bot-654321": SimpleNamespace(
            name="storage-bot-654321", connected=True, healthy=True, active_leases=2
        ),
    }
    current = tuple(statuses.values())
    entered = asyncio.Event()
    resume = asyncio.Event()

    async def status():
        observed = current
        if not entered.is_set():
            entered.set()
            await resume.wait()
        return observed

    async def reconfigure(bots, _users, *, on_publish):
        nonlocal current
        current = tuple(
            SimpleNamespace(**vars(statuses[name]), configuration_key=key)
            for key, name, _ in reversed(bots)
        )
        on_publish()

    runtime.pool = SimpleNamespace(status=status, reconfigure=reconfigure)
    held = asyncio.create_task(manager.snapshot())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        desired = [second] if remove_first else [second, first]
        saved = await manager.save(
            SettingsChange.model_validate(
                {
                    "expected_revision": 1,
                    "clients": [
                        {key: row[key] for key in ("id", "label", "kind")}
                        for row in desired
                    ],
                }
            )
        )
    finally:
        resume.set()
        delayed = await asyncio.wait_for(held, 2)
    for snapshot in (saved, delayed):
        assert snapshot["revision"] == 2
        assert snapshot["applied_revision"] == 2
        assert [row["id"] for row in snapshot["active_clients"]] == [
            row["id"] for row in desired
        ]
        assert [
            (row["id"], row["connected"], row["active_leases"])
            for row in snapshot["clients"]
        ] == (
            [(second["id"], True, 2)]
            if remove_first
            else [(second["id"], True, 2), (first["id"], False, 1)]
        )


@pytest.mark.asyncio
async def test_status_uses_published_slots_while_new_client_is_connecting(
    managed, monkeypatch
):
    from tests.telegram.test_client_pool import FakeClient
    from tgdrive.telegram.clients import build_client_pool

    manager, runtime, settings, _ = managed
    connecting = asyncio.Event()
    release = asyncio.Event()

    class SlowClient(FakeClient):
        async def start(self):
            connecting.set()
            await release.wait()
            return await super().start()

    def build_client(*, bot_token, **_kwargs):
        name = "storage-bot-" + bot_token.split(":", 1)[0]
        return SlowClient(name) if bot_token == SECOND_TOKEN else FakeClient(name)

    monkeypatch.setattr("tgdrive.telegram.clients.Client", build_client)
    pool = runtime.pool = build_client_pool(settings)
    await pool.start()
    first = (await manager.snapshot())["clients"][0]
    change = SettingsChange.model_validate(
        {
            "expected_revision": 0,
            "clients": [
                {
                    "id": first["id"],
                    "label": "Replacement",
                    "kind": "bot",
                    "credential": SECOND_TOKEN,
                }
            ],
        }
    )
    save = asyncio.create_task(manager.save(change))
    try:
        await asyncio.wait_for(connecting.wait(), 2)
        pending = await asyncio.wait_for(manager.snapshot(), 2)
        assert not save.done()
        assert pending["revision"] == pending["applied_revision"] == 1
        assert pending["active_clients"][0]["runtime_name"] == "storage-bot-654321"
        assert pending["active_clients"][0]["label"] == "Replacement"
        assert not pending["clients"][0]["healthy"]
    finally:
        release.set()
        try:
            saved = await asyncio.wait_for(save, 2)
        finally:
            await pool.stop()
    assert saved["clients"][0]["healthy"]


@pytest.mark.asyncio
async def test_replaced_account_is_not_shown_connected_before_restart(managed):
    manager, runtime, _, _ = managed
    runtime.pool = SimpleNamespace(
        status=AsyncMock(
            return_value=(
                SimpleNamespace(
                    name="storage-bot-123456",
                    started=True,
                    connected=True,
                    healthy=True,
                    active_leases=0,
                    last_error_type=None,
                ),
            )
        )
    )
    row = (await manager.snapshot())["clients"][0]
    result = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {
                        "id": row["id"],
                        "label": "Replacement",
                        "kind": "bot",
                        "credential": SECOND_TOKEN,
                    }
                ],
            }
        )
    )
    assert result["clients"][0]["connected"] is None
    assert not result["clients"][0]["healthy"]
    assert result["applied_revision"] == 0
    assert result["active_clients"][0]["connected"] is True


class NativeProbe:
    def __init__(
        self, *, bot=True, premium=False, authorized=True, rights=True, identity=123456
    ):
        self.account = SimpleNamespace(id=identity, bot=bot, premium=premium)
        self.authorized = authorized
        self.rights = rights
        self.connect = AsyncMock()
        self.disconnect = AsyncMock()
        self.sign_in = AsyncMock()
        self.get_me = AsyncMock(return_value=self.account)
        self.is_user_authorized = AsyncMock(return_value=authorized)
        self.get_input_entity = AsyncMock(
            return_value=types.InputPeerChannel(1234567890, 123)
        )
        self.calls = []

    async def __call__(self, request):
        self.calls.append(request)
        return SimpleNamespace(
            chats=[
                types.Channel(
                    id=1234567890,
                    title="Private test",
                    photo=types.ChatPhotoEmpty(),
                    date=datetime.now(UTC),
                    broadcast=True,
                    admin_rights=types.ChatAdminRights(
                        post_messages=self.rights,
                        edit_messages=self.rights,
                        delete_messages=self.rights,
                    ),
                )
            ]
        )


def fake_session():
    session = StringSession()
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(data=b"x" * 256)
    return session.save()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["bot", "user"])
async def test_real_preflight_contract_is_memory_only_checks_getme_and_channel(
    monkeypatch, kind, tmp_path
):
    native = NativeProbe(bot=kind == "bot", premium=kind == "user")
    native.account.first_name = "Telegram Name"
    native.account.username = "telegram_name"
    constructors = []

    def constructor(session, api_id, api_hash, **options):
        constructors.append((session, api_id, api_hash, options))
        return native

    monkeypatch.setattr(management_module, "TelegramClient", constructor)
    row = ManagedClient(
        id="test-account",
        label="Test",
        kind=kind,
        credential=SecretStr(TOKEN if kind == "bot" else fake_session()),
    )
    register_test_backend(monkeypatch, tmp_path)
    cache = IdentityCache(tmp_path)
    result = await verify_connection(
        12345, "a" * 32, row, -1001234567890, identity_cache=cache
    )
    assert result == ("storage-bot-123456" if kind == "bot" else "premium-user-123456")
    assert cache.read(result) == {
        "display_name": "Telegram Name",
        "username": "telegram_name",
    }
    assert isinstance(constructors[0][0], StringSession)
    assert constructors[0][3]["receive_updates"] is False
    assert constructors[0][3]["flood_sleep_threshold"] == 0
    assert constructors[0][3]["base_logger"].propagate is False
    native.disconnect.assert_awaited_once()
    native.get_me.assert_awaited_once()
    assert (
        len(native.calls) == 1
        and native.calls[0].__class__.__name__ == "GetFullChannelRequest"
    )
    if kind == "bot":
        native.sign_in.assert_awaited_once_with(bot_token=TOKEN)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["nonpremium", "expired", "wrong-bot", "rights", "network"]
)
async def test_preflight_failure_never_echoes_secret_and_always_disconnects(
    monkeypatch, case
):
    user = case in {"nonpremium", "expired"}
    native = NativeProbe(
        bot=not user,
        premium=False,
        authorized=case != "expired",
        rights=case != "rights",
        identity=654321 if case == "wrong-bot" else 123456,
    )
    if case == "network":
        native.connect.side_effect = RuntimeError(TOKEN)
    monkeypatch.setattr(
        management_module, "TelegramClient", lambda *_args, **_kwargs: native
    )
    row = ManagedClient(
        id="test-account",
        label="Test",
        kind="user" if user else "bot",
        credential=SecretStr(fake_session() if user else TOKEN),
    )
    with pytest.raises(SettingsProblem) as captured:
        await verify_connection(12345, "a" * 32, row, -1001234567890)
    assert TOKEN not in str(captured.value)
    native.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_restart_applies_enabled_rows_and_removal_cannot_resurrect_environment(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    data = tmp_path / "data"
    backend = register_test_backend(monkeypatch, data)
    candidate = document()
    candidate.clients.append(
        ManagedClient(
            id="disabled-bot",
            label="Disabled",
            kind="bot",
            enabled=False,
            credential=SecretStr(TOKEN),
        )
    )
    save_document(data, candidate, 0)
    monkeypatch.setenv("MONGODB_URI", "mongodb://synthetic.invalid")
    monkeypatch.setenv("ENCRYPTION_KEY", "e" * 64)
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("BOT_TOKENS", TOKEN)
    monkeypatch.setenv("STORAGE_CHANNEL", "-1001234567890")
    monkeypatch.setenv("ADMIN_PASSWORD", "correct horse battery staple")
    monkeypatch.setenv("SESSION_SECRET", "s" * 48)
    applied = Settings(_env_file=None)
    assert applied.bot_tokens == (SECOND_TOKEN,)
    runtime = SimpleNamespace(store=None, pool=None, mongo=backend)
    manager = ConnectionManager(applied, runtime)
    result = await manager.snapshot()
    assert result["revision"] == 1
    assert len(result["clients"]) == 2
    assert len(result["active_clients"]) == 1


@pytest.mark.asyncio
async def test_disabling_expired_bot_does_not_reverify_disabled_credentials(managed):
    manager, _, _, _ = managed
    row = (await manager.snapshot())["clients"][0]
    verified = []

    async def verifier(
        _api_id,
        _api_hash,
        candidate,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        verified.append(candidate.id)
        assert candidate.credential.get_secret_value() == SECOND_TOKEN
        return "storage-bot-654321"

    manager.verifier = verifier
    result = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {
                        "id": row["id"],
                        "label": "Expired",
                        "kind": "bot",
                        "enabled": False,
                    },
                    {"label": "Replacement", "kind": "bot", "credential": SECOND_TOKEN},
                ],
            }
        )
    )
    assert len(verified) == 1
    assert result["clients"][0]["enabled"] is False
    assert result["clients"][1]["enabled"] is True


@pytest.mark.asyncio
async def test_concurrent_managers_cas_after_candidate_verification(managed):
    first, runtime, settings, _ = managed
    entered = 0
    both = asyncio.Event()

    async def verifier(
        _api_id,
        _api_hash,
        _row,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        nonlocal entered
        entered += 1
        if entered == 2:
            both.set()
        await both.wait()
        return "storage-bot-123456"

    first.verifier = verifier
    second = ConnectionManager(settings, runtime, verifier=verifier)
    results = await asyncio.gather(
        first.save(SettingsChange(expected_revision=0, api_id=1)),
        second.save(SettingsChange(expected_revision=0, api_id=2)),
        return_exceptions=True,
    )
    assert sum(isinstance(result, dict) for result in results) == 1
    failures = [result for result in results if isinstance(result, SettingsProblem)]
    assert len(failures) == 1 and failures[0].code == "SETTINGS_CONFLICT"
    saved_document = read_document(settings.resolved_data_dir)
    assert saved_document is not None and saved_document.revision == 1


@pytest.mark.asyncio
async def test_cancelled_preflight_drains_all_probe_tasks_and_never_saves(managed):
    manager, _, settings, _ = managed
    entered = 0
    closed = 0
    both = asyncio.Event()

    async def verifier(
        _api_id,
        _api_hash,
        _row,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        nonlocal entered, closed
        entered += 1
        if entered == 2:
            both.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed += 1

    manager.verifier = verifier
    task = asyncio.create_task(
        manager.save(
            SettingsChange.model_validate(
                {
                    "expected_revision": 0,
                    "clients": [
                        {"label": "One", "kind": "bot", "credential": TOKEN},
                        {"label": "Two", "kind": "bot", "credential": SECOND_TOKEN},
                    ],
                }
            )
        )
    )
    await both.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert closed == 2
    assert read_document(settings.resolved_data_dir) is None


@pytest.mark.asyncio
async def test_inflight_bot_import_blocks_credentials_commit(managed):
    manager, runtime, settings, _ = managed
    runtime.bot_mode = SimpleNamespace(active_imports=1)
    with pytest.raises(SettingsProblem) as captured:
        await manager.save(SettingsChange(expected_revision=0, api_id=222))
    assert captured.value.code == "SETTINGS_BUSY"
    assert read_document(settings.resolved_data_dir) is None


@pytest.mark.asyncio
async def test_removing_premium_preserves_bot_multipart_logical_limit(managed):
    manager, _, settings, _ = managed
    manager.settings = settings.model_copy(
        update={
            "max_file_size": 3000 * 1024**2,
            "string_sessions_csv": SecretStr("synthetic-premium"),
        }
    )
    result = await manager.save(SettingsChange(expected_revision=0, api_id=123))
    assert result["api_id"] == 123
    assert manager.settings.upload_limit == 3000 * 1024**2
    assert read_document(settings.resolved_data_dir) is not None


async def test_premium_login_is_allowed_while_transfers_run(managed):
    manager, runtime, _, _ = managed
    await runtime.transfers.registry.create("uploading")
    assert manager.login_api()[2] == 0


@pytest.mark.asyncio
async def test_stale_completed_receipt_does_not_block_connection_changes(managed):
    manager, runtime, settings, _ = managed
    uploads = ResumableUploads(settings, runtime.transfers)
    try:
        receipt = uploads.create("finished.bin", "/", 3)
        record = await runtime.transfers.registry.create(
            "uploading", transfer_id=receipt["id"]
        )
        record.status = TransferStatus.COMPLETED
        result = await manager.save(SettingsChange(expected_revision=0, api_id=123))
        assert result["revision"] == 1
        assert result["stats"]["active_jobs"] == 0
    finally:
        uploads.close()


@pytest.mark.asyncio
async def test_connection_verifier_port_receives_canonical_options_everywhere(managed):
    manager, runtime, _, _ = managed
    runtime.pool = SimpleNamespace(status=AsyncMock(return_value=()))
    calls = []

    async def verifier(
        api_id,
        api_hash,
        row,
        channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        calls.append((api_id, api_hash, row.id, channel, identity_cache, require_pin))
        return "storage-bot-" + row.credential.get_secret_value().split(":", 1)[0]

    manager.verifier = verifier
    await manager.save(SettingsChange(expected_revision=0, api_id=456))
    await manager.refresh_connections()
    await asyncio.gather(*manager._check_tasks)
    assert len(calls) == 2
    for _, _, _, _, cache, pin in calls:
        assert cache is manager.identity_cache
        assert pin is False


@pytest.mark.asyncio
async def test_save_propagates_verifier_cancellation_without_converting_to_problem(
    managed,
):
    manager, _, settings, _ = managed
    manager.verifier = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await manager.save(SettingsChange(expected_revision=0, api_id=12))
    assert read_document(settings.resolved_data_dir) is None


@pytest.mark.asyncio
async def test_save_captures_snapshot_only_after_commit_and_apply(managed, monkeypatch):
    manager, runtime, settings, _ = managed
    events = []
    original_save = management_module.save_document

    def record_save(*args):
        events.append("commit")
        original_save(*args)

    async def fail_reconfigure(*_args, **_kwargs):
        events.append("apply")
        raise RuntimeError("live apply failed")

    async def record_status():
        events.append("snapshot")
        return ()

    monkeypatch.setattr(management_module, "save_document", record_save)
    runtime.pool = SimpleNamespace(reconfigure=fail_reconfigure, status=record_status)
    result = await manager.save(SettingsChange(expected_revision=0, api_id=789))
    assert result["revision"] == 1
    assert result["applied_revision"] == 0
    assert events == ["commit", "apply", "snapshot"]
    assert read_document(settings.resolved_data_dir) is not None


@pytest.mark.asyncio
async def test_cancellation_while_collecting_health_after_commit_preserves_session(
    managed,
):
    from tests.telegram.test_premium_login import LoginClient
    from tgdrive.settings.premium_login import PremiumLoginService

    manager, runtime, settings, _ = managed
    entered = asyncio.Event()

    async def blocked_status():
        entered.set()
        await asyncio.Event().wait()

    runtime.pool = SimpleNamespace(status=blocked_status)
    client = LoginClient()
    service = PremiumLoginService(
        manager.login_api,
        manager.add_authenticated_session,
        client_factory=lambda *_: client,
        is_session_saved=manager.session_is_saved,
    )
    task = None
    try:
        identity = (await service.begin("owner", 0, "+919876543210", "Premium"))[
            "challenge_id"
        ]
        task = asyncio.create_task(service.verify("owner", identity, code="12345"))
        await entered.wait()
        assert read_document(settings.resolved_data_dir) is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not client.logged_out
        assert read_document(settings.resolved_data_dir) is not None
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_post_commit_mongodb_reply_loss_is_resolved_by_private_probe(
    managed, monkeypatch
):
    manager, runtime, _, _ = managed
    backend = runtime.mongo
    collection = backend.db.settings
    original = collection.replace_one

    def lose_reply(*args, **kwargs):
        original(*args, **kwargs)
        backend._settings_cached = False
        raise ConnectionFailure("synthetic lost commit response")

    monkeypatch.setattr(collection, "replace_one", lose_reply)
    with pytest.raises(ConnectionFailure):
        await manager.add_authenticated_session(
            0, "Premium", "committed-private-session"
        )
    assert manager.session_is_saved("committed-private-session") is True
    assert manager.session_is_saved("not-committed") is False

    def unavailable(_query):
        raise ConnectionFailure("synthetic unavailable settings")

    backend._settings_cached = False
    monkeypatch.setattr(collection, "find_one", unavailable)
    assert manager.session_is_saved("committed-private-session") is None


@pytest.mark.asyncio
async def test_cancellation_after_commit_never_revokes_saved_session(
    managed, monkeypatch
):
    from tests.telegram.test_premium_login import SESSION, LoginClient
    from tgdrive.settings.premium_login import PremiumLoginService

    manager, _, _, _ = managed
    original = management_module.save_document
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    assert task is not None

    def cancel_after_commit(*arguments):
        original(*arguments)
        loop.call_soon_threadsafe(task.cancel)

    monkeypatch.setattr(management_module, "save_document", cancel_after_commit)
    client = LoginClient()

    async def disconnect():
        await asyncio.sleep(0)
        client.disconnected = True

    client.disconnect = disconnect
    service = PremiumLoginService(
        manager.login_api,
        manager.add_authenticated_session,
        client_factory=lambda *_: client,
        is_session_saved=manager.session_is_saved,
    )
    try:
        identity = (await service.begin("owner", 0, "+919876543210", "Premium"))[
            "challenge_id"
        ]
        with pytest.raises(asyncio.CancelledError):
            await service.verify("owner", identity, code="12345")
        assert manager.session_is_saved(SESSION) is True
        assert not client.logged_out
    finally:
        await service.close()


async def test_cancelled_save_drains_commit_and_apply_under_manager_lock(
    managed, monkeypatch
):
    import threading

    manager, _, settings, _ = managed
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    original = management_module.save_document

    def held_commit(*args):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        original(*args)

    monkeypatch.setattr(management_module, "save_document", held_commit)
    task = asyncio.create_task(
        manager.save(SettingsChange(expected_revision=0, api_id=222))
    )
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        assert manager.lock.locked() and not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert settings.api_id == 222 and settings.managed_revision == 1
    saved_document = read_document(settings.resolved_data_dir)
    assert saved_document is not None and saved_document.revision == 1
    assert not manager.lock.locked()


async def test_cached_names_are_read_only_and_hidden_for_replacement_account(managed):
    manager, runtime, _, _ = managed
    old_name = "storage-bot-123456"
    manager.identity_cache.write(
        old_name, {"display_name": "Actual Bot", "username": "actual_bot"}
    )
    runtime.pool = SimpleNamespace(
        status=AsyncMock(
            return_value=(
                SimpleNamespace(
                    name=old_name, started=True, healthy=True, connected=True
                ),
            )
        ),
    )
    before = await manager.snapshot()
    assert before["clients"][0]["display_name"] == "Actual Bot"
    assert before["clients"][0]["username"] == "actual_bot"
    assert before["clients"][0]["label"] == "Storage bot 1"
    result = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {
                        "id": before["clients"][0]["id"],
                        "label": "Replacement",
                        "kind": "bot",
                        "credential": SECOND_TOKEN,
                    }
                ],
            }
        )
    )
    assert result["clients"][0]["display_name"] is None
    assert result["clients"][0]["username"] is None


@pytest.mark.parametrize("failed", [False, True])
def test_refresh_names_requires_owner_and_same_origin_without_saving_configuration(
    managed,
    failed,
):
    from tests.support.app_fixtures import login

    manager, runtime, settings, _ = managed
    manager.verifier = AsyncMock(
        return_value="storage-bot-123456",
        side_effect=SettingsProblem("Private connection details") if failed else None,
    )
    runtime.pool = SimpleNamespace(status=AsyncMock(return_value=()))
    with TestClient(
        create_app(settings, runtime=runtime), base_url="https://testserver"
    ) as client:
        route = "/api/v1/settings/refresh"
        assert client.post(route, json={}).status_code == 401
        login(client)
        assert (
            client.post(
                route, json={}, headers={"Origin": "https://other.example"}
            ).status_code
            == 403
        )
        assert manager.verifier.call_count == 0
        response = client.post(route, json={})
        assert response.status_code == 202
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["revision"] == 0
        assert TOKEN not in response.text

        async def completed_checks():
            await asyncio.gather(*manager._check_tasks)

        # The endpoint accepts background work; a GET need not complete it.
        assert client.portal is not None
        client.portal.call(completed_checks)
        client.get("/api/v1/settings")
        assert manager.verifier.call_count == 1
        assert read_document(settings.resolved_data_dir) is None
        logs = client.get("/api/v1/logs")
        [event] = logs.json()["events"]
        assert event["area"] == "Connections"
        assert event["outcome"] == ("Failed" if failed else "Completed")
        assert "Telegram connection" in event["support_text"]
        assert TOKEN not in logs.text
        assert "Private connection details" not in logs.text


@pytest.mark.asyncio
async def test_refresh_checks_all_enabled_saved_clients_bounded_and_isolates_failure(
    managed,
):
    manager, runtime, _, _ = managed
    rows = []
    for index in range(5):
        rows.append(
            ManagedClient(
                id=f"bot-{index}",
                label=f"Bot {index}",
                kind="bot",
                enabled=index != 4,
                credential=SecretStr(f"{123450 + index}:" + "x" * 30),
            )
        )
    manager.active = rows
    runtime.pool = SimpleNamespace(status=AsyncMock(return_value=()))
    release = asyncio.Event()
    both_entered = asyncio.Event()
    entered = 0
    peak = 0
    calls = []

    async def verify(
        _api_id,
        _api_hash,
        row,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        nonlocal entered, peak
        calls.append(row.id)
        entered += 1
        peak = max(peak, entered)
        if entered == 2:
            both_entered.set()
        try:
            await release.wait()
            if row.id == "bot-1":
                raise SettingsProblem("Storage Channel permission is missing")
            return "storage-bot-" + row.credential.get_secret_value().split(":")[0]
        finally:
            entered -= 1

    manager.verifier = verify
    first = await manager.refresh_connections()
    assert any(
        row.get("connection_check") in {"queued", "checking"}
        for row in first["clients"]
    )
    await manager.refresh_connections()
    await asyncio.wait_for(both_entered.wait(), 2)
    assert peak == 2
    release.set()
    await asyncio.gather(*manager._check_tasks)
    result = await manager.snapshot()
    assert sorted(calls) == ["bot-0", "bot-1", "bot-2", "bot-3"]
    assert peak == 2
    assert result["clients"][1]["connection_check"] == "failed"
    assert (
        result["clients"][1]["connection_check_error"]
        == "Storage Channel permission is missing"
    )
    assert result["clients"][0]["connection_check"] == "passed"
    assert "connection_check" not in result["clients"][4]
    assert result["revision"] == 0


async def test_owner_logs_distinguish_multiple_failed_connections(managed):
    from tgdrive.observability.owner_logs import OwnerLogs

    manager, runtime, settings, _ = managed
    manager.active = [
        ManagedClient(
            id=f"local-bot-{index}",
            label=f"Private account {index}",
            kind="bot",
            enabled=index != 1,
            credential=SecretStr(f"{123450 + index}:" + "x" * 30),
        )
        for index in range(1, 4)
    ]
    runtime.pool = SimpleNamespace(status=AsyncMock(return_value=()))
    manager.verifier = AsyncMock(
        side_effect=SettingsProblem("Provider data https://example.invalid/private")
    )
    logs = OwnerLogs(settings.resolved_data_dir)
    await manager.refresh_connections(owner_logs=logs)
    await asyncio.gather(*manager._check_tasks)
    await logs.flush()
    events = logs.read()["events"]
    assert {event.connection_position for event in events} == {2, 3}
    assert len(events) == 2
    for event in events:
        assert event.outcome == "Failed"
        assert event.connection_position is not None
        copy = event.format_support_details()
        assert f"Saved connection {event.connection_position}" not in copy
        assert "Telegram connection failed its check." in copy
    text = logs.path.read_text()
    for private in ("Private account", "local-bot-", "example.invalid", "123452:"):
        assert private not in text


@pytest.mark.asyncio
async def test_refresh_cancels_on_close_and_hides_results_after_configuration_change(
    managed,
):
    manager, _, _, _ = managed
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def verify(
        _api_id,
        _api_hash,
        _row,
        _channel,
        *,
        identity_cache=None,
        require_pin=True,
    ):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    manager.verifier = verify
    await manager.refresh_connections()
    await entered.wait()
    await manager.close()
    assert cancelled.is_set()
    assert not manager._check_tasks
    manager._checks_revision = 99
    assert "connection_check" not in (await manager.snapshot())["clients"][0]


@pytest.mark.asyncio
async def test_refresh_preserves_flood_wait_and_never_exposes_raw_error(managed):
    manager, runtime, _, _ = managed
    runtime.pool = SimpleNamespace(
        status=AsyncMock(return_value=()), defer_client=AsyncMock()
    )

    class FloodProblem(SettingsProblem):
        retry_after = 120

    problem = FloodProblem("Telegram temporarily limited verification")
    manager.verifier = AsyncMock(side_effect=problem)
    await manager.refresh_connections()
    for _ in range(100):
        if runtime.pool.defer_client.await_count:
            break
        await asyncio.sleep(0.01)
    row = (await manager.snapshot())["clients"][0]
    assert row["connection_check"] == "waiting"
    deadline = row["connection_retry_at"]
    assert manager.identity_cache.retry_at("storage-bot-123456") == deadline
    runtime.pool.defer_client.assert_awaited_once_with("storage-bot-123456", deadline)
    assert manager.verifier.await_count == 1
    await manager.close()
    manager._refresh_not_before = 0
    manager.verifier = AsyncMock(side_effect=RuntimeError("secret-token"))
    # Do not sleep through a persisted wait in this separate error-sanitization check.
    manager.identity_cache.retry_at = lambda _name: 0
    await manager.refresh_connections()
    await asyncio.gather(*manager._check_tasks)
    result = await manager.snapshot()
    assert result["clients"][0]["connection_check"] == "failed"
    assert "secret-token" not in json.dumps(result)


@pytest.mark.asyncio
async def test_refresh_obeys_existing_transfer_pool_wait_before_network_probe(managed):
    import time

    manager, runtime, _, _ = managed
    deadline = time.time() + 300
    runtime.pool = SimpleNamespace(
        status=AsyncMock(return_value=()),
        account_retry_at=AsyncMock(return_value=deadline),
    )
    manager.verifier = AsyncMock()
    await manager.refresh_connections()
    for _ in range(100):
        if runtime.pool.account_retry_at.await_count:
            break
        await asyncio.sleep(0.001)
    result = await manager.snapshot()
    assert result["clients"][0]["connection_check"] == "waiting"
    assert result["clients"][0]["connection_retry_at"] == deadline
    manager.verifier.assert_not_awaited()
    await manager.close()


@pytest.mark.asyncio
async def test_save_applies_connections_to_the_running_pool(managed):
    manager, runtime, settings, _ = managed
    runtime.pool = SimpleNamespace(
        reconfigure=AsyncMock(side_effect=lambda *_args, on_publish: on_publish())
    )
    row = (await manager.snapshot())["clients"][0]
    result = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {"id": row["id"], "label": "Main bot", "kind": "bot"},
                    {"label": "Second", "kind": "bot", "credential": SECOND_TOKEN},
                ],
            }
        )
    )
    assert settings.bot_tokens == (TOKEN, SECOND_TOKEN)
    assert settings.managed_revision == result["revision"] == 1
    bots, users = runtime.pool.reconfigure.await_args.args
    assert [identity for _, identity, _ in bots] == [
        "storage-bot-123456",
        "storage-bot-654321",
    ]
    assert users == []
    assert [client["label"] for client in result["active_clients"]] == [
        "Main bot",
        "Second",
    ]


@pytest.mark.asyncio
async def test_adding_a_bot_is_allowed_while_transfers_run(managed):
    manager, runtime, settings, _ = managed
    await runtime.transfers.registry.create("uploading")
    row = (await manager.snapshot())["clients"][0]
    clients = [{"id": row["id"], "label": row["label"], "kind": "bot"}]
    result = await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    *clients,
                    {"label": "Second", "kind": "bot", "credential": SECOND_TOKEN},
                ],
            }
        )
    )
    assert len(result["clients"]) == 2
    # Removing or disabling an account pending work may need still waits.
    with pytest.raises(SettingsProblem) as captured:
        await manager.save(
            SettingsChange.model_validate({"expected_revision": 1, "clients": clients})
        )
    assert captured.value.code == "SETTINGS_BUSY"
    assert settings.bot_tokens == (TOKEN, SECOND_TOKEN)


def change_main_bot(token, revision=0, **values):
    return SettingsChange.model_validate(
        {"expected_revision": revision, "main_bot": {"credential": token}} | values
    )


def main_bot_runtime(runtime, settings, *, imports=0, backup_token=None):
    """Record live changes to the Main Bot without starting Telegram."""
    applied = []

    async def apply():
        applied.append(settings.main_bot_token_value)

    runtime.main_bot = SimpleNamespace(
        apply=apply,
        retire=AsyncMock(),
        pending_imports=imports,
        check=AsyncMock(),
        status=lambda: {
            "state": "connected",
            "error": None,
            "display_name": None,
            "username": None,
        },
    )
    runtime.bot_mode = SimpleNamespace(active_imports=imports)
    runtime.replica = SimpleNamespace(backup_bot_token=lambda: backup_token)
    return applied


def saved_tokens(settings):
    saved = read_document(settings.resolved_data_dir)
    assert saved is not None and saved.main_bot is not None
    return (
        saved.main_bot.credential.get_secret_value(),
        [row.credential.get_secret_value() for row in saved.clients],
    )


async def test_saving_a_main_bot_applies_it_and_never_returns_the_token(managed):
    manager, runtime, settings, _ = managed
    applied = main_bot_runtime(runtime, settings)
    runtime.pool = SimpleNamespace(
        reconfigure=AsyncMock(side_effect=lambda *_args, on_publish: on_publish())
    )
    before = (await manager.snapshot())["main_bot"]
    assert before["saved"] is False and before["storage_client_id"] is None
    result = await manager.save(change_main_bot(SECOND_TOKEN))
    assert applied == [SECOND_TOKEN]
    assert saved_tokens(settings) == (SECOND_TOKEN, [TOKEN])
    assert settings.bot_tokens == (TOKEN,)
    assert result["revision"] == result["applied_revision"] == 1
    assert result["main_bot"]["saved"] is True
    assert SECOND_TOKEN not in json.dumps(result)
    with pytest.raises(SettingsProblem) as conflict:
        await manager.save(change_main_bot(TOKEN))
    assert conflict.value.code == "SETTINGS_CONFLICT"
    # Later connection changes keep the saved token.
    await manager.save(SettingsChange(expected_revision=1, api_id=4321))
    assert saved_tokens(settings)[0] == SECOND_TOKEN


@pytest.mark.parametrize("edited", ["main", "storage"])
async def test_one_edit_updates_a_bot_serving_both_roles(managed, edited):
    manager, runtime, settings, _ = managed
    settings.main_bot_token = SecretStr(TOKEN)  # From MAIN_BOT_TOKEN.
    applied = main_bot_runtime(runtime, settings, imports=1)
    row = (await manager.snapshot())["clients"][0]
    assert (await manager.snapshot())["main_bot"]["storage_client_id"] == row["id"]
    if edited == "main":
        change = change_main_bot(RENEWED_TOKEN)
    else:
        change = SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {
                        "id": row["id"],
                        "label": row["label"],
                        "kind": "bot",
                        "credential": RENEWED_TOKEN,
                    }
                ],
            }
        )
    await manager.save(change)  # Pending imports continue with the same bot.
    assert saved_tokens(settings) == (RENEWED_TOKEN, [RENEWED_TOKEN])
    assert settings.bot_tokens == (RENEWED_TOKEN,)
    assert applied == [RENEWED_TOKEN]


async def test_a_disabled_storage_bot_row_accepts_its_new_token(managed):
    manager, runtime, settings, _ = managed
    main_bot_runtime(runtime, settings)
    row = (await manager.snapshot())["clients"][0]
    await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {"id": row["id"], "label": "One", "kind": "bot", "enabled": False},
                    {"label": "Two", "kind": "bot", "credential": SECOND_TOKEN},
                ],
            }
        )
    )
    settings.main_bot_token = SecretStr(TOKEN)
    await runtime.transfers.registry.create("uploading")  # Unrelated drive work.
    await manager.save(change_main_bot(RENEWED_TOKEN, revision=1))
    assert saved_tokens(settings) == (RENEWED_TOKEN, [RENEWED_TOKEN, SECOND_TOKEN])


async def test_editing_an_unrelated_storage_bot_leaves_the_main_bot_alone(managed):
    manager, runtime, settings, _ = managed
    settings.main_bot_token = SecretStr(RENEWED_TOKEN)  # Rotated in the environment.
    main_bot_runtime(runtime, settings)
    row = (await manager.snapshot())["clients"][0]
    await manager.save(
        SettingsChange.model_validate(
            {
                "expected_revision": 0,
                "clients": [
                    {"id": row["id"], "label": "Renamed", "kind": "bot"},
                    {"label": "Two", "kind": "bot", "credential": SECOND_TOKEN},
                ],
            }
        )
    )
    saved = read_document(settings.resolved_data_dir)
    assert saved is not None and saved.main_bot is None
    assert settings.main_bot_token_value == RENEWED_TOKEN


async def test_switching_bots_asks_before_cancelling_its_pending_imports(managed):
    manager, runtime, settings, _ = managed
    settings.main_bot_token = SecretStr(TOKEN)
    main_bot_runtime(runtime, settings)
    await runtime.transfers.registry.create("uploading")  # Unrelated drive work.
    await manager.save(change_main_bot(SECOND_TOKEN))
    main_bot_runtime(runtime, settings, imports=2)
    third = "777777:" + "t" * 30
    with pytest.raises(SettingsProblem, match="cancel 2 pending") as asked:
        await manager.save(change_main_bot(third, revision=1))
    assert (asked.value.code, asked.value.status) == ("MAIN_BOT_IMPORTS_PENDING", 409)
    assert saved_tokens(settings)[0] == SECOND_TOKEN
    runtime.main_bot.retire.assert_not_awaited()
    agreed = {"credential": third, "cancel_imports": 2}
    await manager.save(change_main_bot(third, revision=1, main_bot=agreed))
    runtime.main_bot.retire.assert_awaited_once()
    assert saved_tokens(settings)[0] == third


async def test_turning_the_main_bot_off_and_on_survives_a_restart(managed):
    manager, runtime, settings, _ = managed
    settings.main_bot_token = SecretStr(TOKEN)  # From MAIN_BOT_TOKEN.
    main_bot_runtime(runtime, settings)
    off = SettingsChange.model_validate(
        {"expected_revision": 0, "main_bot": {"enabled": False}}
    )
    manager.verifier = AsyncMock(side_effect=AssertionError)  # Needs no Telegram.
    await manager.save(off)
    runtime.main_bot.retire.assert_awaited_once()
    assert saved_tokens(settings)[0] == TOKEN
    assert settings.managed_main_bot_enabled is False
    saved = read_document(settings.resolved_data_dir)
    assert saved is not None and saved.main_bot is not None
    assert saved.main_bot.enabled is False

    # A new token does not turn it on; that needs the owner's switch.
    manager.verifier = AsyncMock(return_value="storage-bot-123456")
    await manager.save(change_main_bot(SECOND_TOKEN, revision=1))
    assert settings.managed_main_bot_enabled is False
    on = SettingsChange.model_validate(
        {"expected_revision": 2, "main_bot": {"enabled": True}}
    )
    await manager.save(on)
    assert manager.verifier.await_count == 2  # Permissions are checked both times.
    assert settings.managed_main_bot_enabled is True
    assert saved_tokens(settings)[0] == SECOND_TOKEN
    runtime.main_bot.retire.assert_awaited_once()


async def test_turning_on_needs_a_token(managed):
    manager, _, _, _ = managed
    with pytest.raises(SettingsProblem, match="Add a token"):
        await manager.save(
            SettingsChange.model_validate(
                {"expected_revision": 0, "main_bot": {"enabled": True}}
            )
        )


async def test_a_main_bot_needs_permissions_and_a_role_of_its_own(managed):
    manager, runtime, settings, _ = managed
    main_bot_runtime(runtime, settings, backup_token="777777:" + "b" * 30)
    with pytest.raises(SettingsProblem, match="Channel Backup bot") as refused:
        await manager.save(change_main_bot("777777:" + "t" * 30))
    assert refused.value.code == "REPLICA_SAME_BOT"
    with pytest.raises(SettingsProblem, match="complete bot token") as invalid:
        await manager.save(change_main_bot("not-a-token"))
    assert invalid.value.status == 422

    async def no_rights(*_args, **_options):
        raise SettingsProblem("internal wording", code="CHANNEL_RIGHTS")

    manager.verifier = no_rights
    with pytest.raises(SettingsProblem, match="Post Messages and Delete Messages"):
        await manager.save(change_main_bot(SECOND_TOKEN))
    assert read_document(settings.resolved_data_dir) is None
    assert settings.main_bot_token_value is None


async def test_refresh_checks_the_main_bot_once(managed):
    manager, runtime, settings, _ = managed
    settings.main_bot_token = SecretStr(TOKEN)
    main_bot_runtime(runtime, settings)
    release = asyncio.Event()
    runtime.main_bot.check = AsyncMock(side_effect=release.wait)
    assert (await manager.refresh_connections())["main_bot"]["checking"] is True
    await manager.refresh_connections()
    release.set()
    await asyncio.gather(*manager._check_tasks)
    runtime.main_bot.check.assert_awaited_once()
    assert (await manager.snapshot())["main_bot"]["checking"] is False


async def test_a_bot_outside_the_channel_is_told_to_join_it(monkeypatch):
    native = NativeProbe()
    native.get_input_entity = AsyncMock(side_effect=ValueError("no such entity"))
    monkeypatch.setattr(
        management_module, "TelegramClient", lambda *_args, **_options: native
    )
    row = ManagedClient(
        id="main-bot", label="Main Bot", kind="bot", credential=SecretStr(TOKEN)
    )
    with pytest.raises(SettingsProblem) as refused:
        await verify_connection(12345, "a" * 32, row, -1001234567890)
    assert refused.value.code == "CHANNEL_RIGHTS"

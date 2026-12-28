from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict, SecretStr
from pymongo.errors import ConnectionFailure

from tests.support import settings_v2_3
from tests.support.mongo_fixtures import register_test_backend
from tests.support.recovery_fixtures import settings
from tgdrive.core import sizing
from tgdrive.core.governor import MANAGED
from tgdrive.recovery.recovery_file import NewerRecoveryFile
from tgdrive.replication import replica_settings
from tgdrive.replication.replica_activation import (
    _normalized_credentials,
    _restored_settings,
)
from tgdrive.replication.replica_settings import (
    bots_row,
    collect_credentials,
    credentials_from_snapshot,
    validate_recovery_settings,
)
from tgdrive.settings.managed_settings import (
    ManagedDocument,
    ManagedMainBot,
    apply_document,
    initial_clients,
    save_document,
    settings_row,
)
from tgdrive.settings.performance_preferences import (
    PerformancePreferences,
    PerformanceSettings,
)


@pytest.fixture
def mongo_backend(tmp_path, monkeypatch):
    return register_test_backend(monkeypatch, settings(tmp_path))


@pytest.mark.parametrize("capture", ["live", "snapshot"])
@pytest.mark.parametrize(
    "saved",
    [
        None,
        {"timezone": "UTC", "auto_preload": False},
        PerformancePreferences(timezone="UTC", cache_memory_bytes=0).model_dump(),
    ],
)
def test_recovery_credentials_ignore_governor_only_changes(
    tmp_path, mongo_backend, capture, saved
):
    configured = settings(tmp_path)
    records = {"settings": []}
    if saved is not None:
        row = {"_id": "performance-preferences", "document": saved}
        mongo_backend.db.settings.insert_one(row)
        records["settings"].append(row)
    runtime = SimpleNamespace(mongo=mongo_backend)

    def collect():
        return (
            collect_credentials(configured, runtime)
            if capture == "live"
            else credentials_from_snapshot(configured, records)
        )

    original = collect()
    for field in MANAGED.intersection(PerformancePreferences.model_fields):
        setattr(configured, field, (getattr(configured, field, None) or 1) + 1000)
    assert collect() == original


@pytest.mark.parametrize(
    "field,value",
    [
        ("timezone", "UTC"),
        ("auto_preload", False),
        ("upload_split_mib", 128),
        ("remote_download_concurrency", 7),
        ("cache_memory_bytes", 0),
    ],
)
def test_saved_recovery_policies_still_change_credentials(
    tmp_path, mongo_backend, field, value
):
    configured = settings(tmp_path)
    runtime = SimpleNamespace(mongo=mongo_backend)
    original = collect_credentials(configured, runtime)
    row = {"_id": "performance-preferences", "document": {field: value}}
    mongo_backend.db.settings.insert_one(row)
    current = collect_credentials(configured, runtime)
    assert current != original
    assert current["preferences"]["performance-preferences.json"][field] == value
    assert credentials_from_snapshot(configured, {"settings": [row]}) == current
    validate_recovery_settings(current)


def test_saved_authentication_changes_credentials_and_old_capsules_remain_valid(
    tmp_path, mongo_backend
):
    configured = settings(tmp_path)
    runtime = SimpleNamespace(mongo=mongo_backend)
    original = collect_credentials(configured, runtime)
    old = copy.deepcopy(original)
    old["preferences"]["performance-preferences.json"]["cache_disk_bytes"] += 1000
    validate_recovery_settings(old)
    document = ManagedDocument(
        revision=3,
        api_id=configured.api_id,
        api_hash=configured.api_hash,
        clients=initial_clients(configured),
    )
    document.clients[0].label = "Updated storage identity"
    document.clients[0].credential = SecretStr("765432:" + "z" * 24)
    save_document(configured.resolved_data_dir, document, 0)
    apply_document(configured, document)
    current = collect_credentials(configured, runtime)
    assert current != original
    assert current["bot_tokens"] == ["765432:" + "z" * 24]
    row = {"_id": "telegram", "document": json.loads(document.private_bytes())}
    assert credentials_from_snapshot(configured, {"settings": [row]}) == current


def test_backups_carry_the_environment_main_bot_and_allowed_users(tmp_path):
    configured = settings(tmp_path)
    token = "765432:" + "m" * 30
    configured.main_bot_token = SecretStr(token)
    configured.telegram_admin_ids_csv = "42,43"
    assert bots_row(configured, [])["document"] == {
        "avoid_temporary_copies": False,
        "main_bot": {"credential": token, "enabled": True},
        "allowed_users": [{"id": 42, "name": None}, {"id": 43, "name": None}],
    }

    # Saved values win, also when the owner removed everyone.
    main_bot = {"credential": "876543:" + "s" * 30, "enabled": False}
    document = json.loads(
        ManagedDocument(
            revision=3,
            api_id=configured.api_id,
            api_hash=configured.api_hash,
            clients=initial_clients(configured),
            main_bot=ManagedMainBot.model_validate(main_bot),
        ).private_bytes()
    )
    preferences = {"allowed_users": [], "avoid_temporary_copies": True}
    rows = [
        settings_row("telegram", document),
        settings_row("bot-preferences", preferences),
    ]
    assert bots_row(configured, rows)["document"] == preferences | {
        "main_bot": main_bot
    }
    # Version 2.3 refuses these fields in the credentials.
    credentials = credentials_from_snapshot(configured, {"settings": rows})
    assert "main_bot" not in credentials["managed_document"]
    assert set(credentials["preferences"]["bot-preferences.json"]) == {
        "folder_path",
        "site_url",
        "encrypt",
    }


def test_captured_recovery_policies_ignore_later_live_policy_changes(
    tmp_path, mongo_backend
):
    configured = settings(tmp_path)
    runtime = SimpleNamespace(mongo=mongo_backend)
    captured = {"_id": "performance-preferences", "document": {"timezone": "UTC"}}
    mongo_backend.db.settings.insert_one(captured)
    original = credentials_from_snapshot(configured, {"settings": [captured]})
    mongo_backend.db.settings.replace_one(
        {"_id": "performance-preferences"},
        {"_id": "performance-preferences", "document": {"timezone": "Europe/Paris"}},
    )
    assert credentials_from_snapshot(configured, {"settings": [captured]}) == original
    assert collect_credentials(configured, runtime) != original


def _saved_at(bound):
    """Give each setting that the owner saves its lowest, highest or empty value."""
    values: dict[str, int | None] = {}
    properties = PerformancePreferences.model_json_schema()["properties"]
    for name in properties.keys() - MANAGED:
        options = properties[name].get("anyOf", [properties[name]])
        if bound == "empty" and {"type": "null"} in options:
            values[name] = None
        for option in options:
            if bound in option:
                values[name] = option[bound]
    return PerformancePreferences.model_validate(values)


@pytest.mark.parametrize("environment", [None, 4])
@pytest.mark.parametrize("bound", ["minimum", "maximum", "empty"])
def test_version_2_3_can_read_settings_and_backups_of_this_version(
    tmp_path, mongo_backend, monkeypatch, bound, environment
):
    monkeypatch.setattr(
        sizing, "_sizes", sizing.choose(sizing.Server(32, 64 * 1024**3))
    )
    configured = settings(tmp_path)
    configured.max_concurrent_transfers = environment
    runtime = SimpleNamespace(mongo=mongo_backend)
    saved = _saved_at(bound)
    PerformanceSettings(configured, runtime)._write(saved)
    row = mongo_backend.db.settings.find_one({"_id": "performance-preferences"})
    settings_v2_3.PerformancePreferences.model_validate(row["document"])

    captured = collect_credentials(configured, runtime)
    assert credentials_from_snapshot(configured, {"settings": [row]}) == captured
    assert captured["preferences"].keys() == settings_v2_3.POLICIES.keys()
    for name, policy in captured["preferences"].items():
        settings_v2_3.POLICIES[name].model_validate(policy)

    # This version restores the real values, and 2.3 can open the restored drive too.
    catalog = {"storage_channel_id": configured.storage_channel}
    credentials = _normalized_credentials(configured, catalog, captured)
    manifest = {
        "candidate": {"credentials": credentials, "catalog": catalog},
        "settings_revision": 1,
    }
    restored = {
        item["_id"]: item for item in _restored_settings(configured, manifest, [row])
    }
    for name, model in settings_v2_3.POLICIES.items():
        model.model_validate(restored[name.removesuffix(".json")]["document"])
    mongo_backend.db.settings.replace_one(
        {"_id": row["_id"]}, restored[row["_id"]], upsert=True
    )
    read = PerformanceSettings(configured, runtime)._read()
    managed: set[str] = set(MANAGED)
    assert read.model_dump(exclude=managed) == saved.model_dump(exclude=managed)


def test_a_number_of_transfers_from_the_environment_stays_out_of_backups(
    tmp_path, mongo_backend
):
    configured = settings(tmp_path)
    configured.max_concurrent_transfers = 20
    captured = collect_credentials(configured, SimpleNamespace(mongo=mongo_backend))
    policy = captured["preferences"]["performance-preferences.json"]
    assert "max_concurrent_transfers" not in policy


@pytest.mark.parametrize("raw", [{"cache_memory_bytes": -1}, {"unknown": 1}])
def test_canonical_defaults_do_not_mask_invalid_saved_resource_values(
    tmp_path, mongo_backend, raw
):
    configured = settings(tmp_path)
    row = {"_id": "performance-preferences", "document": raw}
    mongo_backend.db.settings.insert_one(row)
    with pytest.raises(ValueError):
        collect_credentials(configured, SimpleNamespace(mongo=mongo_backend))
    with pytest.raises(ValueError):
        credentials_from_snapshot(configured, {"settings": [row]})


def test_settings_snapshot_keeps_labels_and_preferences_without_account_sessions(
    tmp_path, mongo_backend
):
    configured = settings(tmp_path)
    configured.string_sessions_csv = SecretStr("syntheticPremiumSession")
    document = ManagedDocument(
        revision=3,
        api_id=configured.api_id,
        api_hash=configured.api_hash,
        clients=initial_clients(configured),
    )
    document.clients[0].label = "Primary storage"
    save_document(configured.resolved_data_dir, document, 0)
    preferences = PerformancePreferences(
        timezone="UTC", cache_memory_bytes=0
    ).model_dump()
    mongo_backend.db.settings.insert_many(
        [
            {"_id": "performance-preferences", "document": preferences},
            {"_id": "bot-preferences", "document": {"encrypt": False}},
        ]
    )
    credentials = collect_credentials(configured, SimpleNamespace(mongo=mongo_backend))
    validate_recovery_settings(credentials)
    assert credentials["managed_document"]["clients"][0]["label"] == "Primary storage"
    assert all(
        client["kind"] == "bot" for client in credentials["managed_document"]["clients"]
    )
    assert "syntheticPremiumSession" not in str(credentials)
    assert (
        credentials["preferences"]["performance-preferences.json"]["timezone"] == "UTC"
    )
    assert credentials["preferences"]["bot-preferences.json"]["encrypt"] is False
    # A list that was never saved must not become a saved empty list on restore.
    rows = list(mongo_backend.db.settings.find({}))
    assert "allowed_users" not in bots_row(configured, rows)["document"]
    earlier = copy.deepcopy(credentials)
    earlier["preferences"]["bot-preferences.json"] = {
        "folder_path": None,
        "site_url": None,
        "encrypt": True,
    }
    validate_recovery_settings(earlier)
    users = [{"id": 7, "name": "Asha"}]
    mongo_backend.db.settings.replace_one(
        {"_id": "bot-preferences"},
        {"_id": "bot-preferences", "document": {"allowed_users": users}},
    )
    rows = list(mongo_backend.db.settings.find({}))
    assert bots_row(configured, rows)["document"]["allowed_users"] == users
    assert "mongodb_backup_key" not in credentials
    assert "mongodb_uri" not in credentials and "DATA_DIR" not in credentials


def test_credentials_collector_validates_private_policy_files(
    tmp_path, mongo_backend, monkeypatch
):
    configured = settings(tmp_path)
    collection = mongo_backend.db.settings
    collection.insert_one({"_id": "bot-preferences", "document": {"encrypt": "x"}})
    runtime = SimpleNamespace(mongo=mongo_backend)
    with pytest.raises(ValueError):
        collect_credentials(configured, runtime)
    collection.replace_one(
        {"_id": "bot-preferences"},
        {"_id": "bot-preferences", "document": {"unknown": "x"}},
    )
    with pytest.raises(ValueError):
        collect_credentials(configured, runtime)

    def unavailable(_query):
        raise ConnectionFailure("synthetic database access failure")

    monkeypatch.setattr(collection, "find_one", unavailable)
    with pytest.raises(ConnectionFailure):
        collect_credentials(configured, runtime)


@pytest.mark.parametrize(
    "damage",
    [
        "traversal",
        "unknown-policy",
        "missing-policy",
        "invalid-value",
        "coerced-api",
        "coerced-enabled",
        "coerced-main-bot",
    ],
)
def test_imported_settings_are_complete_allowlisted_and_strongly_typed(
    tmp_path, damage, mongo_backend
):
    value = collect_credentials(
        settings(tmp_path), SimpleNamespace(mongo=mongo_backend)
    )
    value = copy.deepcopy(value)
    if damage == "traversal":
        value["preferences"]["../secrets"] = {}
    elif damage == "unknown-policy":
        value["preferences"]["arbitrary.json"] = {}
    elif damage == "missing-policy":
        value["preferences"].pop("bot-preferences.json")
    elif damage == "invalid-value":
        value["preferences"]["bot-preferences.json"] = {"encrypt": "yes"}
    elif damage == "coerced-api":
        value["managed_document"]["api_id"] = True
    elif damage == "coerced-main-bot":
        value["managed_document"]["main_bot"] = {
            "credential": "765432:" + "m" * 30,
            "enabled": 1,
        }
    else:
        value["managed_document"]["clients"][0]["enabled"] = "yes"
    with pytest.raises(ValueError):
        validate_recovery_settings(value)


def test_setting_added_after_a_backup_was_made_keeps_the_backup_valid(
    tmp_path, mongo_backend, monkeypatch
):
    value = collect_credentials(
        settings(tmp_path), SimpleNamespace(mongo=mongo_backend)
    )
    older = copy.deepcopy(value)
    # Saved by a release that did not know these defaulted fields yet.
    older["managed_document"]["clients"][0].pop("runtime_name")
    older["preferences"]["bot-preferences.json"].pop("encrypt")
    validate_recovery_settings(older)

    class LaterPolicy(BaseModel):
        model_config = ConfigDict(extra="forbid")

    monkeypatch.setitem(replica_settings.POLICIES, "later.json", LaterPolicy)
    validate_recovery_settings(value)


def test_unknown_setting_is_named_as_newer_without_repeating_its_value(
    tmp_path, mongo_backend
):
    value = collect_credentials(
        settings(tmp_path), SimpleNamespace(mongo=mongo_backend)
    )
    value["managed_document"]["later_setting"] = "private-value"
    with pytest.raises(NewerRecoveryFile) as error:
        validate_recovery_settings(value)
    assert "newer TGDrive" in str(error.value)
    assert "private-value" not in str(error.value)

"""Bounded saved-domain settings carried inside encrypted recovery capsules."""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from tgdrive.core.governor import MANAGED
from tgdrive.settings.bot_settings import BotUploadPreferences, environment_users
from tgdrive.settings.managed_settings import (
    SETTINGS_BESIDE,
    ManagedDocument,
    initial_clients,
    read_document,
    saved_value,
)
from tgdrive.settings.performance_preferences import (
    PerformancePreferences,
    PerformanceSettings,
    readable_by_older_versions,
)

POLICIES = {
    "performance-preferences.json": PerformancePreferences,
    "bot-preferences.json": BotUploadPreferences,
}
# Every version 2 backup holds these. A policy added later is optional.
_FIRST_POLICIES = frozenset({"performance-preferences.json", "bot-preferences.json"})


# Only backups hold this row; a restore turns it into the usual settings.
BOTS_ROW = "backup-bots"


def _performance_defaults(settings):
    defaults = PerformanceSettings(settings, None).value.model_dump()
    # Recovery identity follows saved policy, not changing live resource budgets.
    defaults.update(
        {
            key: value
            for key, value in PerformancePreferences().model_dump().items()
            if key in MANAGED
        }
    )
    # Only a number that the owner saved belongs to the drive.
    defaults["max_concurrent_transfers"] = None
    # Older unsaved TTL was normalized to this default in recovery identities.
    defaults["cache_ttl_seconds"] = PerformancePreferences.model_fields[
        "cache_ttl_seconds"
    ].default
    return defaults


def portable_policy(filename, value):
    """Validate one saved policy and return it as older versions can read it."""
    policy = POLICIES[filename].model_validate(value).model_dump()
    if filename == "performance-preferences.json":
        return readable_by_older_versions(policy)
    return {key: value for key, value in policy.items() if key not in SETTINGS_BESIDE}


def _backup_document(document):
    """Keep what a restored drive needs in the form that 2.3 accepts."""
    # Account sessions are live account access, not necessary drive recovery data.
    clients = [row for row in document.clients if row.kind == "bot"]
    return document.model_copy(update={"clients": clients, "main_bot": None})


def bots_row(settings, rows):
    """The Main Bot and the Allowed Users of a drive, as one row of its backup.

    TGDrive 2.3 refuses unknown fields in the credentials but ignores this row, so
    it can still restore the backup. MAIN_BOT_TOKEN and TELEGRAM_ADMIN_IDS count
    while nothing is saved, because a new server may not have them.
    """
    saved = {row["_id"]: saved_value(row) for row in rows}
    main_bot = saved.get("telegram", {}).get("main_bot")
    if main_bot is None and (token := settings.main_bot_token_value):
        main_bot = {"credential": token, "enabled": settings.managed_main_bot_enabled}
    preferences = BotUploadPreferences.model_validate(saved.get("bot-preferences", {}))
    users = preferences.allowed_users
    if users is None:
        users = environment_users(settings) or None
    document: dict[str, Any] = {
        "avoid_temporary_copies": preferences.avoid_temporary_copies
    }
    if main_bot is not None:
        document["main_bot"] = main_bot
    if users is not None:
        document["allowed_users"] = [user.model_dump() for user in users]
    return {"_id": BOTS_ROW, "document": document}


def collect_credentials(settings, runtime):
    """Capture saved application policies, never deployment paths or DB URI.

    This synchronous snapshot should run in a worker thread. Schema validation
    and byte bounds apply to saved records; a malformed saved policy cannot
    silently be omitted from a claimed complete recovery capsule.
    """
    credentials = {
        "api_id": settings.api_id,
        "api_hash": settings.api_hash.get_secret_value(),
        "session_secret": settings.session_secret.get_secret_value(),
        "bot_tokens": list(settings.bot_tokens),
    }
    document = read_document(settings.resolved_data_dir)
    if document is None:
        document = ManagedDocument(
            revision=max(1, settings.managed_revision),
            api_id=settings.api_id,
            api_hash=settings.api_hash,
            clients=initial_clients(settings),
        )
    document = _backup_document(document)
    credentials["managed_document"] = json.loads(document.private_bytes())
    backend = runtime.mongo
    preferences = {}
    for filename, model in POLICIES.items():
        row = backend.db.settings.find_one({"_id": filename.removesuffix(".json")})
        raw = saved_value(row) if row else None
        if raw is None:
            if model is PerformancePreferences:
                raw = {}
            else:
                raw = BotUploadPreferences().model_dump()
        if model is PerformancePreferences:
            raw = _performance_defaults(settings) | raw
        preferences[filename] = portable_policy(filename, raw)
    credentials["preferences"] = preferences
    return credentials


def credentials_from_snapshot(settings, records):
    """Use the same captured database generation as the recovery catalog."""
    rows = {row["_id"]: saved_value(row) for row in records["settings"]}
    raw = rows.get("telegram")
    document = (
        ManagedDocument.model_validate(raw)
        if raw is not None
        else ManagedDocument(
            revision=max(1, settings.managed_revision),
            api_id=settings.api_id,
            api_hash=settings.api_hash,
            clients=initial_clients(settings),
        )
    )
    document = _backup_document(document)
    document = ManagedDocument.model_validate(json.loads(document.private_bytes()))
    credentials = {
        "api_id": settings.api_id,
        "api_hash": settings.api_hash.get_secret_value(),
        "session_secret": settings.session_secret.get_secret_value(),
        "bot_tokens": [
            client.credential.get_secret_value()
            for client in document.clients
            if client.enabled
        ],
        "managed_document": json.loads(document.private_bytes()),
        "preferences": {},
    }
    defaults = {
        "performance-preferences.json": _performance_defaults(settings),
        "bot-preferences.json": BotUploadPreferences().model_dump(),
    }
    for filename in POLICIES:
        value = defaults[filename] | rows.get(filename.removesuffix(".json"), {})
        credentials["preferences"][filename] = portable_policy(filename, value)
    validate_recovery_settings(credentials)
    return credentials


def _agrees(saved, parsed):
    """Saved fields must match exactly; fields an older file lacks may differ."""
    if isinstance(saved, dict):
        return isinstance(parsed, dict) and all(
            key in parsed and _agrees(value, parsed[key])
            for key, value in saved.items()
        )
    if isinstance(saved, list):
        return (
            isinstance(parsed, list)
            and len(saved) == len(parsed)
            and all(map(_agrees, saved, parsed, strict=True))
        )
    return type(saved) is type(parsed) and saved == parsed


def _validated(model, value):
    """Report a field from a later release by name instead of as damage."""
    from tgdrive.recovery.recovery_file import NewerRecoveryFile

    try:
        return model.model_validate(value)
    except ValidationError as error:
        if any(item["type"] == "extra_forbidden" for item in error.errors()):
            raise NewerRecoveryFile from None
        raise


def validate_recovery_settings(credentials):
    """Validate bounded application settings and optional database archive details.

    A setting added after a backup was made is simply absent from it and takes
    its default, so older backups stay restorable.
    """
    from tgdrive.recovery.recovery_file import NewerRecoveryFile

    if "managed_document" in credentials:
        raw = credentials["managed_document"]
        # PrivateModel normally allows coercion. Serialized capsules must carry
        # actual scalar types so booleans cannot impersonate API/revision IDs.
        if (
            not isinstance(raw, dict)
            or type(raw.get("api_id")) is not int
            or type(raw.get("revision")) is not int
            or type(raw.get("schema_version")) is not int
            or not isinstance(raw.get("clients"), list)
            or any(
                not isinstance(row, dict) or type(row.get("enabled", True)) is not bool
                for row in raw["clients"]
            )
        ):
            raise ValueError
        document = _validated(ManagedDocument, raw)
        if not _agrees(raw, json.loads(document.private_bytes())):
            raise ValueError
    if "preferences" in credentials:
        raw = credentials["preferences"]
        if not isinstance(raw, dict):
            raise ValueError
        if not set(raw) >= _FIRST_POLICIES:
            raise ValueError
        if set(raw) - set(POLICIES):
            raise NewerRecoveryFile
        for filename, value in raw.items():
            _validated(POLICIES[filename], value)

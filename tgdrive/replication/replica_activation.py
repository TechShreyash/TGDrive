"""Explicit, replayable channel recovery activation at an owned startup boundary.

Preparation never replaces a running catalog. Apply must run after the data-dir
and Mongo owner locks, before opening catalog/jobs/upload handles. The existing
MongoDB state and the replica journal are preserved before replacement; restored
sessions are never activated.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import os
import re
import secrets
import stat
import time
from contextlib import closing, suppress
from pathlib import Path

from bson import json_util
from pydantic import SecretStr
from pymongo.errors import PyMongoError

from tgdrive.core.config import Settings
from tgdrive.recovery.staged_snapshot import RecoveryResourceLimit
from tgdrive.recovery.stopping import check_stop, file_sha256
from tgdrive.replication.replica_settings import BOTS_ROW
from tgdrive.replication.replica_state import (
    PrivateRecoveryFileTooLarge,
    atomic_private,
    private_reader,
    read_legacy_value,
)
from tgdrive.replication.restore_switch import (
    begin_loading,
    begin_switch,
    discard_loading,
    finish_switch,
    load_rows,
    pending_restore,
)
from tgdrive.settings.bot_settings import BotUploadPreferences
from tgdrive.settings.managed_settings import (
    SETTINGS_BESIDE,
    ManagedClient,
    ManagedDocument,
    ManagedMainBot,
    SettingsProblem,
    credential_id,
    read_document,
    saved_value,
    settings_row,
)
from tgdrive.storage.capacity import (
    measure_capacity,
    probe_for_directory,
    require_headroom,
)
from tgdrive.storage.client_facts import client_facts
from tgdrive.storage.deletion_batches import continued_deletions
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.portable_catalog import COUNTER_FIELDS, PortableCatalog
from tgdrive.storage.store import ROOT_ID, SCHEMA_VERSION

logger = logging.getLogger(__name__)

MANIFEST = "channel-activation.json"
RESTORED_CHANNEL = "restored-channel.json"
APPLY_ATTEMPTS = 3
_MAX_STAGED_PATH_BYTES = 4096
_PHASES = {"prepared", "preserved", "installing", "applied"}
_MONGO_DOMAIN = ("nodes", "shares", "operations", "deletions", "preparations")
_MONGO_ARCHIVE = (
    *_MONGO_DOMAIN,
    "catalog",
    "settings",
    "jobs",
    "receipts",
    "bot_folders",
    "backups",
)


class ActivationError(SettingsProblem):
    def __init__(self, detail, *, code="RECOVERY_ACTIVATION_FAILED"):
        super().__init__(detail, code=code, status=409)


LEGACY_RECOVERY_RECORD_CODE = "LEGACY_RECOVERY_RECORD"
LEGACY_RECOVERY_RECORD_DETAIL = (
    "This pending recovery record uses an obsolete V1 inline format. "
    "Re-inspect the recovery channel or re-import a V2 recovery snapshot "
    "before activating."
)
LEGACY_RECOVERY_RECORD_ACTION = (
    "Re-inspect the recovery channel or re-import a V2 "
    "recovery snapshot before continuing."
)


def legacy_recovery_record_error() -> ActivationError:
    return ActivationError(
        LEGACY_RECOVERY_RECORD_DETAIL,
        code=LEGACY_RECOVERY_RECORD_CODE,
    )


def is_legacy_inline_candidate(candidate: object) -> bool:
    """Return True when a recovery candidate uses the removed V1 inline format."""
    return (
        isinstance(candidate, dict)
        and "staged" not in candidate
        and ("database" in candidate or "catalog" in candidate)
    )


def resource_error(reason):
    return ActivationError(
        reason + "; this resource rejection does not establish corruption. "
        "The record is preserved. Stop and preserve the "
        "old deployment. Separate fresh recovery requires an intact compatible "
        "archive. If none is available, no fallback is established; preserve this "
        "record. See docs/backup-recovery.md.",
        code="ACTIVATION_RESOURCE_LIMIT",
    )


_resource_error = resource_error


def _raw(value):
    return json_util.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def _digest(value):
    return hashlib.sha256(_raw(value)).hexdigest()


def _catalog_digest(metadata):
    """Differs once anything but the totals changed.

    A background count can still add to them after a very large change. It leaves
    ``totals_pending`` behind, so the digest is the same before and after it.
    """
    if "totals_pending" in metadata:
        totals = {"totals_pending", *COUNTER_FIELDS}
        metadata = {k: v for k, v in metadata.items() if k not in totals}
    return _digest(metadata)


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _document(credentials, revision):
    original = ManagedDocument.model_validate(credentials["managed_document"])
    labels = {
        row.credential.get_secret_value(): row.label
        for row in original.clients
        if row.kind == "bot"
    }
    clients = [
        ManagedClient(
            id=credential_id("bot", token),
            label=labels.get(token, f"Storage bot {index}"),
            kind="bot",
            credential=SecretStr(token),
        )
        for index, token in enumerate(credentials["bot_tokens"], 1)
    ]
    # A restored channel has different access requirements. Old credentials are
    # retained for owner review, but no old bot/Premium session is auto-enabled.
    identifiers = {row.id for row in clients}
    active = {row.credential.get_secret_value() for row in clients}
    for row in original.clients:
        if row.kind == "bot" and row.credential.get_secret_value() in active:
            continue
        identity = row.id
        if identity in identifiers:
            identity = (
                "recovered-"
                + hashlib.sha256(
                    (row.kind + row.credential.get_secret_value()).encode()
                ).hexdigest()[:24]
            )
        identifiers.add(identity)
        clients.append(
            row.model_copy(
                update={
                    "id": identity,
                    "enabled": False,
                    "runtime_name": None,
                }
            )
        )
    return ManagedDocument(
        revision=revision,
        api_id=credentials["api_id"],
        api_hash=SecretStr(credentials["api_hash"]),
        clients=clients,
    )


def _restored_main_bot(settings, bots):
    """The restored Main Bot, or this server's own, turned off.

    The original drive may still run with the same bot. Only one of them should
    import its files, so the owner decides when to turn it on here.
    """
    if saved := bots.get("main_bot"):
        return ManagedMainBot(credential=saved["credential"], enabled=False)
    if settings.main_bot_token_value:
        return ManagedMainBot(credential=settings.main_bot_token, enabled=False)
    return None


def _checked_settings(settings, catalog, credentials, document=None, *, revision=1):
    restoring = document is None
    if document is None:
        document = _document(credentials, revision)
    rows = [
        row
        for kind in ("bot", "user")
        for row in document.clients
        if row.kind == kind and row.enabled
    ]
    value = settings.model_dump(by_alias=True)
    value.update(
        {
            "STORAGE_CHANNEL": catalog["storage_channel_id"],
            "API_ID": document.api_id,
            "API_HASH": document.api_hash,
            "BOT_TOKENS": ",".join(
                row.credential.get_secret_value() for row in rows if row.kind == "bot"
            ),
            "STRING_SESSIONS": ",".join(
                row.credential.get_secret_value() for row in rows if row.kind == "user"
            ),
            "managed_revision": document.revision,
            "managed_client_ids": tuple(row.id for row in rows),
            "managed_client_labels": tuple(row.label for row in rows),
        }
    )
    main_bot = document.main_bot
    if restoring:
        value["SESSION_SECRET"] = credentials["session_secret"]
        main_bot = _restored_main_bot(settings, {})
        for filename, policy in credentials["preferences"].items():
            if filename == "performance-preferences.json":
                value.update({name.upper(): item for name, item in policy.items()})
    if main_bot is not None:
        value.update(
            MAIN_BOT_TOKEN=main_bot.credential,
            managed_main_bot_enabled=main_bot.enabled,
        )
    # Init values outrank managed/environment sources. This applies every Settings
    # validator and prevents model_copy from smuggling unvalidated credentials.
    return Settings(_env_file=None, **value)


def staged_path(settings, descriptor) -> Path:
    """Return where a saved index lies, refusing any path outside DATA_DIR."""
    if (
        not isinstance(descriptor, dict)
        or set(descriptor) != {"path", "sha256"}
        or not isinstance(descriptor["path"], str)
        or not isinstance(descriptor["sha256"], str)
        or re.fullmatch(r"[0-9a-f]{64}", descriptor["sha256"]) is None
    ):
        raise ValueError("Invalid staged recovery descriptor")
    relative = descriptor["path"]
    if (
        len(relative) > _MAX_STAGED_PATH_BYTES
        or len(relative.encode("utf-8")) > _MAX_STAGED_PATH_BYTES
    ):
        raise resource_error("Staged recovery path exceeds its 4096 UTF-8 byte limit")
    if (
        not relative
        or "\\" in relative
        or "\x00" in relative
        or any(part in {"", ".", ".."} for part in relative.split("/"))
        or Path(relative).is_absolute()
    ):
        raise ValueError("Unsafe staged recovery path")
    path = settings.resolved_data_dir
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink():
            raise ValueError("Unsafe staged recovery path")
    return path


def staged_source(settings, descriptor):
    """Bind a private, completed validation index to its immutable file digest."""
    from tgdrive.recovery.staged_snapshot import StagedSnapshot

    path = staged_path(settings, descriptor)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_mode & 0o077:
            raise ValueError("Staged recovery index must be a private regular file")
        if file_sha256(source) != descriptor["sha256"]:
            raise ValueError("Staged recovery index changed")
        snapshot = StagedSnapshot(path, digest=descriptor["sha256"])
        after = path.stat(follow_symlinks=False)
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("Staged recovery index changed")
    return snapshot


def has_staged_file(settings, descriptor) -> bool:
    """Return whether the local index of a restore still exists."""
    path = descriptor.get("path") if isinstance(descriptor, dict) else None
    return isinstance(path, str) and (settings.resolved_data_dir / path).is_file()


def staged_catalog(snapshot, channel):
    if channel != snapshot.catalog["storage_channel_id"] and snapshot.header[
        "replica"
    ] != {"channel": channel}:
        raise ValueError("Staged recovery has no mapping for the requested channel")
    return {
        "schema_version": SCHEMA_VERSION,
        "drive_id": snapshot.catalog["drive_id"],
        "revision": snapshot.catalog["revision"],
        "backed_up_revision": snapshot.catalog["revision"],
        "storage_channel_id": channel,
    }


def _normalized_credentials(settings, catalog, credentials):
    from tgdrive.replication.replica_settings import (
        portable_policy,
        validate_recovery_settings,
    )

    if not isinstance(credentials, dict) or set(credentials) != {
        "api_id",
        "api_hash",
        "session_secret",
        "bot_tokens",
        "managed_document",
        "preferences",
    }:
        raise ValueError("Invalid recovery credentials")
    validate_recovery_settings(credentials)
    if type(credentials["api_id"]) is not int:
        raise ValueError("Invalid recovery API identity")
    if not isinstance(credentials["bot_tokens"], list) or not all(
        isinstance(token, str) for token in credentials["bot_tokens"]
    ):
        raise ValueError("Invalid recovery bot credentials")
    checked = _checked_settings(settings, catalog, credentials)
    return {
        "api_id": checked.api_id,
        "api_hash": checked.api_hash.get_secret_value(),
        "session_secret": checked.session_secret.get_secret_value(),
        "bot_tokens": list(checked.bot_tokens),
        "managed_document": copy.deepcopy(credentials["managed_document"]),
        "preferences": {
            name: portable_policy(name, policy)
            for name, policy in credentials["preferences"].items()
        },
    }


def _candidate(settings, candidate):
    try:
        if not isinstance(candidate, dict):
            raise ValueError
        if is_legacy_inline_candidate(candidate):
            raise legacy_recovery_record_error()
        if "database" in candidate or candidate.get("complete") is not True:
            raise ValueError
        catalog = candidate["catalog"]
        if (
            not isinstance(catalog, dict)
            or catalog.get("schema_version") != SCHEMA_VERSION
        ):
            raise ValueError
        if (
            type(catalog.get("storage_channel_id")) is not int
            or catalog["storage_channel_id"] >= 0
        ):
            raise ValueError
        staged = staged_source(settings, candidate["staged"])
        if catalog != staged_catalog(staged, catalog["storage_channel_id"]):
            raise ValueError("Staged recovery metadata does not match its index")
        with closing(staged.records("settings")) as rows:
            check_recovery_key(settings, {"settings": rows})
        with closing(staged.records("jobs")) as rows:
            for row in rows:
                _history([row])
        catalog = copy.deepcopy(catalog)
        credentials = _normalized_credentials(
            settings, catalog, candidate["credentials"]
        )
        if credentials != _normalized_credentials(
            settings, catalog, staged.header["credentials"]
        ):
            raise ValueError("Staged recovery credentials do not match its index")
        token, key = candidate["token"], candidate["key"]
        _document(dict(credentials, bot_tokens=[token]), 1)
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", key):
            raise ValueError
        result = {
            "catalog": catalog,
            "credentials": credentials,
            "complete": True,
            "token": token,
            "key": key.lower(),
            "staged": copy.deepcopy(candidate["staged"]),
        }
        if "backup_config" in candidate:
            config = candidate["backup_config"]
            if (
                not isinstance(config, dict)
                or set(config) != {"channel", "token"}
                or type(config["channel"]) is not int
                or not -(1 << 63) <= config["channel"] < 0
                or config["channel"] == catalog["storage_channel_id"]
                or not isinstance(config["token"], str)
                or re.fullmatch(r"[1-9][0-9]{4,14}:[A-Za-z0-9_-]{20,}", config["token"])
                is None
            ):
                raise ValueError
            result["backup_config"] = copy.deepcopy(config)
        return result
    except ActivationError:
        raise
    except MemoryError:
        raise resource_error(
            "Pending activation could not fit available memory"
        ) from None
    except Exception:
        raise ActivationError(
            "Recovery activation data is invalid; nothing changed."
        ) from None


def check_recovery_key(settings, database):
    """A capsule key never rotates the deployment's encrypted-file key."""
    from tgdrive.core.encryption import fingerprint

    expected = next(
        (
            row.get("document", {}).get("fingerprint")
            for row in database.get("settings", [])
            if row.get("_id") == "encryption"
        ),
        None,
    )
    if expected != fingerprint(settings.encryption_key):
        raise ActivationError(
            "ENCRYPTION_KEY does not match the recovered drive. Restore the original "
            "deployment key before recovery; no catalog or settings were replaced."
        )


def _history(rows):
    from tgdrive.transfers.tasks import TransferRegistry, TransferStatus

    history = []
    registry = TransferRegistry()
    for row in rows:
        if row.get("archived") is True:
            if not isinstance(row.get("summary"), dict):
                raise ValueError("Invalid archived transfer history")
            history.append(copy.deepcopy(row))
            continue
        registry._load_record(row["_id"], copy.deepcopy(row["data"]))
        record = registry.get(row["_id"])
        if not record.history_visible:
            continue
        if record.status not in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
            record.status = TransferStatus.CANCELLED
            record.phase = "cancelled"
            record.finished_at = record.updated_at
        history.append(registry.history_archive(record))
    return history


def _mongo_empty(backend, session):
    root = backend.db.nodes.find_one({"_id": ROOT_ID}, session=session)
    return (
        bool(root and root.get("kind") == "folder" and root.get("parent_id") is None)
        and backend.db.nodes.count_documents({}, session=session) == 1
        and not any(
            backend.db[name].find_one({}, session=session)
            for name in _MONGO_DOMAIN
            if name != "nodes"
        )
    )


def _mongo_state(backend):
    def read(session):
        metadata = backend.db.catalog.find_one({"_id": "catalog"}, session=session)
        if metadata is None:
            if any(
                backend.db[name].find_one({}, session=session) for name in _MONGO_DOMAIN
            ):
                raise ActivationError(
                    "MongoDB contains orphaned catalog state; preserve and repair "
                    "it first."
                )
            return {"kind": "missing"}
        return {
            "kind": "mongodb",
            "drive_id": metadata.get("drive_id"),
            "revision": metadata.get("revision"),
            "channel": metadata.get("storage_channel_id"),
            "digest": _catalog_digest(metadata),
            "empty": _mongo_empty(backend, session),
        }

    return backend.transaction(read)


def _source(settings, backend=None):
    if backend is None:
        from tgdrive.storage.mongo import for_settings

        backend = for_settings(settings)
    return _mongo_state(backend)


def _compatible(expected, catalog):
    if (
        expected["kind"] == "mongodb"
        and not expected["empty"]
        and expected["drive_id"] != catalog["drive_id"]
    ):
        raise ActivationError(
            "This installation contains a different drive. "
            "Use a separate data directory."
        )


def _manifest_path(settings):
    return settings.resolved_data_dir / MANIFEST


def has_manifest(settings) -> bool:
    path = _manifest_path(settings)
    return path.exists() or path.is_symlink()


def _activation_identity(value):
    fields = (
        "candidate",
        "expected",
        "settings_revision",
        "settings_sha256",
        "backend",
        "mongodb_key_before_sha256",
    )
    return _digest({name: value[name] for name in fields})


def load_manifest(settings):
    path = _manifest_path(settings)
    if not has_manifest(settings):
        return None
    try:
        with private_reader(path) as source:
            value = read_legacy_value(source)
        if isinstance(value, dict) and is_legacy_inline_candidate(
            value.get("candidate")
        ):
            raise legacy_recovery_record_error()
        if (
            not isinstance(value, dict)
            or set(value)
            != {
                "version",
                "id",
                "candidate",
                "expected",
                "phase",
                "settings_revision",
                "settings_sha256",
                "backend",
                "mongodb_key_before_sha256",
            }
            or value["version"] != 1
            or value["phase"] not in _PHASES
        ):
            raise ValueError
        # An applied restore no longer needs its local index. The identity check
        # below still covers every field.
        if value["backend"] != "mongodb" or (
            value["phase"] != "applied"
            and _candidate(settings, value["candidate"]) != value["candidate"]
        ):
            raise ValueError
        fingerprint = value["mongodb_key_before_sha256"]
        if fingerprint is not None and (
            not isinstance(fingerprint, str)
            or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
        ):
            raise ValueError
        identity = _activation_identity(value)
        if value["id"] != identity or not isinstance(value["expected"], dict):
            raise ValueError
        if (
            type(value["settings_revision"]) is not int
            or value["settings_revision"] < 0
        ):
            raise ValueError
        return value
    except PrivateRecoveryFileTooLarge as error:
        raise resource_error(
            f"Pending activation exceeds the {error.maximum_bytes // 1024**2} MiB "
            "compatibility admission limit"
        ) from None
    except RecoveryResourceLimit:
        raise resource_error(
            "Pending activation exceeds provisional decoding limits"
        ) from None
    except MemoryError:
        raise resource_error(
            "Pending activation could not fit available memory"
        ) from None
    except Exception as error:
        if isinstance(error, ActivationError) and error.code in {
            "ACTIVATION_RESOURCE_LIMIT",
            "LEGACY_RECOVERY_RECORD",
        }:
            raise
        raise ActivationError(
            "The private activation record is invalid. Preserve it and repeat "
            "recovery inspection."
        ) from None


def _write(settings, value, *, outstanding_bytes=0):
    try:
        content = _raw(value)
        with io.BytesIO(content) as source:
            read_legacy_value(source)
    except PrivateRecoveryFileTooLarge, RecoveryResourceLimit, MemoryError:
        raise resource_error(
            "New activation record exceeds provisional decoding limits"
        ) from None
    atomic_private(
        _manifest_path(settings),
        content,
        min_free_bytes=settings.min_free_bytes,
        probe_directory=probe_for_directory(settings, settings.resolved_data_dir),
        outstanding_bytes=outstanding_bytes,
    )


def prepare_activation(settings, candidate, *, outstanding_bytes=0):
    """Persist intent only; current catalog/configuration remain untouched."""
    checked = _candidate(settings, candidate)
    existing = load_manifest(settings)
    if existing and existing["phase"] != "applied":
        if existing["candidate"] == checked:
            return existing["id"]
        raise ActivationError(
            "Another activation is pending. Restart and finish it before preparing "
            "another."
        )
    expected = _source(settings)
    _compatible(expected, checked["catalog"])
    document = read_document(settings.resolved_data_dir)
    value = {
        "version": 1,
        "candidate": checked,
        "expected": expected,
        "settings_revision": document.revision if document else 0,
        "settings_sha256": hashlib.sha256(document.private_bytes()).hexdigest()
        if document
        else None,
        "backend": "mongodb",
        "mongodb_key_before_sha256": None,
        "phase": "prepared",
    }
    value["id"] = _activation_identity(value)
    if existing:
        atomic_private(
            settings.resolved_data_dir / "recovery-archive" / existing["id"] / MANIFEST,
            _raw(existing),
            min_free_bytes=settings.min_free_bytes,
            probe_directory=probe_for_directory(settings, settings.resolved_data_dir),
            outstanding_bytes=outstanding_bytes,
        )
    _write(settings, value, outstanding_bytes=outstanding_bytes)
    return value["id"]


def effective_settings(settings):
    """Use recovery credentials before constructing pools and session managers."""
    value = load_manifest(settings)
    if value is None:
        restored = _read_restored_channel(settings)
        if (
            restored is None
            or restored[0] == settings.storage_channel
            or restored[1] not in {None, settings.storage_channel}
        ):
            return settings
        logger.warning(
            "STORAGE_CHANNEL still names the channel from before the restore. The "
            "restored channel is used; update STORAGE_CHANNEL in the deployment."
        )
        return settings.model_copy(update={"storage_channel": restored[0]})
    candidate = value["candidate"]
    try:
        document = None
        applied = value["phase"] == "applied"
        if applied:
            document = read_document(settings.resolved_data_dir)
        return _checked_settings(
            settings,
            candidate["catalog"],
            candidate["credentials"],
            document,
            revision=value["settings_revision"] + 1,
        )
    except DatabaseUnavailable:
        raise
    except Exception:
        raise ActivationError(
            "The activated connection settings are invalid. Preserve local state "
            "and repair the connection."
        ) from None


def _archive_dir(directory, identity):
    archive = directory
    for name in ("recovery-archive", identity):
        archive = archive / name
        if archive.is_symlink():
            raise ActivationError(
                "The recovery archive path is unsafe; nothing changed."
            )
    return archive


_ARCHIVE_CHUNK = 1024 * 1024


def _preserve_mongo(backend, archive, *, min_free_bytes=0, probe_directory=None):
    destination = archive / "mongodb-before.json"
    if destination.exists() or destination.is_symlink():
        # This archive was published with fsync + replace. Replaying preservation
        # only needs the same private-file checks, never a whole-archive read.
        fd = os.open(destination, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ActivationError("Recovery preservation requires private files.")
        finally:
            os.close(fd)
        return
    require_headroom(
        measure_capacity(archive, probe_directory=probe_directory),
        1,
        reserve_bytes=min_free_bytes,
    )
    temporary = archive / (".mongodb-preserve-" + secrets.token_hex(12))
    pending = bytearray()

    def flush(target):
        check_stop()
        for offset in range(0, len(pending), _ARCHIVE_CHUNK):
            chunk = bytes(pending[offset : offset + _ARCHIVE_CHUNK])
            require_headroom(
                measure_capacity(archive, probe_directory=probe_directory),
                len(chunk),
                reserve_bytes=min_free_bytes,
            )
            if target.write(chunk) != len(chunk):
                raise OSError("Incomplete recovery preservation write")
        pending.clear()

    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb", buffering=0) as target:
            # No store is open and this instance owns the database, so nothing
            # changes between these reads. A single transaction would not last.
            backend.check_owner()
            pending.extend(b"{")
            for index, name in enumerate(_MONGO_ARCHIVE):
                pending.extend(b"," if index else b"")
                pending.extend(json.dumps(name).encode() + b":[")
                with closing(backend.db[name].find({}).batch_size(1000)) as rows:
                    for row_index, row in enumerate(rows):
                        pending.extend(b"," if row_index else b"")
                        pending.extend(
                            json_util.dumps(row, separators=(",", ":")).encode()
                        )
                        if len(pending) >= _ARCHIVE_CHUNK:
                            flush(target)
                pending.extend(b"]")
            pending.extend(b"}")
            flush(target)
            os.fsync(target.fileno())
        backend.check_owner()
        os.replace(temporary, destination)
        _sync(archive)
    finally:
        temporary.unlink(missing_ok=True)


def _preserve(settings, value, backend):
    directory = settings.resolved_data_dir
    archive = _archive_dir(directory, value["id"])
    archive.mkdir(parents=True, exist_ok=True, mode=0o700)
    probe = probe_for_directory(settings, archive)
    atomic_private(
        archive / MANIFEST,
        _raw(value),
        min_free_bytes=settings.min_free_bytes,
        probe_directory=probe,
    )
    _preserve_mongo(
        backend,
        archive,
        min_free_bytes=settings.min_free_bytes,
        probe_directory=probe,
    )
    return archive


def _database_nodes(rows):
    from tgdrive.storage.reader_progress import validate_progress_state

    for row in rows:
        validate_progress_state(row)
        # Rebuild derived indexes; saved writer sessions never survive activation.
        values = {key: row[key] for key in ("upload_date", "trashed")}
        if row.get("starred"):
            values["starred"] = True
        if row["kind"] == "file":
            values.update(message_id=row["message_id"], size=row["size"])
            for key in ("parts", "sha256"):
                if row.get(key):
                    values[key] = row[key]
            for field in ("video_progress", "pdf_progress", "active_at"):
                if field in row:
                    values[field] = row[field]
            for key in ("poster", "thumbnail", "storyboard", "preview_failures"):
                if row.get(key) is not None:
                    values[key] = row[key]
            values |= client_facts(row)
        values["part_count"] = len(values.get("parts") or [None])
        yield PortableCatalog.node_document(
            row["_id"], row["parent_id"], row["name"], row["kind"], **values
        )


def _staged_nodes(snapshot, channel):
    remap = channel if channel != snapshot.catalog["storage_channel_id"] else None
    with closing(snapshot.nodes(remap)) as rows:
        yield from _database_nodes(rows)


def _check_unchanged(backend, value, before, session):
    """Refuse the switch if the live drive changed since it was prepared."""
    if before is None:
        current = {"kind": "missing"}
    else:
        current = {
            "kind": "mongodb",
            "drive_id": before.get("drive_id"),
            "revision": before.get("revision"),
            "channel": before.get("storage_channel_id"),
            "digest": _catalog_digest(before),
            "empty": _mongo_empty(backend, session),
        }
    if current != value["expected"]:
        raise ActivationError(
            "MongoDB metadata changed after recovery was prepared; nothing was "
            "replaced."
        )
    saved = backend.db.settings.find_one({"_id": "telegram"}, session=session)
    if (saved["revision"] if saved else 0) != value["settings_revision"]:
        raise ActivationError(
            "Connection settings changed after recovery was prepared; nothing "
            "was replaced."
        )
    digest = (
        hashlib.sha256(
            ManagedDocument.model_validate(saved_value(saved)).private_bytes()
        ).hexdigest()
        if saved
        else None
    )
    if digest != value["settings_sha256"]:
        raise ActivationError("Connection settings changed; nothing was replaced.")


def _restored_settings(settings, value, rows):
    """Return the settings rows of the restored drive with working connections."""
    from argon2 import PasswordHasher

    credentials = value["candidate"]["credentials"]
    desired = _document(credentials, value["settings_revision"] + 1)
    result = {row["_id"]: row for row in rows}
    bots = result.pop(BOTS_ROW, {}).get("document", {})
    # Saved, so MAIN_BOT_TOKEN cannot start the bot at a later restart either.
    desired.main_bot = _restored_main_bot(settings, bots)
    result["telegram"] = settings_row(
        "telegram", json.loads(desired.private_bytes()), revision=desired.revision
    )
    for filename, policy in credentials["preferences"].items():
        identity = filename.removesuffix(".json")
        if identity == "bot-preferences":
            beside = {key: bots[key] for key in SETTINGS_BESIDE if key in bots}
            beside.pop("main_bot", None)
            policy = BotUploadPreferences.model_validate(policy | beside).model_dump()
        # Keep the other fields of the row, such as the real number of transfers.
        result[identity] = result.get(identity, {}) | settings_row(identity, policy)
    document = dict(result.get("bootstrap", {}).get("document", {}))
    document.update(
        {
            "STORAGE_CHANNEL": value["candidate"]["catalog"]["storage_channel_id"],
            "SESSION_SECRET": credentials["session_secret"],
            "API_ID": desired.api_id,
            "API_HASH": desired.api_hash.get_secret_value(),
            "BOT_TOKENS": ",".join(credentials["bot_tokens"]),
            "STRING_SESSIONS": "",
            "MAIN_BOT_TOKEN": None,  # nosec B105 - token reset
            "ADMIN_PASSWORD_HASH": settings.admin_password_hash.get_secret_value()
            if settings.admin_password_hash
            else PasswordHasher().hash(settings.admin_password.get_secret_value()),
        }
    )
    document.pop("ADMIN_PASSWORD", None)
    result["bootstrap"] = {"_id": "bootstrap", "document": document}
    return list(result.values())


def _apply_mongo(settings, value, backend):
    """Load the restored rows beside the live ones, then switch to them."""
    current = backend.db.catalog.find_one({"_id": "catalog"})
    if current and current.get("replica_activation_id") == value["id"]:
        return
    candidate = value["candidate"]
    staged = staged_source(settings, candidate["staged"])

    def rows(name):
        with closing(staged.records(name)) as source:
            for row in source:
                if name == "jobs":
                    yield from _history([row])
                elif name == "shares":
                    yield dict(row, _id=row["id"])
                else:
                    yield row

    begin_loading(backend, value["id"])
    loaded = {
        name: load_rows(backend, value["id"], name, rows(name))
        for name in ("jobs", "bot_folders", "shares")
    }
    loaded["nodes"] = load_rows(
        backend,
        value["id"],
        "nodes",
        _staged_nodes(staged, candidate["catalog"]["storage_channel_id"]),
    )
    settings_rows = _restored_settings(settings, value, rows("settings"))
    with closing(staged.records("deletions")) as pending:
        deletions = continued_deletions(
            staged.catalog, pending, candidate["catalog"]["storage_channel_id"]
        )

    def switch(session):
        backend.fence(session)
        before = backend.db.catalog.find_one({"_id": "catalog"}, session=session)
        # Read and compare in the same fenced transaction that hides the old drive.
        _check_unchanged(backend, value, before, session)
        metadata = {
            "_id": "catalog",
            "schema_version": SCHEMA_VERSION,
            "drive_id": candidate["catalog"]["drive_id"],
            "revision": candidate["catalog"]["revision"],
            "backed_up_revision": candidate["catalog"]["revision"],
            "storage_channel_id": candidate["catalog"]["storage_channel_id"],
            "generation": (before or {}).get("generation", 0) + 1,
            "replica_activation_id": value["id"],
            **staged.counters,
            **deletions,
        }
        begin_switch(backend, value["id"], settings_rows, metadata, loaded, session)

    backend.transaction(switch)
    if finish_switch(backend) is None:
        raise DatabaseUnavailable("Another TGDrive uses this database now.")


def _check_connections(settings, value):
    current = read_document(settings.resolved_data_dir)
    revision = current.revision if current else 0
    digest = hashlib.sha256(current.private_bytes()).hexdigest() if current else None
    if revision != value["settings_revision"] or digest != value["settings_sha256"]:
        raise ActivationError(
            "Connection settings changed after recovery was prepared; "
            "nothing was replaced. Inspect recovery again."
        )


def _apply_phases(settings, value, backend):
    if value["phase"] in {"prepared", "preserved"}:
        _check_connections(settings, value)
        if _source(settings, backend) != value["expected"]:
            raise ActivationError(
                "Local metadata changed after recovery was prepared; nothing was "
                "replaced."
            )
        if value["phase"] == "prepared":
            _preserve(settings, value, backend)
            value["phase"] = "preserved"
            _write(settings, value)
        # This durable boundary authorizes replay after an interrupted MongoDB
        # step, with the previous state preserved above.
        value["phase"] = "installing"
        _write(settings, value)
    if value["phase"] == "installing":
        _apply_mongo(settings, value, backend)
        value["phase"] = "applied"
        _write(settings, value)


def apply_activation(settings, mongo_backend=None):
    """Apply once under startup ownership; any interrupted step is safe to replay."""
    value = load_manifest(settings)
    if value is None or value["phase"] == "applied":
        if mongo_backend is None:
            return False
        # A switch that has begun needs nothing from DATA_DIR, which may be gone.
        finished = finish_switch(mongo_backend)
        if pending_restore(mongo_backend):
            discard_loading(mongo_backend)
        return finished is not None
    if mongo_backend is None:
        raise ActivationError(
            "The configured recovery database is unavailable; no fallback was "
            "attempted."
        )
    for attempt in range(1, APPLY_ATTEMPTS + 1):
        try:
            # Also on a retry: a switch that has begun can only be finished. Its
            # separate collections may already be the live ones.
            if finish_switch(mongo_backend) == value["id"]:
                value["phase"] = "applied"
                _write(settings, value)
            _apply_phases(settings, value, mongo_backend)
            return True
        except (DatabaseUnavailable, PyMongoError) as error:
            # Another instance that took over must not be disturbed.
            mongo_backend.check_owner()
            logger.warning(
                "The restore could not continue (%s), attempt %s of %s",
                type(error).__name__,
                attempt,
                APPLY_ATTEMPTS,
            )
            if attempt < APPLY_ATTEMPTS:
                time.sleep(2**attempt)
    raise ActivationError(
        "MongoDB could not finish the restore. Nothing is lost, and the next start "
        "continues where it stopped. Check the MongoDB connection and its free "
        "space, then restart TGDrive."
    )


def _restored_channel_path(settings):
    return settings.resolved_data_dir / RESTORED_CHANNEL


def _read_restored_channel(settings):
    """Return which channel replaced which one, or ``None``."""
    try:
        with private_reader(_restored_channel_path(settings)) as source:
            value = json.loads(source.read())
        channel, replaced = value["storage_channel"], value["replaces"]
        if type(channel) is not int or type(replaced) not in {int, type(None)}:
            raise ValueError
        return channel, replaced
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as error:
        logger.warning(
            "%s cannot be read (%s) and is ignored",
            RESTORED_CHANNEL,
            type(error).__name__,
        )
        return None


def retire_activation(settings, replaces=None):
    """Remove the private files of a restore that is applied and open.

    MongoDB holds everything now. The record keeps credentials and its index is
    an unencrypted catalog. Only the new channel stays saved, for as long as the
    environment still names ``replaces``, the channel from before the restore.
    """
    value = load_manifest(settings)
    if value is None or value["phase"] != "applied":
        return
    channel = value["candidate"]["catalog"]["storage_channel_id"]
    earlier = _read_restored_channel(settings)
    if earlier and earlier[0] == replaces:
        replaces = earlier[1]
    if channel == replaces:
        _restored_channel_path(settings).unlink(missing_ok=True)
    else:
        atomic_private(
            _restored_channel_path(settings),
            json.dumps({"storage_channel": channel, "replaces": replaces}).encode(),
        )
    archived = _archive_dir(settings.resolved_data_dir, value["id"]) / MANIFEST
    archived.unlink(missing_ok=True)
    _manifest_path(settings).unlink()
    _sync(settings.resolved_data_dir)
    with suppress(OSError, ValueError, SettingsProblem):
        staged_source(settings, value["candidate"]["staged"]).path.unlink()


_staged_source = staged_source
_staged_catalog = staged_catalog
_load = load_manifest

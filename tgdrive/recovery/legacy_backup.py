"""Read backups written by TGDrive 2.0, 2.1 and 2.2.

2.0 and 2.1 used two other containers. Their content is first rewritten as a
version 2 file and then takes the same path as every other backup. All three
releases used catalog schema 4. Staging upgrades those rows one at a time, with
the same result as the upgrade of an existing database on its first start.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bson import json_util

from tgdrive.recovery.recovery_file import LEGACY_MAGICS, sanitize_database
from tgdrive.replication.replica_settings import POLICIES, credentials_from_snapshot
from tgdrive.storage.capacity import probe_for_directory
from tgdrive.storage.catalog_common import RECORD_RETENTION, expiry_date
from tgdrive.storage.catalog_shares import EXPIRED_SHARE_RETENTION
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import SCHEMA_VERSION
from tgdrive.storage.upgrade import OLD_SCHEMA

DATABASE_MAGIC, CHANNEL_MAGIC = LEGACY_MAGICS
# 2.0 and 2.1 never wrote a larger channel backup. It is one JSON document.
MAX_CHANNEL_BACKUP_BYTES = 64 * 1024**2
MAX_LINE_BYTES = 32 * 1024**2
_JSON_OPTIONS = json_util.JSONOptions(tz_aware=True)


def is_old_catalog(row: Any) -> bool:
    return isinstance(row, dict) and row.get("schema_version") == OLD_SCHEMA


def upgraded_row(collection: str, row: dict[str, Any]) -> dict[str, Any]:
    """Return a schema-4 record as the current catalog stores it."""
    if not isinstance(row, dict):
        raise ValueError("Invalid recovery database document")
    expires = datetime.now(UTC) + RECORD_RETENTION
    if collection == "catalog":
        return row | {"schema_version": SCHEMA_VERSION, "upgraded_from": OLD_SCHEMA}
    if collection == "nodes":
        if row["parent_id"] is None:
            return row | {"tokens": [], "group": "folder"}
        return row | PortableCatalog.name_fields(row["name"], row["kind"])
    if collection == "shares" and row["expires_at"] is not None:
        expires = expiry_date(row["expires_at"]) + EXPIRED_SHARE_RETENTION
        return {"expire_at": expires} | row
    if collection == "preparations" or (
        collection == "deletions" and row["state"] == "completed"
    ):
        return {"expire_at": expires} | row
    if collection == "settings" and row["_id"] == "bootstrap":
        document = dict(row["document"])
        document.pop("MONGODB_BACKUP_KEY", None)
        return row | {"document": document}
    return row


def upgraded_credentials(credentials: Any) -> Any:
    """Drop what only the older releases used; everything else stays checked."""
    if not isinstance(credentials, dict):
        return credentials
    result = {
        name: value
        for name, value in credentials.items()
        if name not in {"mongodb_backup_key", "mongodb_archive"}
    }
    if isinstance(result.get("preferences"), dict):
        result["preferences"] = {
            name: value
            for name, value in result["preferences"].items()
            if name in POLICIES
        }
    return result


def _constant(_value):
    raise ValueError("Non-finite recovery number")


def _rewrap_database(source, writer, settings) -> None:
    """Rewrite one record per line, as 2.0 and 2.1 saved the main channel."""
    from tgdrive.recovery.mongo_backup import COLLECTIONS

    def line():
        raw = source.readline(MAX_LINE_BYTES + 1)
        if not raw or len(raw) > MAX_LINE_BYTES:
            raise ValueError("Incomplete or oversized recovery record")
        return json_util.loads(
            raw, json_options=_JSON_OPTIONS, parse_constant=_constant
        )

    header = line()
    if header["format"] != "tgdrive-mongodb" or header["version"] != 1:
        raise ValueError("Invalid recovery header")
    writer.write(b'{"format":"tgdrive-backup","version":2,"complete":true,')
    writer.write(b'"replica":null,"created_at":')
    writer.json(header["created_at"].astimezone(UTC).isoformat(timespec="seconds"))
    writer.write(b',"database":{')
    counts = dict.fromkeys(COLLECTIONS, 0)
    waiting, settings_rows = list(COLLECTIONS), []

    def open_collection(name):
        # The collections follow each other in a fixed order.
        if name not in waiting:
            raise ValueError("Unknown or repeated recovery collection")
        while waiting:
            following = waiting.pop(0)
            if following != COLLECTIONS[0]:
                writer.write(b"],")
            writer.json(following)
            writer.write(b":[")
            if following == name:
                return

    current, written = None, 0
    while not (record := line()).get("complete"):
        name, row = record["collection"], record["document"]
        if name != current:
            open_collection(name)
            current, written = name, 0
        counts[name] += 1
        if name == "sessions":
            continue
        if name == "settings":
            # The same private values are left out as in a current backup.
            [row] = sanitize_database({"settings": [row]})["settings"]
            settings_rows.append(row)
        if written:
            writer.write(b",")
        writer.json(row)
        written += 1
    if record["counts"] != counts or source.read(1):
        raise ValueError("The recovery records are incomplete")
    if waiting:
        open_collection(waiting[-1])
    writer.write(b']},"credentials":')
    writer.json(credentials_from_snapshot(settings, {"settings": settings_rows}))
    writer.write(b"}")


def _rewrap_channel(source, writer) -> None:
    """Rewrite the two catalogs that 2.0 and 2.1 saved in the backup channel."""
    from tgdrive.replication.replica_state import files_in, parts_in

    value = json.loads(source.read(), parse_constant=_constant)
    if (
        value["format"] != "tgdrive-replica"
        or value["version"] != 1
        or value["complete"] is not True
    ):
        raise ValueError("Invalid recovery bundle")
    catalog, replica = value["catalog"], value["replica_catalog"]
    copies = {node["id"]: node for node in files_in(replica)}
    messages: dict[str, int] = {}
    for node in files_in(catalog):
        for old, new in zip(
            parts_in(node), parts_in(copies.pop(node["id"])), strict=True
        ):
            known = messages.setdefault(str(old["message_id"]), new["message_id"])
            if known != new["message_id"]:
                raise ValueError("Conflicting recovery file location")
    if copies:
        raise ValueError("Recovery catalogs contain different files")

    def rows(name, identity):
        return [dict(row, _id=row[identity]) for row in catalog.get(name, [])]

    database: dict[str, list] = {
        "catalog": [
            {
                "_id": "catalog",
                "generation": 1,
                **{
                    name: catalog[name]
                    for name in (
                        "schema_version",
                        "drive_id",
                        "revision",
                        "backed_up_revision",
                        "storage_channel_id",
                    )
                },
            }
        ],
        "nodes": PortableCatalog.mongo_nodes(catalog),
        "shares": rows("shares", "id"),
        "operations": rows("operations", "operation_id"),
        "deletions": rows("deletions", "id"),
        "preparations": rows("folder_preparations", "request_id"),
    }
    for name in (
        "settings",
        "identities",
        "sessions",
        "jobs",
        "receipts",
        "bot_folders",
        "backups",
    ):
        database[name] = []
    writer.json(
        {
            "format": "tgdrive-backup",
            "version": 2,
            "complete": True,
            "created_at": value["created_at"],
            "database": database,
            "replica": {
                "channel": replica["storage_channel_id"],
                "messages": messages,
            },
            "credentials": value["credentials"],
        }
    )


def rewrap(magic: bytes, plaintext: Path, settings, *, outstanding_bytes=0) -> None:
    """Replace authenticated older content with the same drive as version 2."""
    from tgdrive.recovery.snapshot_stream import _Writer

    descriptor, filename = tempfile.mkstemp(
        prefix=".recovery-older-", dir=plaintext.parent
    )
    temporary = Path(filename)
    try:
        with (
            plaintext.open("rb") as source,
            os.fdopen(descriptor, "wb", buffering=0) as target,
        ):
            writer = _Writer(
                target,
                plaintext.parent,
                settings.min_free_bytes,
                None,
                probe_directory=probe_for_directory(settings, plaintext.parent),
                outstanding_bytes=outstanding_bytes,
            )
            if magic == DATABASE_MAGIC:
                _rewrap_database(source, writer, settings)
            else:
                _rewrap_channel(source, writer)
            writer.flush()
            os.fsync(target.fileno())
        os.replace(temporary, plaintext)
    finally:
        temporary.unlink(missing_ok=True)

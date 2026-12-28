"""Rows of files that do not exist, for listings and searches in very large drives.

Only for a separate test database: the files have no bytes in Telegram. Every check
in ``open_test_database`` must pass before anything is written.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

from pymongo import MongoClient
from pymongo.database import Database

from tgdrive.core.config import get_settings
from tgdrive.storage.portable_catalog import PortableCatalog

DATABASE_PREFIX = "tgdrive_benchmark"
IDENTITY = "benchmarkrow"
#: IDs are unique text, so a range over the ID index finds exactly these rows.
AFTER = IDENTITY[:-1] + "x"
SYNTHETIC = {"$gte": IDENTITY, "$lt": AFTER}
LARGE_FOLDER = IDENTITY + "large"
DEPTH = 80
BATCH = 5000
WORDS = (
    *("report", "photo", "invoice", "summer", "video", "backup", "final", "draft"),
    *("music", "lecture", "project", "trip", "family", "scan", "notes", "budget"),
    *("chapter", "season", "episode"),
)
ENDINGS = ("jpg", "png", "mp4", "pdf", "docx", "zip", "mp3", "txt", "mkv", "csv")


def open_test_database(uri: str, name: str) -> tuple[MongoClient[Any], Database[Any]]:
    """Open the test database, or refuse everything that could be a real drive."""
    if not name.startswith(DATABASE_PREFIX):
        raise SystemExit(
            f"Refused: set MONGODB_DATABASE of the test drive to a name that starts "
            f"with {DATABASE_PREFIX}. This keeps your real drive safe."
        )
    client: MongoClient[Any] = MongoClient(uri, tz_aware=True)
    try:
        check_test_database(client[name])
    except BaseException:
        client.close()
        raise
    return client, client[name]


def check_test_database(db: Database[Any]) -> None:
    if db.catalog.find_one({"_id": "catalog"}) is None:
        raise SystemExit("Refused: start TGDrive once with this empty database first.")
    # A running app renews its ownership; a stopped one removes it or lets it expire.
    recently = datetime.now(UTC) - timedelta(minutes=1)
    if db.runtime.find_one({"_id": "owner", "expires_at": {"$gt": recently}}):
        raise SystemExit("Refused: stop TGDrive, wait two minutes and repeat this.")
    others = [{"_id": {"$lt": IDENTITY}}, {"_id": {"$gte": AFTER}}]
    if db.nodes.find_one({"kind": "file", "$or": others}):
        raise SystemExit("Refused: this drive holds files that are not synthetic.")


def rows(count: int, root: str):
    """``count`` items: a fifth in one folder, the rest in many, and one deep path."""
    chance = random.Random(7)  # noqa: S311 - the same drive on every run
    document = PortableCatalog.node_document
    folders = [LARGE_FOLDER]
    yield document(LARGE_FOLDER, root, "benchmark large folder", "folder")
    parent = LARGE_FOLDER
    for level in range(DEPTH):
        identity = f"{IDENTITY}level{level}"
        yield document(identity, parent, f"level {level}", "folder")
        parent = identity
    for number in range(count):
        parent = LARGE_FOLDER if number % 5 == 0 else chance.choice(folders)
        name = f"{chance.choice(WORDS)} {chance.choice(WORDS)} {number}"
        if number % 25 == 1:
            identity = f"{IDENTITY}d{number}"
            yield document(identity, chance.choice(folders[-200:]), name, "folder")
            folders.append(identity)
        else:
            yield document(
                f"{IDENTITY}f{number}",
                parent,
                f"{name}.{chance.choice(ENDINGS)}",
                "file",
                size=chance.randrange(1000, 9_000_000),
                message_id=10_000_000 + number,
                sha256="0" * 64,
            )


def _count(db: Database[Any], files: int, folders: int, size: int) -> None:
    change = {
        "files": files,
        "folders": folders,
        "total_bytes": size,
        "revision": 1,
        "backed_up_revision": 1,
        "generation": 1,
    }
    db.catalog.update_one({"_id": "catalog"}, {"$inc": change})


def grow(db: Database[Any], items: int) -> int:
    """Replace earlier synthetic rows with ``items`` new ones."""
    shrink(db)
    root = db.nodes.find_one({"parent_id": None}, {"_id": 1})
    if root is None:
        raise SystemExit("Refused: this database holds no drive.")
    batch: list[dict[str, Any]] = []
    files = folders = size = 0

    def save() -> None:
        nonlocal files, folders, size
        if not batch:
            return
        db.nodes.insert_many(batch, ordered=False)
        added = sum(row["kind"] == "file" for row in batch)
        _count(db, added, len(batch) - added, sum(row["size"] for row in batch))
        files, folders = files + added, folders + len(batch) - added
        batch.clear()

    for row in rows(items, root["_id"]):
        batch.append(row)
        if len(batch) == BATCH:
            save()
    save()
    return files + folders


def shrink(db: Database[Any]) -> int:
    """Remove every synthetic row, also after an interrupted ``grow``."""
    removed = 0
    while batch := list(
        db.nodes.find({"_id": SYNTHETIC}, {"kind": 1, "size": 1}).limit(BATCH)
    ):
        db.nodes.delete_many({"_id": {"$in": [row["_id"] for row in batch]}})
        files = sum(row["kind"] == "file" for row in batch)
        size = sum(row.get("size") or 0 for row in batch)
        _count(db, -files, files - len(batch), -size)
        removed += len(batch)
    return removed


def connection_settings() -> tuple[str, str]:
    """The settings of the test drive, read the way TGDrive reads them."""
    settings = get_settings()
    return settings.mongodb_uri.get_secret_value(), settings.mongodb_database

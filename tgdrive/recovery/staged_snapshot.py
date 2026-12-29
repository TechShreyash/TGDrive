"""Validate authenticated V2 plaintext without building a catalog in memory.

SQLite is a private, disposable validation index, never the drive's catalog.
Callers must authenticate the complete encrypted file before passing plaintext.
"""

from __future__ import annotations

import math
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from itertools import islice
from pathlib import Path

import ijson
from bson import BSON
from bson.codec_options import CodecOptions
from bson.errors import InvalidDocument

from tgdrive.core.errors import CorruptStoreError
from tgdrive.recovery.recovery_file import (
    NewerRecoveryFile,
    decode_recovery_object,
    validate_catalog_record,
)
from tgdrive.recovery.stopping import check_stop, file_sha256, stoppable_queries
from tgdrive.storage.capacity import measure_capacity, require_headroom
from tgdrive.storage.deletion_batches import batched_count, validate_batch
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import (
    ROOT_ID,
    _FileNode,
    _name_key,
    _strict_int,
    _validate_id,
    _validate_timestamp,
)

# MongoDB already limits individual BSON documents to 16 MiB. Extended JSON
# may expand binary data, so its per-record allowance is larger. Neither limit
# restricts the number of records or total catalog size.
MAX_BSON_BYTES = 16 * 1024**2
MAX_VALUE_BYTES = 32 * 1024**2
MAX_TOKEN_BYTES = MAX_VALUE_BYTES
# An item takes at least 8 bytes in BSON, so every document that MongoDB can hold
# fits. A lower limit once let one large folder upload stop all backups.
MAX_VALUE_ITEMS = MAX_BSON_BYTES // 8
MAX_NESTING = 128
_PLAIN_EVENTS = frozenset({"string", "number", "boolean", "null"})
READ_BYTES = 64 * 1024
# How often staging measures the free space and asks whether to stop.
CHECK_EVERY_BYTES = 1024 * 1024
CHECK_EVERY_RECORDS = 1000
# A part that Telegram no longer has still needs a message ID in a restored
# catalog. These stand-ins lie far above any real channel message, so opening
# the file reports a missing part and can never show another file's bytes.
MISSING_MESSAGE_TOP = 2**31 - 1
MISSING_MESSAGE_FLOOR = 2**31 - 2**24
PREVIEW_FIELDS = ("poster", "thumbnail", "storyboard")
# Every version 2 file holds these. Collections added later are optional.
_FIRST_COLLECTIONS = frozenset(
    {
        "catalog",
        "nodes",
        "shares",
        "operations",
        "deletions",
        "preparations",
        "settings",
        "identities",
        "sessions",
        "jobs",
        "receipts",
        "bot_folders",
        "backups",
    }
)
_BSON_OPTIONS = CodecOptions(tz_aware=True)
_REQUIRED = {
    "format",
    "version",
    "complete",
    "created_at",
    "database",
    "replica",
    "credentials",
}
_SCHEMA = """
CREATE TABLE documents (
    sequence INTEGER PRIMARY KEY, collection TEXT NOT NULL,
    identity BLOB NOT NULL, document BLOB NOT NULL,
    UNIQUE(collection, identity)
);
CREATE INDEX collection_rows ON documents(collection, sequence);
CREATE TABLE nodes (
    id TEXT PRIMARY KEY, parent TEXT, kind TEXT NOT NULL, name_key TEXT NOT NULL,
    trashed INTEGER NOT NULL, size INTEGER NOT NULL, reachable INTEGER DEFAULT 0,
    hidden INTEGER DEFAULT 0
);
CREATE INDEX node_parents ON nodes(parent);
CREATE UNIQUE INDEX sibling_names ON nodes(parent, name_key) WHERE trashed = 0;
CREATE TABLE messages (node TEXT NOT NULL, message INTEGER NOT NULL,
    PRIMARY KEY(node, message));
CREATE INDEX source_messages ON messages(message);
CREATE TABLE mappings (source INTEGER PRIMARY KEY, destination INTEGER UNIQUE);
CREATE TABLE missing (source INTEGER PRIMARY KEY, stand_in INTEGER UNIQUE);
CREATE TABLE shares (id TEXT PRIMARY KEY, node TEXT NOT NULL, hash TEXT UNIQUE);
CREATE TABLE operations (id TEXT PRIMARY KEY, node TEXT UNIQUE);
CREATE TABLE deletions (id TEXT PRIMARY KEY, root TEXT, active INTEGER,
    batched INTEGER);
CREATE UNIQUE INDEX deletion_roots ON deletions(root) WHERE active = 1;
CREATE TABLE deletion_messages (deletion TEXT, message INTEGER,
    PRIMARY KEY(deletion, message));
CREATE TABLE deletion_batches (deletion TEXT, bucket INTEGER,
    PRIMARY KEY(deletion, bucket));
CREATE TABLE preparations (id TEXT PRIMARY KEY);
CREATE TABLE queue (id TEXT PRIMARY KEY);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value BLOB NOT NULL);
"""


class RecoveryResourceLimit(ValueError):
    """JSON admission exceeded a bounded decoder resource allowance."""


def is_missing_message(message_id) -> bool:
    return message_id >= MISSING_MESSAGE_FLOOR


def missing_stand_in(index) -> int:
    """Return the message ID that replaces the ``index``-th missing part."""
    stand_in = MISSING_MESSAGE_TOP - index
    if stand_in < MISSING_MESSAGE_FLOOR:
        raise ValueError("Too many files are missing in Telegram to list")
    return stand_in


def relocate_file(node, locate):
    """Return a node at the message IDs ``locate`` gives, without changing it.

    A missing preview is left out, because TGDrive can draw a new one. A missing
    file part keeps a stand-in, so the owner still sees which file it was.
    """
    if node["kind"] != "file":
        return node
    moved = {**node, "message_id": locate(node["message_id"])}
    if node.get("parts"):
        moved["parts"] = [
            {**part, "message_id": locate(part["message_id"])} for part in node["parts"]
        ]
    for key in PREVIEW_FIELDS:
        if node.get(key):
            message = locate(node[key]["message_id"])
            if is_missing_message(message):
                del moved[key]
            else:
                moved[key] = {**node[key], "message_id": message}
    return moved


def _pack(value):
    raw = BSON.encode(value)
    if len(raw) > MAX_BSON_BYTES:
        raise ValueError("Recovery document exceeds MongoDB's 16 MiB limit")
    return raw


def _unpack(raw):
    return BSON(raw).decode(codec_options=_BSON_OPTIONS)


class _DiskBudget:
    def __init__(
        self, directory, min_free_bytes, *, probe_directory=None, outstanding_bytes=0
    ):
        self.directory = directory
        self.minimum = _strict_int(min_free_bytes, "min_free_bytes")
        self.probe_directory = probe_directory
        self.outstanding_bytes = outstanding_bytes
        self.bytes = self.records = 0
        self.check(force=True)

    def check(self, added_bytes=0, *, force=False):
        self.bytes += added_bytes
        self.records += 1
        if (
            force
            or self.bytes >= CHECK_EVERY_BYTES
            or self.records >= CHECK_EVERY_RECORDS
        ):
            check_stop()
            try:
                require_headroom(
                    measure_capacity(
                        self.directory, probe_directory=self.probe_directory
                    ),
                    max(added_bytes, READ_BYTES),
                    reserve_bytes=self.minimum,
                    outstanding_bytes=self.outstanding_bytes,
                )
            except OSError as error:
                raise OSError(
                    "Not enough temporary space or unavailable recovery capacity; "
                    "check the backing-capacity probe and free space, then retry"
                ) from error
            self.bytes = self.records = 0


def _write_many(db, statement, rows, budget):
    source = iter(rows)
    while batch := list(islice(source, 256)):
        budget.check(len(batch) * 256)
        db.executemany(statement, batch)


class _Reader:
    """Stop a decoder accumulating an enormous token before it emits an event."""

    def __init__(self, source):
        self.source = source
        self.position = self.checkpoint = 0

    def read(self, size=-1):
        if size == 0:
            return b""
        remaining = MAX_TOKEN_BYTES - (self.position - self.checkpoint)
        if remaining <= 0:
            raise RecoveryResourceLimit(
                "Recovery JSON token or whitespace exceeds its limit"
            )
        data = self.source.read(
            min(size if size > 0 else READ_BYTES, READ_BYTES, remaining)
        )
        self.position += len(data)
        return data


class _Parser:
    def __init__(self, source, *, object_hook=decode_recovery_object):
        self.object_hook = object_hook
        self.reader = _Reader(source)
        self.events = iter(
            ijson.basic_parse(self.reader, use_float=True, buf_size=READ_BYTES)
        )

    def next(self):
        event, value = next(self.events)
        self.reader.checkpoint = self.reader.position
        if event == "number" and isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Non-finite recovery number")
        return event, value

    def expect(self, expected):
        event, value = self.next()
        if event != expected:
            raise ValueError("Invalid recovery JSON structure")
        return value

    def _check_record_size(self, start):
        if self.reader.position - start > MAX_VALUE_BYTES + READ_BYTES:
            raise RecoveryResourceLimit("Recovery JSON record exceeds its limit")

    def value(self, first=None, *, depth=0, start=None, items=None):
        if depth >= MAX_NESTING:
            raise RecoveryResourceLimit("Recovery JSON nesting exceeds its limit")
        if start is None:
            start = self.reader.position
        if items is None:
            items = [0]
        event, value = first or self.next()
        self._check_record_size(start)
        if event == "start_map":
            result = {}
            while True:
                event, key = self.next()
                self._check_record_size(start)
                if event == "end_map":
                    break
                if event != "map_key" or key in result:
                    raise ValueError("Duplicate or invalid recovery field")
                items[0] += 1
                if items[0] > MAX_VALUE_ITEMS:
                    raise RecoveryResourceLimit(
                        "Recovery JSON record exceeds its item limit"
                    )
                first = self.next()
                if first[0] in _PLAIN_EVENTS and depth + 1 < MAX_NESTING:
                    self._check_record_size(start)
                    result[key] = first[1]
                else:
                    result[key] = self.value(
                        first, depth=depth + 1, start=start, items=items
                    )
            return self.object_hook(result)
        if event == "start_array":
            result = []
            while True:
                first = self.next()
                self._check_record_size(start)
                if first[0] == "end_array":
                    return result
                items[0] += 1
                if items[0] > MAX_VALUE_ITEMS:
                    raise RecoveryResourceLimit(
                        "Recovery JSON record exceeds its item limit"
                    )
                result.append(
                    self.value(first, depth=depth + 1, start=start, items=items)
                )
        if event not in _PLAIN_EVENTS:
            raise ValueError("Invalid recovery JSON value")
        return value


def _identity(value):
    # Match Python's existing duplicate-id check, including int/float/Int64
    # aliases; arrays and objects were never accepted as snapshot identities.
    hash(value)
    if isinstance(value, (int, float)):
        numerator, denominator = value.as_integer_ratio()
        return f"number:{numerator}/{denominator}".encode()
    return _pack({"id": value})


def _portable_row(row):
    return {key: value for key, value in row.items() if key not in {"_id", "expire_at"}}


def _node(db, row, budget):
    parsed = PortableCatalog.validate_node(PortableCatalog.portable_node(row))
    identity = parsed.id
    parent = row["parent_id"]
    if identity == ROOT_ID:
        if parent is not None or row["kind"] != "folder" or row["trashed"]:
            raise ValueError("Invalid catalog root")
    else:
        _validate_id(parent, allow_root=True)
    db.execute(
        "INSERT INTO nodes(id,parent,kind,name_key,trashed,size) VALUES(?,?,?,?,?,?)",
        (
            identity,
            parent,
            row["kind"],
            _name_key(parsed.name),
            int(parsed.trashed),
            parsed.size if isinstance(parsed, _FileNode) else 0,
        ),
    )
    if row["kind"] == "file":
        messages = [row["message_id"]]
        messages.extend(part["message_id"] for part in row.get("parts") or [])
        for key in PREVIEW_FIELDS:
            if row.get(key):
                messages.append(row[key]["message_id"])
        _write_many(
            db,
            "INSERT OR IGNORE INTO messages(node,message) VALUES(?,?)",
            ((identity, message) for message in messages),
            budget,
        )


def _record(db, collection, row, budget):
    from tgdrive.recovery.recovery_file import sanitize_database

    if not isinstance(row, dict) or "_id" not in row:
        raise ValueError("Invalid recovery database document")
    raw = _pack(row)
    identity = _identity(row["_id"])
    budget.check(len(raw) + 2 * len(identity))
    db.execute(
        "INSERT INTO documents(collection,identity,document) VALUES(?,?,?)",
        (collection, identity, raw),
    )
    if collection == "sessions":
        raise ValueError("Recovery snapshots must not contain browser sessions")
    if collection == "settings":
        if sanitize_database({"settings": [row], "sessions": []})["settings"] != [row]:
            raise ValueError("Recovery snapshots must not contain user sessions")
    elif collection == "catalog":
        validate_catalog_record(row)
    elif collection == "nodes":
        _node(db, row, budget)
    elif collection == "shares":
        share = PortableCatalog.validate_share_record(_portable_row(row))
        db.execute(
            "INSERT INTO shares VALUES(?,?,?)",
            (share["id"], share["node_id"], share["token_hash"]),
        )
    elif collection == "operations":
        operation = _portable_row(row)
        if set(operation) != {"operation_id", "node_id"}:
            raise ValueError("Invalid recovery file operation")
        db.execute(
            "INSERT INTO operations VALUES(?,?)",
            (
                _validate_id(operation["operation_id"]),
                _validate_id(operation["node_id"]),
            ),
        )
    elif collection == "deletions":
        if "intent_id" in row:
            batch = validate_batch(row)
            intent_id, messages = batch["intent_id"], batch["message_ids"]
            db.execute(
                "INSERT INTO deletion_batches VALUES(?,?)", (intent_id, batch["bucket"])
            )
        else:
            if row["_id"] != row["id"]:
                raise ValueError("Invalid deletion identity")
            intent = _portable_row(row)
            count = batched_count(intent)
            intent.pop("message_count", None)
            intent = PortableCatalog.validate_deletion_record(intent)
            intent_id, messages = intent["id"], intent["message_ids"]
            db.execute(
                "INSERT INTO deletions VALUES(?,?,?,?)",
                (
                    intent_id,
                    intent["root_id"],
                    int(intent["state"] != "completed"),
                    int(count is not None),
                ),
            )
        _write_many(
            db,
            "INSERT INTO deletion_messages VALUES(?,?)",
            ((intent_id, message) for message in messages),
            budget,
        )
    elif collection == "preparations":
        preparation = PortableCatalog.validate_folder_preparation(_portable_row(row))
        db.execute("INSERT INTO preparations VALUES(?)", (preparation["request_id"],))


def _database(parser, db, budget, encryption_record):
    """Store every record; return whether a 2.0-2.2 drive was upgraded."""
    from tgdrive.recovery.legacy_backup import is_old_catalog, upgraded_row
    from tgdrive.recovery.mongo_backup import COLLECTIONS

    parser.expect("start_map")
    seen, old = set(), False
    while True:
        event, name = parser.next()
        if event == "end_map":
            break
        if event != "map_key" or name in seen:
            raise ValueError("Duplicate or invalid recovery collection")
        if name not in COLLECTIONS:
            raise NewerRecoveryFile
        seen.add(name)
        parser.expect("start_array")
        while True:
            first = parser.next()
            if first[0] == "end_array":
                break
            row = parser.value(first)
            if name == "catalog" and is_old_catalog(row):
                if len(seen) > 1:
                    raise ValueError("The recovery catalog must come first")
                old = True
            _record(db, name, upgraded_row(name, row) if old else row, budget)
    if not seen >= _FIRST_COLLECTIONS:
        raise ValueError("Missing recovery collection")
    if old and encryption_record is not None:
        # Those releases stored no encrypted parts. The key protects new uploads.
        _record(db, "settings", encryption_record, budget)
    return old


def _missing(parser, db, budget):
    """Store the messages that had no copy when this backup was made."""
    parser.expect("start_array")
    index = 0
    while True:
        first = parser.next()
        if first[0] == "end_array":
            return
        source = parser.value(first)
        if type(source) is not int or not 0 < source <= (1 << 63) - 1:
            raise ValueError("Invalid missing recovery message")
        budget.check(64)
        db.execute("INSERT INTO missing VALUES(?,?)", (source, missing_stand_in(index)))
        index += 1


def _replica(parser, db, budget):
    first = parser.next()
    if first == ("null", None):
        return None
    if first[0] != "start_map":
        raise ValueError("Invalid recovery replica")
    seen, channel = set(), None
    while True:
        event, name = parser.next()
        if event == "end_map":
            break
        if event != "map_key" or name in seen:
            raise ValueError("Duplicate or invalid recovery replica field")
        if name not in {"channel", "messages", "missing"}:
            raise NewerRecoveryFile
        seen.add(name)
        if name == "channel":
            channel = parser.value()
            if type(channel) is not int or not -(1 << 63) <= channel < 0:
                raise ValueError("Invalid recovery replica channel")
        elif name == "missing":
            _missing(parser, db, budget)
        else:
            parser.expect("start_map")
            while True:
                event, source = parser.next()
                if event == "end_map":
                    break
                if (
                    event != "map_key"
                    or len(source) > 19
                    or re.fullmatch(r"[1-9][0-9]*", source) is None
                    or int(source) > (1 << 63) - 1
                ):
                    raise ValueError("Invalid recovery source message")
                destination = parser.value()
                if type(destination) is not int or not 0 < destination < 2**31:
                    raise ValueError("Invalid recovery destination message")
                budget.check(128)
                db.execute(
                    "INSERT INTO mappings VALUES(?,?)", (int(source), destination)
                )
    if not seen >= {"channel", "messages"}:
        raise ValueError("Missing recovery replica field")
    return {"channel": channel}


def _validate_graph(db, catalog, budget):
    if db.execute("SELECT 1 FROM nodes WHERE id=?", (ROOT_ID,)).fetchone() is None:
        raise ValueError("Missing recovery catalog root")
    if db.execute(
        "SELECT 1 FROM nodes n LEFT JOIN nodes p ON p.id=n.parent "
        "WHERE n.id != ? AND (p.id IS NULL OR p.kind != 'folder') LIMIT 1",
        (ROOT_ID,),
    ).fetchone():
        raise ValueError("Invalid recovery catalog parent")
    # A disk-backed frontier handles wide and arbitrarily deep trees without a
    # Python catalog, recursive traversal, or an unbounded ancestry list.
    db.execute("INSERT INTO queue VALUES(?)", (ROOT_ID,))
    while batch := db.execute("SELECT id FROM queue LIMIT 256").fetchall():
        budget.check(256 * len(batch))
        for (identity,) in batch:
            db.execute("DELETE FROM queue WHERE id=?", (identity,))
            db.execute(
                "UPDATE nodes SET reachable=1, hidden=trashed OR COALESCE("
                "(SELECT parent.hidden FROM nodes parent "
                "WHERE parent.id=nodes.parent),0) "
                "WHERE id=?",
                (identity,),
            )
            children = db.execute("SELECT id FROM nodes WHERE parent=?", (identity,))
            _write_many(
                db,
                "INSERT INTO queue VALUES(?)",
                children,
                budget,
            )
    if db.execute("SELECT 1 FROM nodes WHERE reachable=0 LIMIT 1").fetchone():
        raise ValueError("Recovery catalog contains unreachable nodes or cycles")
    if db.execute(
        "SELECT 1 FROM shares s LEFT JOIN nodes n ON n.id=s.node "
        "WHERE n.id IS NULL LIMIT 1"
    ).fetchone():
        raise ValueError("Recovery share references a missing node")
    if db.execute(
        "SELECT 1 FROM operations o JOIN nodes n ON n.id=o.node "
        "WHERE n.kind!='file' LIMIT 1"
    ).fetchone():
        raise ValueError("Recovery operation references a folder")


def _validate_deletions(db, budget):
    if db.execute(
        "SELECT 1 FROM deletion_batches b LEFT JOIN deletions d ON d.id=b.deletion "
        "WHERE d.batched IS NULL OR d.batched=0 LIMIT 1"
    ).fetchone():
        raise ValueError("Recovery deletion batch has no matching intent")
    for (raw,) in db.execute(
        "SELECT document FROM documents WHERE collection='deletions'"
    ):
        intent = _portable_row(_unpack(raw))
        budget.check(len(raw))
        if "intent_id" in intent:
            continue
        count = batched_count(intent)
        if (
            count is not None
            and db.execute(
                "SELECT count(*) FROM deletion_messages WHERE deletion=?",
                (intent["id"],),
            ).fetchone()[0]
            != count
        ):
            raise ValueError("Recovery deletion batch count does not match")
        node = db.execute(
            "SELECT parent,trashed FROM nodes WHERE id=?", (intent["root_id"],)
        ).fetchone()
        if intent["state"] == "completed":
            if node is not None:
                raise ValueError("Completed recovery deletion still has a live root")
            continue
        if node is None or not node[1]:
            raise ValueError("Invalid active recovery deletion root")
        # Compare the recorded path backwards, avoiding a catalog-depth list.
        path = intent["path"]
        end = len(path)
        identity = intent["root_id"]
        first = True
        while identity != ROOT_ID:
            start = path.rfind("/", 0, end)
            if path[start + 1 : end] != identity:
                raise ValueError("Recovery deletion path does not match ancestry")
            parent, trashed = db.execute(
                "SELECT parent,trashed FROM nodes WHERE id=?", (identity,)
            ).fetchone()
            if not first and trashed:
                raise ValueError("Recovery deletion has a trashed ancestor")
            first, identity, end = False, parent, start
        if end != 0:
            raise ValueError("Recovery deletion path does not match ancestry")
        difference = db.execute(
            "WITH RECURSIVE subtree(id) AS (SELECT ? UNION ALL "
            "SELECT n.id FROM nodes n JOIN subtree s ON n.parent=s.id), "
            "expected(message) AS (SELECT m.message FROM messages m "
            "JOIN subtree s ON s.id=m.node), "
            "actual(message) AS (SELECT message FROM deletion_messages "
            "WHERE deletion=?) "
            "SELECT 1 FROM (SELECT message FROM expected "
            "EXCEPT SELECT message FROM actual) "
            "UNION ALL SELECT 1 FROM (SELECT message FROM actual "
            "EXCEPT SELECT message FROM expected) LIMIT 1",
            (intent["root_id"], intent["id"]),
        ).fetchone()
        if difference:
            raise ValueError("Recovery deletion messages do not match its subtree")


def _validate(db, header, budget):
    from tgdrive.recovery.recovery_file import _TOKEN, _credentials

    if type(header["version"]) is int and header["version"] > 2:
        raise NewerRecoveryFile
    if (
        header["format"] != "tgdrive-backup"
        or type(header["version"]) is not int
        or header["version"] != 2
        or header["complete"] is not True
    ):
        raise ValueError("Invalid recovery envelope")
    _validate_timestamp(header["created_at"])
    _credentials(header["credentials"])
    if "recovery_token" in header:
        token = header["recovery_token"]
        if (
            not isinstance(token, str)
            or len(token) > 256
            or not _TOKEN.fullmatch(token)
        ):
            raise ValueError("Invalid recovery bot token")
    rows = db.execute(
        "SELECT document FROM documents WHERE collection='catalog' LIMIT 2"
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("Recovery snapshot requires exactly one catalog")
    catalog = _unpack(rows[0][0])
    _validate_graph(db, catalog, budget)
    _validate_deletions(db, budget)
    if header["replica"] is not None:
        if header["replica"]["channel"] == catalog["storage_channel_id"]:
            raise ValueError("Recovery replica channel must differ from its source")
        # Each catalog message is either copied or listed as missing, never both.
        if any(
            db.execute(query + " LIMIT 1").fetchone()
            for query in (
                "SELECT 1 FROM messages m LEFT JOIN mappings p ON p.source=m.message "
                "LEFT JOIN missing x ON x.source=m.message "
                "WHERE p.source IS NULL AND x.source IS NULL",
                "SELECT 1 FROM mappings p LEFT JOIN messages m ON m.message=p.source "
                "WHERE m.message IS NULL",
                "SELECT 1 FROM missing x LEFT JOIN messages m ON m.message=x.source "
                "WHERE m.message IS NULL",
                "SELECT 1 FROM missing x JOIN mappings p ON p.source=x.source",
            )
        ):
            raise ValueError("Recovery mapping does not match catalog messages")
    db.execute("INSERT INTO metadata VALUES('header',?)", (_pack(header),))
    db.execute("INSERT INTO metadata VALUES('catalog',?)", (_pack(catalog),))


class StagedSnapshot:
    """Read-only validated rows; each iterator keeps only its current row in memory."""

    def __init__(self, path, *, digest=None):
        """``digest`` is the checksum of the file, if the caller just read it."""
        self.path = Path(path)
        with closing(self._connect()) as db, stoppable_queries(db):
            # An index staged by an earlier release has no list of missing files.
            self._lists_missing = (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='missing'"
                ).fetchone()
                is not None
            )
            self.header = _unpack(
                db.execute("SELECT value FROM metadata WHERE key='header'").fetchone()[
                    0
                ]
            )
            self.catalog = _unpack(
                db.execute("SELECT value FROM metadata WHERE key='catalog'").fetchone()[
                    0
                ]
            )
            # BSON represents large plain JSON integers as Int64. Keep the
            # validated envelope scalar types while iterators retain raw BSON.
            if self.header["replica"] is not None:
                self.header["replica"]["channel"] = int(
                    self.header["replica"]["channel"]
                )
            for key in (
                "schema_version",
                "generation",
                "revision",
                "storage_channel_id",
            ):
                self.catalog[key] = int(self.catalog[key])
            self.file_count = db.execute(
                "SELECT count(*) FROM nodes WHERE kind='file'"
            ).fetchone()[0]
            # Python summation avoids SQLite's signed-64-bit sum overflow.
            self.total_bytes = sum(
                size
                for (size,) in db.execute("SELECT size FROM nodes WHERE kind='file'")
            )
            self.counters: dict[str, int] = dict.fromkeys(
                ("files", "folders", "total_bytes", "trashed_files", "trashed_bytes"), 0
            )
            for identity, kind, size, hidden in db.execute(
                "SELECT id,kind,size,hidden FROM nodes"
            ):
                if kind == "file":
                    self.counters["trashed_files" if hidden else "files"] += 1
                    self.counters["trashed_bytes" if hidden else "total_bytes"] += size
                elif identity != ROOT_ID and not hidden:
                    self.counters["folders"] += 1
        if digest is None:
            with self.path.open("rb") as source:
                digest = file_sha256(source)
        self.digest: str = digest

    def _connect(self):
        return sqlite3.connect(
            self.path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True
        )

    def records(self, collection):
        from tgdrive.recovery.mongo_backup import COLLECTIONS

        if collection not in COLLECTIONS:
            raise ValueError("Unknown recovery collection")
        with (
            closing(self._connect()) as db,
            stoppable_queries(db),
            closing(
                db.execute(
                    "SELECT document FROM documents WHERE collection=? "
                    "ORDER BY sequence",
                    (collection,),
                )
            ) as cursor,
        ):
            for (raw,) in cursor:
                yield _unpack(raw)

    @staticmethod
    def _copy(db, source_id):
        row = db.execute(
            "SELECT destination FROM mappings WHERE source=?", (int(source_id),)
        ).fetchone()
        return row[0] if row else None

    def mapping(self, source_id):
        with closing(self._connect()) as db:
            copy = self._copy(db, source_id)
        if copy is None:
            raise KeyError(source_id)
        return copy

    def _check_channel(self, channel):
        if channel is not None and self.header["replica"] != {"channel": channel}:
            raise ValueError("Requested channel has no validated recovery mapping")

    def _locate(self, db, source_id):
        copy = self._copy(db, source_id)
        if copy is None and self._lists_missing:
            row = db.execute(
                "SELECT stand_in FROM missing WHERE source=?", (int(source_id),)
            ).fetchone()
            copy = row[0] if row else None
        if copy is None:
            raise KeyError(source_id)
        return copy

    def copied_documents(self, documents_in):
        """Yield (source, destination, size) for every document with a copy."""
        with closing(self._connect()) as db, closing(self.nodes()) as nodes:
            for node in nodes:
                if node["kind"] != "file":
                    continue
                for row in documents_in(node):
                    copy = self._copy(db, row["message_id"])
                    if copy is not None:
                        yield row["message_id"], copy, row["size"]

    def copied(self):
        """Yield each catalog message with its confirmed copy in the replica."""
        with (
            closing(self._connect()) as db,
            stoppable_queries(db),
            closing(
                db.execute("SELECT source,destination FROM mappings ORDER BY source")
            ) as cursor,
        ):
            yield from cursor

    def missing(self):
        """Yield the catalog messages that have no copy in the replica."""
        if not self._lists_missing:
            return
        with (
            closing(self._connect()) as db,
            closing(db.execute("SELECT source FROM missing ORDER BY source")) as cursor,
        ):
            for (source,) in cursor:
                yield source

    def _remap_node(self, db, row, channel):
        if channel is None:
            return row
        return relocate_file(row, lambda message: self._locate(db, message))

    def nodes(self, channel=None):
        self._check_channel(channel)
        with closing(self._connect()) as db, closing(self.records("nodes")) as rows:
            for row in rows:
                yield self._remap_node(db, row, channel)

    def nodes_after(self, sequence=0, channel=None, *, limit=1):
        """Read some nodes without carrying a SQLite cursor between worker threads."""
        _strict_int(sequence, "sequence")
        self._check_channel(channel)
        with closing(self._connect()) as db:
            found = db.execute(
                "SELECT sequence,document FROM documents WHERE collection='nodes' "
                "AND sequence>? ORDER BY sequence LIMIT ?",
                (sequence, limit),
            ).fetchall()
            return [
                (position, self._remap_node(db, _unpack(raw), channel))
                for position, raw in found
            ]


def stage_snapshot(
    json_path,
    destination,
    *,
    min_free_bytes=0,
    probe_directory=None,
    outstanding_bytes=0,
    encryption_record=None,
):
    """Stage completely authenticated plaintext; delete partial indexes on failure.

    ``encryption_record`` ties a drive from 2.0-2.2 to this server's key. Newer
    drives bring their own record.
    """
    from tgdrive.recovery.legacy_backup import upgraded_credentials

    destination = Path(destination)
    budget = _DiskBudget(
        destination.parent,
        min_free_bytes,
        probe_directory=probe_directory,
        outstanding_bytes=outstanding_bytes,
    )
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with closing(sqlite3.connect(destination)) as db, stoppable_queries(db):
            db.execute("PRAGMA cache_size=-2048")
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA mmap_size=0")
            db.executescript(_SCHEMA)
            with Path(json_path).open("rb") as source:
                parser = _Parser(source)
                parser.expect("start_map")
                header, seen, old = {}, set(), False
                while True:
                    event, name = parser.next()
                    if event == "end_map":
                        break
                    if event != "map_key" or name in seen:
                        raise ValueError("Duplicate or invalid recovery envelope field")
                    if name not in _REQUIRED | {"recovery_token"}:
                        raise NewerRecoveryFile
                    seen.add(name)
                    if name == "database":
                        old = _database(parser, db, budget, encryption_record)
                    elif name == "replica":
                        header[name] = _replica(parser, db, budget)
                    else:
                        header[name] = parser.value()
                if not seen >= _REQUIRED:
                    raise ValueError("Missing recovery envelope field")
                if next(parser.events, None) is not None:
                    raise ValueError("Trailing recovery JSON data")
            if old:
                header["credentials"] = upgraded_credentials(header["credentials"])
            _validate(db, header, budget)
            budget.check(force=True)
            db.commit()
            budget.check(force=True)
        with destination.open("rb") as index:
            os.fsync(index.fileno())
        directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return StagedSnapshot(destination)
    except (
        KeyError,
        TypeError,
        ArithmeticError,
        sqlite3.IntegrityError,
        CorruptStoreError,
        InvalidDocument,
        ijson.JSONError,
    ) as error:
        destination.unlink(missing_ok=True)
        raise ValueError("Invalid recovery snapshot") from error
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def validate_snapshot(
    json_path, *, min_free_bytes=0, probe_directory=None, outstanding_bytes=0
):
    """Validate an exporter file with an automatically removed private index."""
    with tempfile.TemporaryDirectory(
        prefix=".snapshot-", dir=Path(json_path).parent
    ) as directory:
        stage_snapshot(
            json_path,
            Path(directory) / "index.sqlite",
            min_free_bytes=min_free_bytes,
            probe_directory=probe_directory,
            outstanding_bytes=outstanding_bytes,
        )

"""MongoDB connection ownership, bounded requests and installation fencing.

MongoDB is required. No connection string is included in exceptions or
application status.

One TGDrive process owns a database at a time. Its token and a 60-second lease
live in the ``runtime`` document ``owner``; a takeover always writes a new token,
so while the stored token is ours nobody else has written. Transactions prove
ownership by changing that document first and keep it locked until they end.
Single-document writes outside the catalog prove it in the same command.
"""

from __future__ import annotations

import ipaddress
import logging
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tgdrive.settings.managed_settings import ManagedDocument

import pymongo
from bson.codec_options import CodecOptions, TypeDecoder, TypeRegistry
from bson.int64 import Int64
from pymongo import (
    DeleteOne,
    InsertOne,
    MongoClient,
    ReplaceOne,
    ReturnDocument,
    UpdateOne,
)
from pymongo.errors import (
    ClientBulkWriteException,
    DuplicateKeyError,
    PyMongoError,
    ServerSelectionTimeoutError,
)
from pymongo.read_concern import ReadConcern
from pymongo.results import DeleteResult, InsertOneResult, UpdateResult
from pymongo.write_concern import WriteConcern

from tgdrive.core import sizing
from tgdrive.observability.server_timings import MeasuredWriteLock

logger = logging.getLogger(__name__)

LEASE_SECONDS = 60
# Every command ends within this time on the client and the server.
COMMAND_SECONDS = 15
# A renewal admits work for this long. What is left of the lease afterwards
# covers one whole command, so change these three values only together.
OWNED_SECONDS = LEASE_SECONDS - COMMAND_SECONDS
RENEW_SECONDS = 15
RENEW_RETRY_SECONDS = 3
# What is left of the lease of a process that has ended. It must exceed
# RENEW_SECONDS, so a process that is alive after all renews it and stays owner.
ENDED_LEASE_SECONDS = 20

# Records outside the catalog that change one document at a time. Catalog
# collections stay in transactions: their rules span several documents.
SINGLE_DOCUMENT_COLLECTIONS = frozenset(
    {
        "backups",
        "bot_chats",
        "jobs",
        "receipts",
        "replica_copies",
        "replica_state",
        "sessions",
        "settings",
        "webdav",
    }
)
_DOCUMENT_WRITES: dict[str, Callable[..., Any]] = {
    "insert_one": InsertOne,
    "replace_one": ReplaceOne,
    "update_one": UpdateOne,
    "delete_one": DeleteOne,
}
_MAJORITY = WriteConcern("majority")
_TRANSACTION_FAILED = (
    "MongoDB could not confirm a transaction. Check database connectivity, "
    "replica-set support and write permissions; refresh before retrying."
)


class _IntegerDecoder(TypeDecoder):
    @property
    def bson_type(self):
        return Int64

    def transform_bson(self, value):
        return int(value)


class DatabaseUnavailable(RuntimeError):
    pass


class OwnershipHeld(DatabaseUnavailable):
    pass


class OwnershipBusy(OwnershipHeld):
    """A process that was killed left a change open, which MongoDB ends by itself."""


class TransactionConflict(DatabaseUnavailable):
    """Nothing was saved; the same transaction can simply run again."""


class CommitUnknown(DatabaseUnavailable):
    """The commit was sent, but MongoDB never reported whether it was saved."""


class _OwnershipRefused(Exception):
    """The database answered that this process does not hold a usable lease."""


class _Unanswered(Exception):
    """A single command may still take effect; its result was never reported."""


def _server_time(seconds: int) -> dict[str, Any]:
    """An expression for this many seconds from now on the server's clock."""
    return {"$dateAdd": {"startDate": "$$NOW", "unit": "second", "amount": seconds}}


def _log_refusal(error: PyMongoError) -> None:
    """Name the cause; the message itself could contain private values."""
    code = getattr(error, "code", None)
    details = getattr(error, "details", None)
    name = details.get("codeName") if isinstance(details, dict) else None
    logger.warning(
        "MongoDB transaction failed error_type=%s code=%s name=%s",
        type(error).__name__,
        code,
        name,
    )


def _is_transient(error: PyMongoError) -> bool:
    """Whether nothing was saved and the transaction can simply run again."""
    label = "TransientTransactionError"
    # A client-level bulk write wraps the error or server reply with the label.
    cause = getattr(error, "error", None)
    if isinstance(cause, dict):
        return label in cause.get("errorLabels", ())
    return error.has_error_label(label) or (
        isinstance(cause, PyMongoError) and cause.has_error_label(label)
    )


_backends: dict[tuple[str, str], MongoBackend] = {}
_directories: dict[Path, MongoBackend] = {}
_guard = threading.RLock()


def configure(data_dir: Path, uri: str, database: str = "tgdrive") -> MongoBackend:
    with _guard:
        key = (uri, database)
        if key not in _backends:
            _backends[key] = MongoBackend(uri, database)
        backend = _backends[key]
        _directories[data_dir.resolve()] = backend
        return backend


def for_directory(data_dir: Path) -> MongoBackend | None:
    return _directories.get(data_dir.resolve())


def for_settings(settings: Any) -> MongoBackend:
    uri = getattr(settings, "mongodb_uri", None)
    if not uri:
        raise DatabaseUnavailable("MONGODB_URI is required; TGDrive requires MongoDB.")
    return configure(
        settings.resolved_data_dir,
        uri.get_secret_value() if hasattr(uri, "get_secret_value") else uri,
        settings.mongodb_database,
    )


def _compression(uri: str) -> dict[str, Any]:
    """Compress a connection over the internet, unless MONGODB_URI decides.

    Compressing takes longer than sending on the same machine or network: it was
    a third of the CPU time of busy page requests with a local database.
    """
    scheme, _, rest = uri.strip().partition("://")
    if "compressors=" in rest.lower():
        return {}
    addresses = rest.split("/", 1)[0].split("?", 1)[0].rpartition("@")[2].split(",")
    if scheme == "mongodb" and all(map(_nearby, addresses)):
        return {}
    # Python 3.14 ships zstd; it cut a 2.9 MB catalog read to 0.37 MB. zlib is
    # the fallback for older servers.
    return {"compressors": "zstd,zlib"}


def _nearby(address: str) -> bool:
    """A private address, or a name without a domain such as a Docker service."""
    if address.startswith("["):
        host = address[1:].partition("]")[0]
    else:
        host = address.partition(":")[0]
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return "." not in host


class MongoBackend:
    def __init__(self, uri: str, database: str):
        if not isinstance(uri, str) or not uri.strip().startswith(
            ("mongodb://", "mongodb+srv://")
        ):
            raise DatabaseUnavailable(
                "MONGODB_URI must be a MongoDB connection string."
            )
        try:
            self.client = MongoClient(
                uri.strip(),
                appname="TGDrive",
                serverSelectionTimeoutMS=8000,
                connectTimeoutMS=5000,
                timeoutMS=COMMAND_SECONDS * 1000,
                maxPoolSize=sizing.current().database_connections,
                minPoolSize=0,
                retryWrites=True,
                retryReads=True,
                **_compression(uri),
            )
            self.db = self.client.get_database(
                database,
                write_concern=_MAJORITY,
                read_concern=ReadConcern("majority"),
                codec_options=CodecOptions(
                    tz_aware=True, type_registry=TypeRegistry([_IntegerDecoder()])
                ),
            )
        except PyMongoError, TypeError, ValueError:
            client = getattr(self, "client", None)
            if client is not None:
                client.close()
            raise DatabaseUnavailable(
                "MongoDB configuration is invalid. "
                "Check MONGODB_URI and MONGODB_DATABASE."
            ) from None
        self._settings_lock = threading.RLock()
        self._write_lock = MeasuredWriteLock()
        self.deletion_lock = threading.Lock()
        self._settings_cached = False
        self._settings_document: ManagedDocument | None = None
        self.token: str | None = None
        self._stop = threading.Event()
        self._heartbeat: threading.Thread | None = None
        self._healthy_until = 0.0
        self._lost = False
        self._lost_guard = threading.Lock()
        # Called once, from any thread, when another process took ownership.
        # Writes can never resume then; only a restart recovers.
        self.on_ownership_lost: Callable[[], None] | None = None
        # The catalog commit whose outcome is unknown, if any (see CatalogSession).
        self.catalog_unsettled: Any = None
        self.catalog_cache: Any = None
        self._fenced = threading.local()
        self.single_commands = False
        self._document_locks = tuple(threading.Lock() for _ in range(64))
        self._unanswered: list[Any] = []
        self._settle_lock = threading.Lock()

    def ping(self) -> None:
        try:
            self.db.command("ping")
        except PyMongoError:
            raise DatabaseUnavailable(
                "MongoDB is unavailable. Check MONGODB_URI, authentication and "
                "network access, including the Atlas IP access list when applicable."
            ) from None

    def acquire(self) -> None:
        if self.token is not None:
            raise DatabaseUnavailable(
                "This process already has an active MongoDB owner."
            )
        token = uuid.uuid4().hex
        started = time.monotonic()
        try:
            # The server's clock governs expiration. Updating this same document
            # also serializes a takeover against every catalog transaction.
            self.db.runtime.update_one(
                {"_id": "owner"},
                {
                    "$setOnInsert": {
                        "expires_at": datetime(1970, 1, 1, tzinfo=UTC),
                        "epoch": 0,
                    }
                },
                upsert=True,
            )
            result = self.db.runtime.find_one_and_update(
                {
                    "_id": "owner",
                    "$expr": {
                        "$lte": [
                            {
                                "$ifNull": [
                                    "$expires_at",
                                    datetime(1970, 1, 1, tzinfo=UTC),
                                ]
                            },
                            "$$NOW",
                        ]
                    },
                },
                [
                    {
                        "$set": {
                            "token": token,
                            "expires_at": _server_time(LEASE_SECONDS),
                            "epoch": {"$add": [{"$ifNull": ["$epoch", 0]}, 1]},
                        }
                    }
                ],
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError:
            raise OwnershipHeld(
                "Another TGDrive installation is using this MongoDB database. "
                "Stop the other installation before restarting this one."
            ) from None
        except PyMongoError as error:
            if error.timeout and not isinstance(error, ServerSelectionTimeoutError):
                raise OwnershipBusy(
                    "MongoDB answers, but the ownership record of this drive is "
                    "locked. Stop other TGDrive installations that use this "
                    "database, then restart this one."
                ) from None
            raise DatabaseUnavailable(
                "Could not acquire MongoDB ownership. Check database connectivity, "
                "authentication and write permissions."
            ) from None
        if not result or result.get("token") != token:
            raise OwnershipHeld(
                "Another TGDrive installation owns this MongoDB database. "
                "Stop the other installation before restarting this one."
            )
        self.token = token
        self._lost = False
        self._healthy_until = started + OWNED_SECONDS
        self.single_commands = self._verify_single_commands()
        self._stop.clear()
        self._heartbeat = threading.Thread(
            target=self._renew_loop, name="mongodb-owner", daemon=True
        )
        self._heartbeat.start()

    def shorten_lease(self, token: str) -> None:
        """Wait less for the process that held this token and has ended.

        Its last command may still run in MongoDB, so this does not take over. It
        only moves the end of the lease closer; a running owner renews it.
        """
        with suppress(PyMongoError):
            self.db.runtime.update_one(
                {"_id": "owner", "token": token},
                [
                    {
                        "$set": {
                            "expires_at": {
                                "$min": [
                                    "$expires_at",
                                    _server_time(ENDED_LEASE_SECONDS),
                                ]
                            }
                        }
                    }
                ],
            )

    # ----------------------------------------------------------- ownership

    def _renew_loop(self) -> None:
        # This never takes the write lock. A transaction holds the ownership
        # document from its first statement, so a renewal either lands before it
        # or waits for it in MongoDB; it cannot make a running one fail.
        delay = RENEW_SECONDS
        while not self._stop.wait(delay):
            try:
                if not self._renew_lease():
                    return
                delay = RENEW_SECONDS
            except PyMongoError:
                # Reads continue. No remote side effect is admitted after the
                # local deadline, until a renewal succeeds again.
                delay = RENEW_RETRY_SECONDS

    def _renew_lease(self) -> bool:
        """Extend the lease, or report that another process replaced the token."""
        started = time.monotonic()
        if self._renew().matched_count != 1:
            self._lose_ownership()
            return False
        self._extend(started)
        return True

    def _renew(self):
        # An expired lease can be renewed: the token proves nobody took over.
        return self.db.runtime.update_one(
            {"_id": "owner", "token": self.token},
            [{"$set": {"expires_at": _server_time(LEASE_SECONDS)}}],
        )

    def _extend(self, started: float) -> None:
        # Counted from before the request, so it can only end early.
        self._healthy_until = max(self._healthy_until, started + OWNED_SECONDS)

    def _lose_ownership(self) -> None:
        with self._lost_guard:
            if self._lost:
                return
            self._lost = True
        logger.error(
            "Another process took over this MongoDB database, or its ownership "
            "record was removed. Writes are stopped until TGDrive restarts."
        )
        if self.on_ownership_lost is not None:
            try:
                self.on_ownership_lost()
            except Exception:
                logger.exception("Could not react to the lost database ownership")

    @property
    def ownership_lost(self) -> bool:
        """True once another process took over. It stays true until a restart."""
        return self._lost

    def check_owner(self) -> None:
        """Raise unless this process certainly owns the database right now.

        This is a local check without a request. While it passes, only this
        process can change the drive, and every finished change is known here.
        """
        self._check_lease()
        if self.catalog_unsettled is not None:
            raise DatabaseUnavailable(
                "MongoDB has not confirmed the last change yet. Try again shortly."
            )

    def _check_lease(self) -> None:
        if self._lost:
            raise DatabaseUnavailable(
                "Another TGDrive process took over this MongoDB database. Stop the "
                "other process, then restart this one."
            )
        if not self.token or time.monotonic() >= self._healthy_until:
            raise DatabaseUnavailable(
                "MongoDB ownership is unavailable. Transfers are paused and resume "
                "when the database answers again."
            )

    def fence(self, session: Any) -> None:
        """Prove ownership and hold it until this transaction ends.

        Run this first. MongoDB keeps the changed document locked, so no other
        process can take over before the commit, however long the work takes.
        """
        self._check_lease()
        self._fenced.started = time.monotonic()
        result = self.db.runtime.update_one(
            {"_id": "owner", "token": self.token},
            [
                {
                    "$set": {
                        "commits": {"$add": [{"$ifNull": ["$commits", 0]}, 1]},
                        "expires_at": _server_time(LEASE_SECONDS),
                    }
                }
            ],
            session=session,
        )
        if result.matched_count != 1:
            self._lose_ownership()
            raise DatabaseUnavailable("MongoDB ownership changed; writes are stopped.")

    def release(self) -> None:
        self._stop.set()
        if self._heartbeat is not None:
            self._heartbeat.join(timeout=COMMAND_SECONDS + 1)
            self._heartbeat = None
        token, self.token = self.token, None
        self.single_commands = False
        if token:
            with suppress(PyMongoError):
                self.db.runtime.delete_one({"_id": "owner", "token": token})

    # -------------------------------------------------------------- writes

    def write(self, collection, method, *args, **kwargs) -> Any:
        """Save one change, but only while this process owns the database.

        One command is enough for a single document outside the catalog when the
        server supports it. Everything else runs in a transaction.
        """
        if self.single_commands and (
            statement := self._single_document(collection, method, args, kwargs)
        ):
            return self._write_document(collection, method, *statement)

        def apply(session):
            self.fence(session)
            return getattr(collection, method)(*args, session=session, **kwargs)

        return self.transaction(apply)

    def _single_document(self, collection, method, args, kwargs):
        """The document's ID and its bulk statement, or None for other writes."""
        if (
            getattr(collection, "name", None) not in SINGLE_DOCUMENT_COLLECTIONS
            or method not in _DOCUMENT_WRITES
            or not args
            or kwargs.keys() - {"upsert"}
        ):
            return None
        identity = args[0].get("_id")
        if not isinstance(identity, str | int):
            return None
        return identity, _DOCUMENT_WRITES[method](
            *args, **kwargs, namespace=f"{self.db.name}.{collection.name}"
        )

    def _write_document(self, collection, method, identity, statement):
        """Check ownership and change one document in one ordered command.

        The check runs on the server's clock and needs enough lease left for the
        longest command. If it fails, MongoDB does not run the second statement.
        """
        # Writes to one document keep their order; different documents do not
        # wait for each other or for a catalog transaction.
        lock = hash((collection.name, identity)) % len(self._document_locks)
        with self._document_locks[lock]:
            self._settle_documents()
            self._check_lease()
            session = self.client.start_session()
            try:
                try:
                    result = self._owned_command(session, statement)
                except _OwnershipRefused:
                    # Only the lease may be short, for example after a pause.
                    self._confirm_ownership()
                    result = self._owned_command(session, statement)
            except _OwnershipRefused:
                session.end_session()
                raise DatabaseUnavailable(
                    "MongoDB ownership could not be confirmed; nothing was saved."
                ) from None
            except _Unanswered:
                self._unanswered.append(session)
                raise DatabaseUnavailable(_TRANSACTION_FAILED) from None
            except BaseException:
                session.end_session()
                raise
            session.end_session()
        if method == "insert_one":
            return InsertOneResult(identity, True)
        if method == "delete_one":
            return DeleteResult({"n": result.deleted_count}, True)
        # The ownership check always matches one document of its own.
        return UpdateResult(
            {"n": result.matched_count - 1, "nModified": result.modified_count}, True
        )

    def _confirm_ownership(self) -> None:
        try:
            renewed = self._renew_lease()
        except PyMongoError:
            raise DatabaseUnavailable(_TRANSACTION_FAILED) from None
        if not renewed:
            self._check_lease()

    def _ownership_check(self, identity: str = "owner", token: str | None = None):
        """A statement that raises unless this process owns enough lease time.

        It never changes the document, so it cannot disturb an open transaction.
        ``upsert`` matters: without it a missing document would match nothing,
        raise nothing, and let the next statement run.
        """
        owned = {
            "$and": [
                {"$eq": ["$token", token or self.token]},
                {"$gte": ["$expires_at", _server_time(COMMAND_SECONDS)]},
            ]
        }
        # Converting this text to a number always fails. It must contain a field,
        # or MongoDB would evaluate it early and refuse every write.
        refuse = {
            "$toInt": {"$concat": ["not owned by ", {"$ifNull": ["$token", "anyone"]}]}
        }
        return UpdateOne(
            {"_id": identity},
            [{"$set": {"token": {"$cond": [owned, "$token", refuse]}}}],
            upsert=True,
            namespace=f"{self.db.name}.runtime",
        )

    def _owned_command(self, session, *statements, check=None):
        try:
            # An outer, longer time limit must not let a command outlive the lease.
            with pymongo.timeout(COMMAND_SECONDS):
                return self.client.bulk_write(
                    [check or self._ownership_check(), *statements],
                    session=session,
                    ordered=True,
                    write_concern=_MAJORITY,
                )
        except ClientBulkWriteException as error:
            if error.error is not None or error.write_concern_errors:
                raise _Unanswered from None
            errors = error.details.get("writeErrors")
            if errors and errors[0]["idx"] == 0:
                raise _OwnershipRefused from None
            raise DatabaseUnavailable(
                "MongoDB rejected a change; nothing was saved."
            ) from None
        except PyMongoError:
            raise _Unanswered from None

    def _settle_documents(self) -> None:
        """Find out what became of single commands that were never answered.

        MongoDB runs one session's commands in order and refuses an older one
        that arrives late. Once a newer command on that session is answered, the
        lost write has happened or never will, so it cannot undo later work.
        """
        if not self._unanswered:
            return
        with self._settle_lock:
            while self._unanswered:
                session = self._unanswered[-1]
                try:
                    self._owned_command(session)
                except _OwnershipRefused:
                    pass  # An answer is enough here; the next write checks again.
                except _Unanswered:
                    raise DatabaseUnavailable(_TRANSACTION_FAILED) from None
                self._unanswered.pop()
                session.end_session()

    def _verify_single_commands(self) -> bool:
        """Use single commands only where the server refuses every unowned case.

        They need MongoDB 8.0. Older or compatible servers keep transactions.
        """
        refused = (
            self._ownership_check(token="0" * 32),
            self._ownership_check("ownership-check"),
        )
        with self.client.start_session() as session:
            try:
                self._owned_command(session)
                for check in refused:
                    try:
                        self._owned_command(session, check=check)
                    except _OwnershipRefused:
                        continue
                    logger.warning("This server does not support single-command writes")
                    return False
            except DatabaseUnavailable, _OwnershipRefused, _Unanswered:
                return False
        return True

    # -------------------------------------------------------- transactions

    @contextmanager
    def session_transaction(self):
        """One transaction spanning arbitrary catalog work in a ``with`` block.

        ``TransactionConflict`` means nothing was saved and the block can run
        again. ``CommitUnknown`` means the changes may or may not be saved.
        """
        with self._write_lock:
            self._settle_documents()
            self._fenced.started = None
            try:
                with self.client.start_session() as session:
                    session.start_transaction(
                        read_concern=ReadConcern("snapshot"),
                        write_concern=_MAJORITY,
                    )
                    try:
                        yield session
                    except BaseException:
                        with suppress(PyMongoError):
                            session.abort_transaction()
                        raise
                    self._commit(session)
            except PyMongoError as error:
                if _is_transient(error):
                    raise TransactionConflict(_TRANSACTION_FAILED) from None
                _log_refusal(error)
                raise DatabaseUnavailable(_TRANSACTION_FAILED) from None
            self._committed()

    @staticmethod
    def _commit(session) -> None:
        for attempt in range(3):
            try:
                session.commit_transaction()
                return
            except PyMongoError as error:
                if _is_transient(error):
                    raise
                # An unknown commit result is safe to retry.
                if attempt == 2 or not error.has_error_label(
                    "UnknownTransactionCommitResult"
                ):
                    raise CommitUnknown(_TRANSACTION_FAILED) from None

    def _committed(self) -> None:
        # The fence extended the lease, and the commit just made that durable.
        if (started := getattr(self._fenced, "started", None)) is not None:
            self._extend(started)

    def transaction(self, callback):
        """Run ``callback`` in a transaction, again after a transient conflict."""
        with self._write_lock:
            self._settle_documents()
            self._fenced.started = None
            try:
                with self.client.start_session() as session:
                    result = session.with_transaction(
                        callback,
                        read_concern=ReadConcern("snapshot"),
                        write_concern=_MAJORITY,
                    )
            except PyMongoError as error:
                _log_refusal(error)
                raise DatabaseUnavailable(_TRANSACTION_FAILED) from None
            self._committed()
            return result


def bootstrap_values(settings: Any) -> dict[str, Any]:
    """Prepare deployment preferences and owner auth without DB credentials/paths."""
    from argon2 import PasswordHasher
    from pydantic import SecretStr

    from tgdrive.core.config import SERVER_SIZED_SETTINGS

    values = {}
    for key, value in settings.model_dump(by_alias=True).items():
        # Sizes belong to the server, and older versions refuse those of a large one.
        if key in SERVER_SIZED_SETTINGS or key in {
            "MONGODB_URI",
            "MONGODB_DATABASE",
            "ENCRYPTION_KEY",
            "DATA_DIR",
            "CACHE_DIR",
            "DEMO_MODE",
            "DEMO_OPEN",
            "DEMO_ADMIN_PASSWORD",
            "DEMO_ADMIN_PASSWORD_HASH",
            "ADMIN_PASSWORD",
            "managed_revision",
            "managed_client_ids",
            "managed_client_labels",
        }:
            continue
        values[key] = (
            value.get_secret_value() if isinstance(value, SecretStr) else value
        )
    if not values.get("ADMIN_PASSWORD_HASH"):
        values["ADMIN_PASSWORD_HASH"] = PasswordHasher().hash(
            settings.admin_password.get_secret_value()
        )
    return values


def database_is_empty(backend: MongoBackend, *, session=None) -> bool:
    from tgdrive.recovery.mongo_backup import COLLECTIONS

    # Owner access to the recovery shell can create sessions before a drive exists.
    return not any(
        backend.db[name].find_one(
            {"recovery_shell": {"$ne": True}} if name == "sessions" else {},
            session=session,
        )
        for name in COLLECTIONS
    )


def initialize_if_empty(settings: Any, backend: MongoBackend) -> bool:
    """Commit a pristine catalog under ownership before opening the store."""
    from tgdrive.core import encryption
    from tgdrive.core.errors import CorruptStoreError
    from tgdrive.settings.managed_settings import (
        ManagedDocument,
        initial_clients,
    )
    from tgdrive.storage.mongo_store import MongoStore

    def inspect(session):
        backend.fence(session)
        if backend.db.catalog.find_one({"_id": "catalog"}, session=session):
            return False
        if not database_is_empty(backend, session=session):
            raise CorruptStoreError(
                "MongoDB has saved drive state but no catalog. Preserve it and "
                "recover the existing drive; it was not initialized again."
            )
        return True

    # All drive state lives in MongoDB; a lost database is detected by the
    # backup pinned in the storage channel, checked before this runs.
    if not backend.transaction(inspect):
        return False
    import json

    document = ManagedDocument(
        revision=1,
        api_id=settings.api_id,
        api_hash=settings.api_hash,
        clients=initial_clients(settings),
    )
    MongoStore.initialize_catalog(
        backend,
        storage_channel=settings.storage_channel,
        initial_settings=[
            {"_id": "bootstrap", "document": bootstrap_values(settings)},
            encryption.key_record(settings.encryption_key),
            {
                "_id": "telegram",
                "revision": document.revision,
                "document": json.loads(document.private_bytes()),
            },
        ],
    )
    settings.managed_revision = document.revision
    settings.managed_client_ids = tuple(row.id for row in document.clients)
    settings.managed_client_labels = tuple(row.label for row in document.clients)
    return True

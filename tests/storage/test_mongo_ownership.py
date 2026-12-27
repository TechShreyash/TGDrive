"""Database ownership: renewal, takeover, and writes that prove it on their own.

``Server`` evaluates the update expressions TGDrive really sends, against one clock.
tests/storage/test_mongodb.py checks the same rules on a real MongoDB server.
"""

from __future__ import annotations

import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from pymongo.errors import (
    AutoReconnect,
    ClientBulkWriteException,
    InvalidOperation,
    OperationFailure,
)

from tgdrive.storage import mongo
from tgdrive.storage.mongo import (
    CommitUnknown,
    DatabaseUnavailable,
    MongoBackend,
    TransactionConflict,
)

OTHER = "another-process"


class Refused(Exception):
    """An expression raised an error on the server."""


class Server:
    """The ownership document, one jobs collection, and the server's clock."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)
        self.owner: dict[str, Any] | None = None
        self.jobs: dict[str, dict[str, Any]] = {}
        self.commands: list[tuple[Any, int]] = []  # Session and statement count.
        self.lose_reply = False  # Applied, but the answer never arrives.
        self.name = "runtime"

    def value(self, expression: Any, row: dict[str, Any]) -> Any:
        if isinstance(expression, str) and expression.startswith("$"):
            return self.now if expression == "$$NOW" else row.get(expression[1:])
        if not isinstance(expression, dict):
            return expression
        ((operator, raw),) = expression.items()
        if operator == "$dateAdd":
            assert raw["unit"] == "second"
            start = self.value(raw["startDate"], row)
            return start + timedelta(seconds=raw["amount"])
        if operator == "$cond":
            test, yes, no = raw
            return self.value(yes if self.value(test, row) else no, row)
        if operator == "$and":
            return all(self.value(item, row) for item in raw)
        if operator == "$toInt":
            try:
                return int(self.value(raw, row))
            except ValueError as error:
                raise Refused from error
        values = [self.value(item, row) for item in raw]
        if operator == "$ifNull":
            return values[1] if values[0] is None else values[0]
        if operator == "$eq":
            return values[0] == values[1]
        if operator in {"$gte", "$lte"}:
            # MongoDB sorts a missing value before every date.
            if values[0] is None:
                return operator == "$lte"
            return (
                values[0] >= values[1] if operator == "$gte" else values[0] <= values[1]
            )
        if operator == "$add":
            return sum(values)
        if operator == "$concat":
            return "".join(values)
        raise AssertionError(f"Unsupported expression: {operator}")

    def update_one(self, query, pipeline, *, session=None, upsert=False):
        row = self.owner if query["_id"] == "owner" else None
        if row is not None and any(row.get(k) != v for k, v in query.items()):
            row = None
        if row is None and not upsert:
            return SimpleNamespace(matched_count=0)
        result = dict(row or {"_id": query["_id"]})
        ((_, fields),) = pipeline[0].items()
        result.update({name: self.value(v, result) for name, v in fields.items()})
        assert query["_id"] == "owner", "The check must refuse every other document"
        self.owner = result
        return SimpleNamespace(matched_count=1)

    def bulk_write(self, statements, *, session, ordered, write_concern):
        assert ordered and write_concern.document == {"w": "majority"}
        self.commands.append((session, len(statements)))
        counts = SimpleNamespace(matched_count=0, modified_count=0, deleted_count=0)
        for index, statement in enumerate(statements):
            if statement._namespace == "tgdrive.runtime":
                before = self.owner
                try:
                    self.update_one(
                        statement._filter, statement._doc, upsert=statement._upsert
                    )
                except Refused:
                    raise ClientBulkWriteException(
                        {"writeErrors": [{"idx": index, "code": 241}]}, False
                    ) from None
                assert self.owner == before, "The check must not change anything"
                counts.matched_count += 1
                continue
            assert statement._namespace == "tgdrive.jobs"
            kind = type(statement).__name__
            if kind == "InsertOne":
                self.jobs[statement._doc["_id"]] = statement._doc
            elif kind == "DeleteOne":
                removed = self.jobs.pop(statement._filter["_id"], None)
                counts.deleted_count += removed is not None
            else:
                assert kind == "ReplaceOne"
                found = statement._filter["_id"] in self.jobs
                if found or statement._upsert:
                    self.jobs[statement._filter["_id"]] = statement._doc
                counts.matched_count += found
                counts.modified_count += found
        if self.lose_reply:
            self.lose_reply = False
            raise ClientBulkWriteException({"error": AutoReconnect("lost")}, False)
        return counts

    def take_over(self) -> None:
        self.owner = {"_id": "owner", "token": OTHER, "expires_at": self.now}
        self.owner["expires_at"] += timedelta(seconds=60)


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(seconds=1000.0)
    monkeypatch.setattr(mongo.time, "monotonic", lambda: now.seconds)
    return now


@pytest.fixture
def owned(clock):
    """A backend that owns ``server`` through single-command writes."""
    server = Server()
    server.owner = {
        "_id": "owner",
        "token": "mine",
        "expires_at": server.now + timedelta(seconds=60),
    }
    backend = MongoBackend("mongodb://synthetic.invalid", "tgdrive")
    backend.client.close()
    backend.db = SimpleNamespace(name="tgdrive", runtime=server)  # type: ignore[assignment]
    backend.client = MagicMock(bulk_write=server.bulk_write)
    backend.client.start_session.side_effect = lambda: MagicMock()
    backend.token = "mine"
    backend._healthy_until = clock.seconds + 45
    backend.single_commands = True
    return backend, server


def pass_time(clock, server, seconds):
    clock.seconds += seconds
    server.now += timedelta(seconds=seconds)


JOBS = SimpleNamespace(name="jobs")


# ---------------------------------------------------------------- the lease


def test_an_expired_lease_is_renewed_while_nobody_took_over(owned, clock):
    backend, server = owned
    pass_time(clock, server, 600)  # A long outage or a paused machine.
    with pytest.raises(DatabaseUnavailable, match="resume when the database"):
        backend.check_owner()
    assert backend._renew_lease() is True
    backend.check_owner()
    assert not backend.ownership_lost
    assert server.owner is not None
    assert server.owner["expires_at"] == server.now + timedelta(seconds=60)


def test_a_takeover_stops_writes_for_good_and_reports_it_once(owned, clock):
    backend, server = owned
    lost = backend.on_ownership_lost = Mock(side_effect=RuntimeError("shutting down"))
    server.take_over()
    assert backend._renew_lease() is False
    assert backend._renew_lease() is False
    lost.assert_called_once_with()
    assert backend.ownership_lost
    with pytest.raises(DatabaseUnavailable, match="Another TGDrive process"):
        backend.check_owner()
    # Later renewals and transactions never touch the new owner's lease.
    with pytest.raises(DatabaseUnavailable):
        backend.fence(object())
    assert server.owner is not None and server.owner["token"] == OTHER
    with pytest.raises(DatabaseUnavailable, match="Another TGDrive process"):
        backend.write(JOBS, "replace_one", {"_id": "job"}, {"_id": "job"})
    assert server.jobs == {}


def test_a_removed_ownership_record_counts_as_lost(owned):
    backend, server = owned
    server.owner = None
    assert backend._renew_lease() is False
    assert backend.ownership_lost and server.owner is None


def test_renewal_runs_while_another_thread_holds_the_write_lock(owned, clock):
    backend, server = owned
    held, release = threading.Event(), threading.Event()

    def long_transaction():
        with backend.session_transaction():
            held.set()
            release.wait(5)

    worker = threading.Thread(target=long_transaction)
    worker.start()
    try:
        assert held.wait(2)
        pass_time(clock, server, 44)
        renewal = threading.Thread(target=backend._renew_lease)
        renewal.start()
        renewal.join(2)
        assert not renewal.is_alive()
        pass_time(clock, server, 30)
        backend.check_owner()  # 74 seconds after the last renewal before that.
    finally:
        release.set()
        worker.join()


def test_a_failed_renewal_is_tried_again_soon(owned):
    backend, _ = owned
    delays = []

    def wait(delay):
        delays.append(delay)
        return len(delays) == 4

    backend._stop = Mock(wait=wait)
    answers = [AutoReconnect("down"), SimpleNamespace(matched_count=1)]
    backend._renew = Mock(side_effect=[*answers, SimpleNamespace(matched_count=1)])
    backend._renew_loop()
    assert delays == [15, 3, 15, 15]
    assert not backend.ownership_lost


def test_a_transaction_proves_ownership_first_and_extends_the_lease(owned, clock):
    backend, server = owned
    pass_time(clock, server, 40)

    def change(session):
        backend.fence(session)
        pass_time(clock, server, 30)
        return "saved"

    backend.client.start_session.side_effect = None
    session = backend.client.start_session.return_value.__enter__.return_value
    session.with_transaction.side_effect = lambda callback, **_: callback(session)
    assert backend.transaction(change) == "saved"
    # 70 seconds after the last renewal, but 30 after this transaction's proof.
    backend.check_owner()
    pass_time(clock, server, 15)
    with pytest.raises(DatabaseUnavailable):
        backend.check_owner()


# ---------------------------------------------- one command for one document


def test_a_single_document_write_needs_one_command_and_no_global_lock(owned):
    backend, server = owned
    done = []

    def save():
        result = backend.write(
            JOBS, "replace_one", {"_id": "job"}, {"_id": "job", "n": 1}, upsert=True
        )
        done.append(result.matched_count)

    with backend._write_lock:
        worker = threading.Thread(target=save)
        worker.start()
        worker.join(2)
        assert done == [0]
    assert server.jobs == {"job": {"_id": "job", "n": 1}}
    assert [size for _, size in server.commands] == [2]
    changed = backend.write(JOBS, "replace_one", {"_id": "job"}, {"_id": "job", "n": 2})
    assert (changed.matched_count, changed.modified_count) == (1, 1)
    assert backend.write(JOBS, "delete_one", {"_id": "job"}).deleted_count == 1
    assert server.jobs == {}
    assert (
        backend.write(JOBS, "insert_one", {"_id": "new"}).inserted_id
        == "new"
        in server.jobs
    )


@pytest.mark.parametrize("state", ["replaced", "removed"])
def test_a_single_document_write_is_refused_after_a_takeover(owned, state):
    backend, server = owned
    if state == "replaced":
        server.take_over()
    else:
        server.owner = None
    # The local check still passes, exactly like after an unnoticed pause.
    backend.check_owner()
    with pytest.raises(DatabaseUnavailable):
        backend.write(JOBS, "replace_one", {"_id": "job"}, {"_id": "job"}, upsert=True)
    assert server.jobs == {}
    assert backend.ownership_lost


def test_a_short_lease_is_renewed_before_a_single_document_write(owned):
    backend, server = owned
    # Less than one whole command is left, so MongoDB must refuse the first try.
    server.now += timedelta(seconds=50)
    backend.write(JOBS, "insert_one", {"_id": "job"})
    assert "job" in server.jobs
    assert [size for _, size in server.commands] == [2, 2]
    assert server.owner is not None
    assert server.owner["expires_at"] == server.now + timedelta(seconds=60)


def test_a_lost_answer_is_settled_on_its_session_before_the_next_write(owned):
    backend, server = owned
    server.lose_reply = True
    with pytest.raises(DatabaseUnavailable, match="could not confirm"):
        backend.write(JOBS, "insert_one", {"_id": "first"})
    lost = server.commands[-1][0]
    lost.end_session.assert_not_called()
    backend.write(JOBS, "insert_one", {"_id": "second"})
    settled, written = server.commands[-2:]
    # The same session sends a check only, so an old copy can no longer run.
    assert settled == (lost, 1) and written[0] is not lost
    lost.end_session.assert_called_once_with()
    backend.write(JOBS, "insert_one", {"_id": "third"})
    assert len(server.commands) == 4


def test_nothing_is_written_until_a_lost_answer_is_settled(owned):
    backend, server = owned
    server.lose_reply = True
    with pytest.raises(DatabaseUnavailable):
        backend.write(JOBS, "insert_one", {"_id": "first"})
    backend.client.bulk_write = Mock(side_effect=AutoReconnect("still down"))
    with pytest.raises(DatabaseUnavailable):
        backend.write(JOBS, "delete_one", {"_id": "first"})
    with (
        pytest.raises(DatabaseUnavailable),
        backend.session_transaction(),
    ):
        raise AssertionError("A transaction must not start yet")
    assert "first" in server.jobs
    backend.client.bulk_write = server.bulk_write
    backend.write(JOBS, "delete_one", {"_id": "first"})
    assert server.jobs == {}


@pytest.mark.parametrize(
    ("collection", "method", "arguments"),
    [
        ("nodes", "update_one", ({"_id": "file"}, {"$set": {"active_at": 1}})),
        ("jobs", "delete_many", ({"_id": {"$in": ["a", "b"]}},)),
        ("jobs", "update_one", ({"state": "done"}, {"$set": {"seen": True}})),
        ("jobs", "delete_one", ({"_id": {"$in": ["a", "b"]}},)),
    ],
)
def test_other_writes_stay_in_a_transaction(owned, collection, method, arguments):
    backend, server = owned
    backend.transaction = Mock(return_value="done")
    target = SimpleNamespace(name=collection)
    assert backend.write(target, method, *arguments) == "done"
    assert server.commands == []


def test_single_commands_need_a_server_that_refuses_every_unowned_case(owned):
    backend, server = owned
    assert backend._verify_single_commands() is True
    assert server.owner is not None and server.owner["token"] == "mine"

    def ignore_checks(statements, **_kwargs):
        return SimpleNamespace(matched_count=len(statements))

    backend.client.bulk_write = ignore_checks
    assert backend._verify_single_commands() is False
    # MongoDB older than 8.0 has no such command.
    backend.client.bulk_write = Mock(side_effect=InvalidOperation("needs 8.0"))
    assert backend._verify_single_commands() is False
    backend.single_commands = False
    backend.transaction = Mock(return_value="saved")
    assert backend.write(JOBS, "insert_one", {"_id": "job"}) == "saved"


# ------------------------------------------------------------- transactions


def transient() -> OperationFailure:
    return OperationFailure(
        "WriteConflict", 112, {"errorLabels": ["TransientTransactionError"]}
    )


@pytest.mark.parametrize(
    "error",
    [
        transient(),
        ClientBulkWriteException({"error": transient()}, False),
        ClientBulkWriteException(
            {"error": {"ok": 0, "errorLabels": ["TransientTransactionError"]}}, False
        ),
    ],
    ids=["statement", "bulk-error", "bulk-reply"],
)
def test_a_transient_failure_says_that_nothing_was_saved(owned, error):
    backend, _ = owned
    with pytest.raises(TransactionConflict), backend.session_transaction():
        raise error


def test_other_failures_are_not_reported_as_transient(owned):
    backend, _ = owned
    with (
        pytest.raises(DatabaseUnavailable) as failure,
        backend.session_transaction(),
    ):
        raise ClientBulkWriteException({"error": None}, False)
    assert not isinstance(failure.value, TransactionConflict)


def test_a_commit_without_an_answer_is_repeated_and_then_reported(owned):
    backend, _ = owned
    unknown = OperationFailure(
        "lost", 91, {"errorLabels": ["UnknownTransactionCommitResult"]}
    )
    session = MagicMock()
    backend.client.start_session = Mock(return_value=session)
    session.__enter__.return_value = session
    session.commit_transaction.side_effect = [unknown, None]
    with backend.session_transaction():
        pass
    assert session.commit_transaction.call_count == 2
    session.commit_transaction.side_effect = unknown
    with pytest.raises(CommitUnknown), backend.session_transaction():
        pass
    assert session.commit_transaction.call_count == 5


def test_the_client_uses_one_time_limit_that_fits_inside_the_lease():
    backend = MongoBackend("mongodb://synthetic.invalid", "tgdrive")
    with closing(backend.client) as client:
        options = client.options
        assert options.timeout == mongo.COMMAND_SECONDS
        # These would be ignored next to it, so they are not set.
        assert options.pool_options.socket_timeout is None
        assert backend.db.write_concern.document == {"w": "majority"}
    assert mongo.OWNED_SECONDS + mongo.COMMAND_SECONDS <= mongo.LEASE_SECONDS

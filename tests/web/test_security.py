from __future__ import annotations

import pytest

from tgdrive.core.security import (
    InvalidSession,
    LoginLimiter,
    SessionManager,
    client_group,
    safe_name,
    verify_password,
)


def test_session_round_trip_and_expiry() -> None:
    manager = SessionManager(b"k" * 32, ttl_seconds=300)
    token = manager.create(now=1_000)

    payload = manager.verify(token, now=1_299)
    assert payload["iat"] == 1_000

    with pytest.raises(InvalidSession, match="expired"):
        manager.verify(token, now=1_300)
    with pytest.raises(InvalidSession, match="expired"):
        manager.verify(token, now=1_301)


def test_session_rejects_tampering_and_malformed_data() -> None:
    manager = SessionManager(b"k" * 32, ttl_seconds=300)
    token = manager.create(now=1_000)
    payload, signature = token.split(".")

    with pytest.raises(InvalidSession):
        manager.verify(f"{payload}x.{signature}", now=1_001)
    with pytest.raises(InvalidSession):
        manager.verify("not-a-session", now=1_001)


def test_a_checked_signature_is_reused_but_expiry_and_sign_out_are_not(
    monkeypatch,
) -> None:
    from tests.support.mongo_fixtures import FakeMongoBackend

    manager = SessionManager(
        b"k" * 32, ttl_seconds=300, mongo_backend=FakeMongoBackend()
    )
    read = []
    original = manager._read_claims

    def counted(token):
        read.append(token)
        return original(token)

    monkeypatch.setattr(manager, "_read_claims", counted)
    token, other = manager.create(now=1_000), manager.create(now=1_000)
    manager.verify(token, now=1_001)["demo_admin"] = True
    for _ in range(3):
        # A caller cannot change what the next one gets.
        assert "demo_admin" not in manager.verify(token, now=1_001)
    assert read == [token]
    with pytest.raises(InvalidSession, match="timestamp"):
        manager.verify(token, now=900)
    with pytest.raises(InvalidSession, match="expired"):
        manager.verify(token, now=1_300)
    manager.revoke(token)
    with pytest.raises(InvalidSession, match="revoked"):
        manager.verify(token, now=1_001)
    assert manager.verify(other, now=1_001)["iat"] == 1_000


def test_only_valid_tokens_are_remembered_and_only_a_limited_number(
    monkeypatch,
) -> None:
    from tgdrive.core import security

    monkeypatch.setattr(security, "_CHECKED_SESSIONS", 4)
    manager = SessionManager(b"k" * 32, ttl_seconds=300)
    token = manager.create(now=1_000)
    for index in range(20):
        with pytest.raises(InvalidSession):
            manager.verify(f"{token}{index}", now=1_001)
    assert not manager._claims
    for _ in range(20):
        manager.verify(manager.create(now=1_000), now=1_001)
        assert len(manager._claims) <= 4


def test_login_limiter_is_a_sliding_window() -> None:
    limiter = LoginLimiter(attempts=2, window_seconds=10)

    limiter.failure("client", now=1.0)
    assert limiter.check("client", now=2.0).allowed
    limiter.failure("client", now=2.0)
    decision = limiter.check("client", now=3.0)
    assert not decision.allowed
    assert decision.retry_after == 8
    assert limiter.check("client", now=12.1).allowed


def test_success_clears_login_failures() -> None:
    limiter = LoginLimiter(attempts=1, window_seconds=10)
    limiter.failure("client", now=1.0)
    limiter.success("client")
    assert limiter.check("client", now=2.0).allowed


def test_login_limiter_bounds_unique_client_state() -> None:
    limiter = LoginLimiter(attempts=1, window_seconds=10, max_clients=2)
    limiter.failure("first", now=1.0)
    limiter.failure("second", now=1.0)
    limiter.failure("third", now=1.0)

    assert limiter.check("first", now=2.0).allowed


def test_login_attempts_are_counted_per_visitor() -> None:
    assert client_group("192.0.2.1") == "192.0.2.1"
    assert client_group("2001:db8:1:2:aaaa::1") == "2001:db8:1:2::/64"
    assert client_group("2001:db8:1:2:bbbb::9") == "2001:db8:1:2::/64"
    assert client_group("2001:db8:1:3::1") != "2001:db8:1:2::/64"
    assert client_group("::ffff:192.0.2.1") == "192.0.2.1"
    assert client_group("unknown") == "unknown"


def test_sign_in_saves_once_and_clears_expired_sessions_together() -> None:
    from tests.support.mongo_fixtures import FakeMongoBackend

    backend = FakeMongoBackend()
    writes: list[str] = []
    save, transaction = backend.write, backend.transaction

    def write(collection, method, *args, **kwargs):
        writes.append(method)
        return save(collection, method, *args, **kwargs)

    def in_transaction(operation):
        writes.append("transaction")
        return transaction(operation)

    backend.write, backend.transaction = write, in_transaction
    manager = SessionManager(b"k" * 32, ttl_seconds=300, mongo_backend=backend)
    first = manager.create(now=1_000)
    assert writes == ["insert_one"]
    # A restarted server must clear rows that expired while it was stopped.
    manager = SessionManager(b"k" * 32, ttl_seconds=300, mongo_backend=backend)
    second = manager.create(now=1_300)
    assert writes == ["insert_one", "transaction"]
    assert backend.db.sessions.count_documents({}) == 1
    assert manager.verify(second, now=1_301)["iat"] == 1_300
    with pytest.raises(InvalidSession):
        manager.verify(first, now=1_301)


def test_reload_follows_changes_made_by_the_previous_instance() -> None:
    from tests.support.mongo_fixtures import FakeMongoBackend

    backend = FakeMongoBackend()
    old = SessionManager(b"k" * 32, ttl_seconds=300, mongo_backend=backend)
    revoked = old.create(now=1_000)
    new = SessionManager(b"k" * 32, ttl_seconds=300, mongo_backend=backend)
    old.revoke(revoked)
    added = old.create(now=1_001)
    assert new.verify(revoked, now=1_002)
    new.reload()
    with pytest.raises(InvalidSession, match="revoked"):
        new.verify(revoked, now=1_002)
    assert new.verify(added, now=1_002)["iat"] == 1_001


def test_safe_name_removes_paths_controls_and_dangerous_empty_names() -> None:
    assert safe_name("../../folder\\report.txt") == "report.txt"
    assert safe_name("\r\n") == "file"
    assert safe_name("..") == "file"
    assert safe_name(" report + 100%.txt ") == "report + 100%.txt"


def test_password_comparison() -> None:
    assert verify_password("secret", "secret")
    assert not verify_password("secret", "other")


def test_mongodb_sessions_support_concurrent_range_checks_and_logins():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, RLock
    from types import SimpleNamespace

    class Sessions:
        """Thread-safe MongoDB collection double; no external database is used."""

        def __init__(self):
            self.rows = {}
            self.lock = RLock()

        def find(self, query):
            with self.lock:
                return [
                    dict(row)
                    for row in self.rows.values()
                    if row["expires"] > query["expires"]["$gt"]
                ]

        def insert_one(self, row):
            with self.lock:
                self.rows[row["_id"]] = dict(row)

        def delete_one(self, query):
            with self.lock:
                self.rows.pop(query["_id"], None)

        def delete_many(self, query):
            with self.lock:
                for identity in [
                    key
                    for key, row in self.rows.items()
                    if row["expires"] <= query["expires"]["$lte"]
                ]:
                    del self.rows[identity]

    collection = Sessions()
    backend = SimpleNamespace(
        db=SimpleNamespace(sessions=collection),
        write=lambda target, method, *args: getattr(target, method)(*args),
    )

    manager = SessionManager(b"k" * 32, ttl_seconds=300, mongo_backend=backend)
    existing = manager.create(now=1_000)
    start = Barrier(16)

    def check_and_login(_worker):
        start.wait(timeout=10)
        for _ in range(40):
            assert manager.verify(existing, now=1_001)["iat"] == 1_000
            token = manager.create(now=1_001)
            assert manager.verify(token, now=1_002)["iat"] == 1_001
            manager.revoke(token)
            with pytest.raises(InvalidSession, match="revoked"):
                manager.verify(token, now=1_002)

    try:
        with ThreadPoolExecutor(max_workers=16) as workers:
            list(workers.map(check_and_login, range(16)))
        manager.revoke(existing)
        with pytest.raises(InvalidSession, match="revoked"):
            manager.verify(existing, now=1_002)
    finally:
        manager.close()

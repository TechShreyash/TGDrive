"""Authentication, request throttling, and untrusted-name helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
import unicodedata
from collections import OrderedDict, deque
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Final

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from pymongo.errors import PyMongoError

SESSION_COOKIE: Final = "tgdrive_session"
_TOKEN_VERSION: Final = 1
# How long a visitor of an open demo keeps one session. The website asks for the
# next one after half of this time.
VISITOR_SESSION_SECONDS: Final = 6 * 3600
# Sessions whose signature was checked. Only valid tokens take a place here.
_CHECKED_SESSIONS: Final = 1024


def credential_session_key(key: bytes, credential: str) -> bytes:
    """Invalidate browser sessions when the configured owner credential changes.

    Derive from the configured value, rather than a freshly salted login hash,
    so ordinary restarts preserve sessions. Share-link keys stay independent.
    """

    return hmac.new(
        key, b"tgdrive/owner-session/v1\0" + credential.encode(), hashlib.sha256
    ).digest()


def demo_admin_session_key(key: bytes, credential: str) -> bytes:
    """Keep demo administrator sessions independent of ordinary owner sessions."""

    return hmac.new(
        key, b"tgdrive/demo-admin-session/v1\0" + credential.encode(), hashlib.sha256
    ).digest()


def demo_visitor_session_key(key: bytes, credential: str) -> bytes:
    """Sign the sessions an open demo gives to visitors who have no password."""

    return hmac.new(
        key, b"tgdrive/demo-visitor-session/v1\0" + credential.encode(), hashlib.sha256
    ).digest()


class InvalidSession(ValueError):
    """Raised when a session token is invalid or expired."""


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


class SessionManager:
    """Create and verify compact HMAC-authenticated admin sessions."""

    def __init__(
        self,
        key: bytes,
        ttl_seconds: int,
        *,
        mongo_backend=None,
        demo_admin_key: bytes | None = None,
        demo_visitor_key: bytes | None = None,
    ) -> None:
        if len(key) < 32:
            raise ValueError("session key must contain at least 32 bytes")
        if demo_admin_key is not None and len(demo_admin_key) < 32:
            raise ValueError(
                "demo administrator session key must contain at least 32 bytes"
            )
        self._key = key
        self._demo_admin_key = demo_admin_key
        self._demo_visitor_key = demo_visitor_key
        self._ttl_seconds = ttl_seconds
        self._mongo_backend = mongo_backend
        self._mongo = mongo_backend.db.sessions if mongo_backend is not None else None
        # Token digest to expiry. Expired rows stay until the next sign-in.
        self._mongo_sessions: dict[str, int] = {}
        # Token digest to claims. Expiry and sign-out are checked every time.
        self._claims: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        """Read saved sessions again.

        Another instance can sign people in and out until this one owns the
        database, so startup calls this once more after taking ownership.
        """
        if self._mongo is None:
            return
        from tgdrive.storage.mongo import DatabaseUnavailable

        try:
            self._mongo_sessions = {
                row["_id"]: row["expires"] for row in self._mongo.find({})
            }
        except PyMongoError:
            raise DatabaseUnavailable(
                "MongoDB is unavailable. Restore database access, then restart "
                "TGDrive. Owner sign-in requires the configured database."
            ) from None

    def close(self) -> None:
        """The shared MongoDB backend owns its connection lifecycle."""

    def revoke(self, token: str) -> None:
        with suppress(InvalidSession):
            if self.verify(token).get("demo_visitor"):
                return  # Nothing is stored, and anyone can get another one.
        if self._mongo is not None:
            assert self._mongo_backend is not None
            digest = hashlib.sha256(token.encode()).hexdigest()
            self._mongo_backend.write(self._mongo, "delete_one", {"_id": digest})
            self._mongo_sessions.pop(digest, None)
            return

    def create(
        self,
        *,
        now: int | None = None,
        demo_admin: bool = False,
        recovery_shell: bool = False,
    ) -> str:
        signing_key = self._demo_admin_key if demo_admin else self._key
        if signing_key is None:
            raise ValueError("Demo administrator sign-in is not configured")
        issued_at = int(time.time() if now is None else now)
        payload: dict[str, Any] = {
            "v": _TOKEN_VERSION,
            "iat": issued_at,
            "exp": issued_at + self._ttl_seconds,
            "nonce": secrets.token_urlsafe(18),
        }
        if demo_admin:
            payload["demo_admin"] = True
        token = self._sign(payload, signing_key)
        if self._mongo is not None:
            digest = hashlib.sha256(token.encode()).hexdigest()
            self._save(
                {
                    "_id": digest,
                    "expires": payload["exp"],
                    **({"recovery_shell": True} if recovery_shell else {}),
                },
                issued_at,
            )
            self._mongo_sessions[digest] = payload["exp"]
        return token

    @property
    def visitor_seconds(self) -> int:
        return min(self._ttl_seconds, VISITOR_SESSION_SECONDS)

    def create_visitor(self, *, now: int | None = None) -> str:
        """A restricted session for an open demo, proven by its signature alone.

        Nothing is stored, so visitors cannot fill the database or the memory.
        """
        if self._demo_visitor_key is None:
            raise ValueError("Demo visits without a password are not enabled")
        issued_at = int(time.time() if now is None else now)
        return self._sign(
            {
                "v": _TOKEN_VERSION,
                "iat": issued_at,
                "exp": issued_at + self.visitor_seconds,
                "nonce": secrets.token_urlsafe(18),
                "demo_visitor": True,
            },
            self._demo_visitor_key,
        )

    @staticmethod
    def _signature(encoded: str, key: bytes) -> str:
        return _b64encode(
            hmac.new(key, encoded.encode("ascii"), hashlib.sha256).digest()
        )

    @classmethod
    def _sign(cls, payload: dict[str, Any], key: bytes) -> str:
        encoded = _b64encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
        )
        return f"{encoded}.{cls._signature(encoded, key)}"

    def _save(self, row: dict[str, object], now: int) -> None:
        """Insert one session, clearing expired ones in the same transaction."""
        collection, backend = self._mongo, self._mongo_backend
        assert collection is not None and backend is not None
        expired = [
            digest
            for digest, expires in list(self._mongo_sessions.items())
            if expires <= now
        ]
        if not expired:
            backend.write(collection, "insert_one", row)
            return

        def replace_expired(session) -> None:
            backend.fence(session)
            collection.delete_many({"expires": {"$lte": now}}, session=session)
            collection.insert_one(row, session=session)

        backend.transaction(replace_expired)
        for digest in expired:
            self._mongo_sessions.pop(digest, None)

    def _signed_claims(self, token: str, digest: str) -> dict[str, Any]:
        """Check everything about a token that can never change.

        Every request and every streamed block asks for this.
        """
        payload = self._claims.get(digest)
        if payload is None:
            payload = self._read_claims(token)
            if len(self._claims) >= _CHECKED_SESSIONS:
                self._claims.clear()
            self._claims[digest] = payload
        return payload

    def _read_claims(self, token: str) -> dict[str, Any]:
        encoded, supplied_signature = token.split(".", 1)
        keys = {
            None: self._key,
            "demo_admin": self._demo_admin_key,
            "demo_visitor": self._demo_visitor_key,
        }
        # Compare with every key, whatever the token claims.
        signed_by = [
            capability
            for capability, key in keys.items()
            if key is not None
            and hmac.compare_digest(supplied_signature, self._signature(encoded, key))
        ]
        if not signed_by:
            raise InvalidSession("invalid session signature")
        payload = json.loads(_b64decode(encoded))
        if not isinstance(payload, dict):
            raise InvalidSession("malformed session")
        claimed = [
            capability
            for capability in ("demo_admin", "demo_visitor")
            if payload.get(capability) is True
        ]
        # Each key proves one capability: a visitor cannot claim another one.
        if (claimed or [None]) != signed_by:
            raise InvalidSession("invalid session capability signature")
        if payload.get("v") != _TOKEN_VERSION:
            raise InvalidSession("unsupported session version")
        if not isinstance(payload.get("exp"), int):
            raise InvalidSession("session expired")
        if not isinstance(payload.get("iat"), int):
            raise InvalidSession("invalid session timestamp")
        if not isinstance(payload.get("nonce"), str):
            raise InvalidSession("invalid session nonce")
        return payload

    def verify(self, token: str, *, now: int | None = None) -> dict[str, int | str]:
        try:
            digest = hashlib.sha256(token.encode()).hexdigest()
            payload = self._signed_claims(token, digest)
        except InvalidSession:
            raise
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            raise InvalidSession("malformed session") from exc
        current_time = int(time.time() if now is None else now)
        if payload["exp"] <= current_time:
            raise InvalidSession("session expired")
        if payload["iat"] > current_time + 60:
            raise InvalidSession("invalid session timestamp")
        if (
            self._mongo is not None
            and not payload.get("demo_visitor")
            and self._mongo_sessions.get(digest, 0) <= current_time
        ):
            raise InvalidSession("Session was revoked")
        return dict(payload)


@dataclass(frozen=True, slots=True)
class LoginDecision:
    allowed: bool
    retry_after: int = 0


def client_group(address: str) -> str:
    """The visitor to count attempts for: one IPv4 address or one IPv6 /64.

    An IPv6 customer owns at least a /64 and can use any address in it.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network((int(ip), 64), strict=False))
    return str(ip)


class LoginLimiter:
    """Small in-memory sliding-window limiter for password attempts."""

    def __init__(
        self,
        attempts: int = 5,
        window_seconds: int = 300,
        max_clients: int = 10_000,
    ) -> None:
        if attempts <= 0 or window_seconds <= 0 or max_clients <= 0:
            raise ValueError("login limiter settings must be positive")
        self._attempts = attempts
        self._window = window_seconds
        self._max_clients = max_clients
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, key: str, *, now: float | None = None) -> LoginDecision:
        current = time.monotonic() if now is None else now
        failures = self._failures.get(key)
        if failures is None:
            if len(self._failures) >= self._max_clients:
                self._failures.popitem(last=False)
            failures = deque()
            self._failures[key] = failures
        else:
            self._failures.move_to_end(key)
        while failures and failures[0] <= current - self._window:
            failures.popleft()
        if len(failures) < self._attempts:
            return LoginDecision(True)
        retry_after = max(1, int(self._window - (current - failures[0])))
        return LoginDecision(False, retry_after)

    def failure(self, key: str, *, now: float | None = None) -> None:
        current = time.monotonic() if now is None else now
        self.check(key, now=current)
        self._failures[key].append(current)

    def success(self, key: str) -> None:
        self._failures.pop(key, None)


def verify_password(candidate: str, expected: str) -> bool:
    """Compare passwords without content-dependent early exits."""

    if expected.startswith("$argon2id$"):
        try:
            return PasswordHasher().verify(expected, candidate)
        except VerificationError:
            return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def safe_name(value: str | None, *, fallback: str = "file") -> str:
    """Normalize an untrusted display/file name without interpreting it as a path."""

    raw = (value or "").replace("\\", "/").rsplit("/", 1)[-1]
    normalized = unicodedata.normalize("NFC", raw).strip()
    normalized = "".join(
        char for char in normalized if unicodedata.category(char) != "Cc"
    )
    normalized = normalized.strip(". ")
    if normalized in {"", ".", ".."}:
        normalized = fallback
    # Telegram and common filesystems become unreliable with very long names.
    return normalized[:240]

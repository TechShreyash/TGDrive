"""Write locks of WebDAV clients, so that two programs never save over each other.

They are only in memory: one process serves the drive, and after a restart they are
gone, which RFC 4918 allows. They count for WebDAV requests alone. The website and the
API do not know them.

A lock belongs to an address, not to an item. Names that differ only in capital
letters cannot be in one folder, so they share a lock.
"""

from __future__ import annotations

import re
import time
import uuid
from collections import Counter, OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from tgdrive.storage.store import _name_key
from tgdrive.webdav.call import Refused
from tgdrive.webdav.paths import BadAddress, destination_names, href
from tgdrive.webdav.xml import LockRequest, active_lock

type Path = tuple[str, ...]

# Clients renew a lock while they need it. One that crashed blocks others this long.
MAX_LOCK_SECONDS = 600
# davfs2 keeps one for each new file until it is uploaded, so a copied folder needs
# many. Each takes about 1 KB of memory.
MAX_LOCKS = 10_000
# A laptop can sleep while a document is open. What is remembered of a lock that ended
# by time lets its client save afterwards, if the file is still the same.
REMEMBERED_SECONDS = 24 * 3600
MAX_REMEMBERED = 1000
_SWEEP_SECONDS = 60


def lock_path(names: Iterable[str]) -> Path:
    return tuple(_name_key(name) for name in names)


def wanted_seconds(header: str) -> int:
    """The first time in a ``Timeout`` header that TGDrive can read, up to its limit."""
    for value in header.split(","):
        kind, _, seconds = value.strip().lower().partition("-")
        if kind == "second" and seconds.isascii() and seconds.isdigit():
            return max(1, min(int(seconds[:10]), MAX_LOCK_SECONDS))
    return MAX_LOCK_SECONDS


@dataclass(slots=True, eq=False)
class Lock:
    path: Path
    names: tuple[str, ...]
    address: str
    folder: bool
    deep: bool  # For a folder: everything in it, and not only its list of names.
    exclusive: bool
    owner: str
    owner_is_address: bool
    password_id: str
    seconds: int
    expires: float
    token: str = field(default_factory=lambda: f"opaquelocktoken:{uuid.uuid4()}")
    # Uploads that named this lock and still run. It does not end during them.
    uses: int = 0
    # The ID of the file that this client knows: from when it made the lock, or what
    # it saved since. A folder has none, because its ID says nothing about its files.
    version: str | None = None

    def renew(self, seconds: int) -> None:
        self.seconds = seconds
        self.expires = time.monotonic() + seconds

    def address_for(self, prefix: Sequence[str] = ()) -> str:
        if not prefix:
            return self.address
        prefix_path = lock_path(prefix)
        if (
            len(self.path) >= len(prefix_path)
            and self.path[: len(prefix_path)] == prefix_path
        ):
            return href(list(self.names[len(prefix_path) :]), folder=self.folder)
        return href([], folder=True)

    def touches(self, target: Target) -> bool:
        """Whether this lock protects something that a change of the target needs."""
        inside = len(target.path) - len(self.path)
        if inside >= 0:
            return target.path[: len(self.path)] == self.path and (
                inside == 0 or self.deep or (inside == 1 and target.membership)
            )
        return target.below and self.path[: len(target.path)] == target.path

    def describe(self, *, secret: bool = True, prefix: Sequence[str] = ()) -> str:
        """The lock as clients read it. Its token is only for the one that made it.

        davfs2 looks for its own forgotten locks by the user name, which is the same
        for everybody here. With the token it would overwrite the file of another one.
        """
        left = self.expires - time.monotonic()
        return active_lock(
            token=self.token if secret else "",
            address=self.address_for(prefix),
            exclusive=self.exclusive,
            deep=self.deep,
            owner=self.owner,
            owner_is_address=self.owner_is_address,
            seconds=max(1, round(left)) if not self.uses else self.seconds,
        )


@dataclass(frozen=True, slots=True)
class Target:
    """An address that a request changes, and which locks protect it."""

    path: Path
    # The name appears or disappears, which changes the folder that holds it.
    membership: bool = False
    # Everything below it goes with it.
    below: bool = False


def note_version(submitted: Iterable[Lock], path: Path, version: str) -> None:
    """Remember what a client saved with its lock on this file."""
    for lock in submitted:
        if lock.path == path:
            lock.version = version


def _locked(lock: Lock, prefix: Sequence[str] = ()) -> Refused:
    return Refused(
        423,
        "Another program has locked this. Try again when it is finished.",
        condition="lock-token-submitted",
        address=lock.address_for(prefix),
    )


class LockTable:
    """Runs on the event loop. Between a check and its result nothing else runs."""

    def __init__(self, allowed: Callable[[str], bool]) -> None:
        # Whether an app password still works. Its locks end when it is revoked.
        self._allowed = allowed
        # Tuples are replaced and never changed: listings read them in a thread.
        self._at: dict[Path, tuple[Lock, ...]] = {}
        self._tokens: dict[str, Lock] = {}
        self._counts: Counter[str] = Counter()
        # Locks that ended by time, the oldest first. They protect nothing.
        self._ended: OrderedDict[str, Lock] = OrderedDict()
        self._sweep_at = 0.0
        # Changes that are being made at the moment; see ``changing``.
        self._changes: list[Target] = []

    # --------------------------------------------------------------- lookups

    @property
    def empty(self) -> bool:
        self._sweep()
        return not self._at

    def _live(self, lock: Lock) -> bool:
        return (lock.uses > 0 or lock.expires > time.monotonic()) and self._allowed(
            lock.password_id
        )

    def covering(self, path: Path) -> list[Lock]:
        """The locks that protect the item at this address."""
        if not self._at:
            return []
        return [
            lock
            for end in range(len(path) + 1)
            for lock in self._at.get(path[:end], ())
            if (lock.deep or end == len(path)) and self._live(lock)
        ]

    def below(self, path: Path) -> list[Lock]:
        """The locks on anything inside this folder."""
        return [
            lock
            for lock in self._tokens.values()
            if len(lock.path) > len(path)
            and lock.path[: len(path)] == path
            and self._live(lock)
        ]

    def describe(self, names: Sequence[str], *, prefix: Sequence[str] = ()) -> str:
        """The locks on an address, for anybody who asks."""
        found = self.covering(lock_path(names))
        return "".join(lock.describe(secret=False, prefix=prefix) for lock in found)

    def held(self, token: str, password_id: str) -> Lock | None:
        """The lock with this token, only for the app password that made it."""
        lock = self._tokens.get(token)
        if lock is None or lock.password_id != password_id or not self._live(lock):
            return None
        return lock

    def ended(self, token: str, password_id: str) -> Lock | None:
        """A file lock that ended by time lately, for the password that made it."""
        lock = self._tokens.get(token) or self._ended.get(token)
        if (
            lock is None
            or lock.password_id != password_id
            or lock.version is None
            or not self._allowed(password_id)
            or self._live(lock)
            or lock.expires + REMEMBERED_SECONDS <= time.monotonic()
        ):
            return None
        return lock

    def revive(self, lock: Lock) -> bool:
        """Give an ended lock back, unless another one is there now."""
        if self.covering(lock.path):
            return False
        self._ended.pop(lock.token, None)
        if lock.token not in self._tokens:
            self._insert(lock)
        lock.renew(lock.seconds)
        return True

    # --------------------------------------------------------------- changes

    def check(
        self,
        targets: Iterable[Target],
        submitted: Collection[Lock],
        *,
        prefix: Sequence[str] = (),
    ) -> None:
        """Refuse a change that locks forbid, unless the client named them.

        Several shared locks can protect one item. Naming one of them is enough.
        """

        def permitted(locks: list[Lock]) -> None:
            if locks and not any(lock in submitted for lock in locks):
                raise _locked(locks[0], prefix)

        if not self._at:
            return
        for target in targets:
            permitted(self.covering(target.path))
            if target.membership and target.path:
                permitted(self.covering(target.path[:-1]))
            if target.below:
                for lock in self.below(target.path):
                    permitted(self.covering(lock.path))

    @contextmanager
    def changing(
        self,
        targets: Sequence[Target],
        submitted: Collection[Lock],
        *,
        prefix: Sequence[str] = (),
    ) -> Iterator[None]:
        """Make a change that the locks permit. New locks wait until it is done.

        Otherwise a client could lock a file, read it, and then lose the change that
        was already on its way.
        """
        self.check(targets, submitted, prefix=prefix)
        self._changes += targets
        try:
            yield
        finally:
            for target in targets:
                self._changes.remove(target)

    def in_change(self, path: Path, *, deep: bool) -> bool:
        """Whether something that a new lock would protect changes at the moment."""
        for target in self._changes:
            shorter = min(len(target.path), len(path))
            if target.path[:shorter] != path[:shorter]:
                continue
            distance = len(target.path) - len(path)
            if (
                distance == 0
                or (distance > 0 and deep)
                or (distance == 1 and target.membership)
                or (distance < 0 and target.below)
            ):
                return True
        return False

    @contextmanager
    def kept(self, locks: Collection[Lock]) -> Iterator[None]:
        """Keep locks during an upload, which can take longer than their time."""
        for lock in locks:
            lock.uses += 1
        try:
            yield
        finally:
            for lock in locks:
                lock.uses -= 1
                if not lock.uses:
                    lock.expires = max(lock.expires, time.monotonic() + lock.seconds)

    # ----------------------------------------------------- locks themselves

    def add(
        self,
        names: Sequence[str],
        wanted: LockRequest,
        *,
        folder: bool,
        deep: bool,
        password_id: str,
        seconds: int,
        prefix: Sequence[str] = (),
    ) -> Lock:
        path = lock_path(names)
        others = self.covering(path) + (self.below(path) if deep else [])
        for other in others:
            if wanted.exclusive or other.exclusive:
                raise Refused(
                    423,
                    "Another program has locked this. Try again when it is finished.",
                    condition="no-conflicting-lock",
                    address=other.address_for(prefix),
                )
        if self._counts[password_id] >= MAX_LOCKS:
            self._sweep(now=True)
            if self._counts[password_id] >= MAX_LOCKS:
                raise Refused(
                    503,
                    "This app password has too many locks. Try again shortly.",
                    headers={"Retry-After": "30"},
                )
        self._sweep()
        lock = Lock(
            path=path,
            names=tuple(names),
            address=href(list(names), folder=folder),
            folder=folder,
            deep=deep,
            exclusive=wanted.exclusive,
            owner=wanted.owner,
            owner_is_address=wanted.owner_is_address,
            password_id=password_id,
            seconds=seconds,
            expires=time.monotonic() + seconds,
        )
        self._insert(lock)
        return lock

    def _insert(self, lock: Lock) -> None:
        self._at[lock.path] = (*self._at.get(lock.path, ()), lock)
        self._tokens[lock.token] = lock
        self._counts[lock.password_id] += 1

    def remove(self, lock: Lock) -> None:
        self._ended.pop(lock.token, None)
        if self._tokens.pop(lock.token, None) is None:
            return
        self._counts[lock.password_id] -= 1
        left = tuple(other for other in self._at[lock.path] if other is not lock)
        if left:
            self._at[lock.path] = left
        else:
            del self._at[lock.path]

    def remove_all(self, path: Path, *, itself: bool = True) -> None:
        """Forget the locks of an item that is gone, and of everything in it."""
        if not self._at:
            return
        for lock in self.below(path) + list(self._at.get(path, ()) if itself else ()):
            self.remove(lock)

    def _sweep(self, *, now: bool = False) -> None:
        """Take out the locks that have ended, at most once a minute."""
        moment = time.monotonic()
        if not now and moment < self._sweep_at:
            return
        self._sweep_at = moment + _SWEEP_SECONDS
        for lock in tuple(self._tokens.values()):
            if not self._live(lock):
                self.remove(lock)
                if lock.version is not None and self._allowed(lock.password_id):
                    self._ended[lock.token] = lock
        while self._ended:
            oldest = next(iter(self._ended.values()))
            if (
                len(self._ended) <= MAX_REMEMBERED
                and oldest.expires + REMEMBERED_SECONDS > moment
            ):
                break
            del self._ended[oldest.token]


# ------------------------------------------------------------------- If header


@dataclass(frozen=True, slots=True)
class Condition:
    value: str
    is_etag: bool
    negated: bool


@dataclass(frozen=True, slots=True)
class ConditionList:
    """Conditions that must all be true, for one address or for the whole request."""

    names: tuple[str, ...] | None  # None: the header names no address.
    conditions: tuple[Condition, ...]
    elsewhere: bool = False  # The address is not in this drive, so nothing is true.


_IF_PART = re.compile(
    r"\s*(?:(?P<open>\()|(?P<close>\))|(?P<negated>[Nn][Oo][Tt])(?=[\s<\[])"
    r'|<(?P<address>[^<>]*)>|\[\s*(?P<etag>(?:W/)?"[^"]*"|[^\]\s]*)\s*\])'
)


def read_if(header: str) -> list[ConditionList]:
    """The ``If`` header: at least one of its lists must be true.

    For example ``(<token> ["etag"])`` or ``</dav/a.txt> (<token>) (Not <token>)``.
    """
    bad = Refused(400, "The If header is not valid.")
    lists: list[ConditionList] = []
    names: tuple[str, ...] | None = None
    elsewhere = negated = False
    unused_address = False
    inside: list[Condition] | None = None
    position, header = 0, header.rstrip()
    while position < len(header):
        part = _IF_PART.match(header, position)
        if part is None:
            raise bad
        position = part.end()
        if inside is None:
            if part["open"]:
                inside, unused_address = [], False
            elif part["address"] is not None and not unused_address:
                if lists and lists[0].names is None and not lists[0].elsewhere:
                    raise bad  # Either every list has an address or none has.
                unused_address, elsewhere = True, False
                try:
                    names = tuple(destination_names(part["address"]))
                except BadAddress:
                    names, elsewhere = None, True
            else:
                raise bad
        elif part["close"]:
            if not inside or negated:
                raise bad
            lists.append(ConditionList(names, tuple(inside), elsewhere))
            inside = None
        elif part["negated"] and not negated:
            negated = True
        elif part["address"] is not None or part["etag"] is not None:
            etag = part["etag"]
            value = part["address"] if etag is None else etag.removeprefix("W/")
            inside.append(Condition(value, etag is not None, negated))
            negated = False
        else:
            raise bad
    if inside is not None or unused_address or not lists:
        raise bad
    return lists

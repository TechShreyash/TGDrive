"""Lifecycle-safe leasing for Telegram bot and user clients."""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from statistics import median
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from weakref import WeakKeyDictionary

from tgdrive.media.media_scheduler import (
    MediaPriority,
    MediaPriorityScope,
    current_fair_group,
    effective_priority,
)
from tgdrive.media.port import MediaErrorInfo, data_center_of, reads_directly
from tgdrive.telegram.connection_errors import (
    TelegramConnectionError,
    connection_problem,
    removed_sender,
)
from tgdrive.telegram.origin_admission import OriginAdmissionQueue
from tgdrive.telegram.send_pace import SendPace
from tgdrive.transfers.bandwidth import admission_wait

if TYPE_CHECKING:
    from tgdrive.core.config import Settings
    from tgdrive.transfers.background import BackgroundAdmission
    from tgdrive.transfers.bandwidth import FileBandwidth

logger = logging.getLogger(__name__)

type ClientKind = Literal["bot", "user"]

# First and longest wait before an account that failed is tried again.
REPAIR_FIRST_SECONDS = 60.0
REPAIR_LONGEST_SECONDS = 3600.0
REPAIR_CHECK_SECONDS = 30.0

# A read is stuck after this long, if others need less than a third of the time.
STUCK_SECONDS = 0.5
STUCK_FACTOR = 3
# A connection is slow if good ones are twice as fast. If those need more than this
# for a part (17 Mbps), the line itself is slow and a new connection does not help.
OUTPACED_FACTOR = 2
GOOD_PART_SECONDS = 0.25

# A shorter send says little about the speed of an account, and may go to any.
LARGE_UPLOAD_BYTES = 64 * 1024**2
# Normal bots differ by up to 15 %, slow ones need about twice as long.
SLOW_UPLOAD_FACTOR = 1.5
# Then a slow account gets another try: its speed changes over the day.
SLOW_UPLOAD_SECONDS = 3600.0


class TelegramClientLifecycle(Protocol):
    """The small portion of the Telegram client lifecycle used by the pool."""

    def start(self) -> Any | Awaitable[Any]: ...

    def stop(self) -> Any | Awaitable[Any]: ...


type ClientFactory = Callable[
    [], TelegramClientLifecycle | Awaitable[TelegramClientLifecycle]
]
type ClientSource = TelegramClientLifecycle | ClientFactory
type ClientConfiguration = tuple[str | None, str | None, ClientSource]
type ClientEntry = ClientSource | ClientConfiguration


class PoolState(StrEnum):
    NEW = "new"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    FAILED = "failed"


class ClientPoolError(RuntimeError):
    """Base class for client-pool failures."""


class ClientPoolNotRunning(ClientPoolError):
    """A lease was requested while the pool was not accepting work."""


class NoClientAvailable(ClientPoolError):
    """No started, healthy client satisfies a lease request."""


class DuplicateClientIdentity(ClientPoolError):
    """A second configured connection resolves to an already pooled account."""


class NoPremiumClientAvailable(NoClientAvailable):
    """A premium lease was requested without a usable user client."""


class ClientPoolStartError(ClientPoolError):
    """One or more clients failed to start.

    All clients that were materialized are asked to stop before this exception
    is raised.  The original exceptions remain available in ``failures``.
    """

    def __init__(
        self,
        failures: tuple[tuple[str, BaseException], ...],
        cleanup_failures: tuple[tuple[str, BaseException], ...] = (),
    ) -> None:
        self.failures = failures
        self.cleanup_failures = cleanup_failures
        labels = ", ".join(
            f"{name} ({type(error).__name__})" for name, error in failures
        )
        message = f"failed to start client pool: {labels}"
        if cleanup_failures:
            message += f"; {len(cleanup_failures)} cleanup operation(s) also failed"
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class ClientStatus:
    name: str
    kind: ClientKind
    started: bool
    healthy: bool
    connected: bool | None
    active_leases: int
    last_error_type: str | None
    display_name: str | None = None
    username: str | None = None
    identity_refreshing: bool = False
    identity_retry_at: float | None = None
    error: str | None = None
    error_code: str | None = None
    configuration_key: str | None = None


@dataclass(frozen=True, slots=True)
class PoolHealth:
    state: PoolState
    ready: bool
    total_clients: int
    started_clients: int
    healthy_clients: int
    active_leases: int
    bot_clients: int
    premium_clients: int


@dataclass(slots=True)
class _ClientSlot:
    source: ClientSource
    kind: ClientKind
    index: int
    is_factory: bool
    client: TelegramClientLifecycle | None = None
    started: bool = False
    healthy: bool = False
    active: int = 0
    selected_at: int = 0
    media_active: int = 0
    download_active: int = 0
    cooldown_until: float = 0
    # Large uploads prefer other free accounts until then (monotonic clock).
    slow_upload_until: float = -math.inf
    error: BaseException | None = None
    needs_stop: bool = False
    # Credential identity used by ``reconfigure`` to keep unchanged clients.
    key: str | None = None
    # Account name known before start (bots), so leases can wait for it.
    identity: str | None = None
    starting: bool = False
    # Next automatic repair (wall clock) and the wait after it; 0 when unset.
    repair_at: float = 0
    repair_delay: float = 0

    @property
    def fallback_name(self) -> str:
        return f"{self.kind}-{self.index + 1}"

    @property
    def name(self) -> str:
        value = getattr(self.client, "name", None)
        if value not in (None, ""):
            return str(value)
        return self.identity or self.fallback_name


def _label(slot: _ClientSlot) -> tuple[str, str]:
    return slot.kind, slot.name


def _part_sample(slot: _ClientSlot, data_center: int | None) -> tuple[float, float]:
    """When this account last got a part from there, and the seconds that one takes.

    Without a known data center, the latest part from any of them counts.
    """
    samples = getattr(slot.client, "download_part_samples", None) or {}
    never = -math.inf, 0.0
    if data_center is None:
        return max(samples.values(), default=never)
    return samples.get(data_center) or samples.get(None) or never


def _part_seconds(slot: _ClientSlot, data_center: int | None) -> float | None:
    """How long a part from there takes on this account, if measured lately."""
    at, seconds = _part_sample(slot, data_center)
    return seconds if time.monotonic() - at < 60 else None


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class ClientPool:
    """Own and fairly lease bot and premium-user clients.

    Sources may be already-created Telegram clients or zero-argument
    synchronous/asynchronous factories.  ``start`` and ``stop`` are
    idempotent; clients start and stop concurrently.
    """

    bandwidth: FileBandwidth | None = None
    background: BackgroundAdmission | None = None
    # Returns None when an account can use the storage channel again.
    channel_probe: Callable[[Any], Awaitable[object | None]] | None = None

    def __init__(
        self,
        bot_clients: Iterable[ClientEntry] = (),
        user_clients: Iterable[ClientEntry] = (),
        *,
        allow_partial_start: bool = False,
        media_send_interval: float = 0.0,
        uploads_per_bot: int = 1,
        media_cache_dir: Any = None,
        media_per_bot: int = 3,
        max_media_queue: int = 256,
    ) -> None:
        self._allow_partial_start = allow_partial_start
        self.media_cache_dir = media_cache_dir
        self._validate_upload_limit(uploads_per_bot)
        self._uploads_per_bot = uploads_per_bot
        self._validate_media_limit(media_per_bot)
        self._media_per_bot = media_per_bot
        self._validate_queue_limit(max_media_queue)
        self._max_media_queue = max_media_queue
        self._origin = OriginAdmissionQueue(max_queue=max_media_queue)
        # For each data center: when an account was measured, and its seconds a part.
        self._paces: dict[int | None, WeakKeyDictionary[Any, tuple[float, float]]] = {}
        # The latest large uploads: account, start, end and bytes per second.
        self._uploads: deque[tuple[_ClientSlot, float, float, float]] = deque(maxlen=64)
        self._slots: list[_ClientSlot] = []
        # Removed clients finish their leases here, then disconnect.
        self._retiring: list[_ClientSlot] = []
        self._retire_tasks: set[asyncio.Task] = set()
        sources_by_kind: tuple[tuple[ClientKind, Iterable[ClientEntry]], ...] = (
            ("bot", bot_clients),
            ("user", user_clients),
        )
        for kind, sources in sources_by_kind:
            for index, source in enumerate(sources):
                # ``(key, identity, source)`` entries can later be reconfigured.
                key, identity = None, None
                if isinstance(source, tuple):
                    key, identity, source = source
                is_factory = callable(source) and not callable(
                    getattr(source, "start", None)
                )
                self._slots.append(
                    _ClientSlot(
                        source=cast(ClientSource, source),
                        kind=kind,
                        index=index,
                        is_factory=is_factory,
                        client=None
                        if is_factory
                        else cast(TelegramClientLifecycle, source),
                        key=key,
                        identity=identity,
                    )
                )

        self._state = PoolState.NEW
        self._lifecycle_lock = asyncio.Lock()
        self._leases = asyncio.Condition()
        self._selection_counter = 0
        self._pace = SendPace(media_send_interval)
        self._send_lock = asyncio.Lock()
        self._next_send = 0.0
        self._channel_cooldown_until = 0.0
        self._account_cooldowns: dict[str, float] = {}
        self._repair_task: asyncio.Task | None = None
        self._repair_changed = asyncio.Event()

    @staticmethod
    def _validate_upload_limit(value: int) -> None:
        if type(value) is not int or value < 1:
            raise ValueError("Uploads per bot must be at least 1")

    @property
    def uploads_per_bot(self) -> int:
        return self._uploads_per_bot

    @staticmethod
    def _validate_media_limit(value: int) -> None:
        if type(value) is not int or value < 1:
            raise ValueError("Combined media activity must be at least 1")

    @property
    def media_per_bot(self) -> int:
        return self._media_per_bot

    async def set_media_per_bot(self, value: int) -> None:
        self._validate_media_limit(value)
        async with self._leases:
            self._media_per_bot = value
            self._leases.notify_all()

    @staticmethod
    def _validate_queue_limit(value: int) -> None:
        if type(value) is not int or value < 1:
            raise ValueError("Telegram queue limit must be at least 1")

    async def set_media_queue_limit(self, value: int) -> None:
        self._validate_queue_limit(value)
        async with self._leases:
            self._max_media_queue = value
            self._origin.max_queue = value
            self._leases.notify_all()

    @staticmethod
    def classify_error(error: BaseException) -> MediaErrorInfo | None:
        """Translate Telethon errors behind the TelegramMediaPort boundary."""
        from tgdrive.telegram.clients import classify_telethon_error

        return classify_telethon_error(error)

    @staticmethod
    def block_identity(
        message: Any, index: int = 0
    ) -> tuple[tuple[Any, ...], int] | None:
        """Resolve an immutable Telegram block identity behind TelegramMediaPort."""
        from tgdrive.telegram.clients import _block_identity

        return _block_identity(message, index)

    async def set_uploads_per_bot(self, value: int) -> None:
        """Change admission without cancelling leases already in progress."""
        self._validate_upload_limit(value)
        async with self._leases:
            self._uploads_per_bot = value
            self._leases.notify_all()

    def configure_transport(
        self, *, upload_pipeline: int, request_limit: int, parts_per_second: float
    ) -> None:
        # Retiring clients can still carry requests until their leases end.
        for slot in (*self._slots, *self._retiring):
            configure = getattr(slot.client, "configure_transport", None)
            if callable(configure):
                configure(
                    upload_pipeline=upload_pipeline,
                    request_limit=request_limit,
                    parts_per_second=parts_per_second,
                )

    @property
    def state(self) -> PoolState:
        return self._state

    async def __aenter__(self) -> ClientPool:
        return await self.start()

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.stop()

    async def start(self) -> ClientPool:
        """Materialize and concurrently start every configured client."""

        async with self._lifecycle_lock:
            if self._state is PoolState.RUNNING:
                return self

            self._state = PoolState.STARTING
            for slot in self._slots:
                slot.error = None
                slot.healthy = False

            try:
                results = await asyncio.gather(
                    *(self._start_slot(slot) for slot in self._slots),
                    return_exceptions=True,
                )
            except BaseException:
                await self._stop_materialized()
                self._state = PoolState.FAILED
                raise

            failures = tuple(
                (slot.name, result)
                for slot, result in zip(self._slots, results, strict=True)
                if isinstance(result, BaseException)
            )
            if failures:
                usable_bot = any(
                    slot.kind == "bot" and slot.started and self._slot_is_healthy(slot)
                    for slot in self._slots
                )
                if self._allow_partial_start and usable_bot:
                    # Optional accounts must not take working storage bots down.
                    # Failed clients may have opened connections before failing.
                    await asyncio.gather(
                        *(
                            self._stop_slot(slot)
                            for slot, result in zip(self._slots, results, strict=True)
                            if isinstance(result, BaseException) and slot.needs_stop
                        ),
                        return_exceptions=True,
                    )
                else:
                    cleanup_failures = await self._stop_materialized()
                    self._state = PoolState.FAILED
                    raise ClientPoolStartError(failures, cleanup_failures)

            await self._drop_duplicates()
            self._state = PoolState.RUNNING
            healthy = [s.name for s in self._slots if s.started and s.healthy]
            failed = [s.name for s in self._slots if not (s.started and s.healthy)]
            logger.info(
                "Telegram connected: %d of %d accounts%s",
                len(healthy),
                len(self._slots),
                f"; not connected: {', '.join(failed)}" if failed else "",
            )
            self._schedule_repair()
            return self

    async def _drop_duplicates(self) -> None:
        seen: dict[str, _ClientSlot] = {}
        for slot in self._slots:
            if not slot.started or not self._slot_is_healthy(slot):
                continue
            previous = seen.get(slot.name)
            if previous is None:
                seen[slot.name] = slot
                continue
            error = DuplicateClientIdentity(
                "This Telegram account already has a usable connection"
            )
            if slot.client is previous.client:
                # A shared instance must only be stopped by its owning slot.
                slot.started = False
                slot.needs_stop = False
            else:
                # Failed disconnects remain unhealthy and are retried at stop.
                await asyncio.gather(self._stop_slot(slot), return_exceptions=True)
            slot.healthy = False
            slot.error = error

    async def reconfigure(
        self,
        bot_clients: Iterable[ClientConfiguration] = (),
        user_clients: Iterable[ClientConfiguration] = (),
        *,
        on_publish: Callable[[], None] | None = None,
    ) -> None:
        """Apply a new client list without interrupting unchanged clients.

        Entries are ``(key, identity, source)``. A slot whose kind and key are
        unchanged keeps running. New clients start now, removed ones stop taking
        leases and disconnect after their current work. A replacement with the
        same identity (one bot, new token) waits for the old client to stop,
        because both use one session file. Failed clients are retried.
        The publication callback runs with the slots locked, before startup.
        """
        retry_pool = False
        async with self._lifecycle_lock:
            current = {(slot.kind, slot.key): slot for slot in self._slots}
            ordered: list[_ClientSlot] = []
            entries_by_kind: tuple[
                tuple[ClientKind, Iterable[ClientConfiguration]], ...
            ] = (("bot", bot_clients), ("user", user_clients))
            for kind, entries in entries_by_kind:
                for index, (key, identity, source) in enumerate(entries):
                    slot = current.pop((kind, key), None) if key is not None else None
                    if slot is None:
                        is_factory = callable(source) and not callable(
                            getattr(source, "start", None)
                        )
                        slot = _ClientSlot(
                            source=source,
                            kind=kind,
                            index=index,
                            is_factory=is_factory,
                            client=None
                            if is_factory
                            else cast(TelegramClientLifecycle, source),
                            key=key,
                            identity=identity,
                        )
                    slot.index = index
                    ordered.append(slot)
            retired = list(current.values())
            async with self._leases:
                self._slots = ordered
                self._retiring.extend(retired)
                if on_publish is not None:
                    on_publish()
                self._leases.notify_all()
            running = self._state is PoolState.RUNNING
            retry_pool = self._state is PoolState.FAILED
            blocked: list[_ClientSlot] = []
            ready: list[_ClientSlot] = []
            if running:
                busy = {
                    slot.identity
                    for slot in self._retiring
                    if slot.identity and slot.needs_stop
                }
                for slot in ordered:
                    if slot.started or slot.starting:
                        continue
                    slot.starting = True
                    (blocked if slot.identity in busy else ready).append(slot)
            for slot in retired:
                self._spawn(self._retire(slot))
            if blocked:
                self._spawn(self._start_after_retire(blocked))
            if ready:
                await self._start_new(ready)
        if retry_pool:
            # A pool that failed to start (for example its only bot was
            # revoked) retries with the repaired list instead of waiting.
            with suppress(ClientPoolStartError):
                await self.start()

    async def retry_failed(self, only: _ClientSlot | None = None) -> None:
        """Reconnect configured clients that are not running; others stay."""
        retry_pool = False
        async with self._lifecycle_lock:
            # A failed disconnect still owns its session file.
            await asyncio.gather(
                *(
                    self._retire(slot)
                    for slot in tuple(self._retiring)
                    if slot.needs_stop and slot.error is not None
                )
            )
            retry_pool = self._state is PoolState.FAILED
            if self._state is PoolState.RUNNING:
                ready = [
                    slot
                    for slot in self._slots
                    if (only is None or slot is only)
                    and not slot.started
                    and not slot.starting
                    and not any(
                        old.identity == slot.identity and old.needs_stop
                        for old in self._retiring
                        if slot.identity
                    )
                ]
                for slot in ready:
                    slot.starting = True
                if ready:
                    await self._start_new(ready)
        if retry_pool:
            with suppress(ClientPoolStartError):
                await self.start()

    def _needs_repair(self, slot: _ClientSlot) -> bool:
        if slot.error is None or slot.starting:
            return False
        if not slot.started:
            return not isinstance(slot.error, DuplicateClientIdentity)
        return self.channel_probe is not None and self._lost_channel_access(slot)

    @staticmethod
    def _lost_channel_access(slot: _ClientSlot) -> bool:
        return (
            slot.started
            and isinstance(slot.error, TelegramConnectionError)
            and slot.error.code == "TELEGRAM_CHANNEL_ACCESS"
        )

    def _schedule_repair(self) -> None:
        """Retry failed accounts on a timer, so a short outage does not cost one."""
        self._repair_changed.set()
        if (
            self._state is PoolState.RUNNING
            and (self._repair_task is None or self._repair_task.done())
            and any(self._needs_repair(slot) for slot in self._slots)
        ):
            self._repair_task = asyncio.create_task(
                self._repair(), name="telegram-account-repair"
            )

    async def _repair(self) -> None:
        while self._state is PoolState.RUNNING:
            self._repair_changed.clear()
            now = time.time()
            waiting = []
            for slot in tuple(self._slots):
                if not self._needs_repair(slot):
                    if slot.error is None:
                        slot.repair_at = slot.repair_delay = 0
                    continue
                if not slot.repair_delay:
                    slot.repair_delay = REPAIR_FIRST_SECONDS
                    slot.repair_at = max(slot.repair_at, now + slot.repair_delay)
                due = max(slot.repair_at, self._account_cooldowns.get(slot.name, 0))
                if due > now:
                    waiting.append(due)
                    continue
                slot.repair_delay = min(slot.repair_delay * 2, REPAIR_LONGEST_SECONDS)
                slot.repair_at = time.time() + slot.repair_delay
                if slot.started:
                    await self._recheck_channel_access(slot)
                else:
                    await self.retry_failed(slot)
                waiting.append(time.time())  # Look at the outcome right away.
            if not waiting:
                return
            with suppress(TimeoutError):
                async with asyncio.timeout(max(0, min(waiting) - time.time())):
                    await self._repair_changed.wait()

    async def _recheck_channel_access(self, slot: _ClientSlot) -> None:
        client, probe = slot.client, self.channel_probe
        if client is None or probe is None:
            return
        try:
            async with asyncio.timeout(REPAIR_CHECK_SECONDS):
                problem = await probe(client)
        except Exception as error:
            logger.debug("Channel access recheck failed: %s", type(error).__name__)
            return
        if problem is None and slot.client is client:
            await self.restore_channel_access(slot.name, configuration_key=slot.key)
            logger.info("Telegram %s can use the channel again: %s", *_label(slot))

    def _spawn(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._retire_tasks.add(task)
        task.add_done_callback(self._retire_tasks.discard)

    async def _start_new(self, slots: list[_ClientSlot]) -> None:
        try:
            await asyncio.gather(
                *(self._start_slot(slot) for slot in slots), return_exceptions=True
            )
            for slot in slots:
                if slot.error is not None and slot.needs_stop:
                    await asyncio.gather(self._stop_slot(slot), return_exceptions=True)
            await self._drop_duplicates()
            for slot in slots:
                if slot.started and slot.healthy:
                    logger.info("Telegram %s connected: %s", slot.kind, slot.name)
                else:
                    logger.warning(
                        "Telegram %s could not connect: %s (%s)",
                        slot.kind,
                        slot.name,
                        type(slot.error).__name__,
                    )
        finally:
            for slot in slots:
                slot.starting = False
            await self._notify_leases()
            self._schedule_repair()

    async def _retire(self, slot: _ClientSlot) -> None:
        try:
            async with self._leases:
                await self._leases.wait_for(lambda: slot.active == 0)
            if slot.needs_stop:
                await self._stop_slot(slot)
            logger.info("Telegram %s removed: %s", slot.kind, slot.name)
        except Exception:
            logger.warning("A removed Telegram client did not disconnect cleanly")
        finally:
            async with self._leases:
                if not slot.needs_stop and slot in self._retiring:
                    self._retiring.remove(slot)
                self._leases.notify_all()

    async def _start_after_retire(self, slots: list[_ClientSlot]) -> None:
        names = {slot.identity for slot in slots}
        while True:
            async with self._leases:
                await self._leases.wait_for(
                    lambda names=names: (
                        not any(
                            old.identity in names and old.needs_stop
                            for old in self._retiring
                        )
                    )
                )
            async with self._lifecycle_lock:
                ready = [
                    slot
                    for slot in slots
                    if self._state is PoolState.RUNNING
                    and any(live is slot for live in self._slots)
                    and not slot.started
                ]
                for slot in slots:
                    if not any(live is slot for live in ready):
                        slot.starting = False
                # A later replacement may have retired another matching session.
                names = {slot.identity for slot in ready if slot.identity}
                if any(
                    old.identity in names and old.needs_stop for old in self._retiring
                ):
                    continue
                if ready:
                    await self._start_new(ready)
                return

    async def stop(
        self,
        *,
        drain_timeout: float | None = None,
    ) -> tuple[tuple[str, BaseException], ...]:
        """Stop accepting leases, drain active leases, and stop all clients.

        The returned tuple contains any stop errors after every client has
        been attempted.  Repeated calls after shutdown are no-ops.
        """

        if self._repair_task is not None:
            # It can hold the lifecycle lock while an account connects.
            self._repair_task.cancel()
            await asyncio.gather(self._repair_task, return_exceptions=True)
            self._repair_task = None
        async with self._lifecycle_lock:
            if self._state in (PoolState.NEW, PoolState.STOPPED):
                self._state = PoolState.STOPPED
                return ()

            previous_state = self._state
            self._state = PoolState.STOPPING
            self._repair_changed.set()
            async with self._leases:
                self._leases.notify_all()
            try:
                wait_for_leases = self._wait_for_all_leases()
                if drain_timeout is None:
                    await wait_for_leases
                else:
                    await asyncio.wait_for(wait_for_leases, timeout=drain_timeout)
            except TimeoutError:
                self._state = (
                    PoolState.RUNNING
                    if previous_state is PoolState.RUNNING
                    else previous_state
                )
                self._schedule_repair()
                raise

            for task in list(self._retire_tasks):
                task.cancel()
            await asyncio.gather(*self._retire_tasks, return_exceptions=True)
            failures = await self._stop_materialized()
            self._retiring.clear()
            self._state = PoolState.STOPPED
            return failures

    @asynccontextmanager
    async def lease(
        self,
        *,
        premium: bool = False,
        premium_required: bool | None = None,
        prefer_premium: bool = False,
        client_name: str | None = None,
        preferred_download_client: TelegramClientLifecycle | None = None,
        previous_download_clients: Sequence[TelegramClientLifecycle] = (),
        download_message: object = None,
        position: int | None = None,
        media: bool = False,
        allow_users: bool = False,
        download: bool = False,
        respect_cooldown: bool = False,
        priority: MediaPriority | MediaPriorityScope = "demand",
        request_id: str | None = None,
        upload_size: int = 0,
    ) -> AsyncIterator[TelegramClientLifecycle]:
        """Lease a healthy client and always release its count.

        premium requires a user account, as for larger uploads.
        prefer_premium first considers healthy users and otherwise bots,
        so reads continue when no usable optional user is present.
        allow_users admits both account kinds for bot-compatible media parts;
        with prefer_premium, ready user slots are selected before bot slots.
        premium-required documents remain restricted to user accounts.
        download_message, when known, prefers accounts that are connected to the
        data center of its file.
        position is the place of a block in its file: the waiting blocks of one
        request go in this order.
        upload_size is what an upload will send. A large one takes a slow account
        only if no other is free.
        """

        if effective_priority(priority) not in (
            "playback",
            "demand",
            "ahead",
            "preload",
        ):
            raise ValueError("Unknown media priority")
        if premium_required is not None:
            premium = premium_required
        kind: ClientKind = "user" if premium else "bot"

        async with self._leases:
            ticket = object()
            unsubscribe = own = None
            if media or download:
                own = self._origin.enqueue(
                    ticket=ticket,
                    kind=None if allow_users and not premium else kind,
                    name=client_name,
                    priority=effective_priority(priority),
                    download=download,
                    request_id=request_id,
                    fair_group=current_fair_group(),
                    position=position,
                )
                if isinstance(priority, MediaPriorityScope):

                    def promote_waiter():
                        # Its demand arrival is now, not when background work
                        # originally queued. Keep existing demand ahead of it.
                        self._origin.promote(own, priority.priority)

                    unsubscribe = priority.subscribe(
                        self._leases,
                        promote_waiter,
                    )
            try:
                while True:
                    if self._state is not PoolState.RUNNING:
                        raise ClientPoolNotRunning(
                            f"client pool is {self._state.value}; not accepting leases"
                        )

                    def available(candidate_kind: ClientKind) -> list[_ClientSlot]:
                        return [
                            slot
                            for slot in self._slots
                            if slot.kind == candidate_kind
                            and slot.client is not None
                            and slot.started
                            and self._slot_is_healthy(slot)
                            and (client_name is None or slot.name == client_name)
                        ]

                    candidates = available(kind)
                    if allow_users and not premium:
                        candidates += available("user")
                    elif prefer_premium and not premium:
                        preferred = available("user")
                        if download or respect_cooldown:
                            # A cooling Premium account must not strand idle bots.
                            now = time.time()
                            ready_users = [
                                slot for slot in preferred if slot.cooldown_until <= now
                            ]
                            ready_bots = [
                                slot
                                for slot in candidates
                                if slot.cooldown_until <= now
                            ]
                            candidates = (
                                ready_users or ready_bots or (preferred + candidates)
                            )
                        else:
                            candidates = preferred or candidates
                    if not candidates:
                        matching = [
                            slot
                            for slot in self._slots
                            if (client_name is None or slot.name == client_name)
                            and (slot.kind == kind or (allow_users and not premium))
                        ]
                        if any(
                            slot.starting
                            and (slot.kind == kind or (allow_users and not premium))
                            # A Premium account's name is known only after start.
                            and (
                                client_name is None
                                or slot.identity in (None, client_name)
                            )
                            for slot in self._slots
                        ):
                            # A new or replacement client is connecting.
                            with admission_wait():
                                await self._leases.wait()
                            continue
                        if client_name is not None and not matching:
                            raise removed_sender(client_name)
                        for unavailable in matching:
                            problem = connection_problem(
                                unavailable.error
                                or getattr(
                                    unavailable.client, "connection_error", None
                                ),
                                unavailable.kind,
                                client_name=unavailable.name,
                            )
                            if problem is not None:
                                raise problem
                        if premium and not any(
                            slot.kind == kind for slot in self._slots
                        ):
                            raise NoPremiumClientAvailable(
                                "no premium user clients are configured"
                            )
                        raise NoClientAvailable(
                            "no healthy matching Telegram clients are available"
                        )
                    now = time.time()
                    if previous_download_clients:
                        candidates = self._without_previous(
                            candidates, previous_download_clients
                        )

                    # Read before the turns are compared: if the moment passes in
                    # between, this waiter looks again instead of sleeping on.
                    moves_up = self._origin.moves_up_in(own) if own else None
                    earlier_origin_for = (
                        self._origin.turn_checker(
                            ticket,
                            now,
                            uploads_per_bot=self._uploads_per_bot,
                            channel_cooldown_until=self._channel_cooldown_until,
                        )
                        if media or download
                        else None
                    )
                    eligible = [
                        slot
                        for slot in candidates
                        if (not download or slot.download_active < self._media_per_bot)
                        and (
                            not (download or media)
                            or (
                                slot.media_active + slot.download_active
                                < self._media_per_bot
                                and (
                                    earlier_origin_for is None
                                    or not earlier_origin_for(slot)
                                )
                            )
                        )
                        and (
                            not (download and slot.download_active)
                            or not self._is_slow(slot, data_center_of(download_message))
                        )
                        and (
                            not (download or respect_cooldown)
                            or slot.cooldown_until <= now
                        )
                        and (
                            not media
                            or (
                                slot.media_active
                                < (self._uploads_per_bot if slot.kind == "bot" else 1)
                                and max(
                                    slot.cooldown_until, self._channel_cooldown_until
                                )
                                <= now
                            )
                        )
                    ]
                    if eligible:
                        slot = self._select_slot(
                            eligible,
                            download,
                            media,
                            priority,
                            prefer_premium,
                            preferred_download_client,
                            download_message,
                            large_upload=upload_size >= LARGE_UPLOAD_BYTES,
                        )
                        self._selection_counter += 1
                        slot.selected_at = self._selection_counter
                        slot.active += 1
                        if download:
                            slot.download_active += 1
                        if media:
                            slot.media_active += 1
                        client = cast(TelegramClientLifecycle, slot.client)
                        if media or download:
                            self._origin.admitted(
                                ticket,
                                client_name=slot.name,
                                priority=effective_priority(priority),
                                download=download,
                            )
                        break
                    deadlines = [
                        max(
                            slot.cooldown_until,
                            self._channel_cooldown_until if media else 0,
                        )
                        for slot in candidates
                        if max(
                            slot.cooldown_until,
                            self._channel_cooldown_until if media else 0,
                        )
                        > now
                    ]
                    timeout = max(0.001, min(deadlines) - now) if deadlines else None
                    # A busy account can become free before another's cooldown ends.
                    announced = timeout if len(deadlines) == len(candidates) else None
                    if moves_up is not None:
                        timeout = min(timeout or moves_up, moves_up)
                    with admission_wait(announced), suppress(TimeoutError):
                        async with asyncio.timeout(timeout):
                            await self._leases.wait()
            finally:
                if unsubscribe is not None:
                    unsubscribe()
                if media or download:
                    self._origin.remove(ticket)
                    self._leases.notify_all()

        started = time.monotonic()
        try:
            yield client
        except Exception as error:
            problem = await self.report_failure(client, error)
            if problem is not None:
                raise problem from None
            raise
        finally:
            # Release synchronously: waiting for the condition lock here could be
            # cancelled and leak the slot. No await runs between these updates.
            if slot.active <= 0:
                raise RuntimeError("client lease accounting underflow")
            slot.active -= 1
            if download:
                slot.download_active -= 1
            if media:
                slot.media_active -= 1
            if media or download:
                self._origin.released(ticket, time.monotonic() - started)
            await asyncio.shield(self._notify_leases())

    def _is_slow(self, slot: _ClientSlot, data_center: int | None) -> bool:
        """Whether most others are far faster. Then it reads only one block at a time.

        A file arrives in order, so its blocks would hold back those of the others.
        """
        seconds = _part_seconds(slot, data_center)
        if seconds is None:
            return False
        others = [
            value
            for other in self._slots
            if other is not slot
            and self._slot_is_healthy(other)
            and (value := _part_seconds(other, data_center)) is not None
        ]
        return bool(others) and seconds > STUCK_FACTOR * median(others)

    def _without_previous(self, candidates, previous):
        """Rather wait for a busy account than ask one that was just too slow.

        If every account was tried for this block, only the latest is left out.
        """
        for avoided in (previous, previous[-1:]):
            others = [
                slot
                for slot in candidates
                if slot.client not in avoided and self._reads_soon(slot)
            ]
            if others:
                return others
        return candidates

    def _reads_soon(self, slot: _ClientSlot) -> bool:
        """Reads give their places back quickly, uploads and waits do not."""
        return (
            slot.media_active < self._media_per_bot
            and slot.cooldown_until <= time.time()
        )

    @staticmethod
    def _select_slot(
        eligible,
        download,
        media,
        priority,
        prefer_premium,
        preferred_download_client,
        download_message=None,
        large_upload=False,
    ):
        # Recent native half-block times exclude scheduler waits and
        # client bandwidth pacing. Unmeasured or stale lanes get a
        # probe. Prefer proven lanes when a player needs bytes now.
        samples = {}
        if download:
            place = data_center_of(download_message)
            for item in eligible:
                if (seconds := _part_seconds(item, place)) is not None:
                    samples[item.index, item.kind] = seconds
        best = min(samples.values(), default=1.0)
        probe = best * (
            3 if best > 0.01 and effective_priority(priority) == "playback" else 1
        )

        now = time.monotonic()

        def slow(item):
            return large_upload and now < item.slow_upload_until

        def load_score(item):
            if download:
                latency = samples.get((item.index, item.kind), probe)
                return max(best, latency) * (1 + item.download_active)
            return item.media_active if media else item.active

        return min(
            eligible,
            key=lambda item: (
                not reads_directly(item.client, download_message),
                # A slow Premium account is no reason to go before the bots.
                prefer_premium and (item.kind != "user" or slow(item)),
                load_score(item),
                slow(item),
                download and item.client is not preferred_download_client,
                item.selected_at,
                item.index,
            ),
        )

    async def _notify_leases(self) -> None:
        async with self._leases:
            self._leases.notify_all()

    def has_fast_download_alternative(
        self, message: object, current, elapsed: float
    ) -> bool:
        """Whether another account usually needs far less time for a part.

        It may be busy: the block that a reader waits for gets its next free place.
        But it must be connected to the data center of the file, or it starts later.
        After a quiet minute no speed is known, and one longer wait is the only sign.
        """
        if elapsed < STUCK_SECONDS:
            return False
        place = data_center_of(message)
        others = measured = False
        for slot in self._slots:
            seconds = _part_seconds(slot, place)
            measured = measured or seconds is not None
            if (
                slot.client is current
                or not slot.started
                or not self._slot_is_healthy(slot)
                or not self._reads_soon(slot)
                or not reads_directly(slot.client, message)
            ):
                continue
            others = True
            if seconds is not None and STUCK_FACTOR * seconds < elapsed:
                return True
        return others and not measured and elapsed >= STUCK_FACTOR * STUCK_SECONDS

    def is_outpaced(self, current, data_center: int | None, seconds: float) -> bool:
        """Whether this connection is much slower than good ones of other accounts.

        ``seconds`` is what it needs for a part, and is kept to judge the others.
        Often half of the connections lose packets on their way, so the average
        says little. The best quarter shows what a connection can do here.
        """
        now = time.monotonic()
        paces = self._paces.setdefault(data_center, WeakKeyDictionary())
        paces[current] = now, seconds
        others = sorted(
            pace
            for client, (at, pace) in paces.items()
            if client is not current and now - at < 60
        )
        good = others[len(others) // 4] if others else GOOD_PART_SECONDS
        return good < GOOD_PART_SECONDS and seconds > OUTPACED_FACTOR * good

    def record_upload(
        self, current, size: int, started: float, ended: float, paused: float = 0
    ) -> None:
        """Remember whether an account sent much slower than others at the same time.

        Only sends that overlap are compared, because the line of the server can be
        shared by one upload now and by ten a minute later. When a full line is the
        limit, the last send gets the room of the finished ones and catches up.
        """
        slot = next((slot for slot in self._slots if slot.client is current), None)
        if slot is None or size < LARGE_UPLOAD_BYTES or ended - started <= paused:
            return
        speed = size / (ended - started - paused)
        others = [
            other_speed
            for other, start, end, other_speed in self._uploads
            if other is not slot
            and min(end, ended) - max(start, started)
            >= min(end - start, ended - started) / 2
        ]
        self._uploads.append((slot, started, ended, speed))
        if others:
            slow = speed * SLOW_UPLOAD_FACTOR < median(others)
            slot.slow_upload_until = ended + SLOW_UPLOAD_SECONDS if slow else -math.inf

    def others_deliver(self, current, data_center: int | None, silent: float) -> bool:
        """Whether most other accounts are fast while this one sends nothing.

        If all of them are slow or silent, the line or the server is the reason.
        """
        if silent < STUCK_SECONDS:
            return False
        now = time.monotonic()
        fast = slow = 0
        for slot in self._slots:
            if slot.client is current:
                continue
            at, seconds = _part_sample(slot, data_center)
            # The part must have come well after this account fell silent. When the
            # line or the server pauses, all accounts fall silent together.
            later = silent - (now - at)
            if later > STUCK_SECONDS / 2 and STUCK_FACTOR * seconds < silent:
                fast += 1
            elif slot.download_active:
                slow += 1
        return fast > 0 and fast >= slow

    async def download_capacity(self) -> int:
        """Potential read windows; upload/read admission shares the media ceiling."""
        async with self._leases:
            return sum(
                self._media_per_bot
                for slot in self._slots
                if slot.started and self._slot_is_healthy(slot)
            )

    @property
    def preview_waiting(self) -> bool:
        return self._origin.preview_waiting or any(
            getattr(
                getattr(slot.client, "_media_scheduler", None), "preview_waiting", False
            )
            for slot in self._slots
        )

    @property
    def account_count(self) -> int:
        """All accounts, connected or not."""
        return len(self._slots)

    def other_transfers(self, request_id: str) -> int:
        """Uploads and downloads of others that have a place or wait for one."""
        rows = (*self._origin.active.values(), *self._origin.waiters)
        return sum(row["request_id"] != request_id for row in rows)

    def performance_snapshot(self) -> dict[str, Any]:
        """Event-loop-local, bounded observations; queue ETAs are estimates."""
        now = time.monotonic()
        mean = self._origin.mean_duration
        queue = self._origin.ordered()
        accounts = []
        for slot in self._slots:
            scheduler = getattr(slot.client, "_media_scheduler", None)
            accounts.append(
                dict(
                    name=slot.name,
                    kind=slot.kind,
                    uploads=slot.media_active,
                    downloads=slot.download_active,
                    combined_limit=self._media_per_bot,
                    connected=self._slot_is_healthy(slot),
                    cooldown_seconds=max(0.0, slot.cooldown_until - time.time()),
                    requests=scheduler.snapshot() if scheduler is not None else None,
                )
            )
        active_count = sum(
            slot.media_active + slot.download_active for slot in self._slots
        )
        sample = self._origin.record_sample(active_count)
        return dict(
            **sample,
            max_queue=self._max_media_queue,
            estimates=True,
            mean_activity_seconds=mean,
            queue=[
                dict(
                    position=index + 1,
                    priority=row["priority"],
                    request_id=row["request_id"],
                    operation="download" if row["download"] else "upload",
                    client_name=row["name"],
                    waiting_seconds=round(now - row["queued_at"], 3),
                    estimated_wait_seconds=self._origin.estimate_wait(
                        row,
                        index,
                        mean,
                        slots=self._slots,
                        slot_is_healthy=self._slot_is_healthy,
                        media_per_bot=self._media_per_bot,
                        channel_cooldown_until=self._channel_cooldown_until,
                    ),
                )
                for index, row in enumerate(queue[:128])
            ],
            accounts=accounts,
            active_requests=[
                dict(
                    request_id=row["request_id"],
                    client_name=row["name"],
                    priority=row["priority"],
                    operation=row["operation"],
                    elapsed_seconds=round(now - row["started_at"], 3),
                )
                for row in list(self._origin.active.values())[:128]
            ],
            history=self._origin.history(),
            history_window_seconds=300,
        )

    def queue_estimate(self, request_id: str) -> dict[str, Any] | None:
        """Find a request without exposing other visitors' queue identifiers."""
        return self.queue_estimates((request_id,)).get(request_id)

    def queue_estimates(self, request_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Share one queue observation across a batch of owner transfer snapshots."""
        return self._origin.queue_estimates(
            request_ids,
            slots=self._slots,
            slot_is_healthy=self._slot_is_healthy,
            media_per_bot=self._media_per_bot,
            channel_cooldown_until=self._channel_cooldown_until,
        )

    async def media_capacity(self, *, premium=False, allow_users=False) -> int:
        """Potential media slots; leases enforce occupancy, fairness and cooldowns.

        Include occupied/cooling slots so a coordinator does not permanently
        shrink when another transfer temporarily owns them.
        """
        async with self._leases:
            if self._state is not PoolState.RUNNING:
                return 0
            return sum(
                self._uploads_per_bot if slot.kind == "bot" else 1
                for slot in self._slots
                if slot.started
                and self._slot_is_healthy(slot)
                and (
                    slot.kind == "user"
                    if premium
                    else allow_users or slot.kind == "bot"
                )
            )

    async def defer_client(self, client_name: str, deadline: float) -> None:
        """Apply a persisted account FloodWait to every new media lease."""
        async with self._leases:
            self._account_cooldowns[client_name] = max(
                self._account_cooldowns.get(client_name, 0),
                deadline,
            )
            for slot in self._slots:
                if slot.name == client_name:
                    slot.cooldown_until = max(slot.cooldown_until, deadline)
            self._leases.notify_all()

    async def account_retry_at(self, client_name: str) -> float:
        """Share account waits with isolated owner-initiated connection checks."""
        async with self._leases:
            return max(
                self._account_cooldowns.get(client_name, 0),
                *(
                    slot.cooldown_until
                    for slot in self._slots
                    if slot.name == client_name
                ),
                0,
            )

    async def defer_channel(self, deadline: float) -> None:
        """Message-publishing FloodWait is shared across channel writers."""
        async with self._leases:
            now = time.time()
            # Writers report one wait more than once; slow down once for it.
            if now >= self._channel_cooldown_until and deadline > now:
                self._pace.flooded()
            self._channel_cooldown_until = max(self._channel_cooldown_until, deadline)
            self._leases.notify_all()

    async def pace_send(self, channel: int) -> None:
        """Adaptive shared pacing; server FloodWait always takes precedence."""
        with admission_wait(self._channel_cooldown_until - time.time()):
            async with self._send_lock:
                while True:
                    # A cooldown reported while this waits extends the wait.
                    ready = max(self._next_send, self._channel_cooldown_until)
                    if (remaining := ready - time.time()) <= 0:
                        break
                    await asyncio.sleep(remaining)
                self._next_send = time.time() + self._pace.interval
                self._pace.sent(
                    sum(
                        slot.kind == "bot" and self._slot_is_healthy(slot)
                        for slot in self._slots
                    )
                )

    def kind_of(self, client: TelegramClientLifecycle) -> ClientKind:
        """Return the configured account kind without exposing credentials."""

        return self._find_slot(client).kind

    async def mark_unhealthy(
        self,
        client: TelegramClientLifecycle,
        error: BaseException | None = None,
    ) -> None:
        """Exclude ``client`` from future leases until marked healthy again."""

        async with self._leases:
            slot = self._find_slot(client)
            slot.healthy = False
            slot.error = error
            self._leases.notify_all()
        self._schedule_repair()

    async def report_failure(
        self, client: TelegramClientLifecycle, error: BaseException
    ) -> TelegramConnectionError | None:
        """Quarantine revoked credentials or channel access, leaving waits alone."""
        slot = self._find_slot(client)
        if (
            isinstance(error, TelegramConnectionError)
            and error.client_name is not None
            and error.client_name != slot.name
        ):
            return None  # A nested lease failed on another account.
        problem = connection_problem(error, slot.kind, client_name=slot.name)
        if problem is not None:
            await self.mark_unhealthy(client, problem)
        return problem

    async def restore_channel_access(
        self, name: str, *, configuration_key: str | None = None
    ) -> None:
        """Re-enable only the live credential configuration that was verified."""
        async with self._leases:
            for slot in self._slots:
                if (
                    slot.name == name
                    and slot.key == configuration_key
                    and self._connected_state(slot.client) is not False
                    and self._lost_channel_access(slot)
                ):
                    slot.healthy = True
                    slot.error = None
            self._leases.notify_all()

    async def mark_healthy(self, client: TelegramClientLifecycle) -> None:
        async with self._leases:
            slot = self._find_slot(client)
            if not slot.started:
                raise ClientPoolError("cannot mark a stopped client healthy")
            slot.healthy = True
            slot.error = None
            self._leases.notify_all()

    async def status(self) -> tuple[ClientStatus, ...]:
        """Return a stable snapshot without exposing credential values."""

        async with self._leases:
            return tuple(
                ClientStatus(
                    name=slot.name,
                    kind=slot.kind,
                    started=slot.started,
                    healthy=self._slot_is_healthy(slot),
                    connected=self._connected_state(slot.client),
                    active_leases=slot.active,
                    last_error_type=(
                        type(slot.error).__name__ if slot.error is not None else None
                    ),
                    display_name=getattr(slot.client, "display_name", None),
                    username=getattr(slot.client, "username", None),
                    identity_refreshing=bool(
                        getattr(slot.client, "identity_refreshing", False)
                    ),
                    identity_retry_at=getattr(slot.client, "identity_retry_at", None),
                    error=str(problem)
                    if (problem := self._shown_problem(slot))
                    else None,
                    error_code=problem.code if problem else None,
                    configuration_key=slot.key,
                )
                for slot in self._slots
            )

    @staticmethod
    def _shown_problem(slot: _ClientSlot) -> TelegramConnectionError | None:
        """Explain why an account is not usable, also while it may not sign in."""
        error = slot.error or getattr(slot.client, "connection_error", None)
        left = slot.repair_at - time.time()
        if isinstance(getattr(slot.error, "seconds", None), int) and left > 0:
            minutes = math.ceil(left / 60)
            return TelegramConnectionError(
                "Telegram lets this account sign in again in about "
                f"{minutes} minute{'s' if minutes > 1 else ''}, because it signed in "
                "too often. TGDrive then connects by itself. Do not restart: that "
                "does not make it faster.",
                "TELEGRAM_RECONNECTING",
                client_name=slot.name,
            )
        return connection_problem(error, slot.kind, client_name=slot.name)

    def refresh_identities(self) -> None:
        """Schedule optional lookups without delaying requests or replacing clients."""
        for slot in self._slots:
            refresh = getattr(slot.client, "refresh_identity", None)
            if slot.started and callable(refresh):
                refresh()

    async def health(self) -> PoolHealth:
        statuses = await self.status()
        started = sum(item.started for item in statuses)
        healthy = sum(item.healthy for item in statuses)
        total = len(statuses)
        return PoolHealth(
            state=self._state,
            ready=(
                self._state is PoolState.RUNNING
                and (
                    any(item.kind == "bot" and item.healthy for item in statuses)
                    if self._allow_partial_start
                    else total > 0 and started == total and healthy == total
                )
            ),
            total_clients=total,
            started_clients=started,
            healthy_clients=healthy,
            active_leases=sum(item.active_leases for item in statuses),
            bot_clients=sum(item.kind == "bot" for item in statuses),
            premium_clients=sum(item.kind == "user" for item in statuses),
        )

    async def _start_slot(self, slot: _ClientSlot) -> None:
        try:
            if slot.is_factory:
                slot.client = await _maybe_await(cast(ClientFactory, slot.source)())
            if slot.client is None:
                raise TypeError(f"{slot.fallback_name} factory returned None")
            slot.needs_stop = True

            starter = getattr(slot.client, "start", None)
            stopper = getattr(slot.client, "stop", None)
            if not callable(starter) or not callable(stopper):
                raise TypeError(
                    f"{slot.fallback_name} must provide callable start() and stop()"
                )

            binder = getattr(slot.client, "bind_send_gate", None)
            if callable(binder):
                binder(self.pace_send, self.defer_channel)
            identity_binder = getattr(slot.client, "bind_identity_pool", None)
            if callable(identity_binder):
                identity_binder(self)
            bandwidth_binder = getattr(slot.client, "bind_bandwidth", None)
            if callable(bandwidth_binder):
                bandwidth_binder(self.bandwidth)
            await _maybe_await(starter())
            slot.started = True
            slot.healthy = True
            slot.cooldown_until = max(
                slot.cooldown_until,
                self._account_cooldowns.get(slot.name, 0),
            )
            slot.error = None
        except BaseException as error:
            slot.error = error
            slot.healthy = False
            seconds = getattr(error, "seconds", None)
            if isinstance(seconds, int):
                # A FloodWait on signing in also holds the automatic retry.
                slot.repair_at = max(slot.repair_at, time.time() + seconds + 1)
            raise

    async def _stop_materialized(
        self,
    ) -> tuple[tuple[str, BaseException], ...]:
        slots = [
            slot
            for slot in (*self._slots, *self._retiring)
            if slot.client is not None and slot.needs_stop
        ]
        results = await asyncio.gather(
            *(self._stop_slot(slot) for slot in slots),
            return_exceptions=True,
        )
        return tuple(
            (slot.name, result)
            for slot, result in zip(slots, results, strict=True)
            if isinstance(result, BaseException)
        )

    async def _stop_slot(self, slot: _ClientSlot) -> None:
        client = slot.client
        stopped = False
        try:
            if client is not None:
                stopper = getattr(client, "stop", None)
                if callable(stopper):
                    await _maybe_await(stopper())
            stopped = True
        except BaseException as error:
            slot.error = error
            raise
        finally:
            slot.started = False
            slot.healthy = False
            slot.active = 0
            slot.media_active = 0
            if stopped:
                slot.needs_stop = False
            if slot.is_factory and stopped:
                slot.client = None

    async def _wait_for_all_leases(self) -> None:
        async with self._leases:
            await self._leases.wait_for(
                lambda: all(
                    slot.active == 0 for slot in (*self._slots, *self._retiring)
                )
            )

    def _find_slot(self, client: TelegramClientLifecycle) -> _ClientSlot:
        for slot in (*self._slots, *self._retiring):
            if slot.client is client:
                return slot
        raise ValueError("client does not belong to this pool")

    @staticmethod
    def _connected_state(client: TelegramClientLifecycle | None) -> bool | None:
        if client is None:
            return None
        connected = getattr(client, "is_connected", None)
        return connected if isinstance(connected, bool) else None

    def _slot_is_healthy(self, slot: _ClientSlot) -> bool:
        connected = self._connected_state(slot.client)
        return slot.healthy and connected is not False


async def current_upload_limit(settings: Settings, pool: Any) -> int:
    """Admit logical files independently of optional Premium availability."""

    return settings.upload_limit

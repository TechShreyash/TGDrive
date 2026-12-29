"""Run one speed check at a time inside the app and clean up after it.

The check borrows what the running app already owns: its accounts, its database
connection and its limits. It stays inside a time limit, keeps its temporary files
inside the upload budget, and leaves nothing behind, also after a crash.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tgdrive import __version__
from tgdrive.core.concurrency import await_owned
from tgdrive.core.runtime import drive_admission
from tgdrive.core.system_resources import cpu_snapshot, memory_snapshot
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.speedcheck import last_result, server_parts
from tgdrive.speedcheck.cleanup_record import (
    TEMPORARY_FOLDER,
    CleanupRecord,
    prepare_folder,
    remove_folder,
)
from tgdrive.speedcheck.report import Report, build_report, measured, unmeasured
from tgdrive.speedcheck.sizes import NORMAL, SMALL, Sizes
from tgdrive.speedcheck.telegram_parts import TelegramCheck, remove_messages
from tgdrive.storage.capacity import measure_capacity, usable_headroom
from tgdrive.transfers.staging import StorageUnavailable, pending_staging_claim

logger = logging.getLogger(__name__)

MIB = 1024 * 1024
# Parts that have not started by then are left out. The part with Telegram is the last
# one, and its own limit grows with the number of accounts.
TOTAL_SECONDS = 90.0
PART_SECONDS = 45.0
REACTION_INTERVAL = 0.05
# Test messages of an earlier check, looked for again after these pauses.
RETRY_PAUSES = (30.0, 60.0, 300.0, 1800.0)
CLOSE_SECONDS = 8.0
# Visitors of a public demo share one small server. Until this long after a check,
# they get its result instead of a new check.
VISITOR_PAUSE_SECONDS = 900.0


@dataclass(frozen=True, slots=True)
class Options:
    telegram: bool = True
    small: bool = False
    # Readings of the browser that started the check, by part.
    browser: tuple[tuple[str, float], ...] = ()
    # A visitor of a public demo, who joins a running or recent check.
    visitor: bool = False


class _Paused(Exception):
    """The drive stopped accepting work while the check ran."""


@dataclass(frozen=True, slots=True)
class Part:
    step: str
    names: tuple[str, ...]
    work: Callable[[], Awaitable[list[Report]]]
    # About how long it takes, for the progress that people see.
    seconds: float = 1.0
    # The time limit, if it is not the usual one.
    longest: float | None = None


class SpeedCheck:
    def __init__(self, state: Any, settings: Any) -> None:
        self._app, self._settings = state, settings
        self._record = CleanupRecord(settings.resolved_data_dir)
        self._task: asyncio.Task[None] | None = None
        self._leftovers: asyncio.Task[None] | None = None
        self._phase = "idle"
        self._step = self._detail = ""
        self._done = self._steps = 0
        # Expected seconds: of the finished parts, of the current one, and of all.
        self._finished_seconds = self._part_seconds = 0.0
        self._all_seconds = 1.0
        self._part_started = 0.0
        self._started = 0.0
        self._ended: float | None = None
        self._measured = 0.0
        self._delays: list[float] = []
        self._telegram: TelegramCheck | None = None
        self._closing = self._cleaning = False
        # An earlier cleanup and a new check use the same record and folders.
        self._leftovers_lock = asyncio.Lock()
        self.report: Report | None = None
        self._last: last_result.LastResult | None = None

    # --------------------------------------------------------------- state

    @property
    def _runtime(self) -> Any:
        return self._app.runtime

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def snapshot(self) -> dict[str, Any]:
        return {
            "phase": self._phase,
            "step": self._step,
            "detail": self._detail,
            "steps_done": self._done,
            "steps": self._steps,
            "progress": round(self._progress(), 3) if self.running else None,
            "elapsed_seconds": (
                round(time.monotonic() - self._started, 1) if self.running else None
            ),
            "report": self.report,
            "report_age_seconds": (
                round(time.monotonic() - self._measured)
                if self.report is not None
                else None
            ),
        }

    def _progress(self) -> float:
        """How much of the expected time is over, from 0 to 1."""
        elapsed = time.monotonic() - self._part_started
        # A part that takes longer than expected waits just before its end.
        current = min(elapsed, 0.95 * self._part_seconds)
        return min(1.0, (self._finished_seconds + current) / self._all_seconds)

    @property
    def _shared(self) -> bool:
        """Whether a visitor gets the current check instead of a new one."""
        return self.running or (
            self._ended is not None
            and time.monotonic() - self._ended < VISITOR_PAUSE_SECONDS
        )

    async def start(self, options: Options) -> dict[str, Any]:
        """Begin a check, or say why it cannot run now."""
        if await asyncio.to_thread(self._paused):
            raise SettingsProblem(
                "A restore, a recovery or a restart is not finished. Start the speed "
                "check after it.",
                code="SPEED_CHECK_PAUSED",
                status=409,
            )
        # No await from here to the new task, so two requests cannot both start.
        if options.visitor and self._shared:
            return self.snapshot()
        if self.running:
            raise SettingsProblem(
                "A speed check is already running.",
                code="SPEED_CHECK_RUNNING",
                status=409,
            )
        self._phase, self._step, self._detail = "running", "Preparing", ""
        self._cleaning = False
        self._done, self._steps = 0, 1
        self._finished_seconds = self._part_seconds = 0.0
        self._started = time.monotonic()
        self._task = asyncio.create_task(self._run(options), name="speed-check")
        return self.snapshot()

    def _paused(self) -> bool:
        runtime = self._runtime
        return (
            self._closing
            or not getattr(runtime, "ready", False)
            or drive_admission(runtime).pauses_admission
        )

    async def cancel(self) -> dict[str, Any]:
        """Stop the check and wait until its files and messages are removed."""
        if (task := self._task) is not None and not task.done():
            self._interrupt(task)
            await asyncio.wait({task})
        return self.snapshot()

    def _interrupt(self, task: asyncio.Task[None]) -> None:
        """Stop measuring, but let a cleanup that already runs come to its end."""
        if not self._cleaning and not task.cancelling():
            task.cancel()

    async def close(self) -> None:
        """Stop for shutdown. What cannot be removed in time waits for the start."""
        self._closing = True
        tasks = {task for task in (self._task, self._leftovers) if task is not None}
        if self._task is not None:
            self._interrupt(self._task)
        if self._leftovers is not None:
            self._leftovers.cancel()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=CLOSE_SECONDS)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=1)

    # ------------------------------------------------------------- the run

    async def _run(self, options: Options) -> None:
        phase = "failed"
        reaction = asyncio.create_task(self._watch_reaction())
        try:
            self.report = await self._measure(options)
            self._measured = time.monotonic()
            phase = "finished"
            logger.info("Speed check finished: %s", self.report["slowest"])
        except asyncio.CancelledError:
            phase = "cancelled"
            raise
        except Exception as error:
            logger.warning("Speed check failed: %s", type(error).__name__)
            self._detail = (
                "TGDrive could not write its test files. Check the free space and "
                "the permissions of DATA_DIR and CACHE_DIR."
                if isinstance(error, OSError)
                else "The check stopped after an unexpected error. The server log "
                "names it."
            )
        finally:
            reaction.cancel()
            self._cleaning = True
            self._step = "Removing the test files"
            try:
                if phase == "finished":
                    await self._remember()
                await self._clean_up()
            finally:
                self._phase, self._step = phase, ""
                self._ended = time.monotonic()

    async def _remember(self) -> None:
        assert self.report is not None
        try:
            await asyncio.to_thread(
                last_result.save,
                self._settings.resolved_data_dir,
                self.report,
                self._last,
            )
        except OSError as error:  # The page still has the result.
            logger.warning("Speed check result not saved: %s", type(error).__name__)

    async def _measure(self, options: Options) -> Report:
        settings = self._settings
        data_dir, cache_dir = settings.resolved_data_dir, settings.resolved_cache_dir
        self._last = await asyncio.to_thread(last_result.load, data_dir)
        # Messages of an earlier check must be gone before new ones are sent.
        async with self._leftovers_lock:
            leftovers = (
                await asyncio.to_thread(self._record.load)
                and not await self._remove_leftovers()
            )
            if not leftovers:
                await asyncio.to_thread(self._record.begin, settings.storage_channel)
        files = await asyncio.to_thread(prepare_folder, cache_dir)
        blocks = await asyncio.to_thread(prepare_folder, data_dir)
        small = options.small or bool(getattr(settings, "demo_mode", False))
        busy = self._busy()
        self._telegram = None
        notes: list[str] = []
        stages = [measured(part, value) for part, value in options.browser]
        if leftovers:
            stages.append(
                unmeasured(
                    "telegram_upload",
                    "Test messages of an earlier check are not removed yet. TGDrive "
                    "keeps trying; repeat the check later.",
                )
            )
        with ExitStack() as claims:
            sizes = self._claim_space(claims, small=small)
            small = sizes is not NORMAL
            parts = self._parts(
                sizes, files, blocks, telegram=options.telegram and not leftovers
            )
            stages += await self._measure_parts(parts)
        stages += self._reaction()
        if (telegram := self._telegram) is not None:
            busy = busy or telegram.disturbed
            if telegram.sent_bytes:
                notes.append(
                    f"The check sent {telegram.sent_bytes / MIB:,.0f} MiB to Telegram "
                    f"and read {telegram.received_bytes / MIB:,.0f} MiB back."
                )
        if self._last is not None and not busy:
            kind = "small" if small else "full"
            last_result.compare(stages, self._last.values.get(kind, {}))
        if small:
            who = "A visitor started this small check" if options.visitor else ""
            notes.append(f"{who or 'A small check ran'}. Its speeds are less exact.")
        if busy:
            notes.append(
                "Uploads, downloads or playback ran at the same time. The speeds are "
                "lower because of that."
            )
        return build_report(
            stages,
            version=__version__,
            finished_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            seconds=time.monotonic() - self._started,
            small=small,
            busy=busy,
            environment=await self._environment(),
            notes=notes,
        )

    def _claim_space(self, claims: ExitStack, *, small: bool) -> Sizes | None:
        """Reserve upload space like a transfer does, or a smaller amount of it."""
        for sizes in (SMALL,) if small else (NORMAL, SMALL):
            with suppress(StorageUnavailable):
                claims.enter_context(
                    pending_staging_claim(
                        self._runtime.transfers, "speedcheck", sizes.largest
                    )
                )
                return sizes
        return None

    def _parts(
        self, sizes: Sizes | None, files: Path, blocks: Path, *, telegram: bool
    ) -> list[Part]:
        runtime = self._runtime
        parts: list[Part] = [
            Part(
                "Asking MongoDB",
                ("database_answer", "database_change"),
                lambda: self._thread(server_parts.measure_database, runtime.mongo),
            ),
            Part(
                "Measuring the processor",
                ("processor",),
                lambda: self._thread(server_parts.measure_processor),
            ),
            Part("Reading the memory limits", ("memory",), self._memory),
            Part(
                "Opening pages",
                ("page_folder", "page_search", "page_status"),
                lambda: self._thread(
                    server_parts.measure_pages, runtime.store, self._read_status
                ),
            ),
        ]
        if sizes is None:

            async def full() -> list[Report]:
                return [
                    unmeasured(
                        "disk_write",
                        "There is not enough free space for a test file of "
                        f"{SMALL.disk // MIB} MiB. Free some space, or let running "
                        "uploads finish.",
                        problem=True,
                    )
                ]

            return [*parts, Part("Checking the free space", ("disk_write",), full)]
        parts += [
            Part(
                "Writing to the disk",
                ("disk_write", "disk_read", "disk_sync"),
                lambda: self._thread(server_parts.measure_disk, files, sizes.disk),
            ),
            Part(
                "Reading from the cache",
                ("cache_read",),
                lambda: self._cache(blocks, sizes.cache),
            ),
        ]
        if telegram:
            check = self._telegram = TelegramCheck(
                runtime.pool,
                self._settings.storage_channel,
                self._record,
                files,
                sizes=sizes,
                free_memory=_free_memory,
                limits=self._speed_limits(),
                split_mib=getattr(self._settings, "upload_split_mib", 0),
                tell=self._tell,
            )
            accounts = runtime.pool.account_count
            parts.append(
                Part(
                    "Preparing the test with Telegram",
                    ("telegram_upload", "telegram_download", "telegram_first_block"),
                    check.measure,
                    sizes.telegram_seconds(accounts),
                    # The last account may still finish, and its answers may be late.
                    longest=sizes.longest(accounts) + 30,
                )
            )
        return parts

    def _tell(self, step: str) -> None:
        self._step = step

    async def _measure_parts(self, parts: list[Part]) -> list[Report]:
        self._steps = len(parts) + 1  # The last step removes the test files.
        self._all_seconds = sum(part.seconds for part in parts) + 1
        stages: list[Report] = []
        for part in parts:
            names = part.names
            left = TOTAL_SECONDS - (time.monotonic() - self._started)
            self._step = part.step
            self._part_started = time.monotonic()
            self._part_seconds = part.seconds
            if left <= 0:
                stages += [
                    unmeasured(name, "The time limit was reached before this part.")
                    for name in names
                ]
                continue
            found: list[Report] = []
            try:
                if await asyncio.to_thread(self._paused):
                    raise _Paused
                async with asyncio.timeout(part.longest or min(left, PART_SECONDS)):
                    found = await part.work()
            except _Paused:
                found = [
                    unmeasured(name, "A restore or recovery started.") for name in names
                ]
            except Exception as error:
                # Messages of drivers can name hosts; the class is enough.
                logger.warning(
                    "Speed check part %s failed: %s", names[0], type(error).__name__
                )
                found = [
                    unmeasured(
                        names[0],
                        "It took too long."
                        if isinstance(error, TimeoutError)
                        else "It failed. Owner Logs and the server log may say why.",
                        problem=True,
                    )
                ]
            stages += [item for item in found if item["id"] not in _ids(stages)]
            self._done += 1
            self._finished_seconds += part.seconds
            self._part_seconds = 0.0
        return stages

    async def _thread(
        self, work: Callable[..., list[Report]], *arguments: Any
    ) -> list[Report]:
        """Run blocking work that stops early when the check is cancelled."""
        halt = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(work, *arguments, halt))
        return await await_owned(task, on_cancel=halt.set)

    # --------------------------------------------------------------- parts

    async def _memory(self) -> list[Report]:
        governor = getattr(self._runtime, "governor", None)
        tuning = governor.snapshot().get("values", {}) if governor else {}
        return await asyncio.to_thread(server_parts.measure_memory, tuning)

    async def _cache(self, folder: Path, size: int) -> list[Report]:
        settings = self._settings

        def room() -> int | None:
            capacity = measure_capacity(
                folder,
                probe_directory=getattr(settings, "data_backing_capacity_dir", None),
            )
            reserve = getattr(settings, "cache_min_free_bytes", 0)
            return usable_headroom(capacity, reserve)

        free = await asyncio.to_thread(room)
        if free is None or free < 2 * size:
            return [
                unmeasured(
                    "cache_read", "The disk of DATA_DIR has no free space for a cache."
                )
            ]
        return await self._thread(server_parts.measure_cache, folder, size)

    def _read_status(self) -> object:
        backup = getattr(self._runtime, "backup", None)
        read = getattr(backup, "protection_status", None)
        return read(self._runtime.store) if callable(read) else None

    async def _watch_reaction(self) -> None:
        """Notice how late a short timer fires while the server works."""
        self._delays = delays = []
        while True:
            started = time.perf_counter()
            await asyncio.sleep(REACTION_INTERVAL)
            delays.append(time.perf_counter() - started - REACTION_INTERVAL)

    def _reaction(self) -> list[Report]:
        delays = sorted(self._delays)
        if not delays:
            return []
        usual = delays[min(len(delays) - 1, int(0.95 * len(delays)))]
        return [
            measured(
                "reaction",
                max(0.0, usual) * 1000,
                "95 of 100 requests waited no longer than this before the server "
                "began to work on them.",
                slowest_ms=round(max(0.0, delays[-1]) * 1000, 1),
            )
        ]

    def _busy(self) -> bool:
        snapshot = getattr(self._runtime.pool, "performance_snapshot", None)
        if not callable(snapshot):
            return False
        load: Any = snapshot()
        return bool(load.get("active") or load.get("queued"))

    def _speed_limits(self) -> dict[str, float | None]:
        bandwidth = getattr(self._runtime, "bandwidth", None)
        if bandwidth is None:
            return {}
        limits = bandwidth.snapshot()
        return {
            f"telegram_{name}": None if rate is None else rate * 8 / 1e6
            for name in ("upload", "download")
            for rate in (limits[name]["configured_bytes_per_second"],)
        }

    async def _environment(self) -> dict[str, Any]:
        """The kind of server, without anything that identifies it or its owner."""
        runtime = self._runtime

        def read() -> dict[str, Any]:
            memory = memory_snapshot()
            limit = memory["limit_bytes"]
            totals: dict[str, Any] = {}
            with suppress(Exception):
                totals = runtime.store.statistics()
            return {
                "CPU cores for TGDrive": cpu_snapshot()["capacity_cores"],
                "Memory for TGDrive (MiB)": round(limit / MIB) if limit else None,
                "Processor type": platform.machine(),
                "Python": platform.python_version(),
                "MongoDB": server_parts.database_version(runtime.mongo),
                "Files": totals.get("files"),
                "Folders": totals.get("folders"),
            }

        found = await asyncio.to_thread(read)
        with suppress(Exception):
            health = await runtime.pool.health()
            found["Bots"] = health.bot_clients
            found["Premium accounts"] = health.premium_clients
        return found

    # ------------------------------------------------------------- cleanup

    async def _clean_up(self) -> None:
        """Remove everything of this check; keep the record if messages remain."""
        folder = self._settings.resolved_cache_dir / TEMPORARY_FOLDER
        removed = False
        try:
            removed = await remove_messages(self._runtime.pool, self._record, folder)
        finally:
            await asyncio.to_thread(self._remove_files, messages_removed=removed)
            if not removed:
                self._retry_later()

    def _remove_files(self, *, messages_removed: bool) -> None:
        remove_folder(self._settings.resolved_cache_dir)
        remove_folder(self._settings.resolved_data_dir)
        if messages_removed:
            self._record.remove()

    async def _remove_leftovers(self) -> bool:
        """Finish the cleanup of an earlier check, using the loaded record."""
        folder = self._settings.resolved_cache_dir / TEMPORARY_FOLDER
        removed = await remove_messages(self._runtime.pool, self._record, folder)
        await asyncio.to_thread(self._remove_files, messages_removed=removed)
        return removed

    def recover(self) -> None:
        """Remove what a check left behind when the app stopped during it."""
        self._retry_later(at_once=True)

    def _retry_later(self, *, at_once: bool = False) -> None:
        if self._closing or (
            self._leftovers is not None and not self._leftovers.done()
        ):
            return

        async def retry() -> None:
            for pause in (0.0, *RETRY_PAUSES) if at_once else RETRY_PAUSES:
                await asyncio.sleep(pause)
                async with self._leftovers_lock:
                    if self.running:
                        return  # The new check removes them first.
                    found = await asyncio.to_thread(self._record.load)
                    if not found or await self._remove_leftovers():
                        return

        self._leftovers = asyncio.create_task(retry(), name="speed-check-cleanup")


def _free_memory() -> int | None:
    """Pages of files count as free, because the kernel can drop them."""
    return memory_snapshot(stream_headroom=True)["stream_available_bytes"]


def _ids(stages: list[Report]) -> set[str]:
    return {stage["id"] for stage in stages}

"""Notice when a service of the drive fails or works again, for the owner's Logs.

Every look reads values that TGDrive already keeps in memory. It sends no request to
MongoDB or Telegram, so it costs almost nothing and also works during an outage.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import suppress
from typing import TYPE_CHECKING, Any

from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.storage.mongo import DatabaseUnavailable

if TYPE_CHECKING:
    from tgdrive.core.runtime import Runtime
    from tgdrive.telegram.client_pool import ClientStatus

logger = logging.getLogger(__name__)
LOOK_SECONDS = 15
# A short interruption repairs itself and is not worth an event.
ACCOUNT_LOST_SECONDS = 30
DATABASE_LOST_SECONDS = 10
BACKUP_FAILING_SECONDS = 600
# Telegram often asks for pauses of some seconds.
LONG_WAIT_SECONDS = 300
_ACCOUNT_PROBLEMS = {
    "TELEGRAM_CREDENTIALS_REVOKED": SystemOperation.ACCOUNT_SIGN_IN,
    "TELEGRAM_CHANNEL_ACCESS": SystemOperation.ACCOUNT_CHANNEL,
}


class EventWatch:
    def __init__(
        self, runtime: Runtime, *, clock: Callable[[], float] = time.time
    ) -> None:
        self._runtime = runtime
        self._logs = runtime.owner_logs
        self._clock = clock
        self._task: asyncio.Task[None] | None = None
        # When each current problem began, and which ones have an event.
        self._since: dict[tuple[str, str], float] = {}
        self._reported: set[tuple[str, str]] = set()
        self._waits: dict[str, float] = {}
        self._backed_up_at = clock()
        self._backup_run = 0

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="owner-logs-watch")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(LOOK_SECONDS)
            try:
                await self.look()
            except Exception:
                logger.exception("Could not check the services for owner Logs")

    async def look(self) -> None:
        now = self._clock()
        self._look_at_database(now)
        await self._look_at_accounts(now)
        self._follow(
            SystemOperation.STORAGE_CHANNEL,
            self._runtime.storage_channel_error is not None,
            now,
        )
        await self._look_at_backups(now)

    def _follow(
        self,
        operation: SystemOperation,
        failing: bool,
        now: float,
        *,
        subject: str = "",
        lasting: float = 0,
        account: str | None = None,
    ) -> None:
        """Report a problem once it lasts, and once more when it has ended."""
        key = (operation.value, subject)
        details: dict[str, object] = {"account": account}
        if failing:
            began = self._since.setdefault(key, now)
            if key in self._reported or now - began < lasting:
                return
            self._reported.add(key)
        else:
            began = self._since.pop(key, None)
            if key not in self._reported:
                return
            self._reported.discard(key)
            if began is not None:
                details["seconds"] = now - began
        self._logs.record_system(
            operation,
            "Failed" if failing else "Completed",
            details=details,
            # A connection that comes and goes stays one event an hour.
            group=f"{operation.value}-{int(now // 3600)}",
        )

    def _look_at_database(self, now: float) -> None:
        mongo = self._runtime.mongo
        if getattr(mongo, "ownership_lost", False):
            return  # This process is stopping and has said so.
        try:
            mongo.check_owner()
            failing = False
        except DatabaseUnavailable:
            failing = True
        self._follow(
            SystemOperation.DATABASE_CONNECTION,
            failing,
            now,
            lasting=DATABASE_LOST_SECONDS,
        )

    async def _look_at_accounts(self, now: float) -> None:
        pool: Any = self._runtime.pool
        if not hasattr(pool, "status"):
            return
        accounts: tuple[ClientStatus, ...] = await pool.status()
        for item in accounts:
            shown = item.display_name or item.name
            current = _ACCOUNT_PROBLEMS.get(item.error_code or "")
            if current is None and not item.healthy:
                current = SystemOperation.ACCOUNT_CONNECTION
            for operation in (
                *_ACCOUNT_PROBLEMS.values(),
                SystemOperation.ACCOUNT_CONNECTION,
            ):
                self._follow(
                    operation,
                    operation is current,
                    now,
                    subject=item.name,
                    account=shown,
                    lasting=ACCOUNT_LOST_SECONDS
                    if operation is SystemOperation.ACCOUNT_CONNECTION
                    else 0,
                )
            await self._look_at_wait(pool, item.name, shown, now)
        self._forget({item.name for item in accounts})

    async def _look_at_wait(self, pool: Any, name: str, shown: str, now: float) -> None:
        until = await pool.account_retry_at(name)
        known = self._waits.get(name, 0.0)
        if until <= now:
            self._waits.pop(name, None)
        elif until - now >= LONG_WAIT_SECONDS and known <= now:
            self._waits[name] = until
            self._logs.record_system(
                SystemOperation.ACCOUNT_WAIT,
                "Warning",
                details={"account": shown, "wait": until - now},
                group=f"wait-{int(now // 86400)}",
            )

    def _forget(self, names: set[str]) -> None:
        """Drop accounts that the owner removed; they did not get repaired."""
        gone = {key for key in self._since if key[1] and key[1] not in names}
        for key in gone:
            del self._since[key]
            self._reported.discard(key)
        for name in self._waits.keys() - names:
            del self._waits[name]

    async def _look_at_backups(self, now: float) -> None:
        backup: Any = self._runtime.backup
        if not hasattr(backup, "health"):
            return
        # A save holds the lock this needs for as long as MongoDB does not answer.
        saved_at, manual, failing = await asyncio.to_thread(backup.health)
        if saved_at > self._backed_up_at:
            self._backed_up_at = saved_at
            # Backup Now has its own event.
            if not manual:
                self._logs.record_system(
                    SystemOperation.BACKUP_AUTOMATIC,
                    "Completed",
                    group=f"backup-{int(now // 86400)}-{self._backup_run}",
                )
        key = (SystemOperation.BACKUP_AUTOMATIC.value, "")
        if not failing:
            self._since.pop(key, None)
            self._reported.discard(key)
        elif (
            now - self._since.setdefault(key, now) >= BACKUP_FAILING_SECONDS
            and key not in self._reported
        ):
            self._reported.add(key)
            # Later backups get their own event, after this one.
            self._backup_run += 1
            self._logs.record_system(SystemOperation.BACKUP_AUTOMATIC, "Failed")

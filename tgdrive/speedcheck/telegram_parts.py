"""Measure uploads to and downloads from Telegram with a few small test messages.

One account first works alone, then all accounts work at the same time. Both use the
app's own accounts, slots, speed limits and waits, at the lowest priority. The bytes
are random and encrypted like every upload, the messages never enter the catalog, and
the cleanup record names each one before Telegram can publish it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tgdrive.core import encryption
from tgdrive.media.media_scheduler import media_priority
from tgdrive.speedcheck.cleanup_record import MAX_ATTEMPTS, CleanupRecord, TestMessage
from tgdrive.speedcheck.report import (
    Report,
    Verdict,
    format_value,
    measured,
    rounded,
    unmeasured,
)

logger = logging.getLogger(__name__)

MIB = 1024 * 1024
CAPTION = "TGDrive speed check. TGDrive removes this message automatically."
FILE_NAME = "tgdrive-speed-check.bin"
MAX_ACCOUNTS = 16
# One account needs about this much memory for the parts it sends or receives.
ACCOUNT_MEMORY_BYTES = 24 * MIB
ALONE_SECONDS = 12.0
TOGETHER_SECONDS = 16.0
CLEANUP_SECONDS = 15.0
WAIT_LOOK_SECONDS = 0.25
# From here on, more accounts clearly help or clearly do not.
MORE_ACCOUNTS_HELP, MORE_ACCOUNTS_DO_NOT = 1.6, 1.2


@dataclass(frozen=True, slots=True)
class Account:
    name: str
    label: str


@dataclass(slots=True)
class Transfer:
    """One test file on its way, with the bytes Telegram has confirmed so far."""

    account: Account
    offset: int
    size: int
    nonce: str = field(default_factory=encryption.new_nonce)
    message_id: int | None = None
    done: int = 0
    started: float | None = None
    ended: float | None = None
    problem: str = ""
    damaged: bool = False

    def moved(self, done: int) -> None:
        self.done, self.ended = done, time.perf_counter()

    @property
    def mbps(self) -> float | None:
        return _mbps(self.done, self.started, self.ended)


def _mbps(size: int, started: float | None, ended: float | None) -> float | None:
    if not size or started is None or ended is None or ended <= started:
        return None
    return size * 8 / 1e6 / (ended - started)


def together_mbps(transfers: Iterable[Transfer]) -> float | None:
    """All bytes divided by the time from the first start to the last end."""
    moved = [item for item in transfers if item.mbps is not None]
    if not moved:
        return None
    return _mbps(
        sum(item.done for item in moved),
        min(item.started for item in moved if item.started is not None),
        max(item.ended for item in moved if item.ended is not None),
    )


def write_source(path: Path, size: int) -> None:
    with path.open("xb") as target:
        for _ in range(size // MIB):
            target.write(secrets.token_bytes(MIB))


class TelegramCheck:
    def __init__(
        self,
        pool: Any,
        channel: int,
        record: CleanupRecord,
        folder: Path,
        *,
        file_bytes: int,
        available_memory: int | None = None,
        limits: dict[str, float | None] | None = None,
    ) -> None:
        self.pool, self.channel, self.record = pool, channel, record
        self.source = folder / "telegram.bin"
        self.file_bytes = file_bytes
        self._limits = limits or {}
        # Each account sends at least one MiB of the bytes for all accounts.
        self._places = min(MAX_ACCOUNTS, 2 * file_bytes // MIB)
        if available_memory is not None:
            self._places = min(
                self._places, max(1, available_memory // ACCOUNT_MEMORY_BYTES)
            )
        self._accounts: list[Account] = []
        self._total = 0
        self._waiting: dict[str, int] = {}
        self._channel_waits = False
        self._alone: list[Transfer] = []
        self._together: list[Transfer] = []

    # ------------------------------------------------------------ accounts

    async def find_accounts(self) -> None:
        """Healthy accounts that Telegram has not told to wait."""
        rows = await self.pool.status()
        self._total = len(rows)
        kinds = {"bot": "bot", "user": "Premium"}
        for number, row in enumerate(rows, 1):
            if not row.healthy:
                continue
            # Names can identify the owner, so the report only has numbers.
            account = Account(row.name, f"Account {number} ({kinds[row.kind]})")
            if waits := await self._wait_left(account):
                self._waiting[account.label] = waits
            elif len(self._accounts) < self._places:
                self._accounts.append(account)

    async def _wait_left(self, account: Account) -> int:
        """Seconds that Telegram still asks this account to wait; 0 when it is free."""
        left = await self.pool.account_retry_at(account.name) - time.time()
        return max(1, round(left)) if left > 0 else 0

    def _plan(self) -> tuple[list[Transfer], list[Transfer]]:
        """At most three files of ``file_bytes`` in total."""
        alone = [Transfer(self._accounts[0], 0, self.file_bytes)]
        count = len(self._accounts)
        if count < 2:
            return alone, []
        size = max(MIB, min(self.file_bytes, 2 * self.file_bytes // count // MIB * MIB))
        return alone, [Transfer(account, 0, size) for account in self._accounts]

    # ----------------------------------------------------------- transfers

    async def _run(
        self,
        transfers: list[Transfer],
        move: Callable[[Transfer], Awaitable[None]],
        seconds: float,
    ) -> None:
        async def asked_to_wait(account: Account) -> int:
            """An upload waits by itself when Telegram asks for it; notice that."""
            while not (waits := await self._wait_left(account)):  # noqa: ASYNC110
                await asyncio.sleep(WAIT_LOOK_SECONDS)
            return waits

        async def one(transfer: Transfer) -> None:
            media_priority.set("preload")
            if waits := await self._wait_left(transfer.account):
                transfer.problem = self._must_wait(transfer.account, waits)
                return
            work = asyncio.ensure_future(move(transfer))
            asked = asyncio.create_task(asked_to_wait(transfer.account))
            try:
                async with asyncio.timeout(seconds):
                    await asyncio.wait({work, asked}, return_when="FIRST_COMPLETED")
                    if work.done():
                        await work
                    else:
                        transfer.problem = self._must_wait(
                            transfer.account, asked.result()
                        )
            except TimeoutError:
                transfer.problem = (
                    "stopped at the time limit"
                    if transfer.done
                    else "no free place or no answer in time"
                )
            except Exception as error:
                transfer.problem = self._explain(error, transfer.account)
            finally:
                work.cancel()
                asked.cancel()
                await asyncio.gather(work, asked, return_exceptions=True)

        async with asyncio.TaskGroup() as group:
            for transfer in transfers:
                group.create_task(one(transfer))

    def _must_wait(self, account: Account, seconds: int) -> str:
        self._waiting[account.label] = max(1, seconds)
        return f"Telegram asked for a wait of {seconds} s"

    def _explain(self, error: Exception, account: Account) -> str:
        found = self.pool.classify_error(error)
        if found is not None and found.kind == "flood_wait":
            if getattr(error, "tgdrive_channel_flood", False):
                self._channel_waits = True
            return self._must_wait(account, found.seconds)
        logger.warning("Speed check transfer failed: %s", type(error).__name__)
        return "the transfer failed"

    async def _send(self, transfer: Transfer) -> None:
        random_id = secrets.randbits(63)

        async def before_dispatch() -> None:
            # From here on Telegram can publish the message.
            await asyncio.to_thread(
                self.record.sending, transfer.account.name, random_id
            )

        async with self.pool.lease(
            client_name=transfer.account.name,
            allow_users=True,
            media=True,
            priority="preload",
        ) as client:
            transfer.started = time.perf_counter()
            message = await client.send_staged(
                self.channel,
                self.source,
                file_name=FILE_NAME,
                random_id=random_id,
                caption=CAPTION,
                offset=transfer.offset,
                size=transfer.size,
                progress=lambda done, _total: transfer.moved(done),
                before_dispatch=before_dispatch,
                generate_thumbnail=False,
                nonce=transfer.nonce,
            )
            transfer.message_id = message.id
            await asyncio.to_thread(self.record.sent, random_id, message.id)

    async def _receive(self, transfer: Transfer) -> None:
        digest = hashlib.sha256()

        def check(offset: int, block: bytes) -> None:
            digest.update(encryption.crypt(transfer.nonce, offset, block))

        async with self.pool.lease(
            client_name=transfer.account.name,
            allow_users=True,
            download=True,
            respect_cooldown=True,
            priority="preload",
        ) as client:
            message = await client.get_messages(
                self.channel, message_ids=transfer.message_id
            )
            if message is None or getattr(message, "empty", False):
                raise FileNotFoundError("The test message is missing")
            transfer.started = time.perf_counter()
            blocks = client.stream_media(
                message, limit=transfer.size // MIB, offset=0, use_cache=False
            )
            async with aclosing(blocks):
                async for block in blocks:
                    offset = transfer.done
                    transfer.moved(offset + len(block))
                    await asyncio.to_thread(check, offset, block)
        if transfer.done != transfer.size or digest.digest() != await asyncio.to_thread(
            self._source_digest, transfer.size
        ):
            transfer.damaged = True
            transfer.problem = "Telegram returned different bytes"

    def _source_digest(self, size: int) -> bytes:
        with self.source.open("rb") as source:
            return hashlib.sha256(source.read(size)).digest()

    # --------------------------------------------------------------- parts

    async def upload(self) -> list[Report]:
        await self.find_accounts()
        if not self._accounts:
            return [
                unmeasured("telegram_upload", self._nobody_ready(), problem=True),
                unmeasured("telegram_download", self._nobody_ready()),
            ]
        await asyncio.to_thread(write_source, self.source, self.file_bytes)
        self._alone, self._together = self._plan()
        await self._run(self._alone, self._send, ALONE_SECONDS)
        if self._channel_waits:
            self._together = []  # No account may send to the channel now.
        await self._run(self._together, self._send, TOGETHER_SECONDS)
        return [self._report("telegram_upload", self._alone, self._together)]

    async def download(self) -> list[Report]:
        def stored(transfers: list[Transfer]) -> list[Transfer]:
            return [
                Transfer(
                    item.account,
                    item.offset,
                    item.size,
                    nonce=item.nonce,
                    message_id=item.message_id,
                )
                for item in transfers
                if item.message_id is not None
            ]

        alone, together = stored(self._alone), stored(self._together)
        if not alone and not together:
            return [
                unmeasured(
                    "telegram_download",
                    "No test file reached Telegram, so none could be read back.",
                )
            ]
        await self._run(alone, self._receive, ALONE_SECONDS)
        await self._run(together, self._receive, TOGETHER_SECONDS)
        return [self._report("telegram_download", alone, together)]

    def _nobody_ready(self) -> str:
        if self._waiting:
            return (
                "Telegram told every account to wait. The shortest wait is "
                f"{min(self._waiting.values())} s."
            )
        return "No Telegram account is connected. Open Connections."

    def _report(
        self, part: str, alone: list[Transfer], together: list[Transfer]
    ) -> Report:
        single, joint = together_mbps(alone), together_mbps(together)
        value = max((speed for speed in (single, joint) if speed), default=None)
        transfers = together or alone
        problems = sorted({item.problem for item in (*alone, *together)} - {""})
        if value is None:
            reason = "; ".join(problems) or "no bytes arrived"
            return unmeasured(
                part, f"No test file came through: {reason}.", problem=True
            )
        sentences = []
        if single is not None:
            sentences.append(f"One account alone: {format_value(single, 'Mbps')}.")
        if joint is not None:
            sentences.append(
                f"{len(together)} accounts together: {format_value(joint, 'Mbps')}."
            )
        advice = self._advice(part, value, single, joint)
        damaged = any(item.damaged for item in (*alone, *together))
        verdict: Verdict | None = "problem" if damaged else None
        if self._waiting:
            waits = max(self._waiting.values())
            sentences.append(
                f"{len(self._waiting)} of {self._total} accounts must wait up to "
                f"{waits} s, because Telegram asked for it."
            )
        elif problems:
            sentences.append(f"Some transfers did not finish: {'; '.join(problems)}.")
        return measured(
            part,
            value,
            " ".join(sentences),
            advice=advice,
            verdict=verdict,
            one_account_mbps=None if single is None else rounded(single),
            all_accounts_mbps=None if joint is None else rounded(joint),
            accounts=[
                {
                    "account": item.account.label,
                    "mbps": None if item.mbps is None else rounded(item.mbps),
                    "problem": item.problem or None,
                }
                for item in transfers
            ],
            accounts_connected=self._total,
            failed=sum(bool(item.problem) for item in transfers),
            waits=dict(self._waiting),
        )

    def _advice(
        self, part: str, value: float, single: float | None, joint: float | None
    ) -> str | None:
        limit = self._limits.get(part)
        if limit is not None and value >= 0.8 * limit:
            return (
                f"Your own speed limit of {format_value(limit, 'Mbps')} sets this "
                "speed. Change it in Settings, Transfer limits."
            )
        if self._waiting:
            return "Wait until Telegram accepts requests again, then repeat the check."
        if single is None or joint is None:
            return (
                "Add a second bot in Connections and repeat the check. If it does not "
                "help, the server's own connection is the limit."
            )
        if joint >= MORE_ACCOUNTS_HELP * single:
            return "More accounts make it faster. Add another bot in Connections."
        if joint <= MORE_ACCOUNTS_DO_NOT * single:
            return (
                "More accounts do not make it faster. The server's connection to "
                "Telegram or its CPU is the limit."
            )
        return None


async def _find_message(
    pool: Any, channel: int, row: TestMessage, folder: Path
) -> int | None:
    """Learn the ID of a message whose answer was lost.

    Telegram makes one message for one account and random ID. Sending again with the
    same ID therefore returns the first message, or makes a tiny new one if the first
    request never arrived. Either way this is the message to delete.
    """
    tiny = folder / "tiny.bin"

    def write() -> None:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        tiny.write_bytes(b"0")

    await asyncio.to_thread(write)
    async with pool.lease(client_name=row["account"], allow_users=True) as client:
        message = await client.send_staged(
            channel,
            tiny,
            file_name=FILE_NAME,
            random_id=row["random_id"],
            caption=CAPTION,
            offset=0,
            size=1,
            generate_thumbnail=False,
        )
    return message.id


async def remove_messages(pool: Any, record: CleanupRecord, folder: Path) -> bool:
    """Delete every test message in the record; True when none is left."""
    if record.channel is None or not record.messages:
        return True
    left = list(record.messages)
    reached = False
    failure: Exception | None = None
    try:
        async with asyncio.timeout(CLEANUP_SECONDS):
            async with pool.lease() as client:
                reached = True  # Without any account a try says nothing.
                known = [row for row in left if row["message_id"] is not None]
                if known:
                    # Deleting a message twice is harmless, so a lost answer is too.
                    await client.delete_messages(
                        record.channel, [row["message_id"] for row in known]
                    )
                    left = [row for row in left if row["message_id"] is None]
            for row in tuple(left):
                try:
                    identity = await _find_message(pool, record.channel, row, folder)
                    async with pool.lease() as client:
                        await client.delete_messages(record.channel, [identity])
                    left.remove(row)
                except Exception as error:  # Another account can still answer.
                    failure = error
    except Exception as error:
        failure = error
    if left:
        logger.warning(
            "%d speed check messages are not removed yet: %s",
            len(left),
            type(failure).__name__,
        )
    record.attempts += reached
    if left and record.attempts >= MAX_ATTEMPTS:
        logger.warning(
            "%d speed check messages could not be removed. Delete messages with the "
            "text “TGDrive speed check” in the storage channel by hand.",
            len(left),
        )
        left = []
    if left:
        await asyncio.to_thread(record.keep_only, left)
    return not left

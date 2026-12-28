"""Measure uploads to and downloads from Telegram with one small test message.

One account first works alone, then all accounts work at the same time. Each account
moves the same number of bytes both times, because a short transfer is slower than a
long one: only equal ones show what more accounts bring.

Only one upload becomes a message, which every account then reads. The others end
before that, so a check neither fills the channel nor holds back other uploads.
Everything uses the app's own accounts, slots, speed limits and waits, at the lowest
priority. The bytes are random and encrypted like every upload, the message never
enters the catalog, and the cleanup record names it before Telegram can publish it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tgdrive.core import encryption
from tgdrive.media.media_scheduler import media_priority
from tgdrive.speedcheck.answers import LARGE_FILE_BYTES
from tgdrive.speedcheck.cleanup_record import MAX_ATTEMPTS, CleanupRecord, TestMessage
from tgdrive.speedcheck.report import (
    RULES,
    Report,
    Verdict,
    format_value,
    measured,
    rounded,
    unmeasured,
)
from tgdrive.transfers.multipart_transfer import STANDARD_SPLIT_MIB, planned_part_size

logger = logging.getLogger(__name__)

MIB = 1024 * 1024
# Telegram receives and confirms files in parts of this size.
PART_BYTES = 512 * 1024
CAPTION = "TGDrive speed check. TGDrive removes this message automatically."
FILE_NAME = "tgdrive-speed-check.bin"
MAX_ACCOUNTS = 16
# What all accounts send, and later read back, in one check. With MAX_ACCOUNTS, one
# account still moves one MiB.
TOTAL_BYTES = 24 * MIB
# The bytes of an account need memory as read, encrypted, packed and on their way.
MEMORY_COPIES = 4
ALONE_SECONDS = 12.0
TOGETHER_SECONDS = 16.0
CLEANUP_SECONDS = 15.0
WAIT_LOOK_SECONDS = 0.25
# All accounts begin together, but not later than this after the first one is ready.
START_SECONDS = 2.0
# From here on, more accounts clearly help or clearly do not.
MORE_ACCOUNTS_HELP, MORE_ACCOUNTS_DO_NOT = 1.6, 1.2


@dataclass(frozen=True, slots=True)
class Account:
    name: str
    label: str


@dataclass(slots=True)
class Transfer:
    """The bytes that one account moves, with those that are confirmed so far."""

    account: Account
    size: int
    nonce: str = field(default_factory=encryption.new_nonce)
    # Whether the upload becomes a message, and which message a download reads.
    publish: bool = False
    message_id: int | None = None
    started: float | None = None
    # When how many bytes had arrived.
    steps: list[tuple[float, int]] = field(default_factory=list)
    first_block: float | None = None
    problem: str = ""
    damaged: bool = False

    def moved(self, done: int) -> None:
        self.steps.append((time.perf_counter(), done))

    @property
    def done(self) -> int:
        return self.steps[-1][1] if self.steps else 0

    @property
    def ended(self) -> float | None:
        return self.steps[-1][0] if self.steps else None

    @property
    def mbps(self) -> float | None:
        return _mbps(self.done, self.started, self.ended)

    def done_at(self, moment: float) -> float:
        """The bytes until then; between two steps they grow evenly."""
        if self.started is None or moment <= self.started:
            return 0.0
        before, done = self.started, 0
        for when, total in self.steps:
            if when >= moment:
                return done + (total - done) * (moment - before) / (when - before)
            before, done = when, total
        return done


def _mbps(size: float, started: float | None, ended: float | None) -> float | None:
    if not size or started is None or ended is None or ended <= started:
        return None
    return size * 8 / 1e6 / (ended - started)


def together_mbps(transfers: Iterable[Transfer]) -> float | None:
    """The speed of all accounts while all of them work.

    It ends when the first one has everything. Later the others work alone, and one
    slow account would make the speed of all look slow.
    """
    moved = [item for item in transfers if item.mbps is not None]
    if not moved:
        return None
    started = min(item.started for item in moved if item.started is not None)
    complete = [item.ended for item in moved if item.done == item.size]
    ends = complete or [max(item.ended for item in moved if item.ended is not None)]
    ended = min(end for end in ends if end is not None)
    return _mbps(sum(item.done_at(ended) for item in moved), started, ended)


def plan(accounts: int, largest: int, memory: int | None) -> tuple[int, int]:
    """How many accounts work at once, and how many bytes each of them moves.

    The first account moves this amount alone and again with the others. Little free
    memory first means fewer bytes, down to one MiB, and only then fewer accounts.
    """
    count = min(MAX_ACCOUNTS, accounts)
    if memory is not None:
        count = min(count, max(1, memory // (MEMORY_COPIES * MIB)))
    size = largest if count < 2 else min(largest, TOTAL_BYTES // (count + 1))
    if memory is not None:
        size = min(size, memory // (MEMORY_COPIES * max(1, count)))
    return count, max(MIB, size // PART_BYTES * PART_BYTES)


class _Start:
    """Let all accounts begin at the same moment, or the late ones a little later."""

    def __init__(self, accounts: int) -> None:
        self._missing = accounts
        self._begun = asyncio.Event()

    def ready(self) -> None:
        """One account is ready, or it failed."""
        self._missing -= 1
        if self._missing <= 0:
            self._begun.set()

    async def wait(self) -> None:
        self.ready()
        with suppress(TimeoutError):
            async with asyncio.timeout(START_SECONDS):
                await self._begun.wait()
        self._begun.set()


def write_source(path: Path, size: int) -> None:
    with path.open("xb") as target:
        for _ in range(0, size, PART_BYTES):
            target.write(secrets.token_bytes(PART_BYTES))


class TelegramCheck:
    def __init__(
        self,
        pool: Any,
        channel: int,
        record: CleanupRecord,
        folder: Path,
        *,
        largest: int,
        available_memory: int | None = None,
        limits: dict[str, float | None] | None = None,
        split_mib: int = STANDARD_SPLIT_MIB,
    ) -> None:
        self.pool, self.channel, self.record = pool, channel, record
        self.source = folder / "telegram.bin"
        # An account never moves more than this at a time.
        self.largest = largest
        self._memory, self._split_mib = available_memory, split_mib
        self._limits = limits or {}
        self._accounts: list[Account] = []
        self._total = 0
        self._size = 0
        self._left_out = ""
        # Accounts that divide the parts of one large file between them.
        self._large_file_accounts = 1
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
            else:
                self._accounts.append(account)
        ready = len(self._accounts)
        used, self._size = plan(ready, self.largest, self._memory)
        del self._accounts[used:]
        offline = self._total - ready - len(self._waiting)
        if used < min(ready, MAX_ACCOUNTS):
            self._left_out = (
                f"The free memory is enough for {used} of {ready} accounts at once."
            )
        elif used < ready:
            self._left_out = f"The check uses at most {MAX_ACCOUNTS} accounts."
        elif offline:
            self._left_out = f"{offline} of {self._total} accounts are not connected."
        part = planned_part_size(
            LARGE_FILE_BYTES,
            limit=STANDARD_SPLIT_MIB * MIB,
            configured_mib=self._split_mib,
            accounts=ready,
        )
        self._large_file_accounts = max(
            1, min(ready, math.ceil(LARGE_FILE_BYTES / part))
        )

    async def _wait_left(self, account: Account) -> int:
        """Seconds that Telegram still asks this account to wait; 0 when it is free."""
        left = await self.pool.account_retry_at(account.name) - time.time()
        return max(1, round(left)) if left > 0 else 0

    # ----------------------------------------------------------- transfers

    async def _run(
        self,
        transfers: list[Transfer],
        move: Callable[[Transfer, _Start], Awaitable[None]],
        seconds: float,
    ) -> None:
        start = _Start(len(transfers))

        async def asked_to_wait(account: Account) -> int:
            """An upload waits by itself when Telegram asks for it; notice that."""
            while not (waits := await self._wait_left(account)):  # noqa: ASYNC110
                await asyncio.sleep(WAIT_LOOK_SECONDS)
            return waits

        async def one(transfer: Transfer) -> None:
            media_priority.set("preload")
            if waits := await self._wait_left(transfer.account):
                transfer.problem = self._must_wait(transfer.account, waits)
                start.ready()
                return
            work = asyncio.ensure_future(move(transfer, start))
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
                if transfer.started is None:
                    start.ready()  # The others need not wait for it.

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

    async def _send(self, transfer: Transfer, start: _Start) -> None:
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
            await start.wait()
            transfer.started = time.perf_counter()
            what: dict[str, Any] = {
                "size": transfer.size,
                "nonce": transfer.nonce,
                "progress": lambda done, _total: transfer.moved(done),
            }
            if not transfer.publish:
                await client.send_unpublished(self.source, **what)
                return
            message = await client.send_staged(
                self.channel,
                self.source,
                file_name=FILE_NAME,
                random_id=random_id,
                caption=CAPTION,
                before_dispatch=before_dispatch,
                generate_thumbnail=False,
                **what,
            )
            transfer.message_id = message.id
            await asyncio.to_thread(self.record.sent, random_id, message.id)

    async def _receive(self, transfer: Transfer, start: _Start) -> None:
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
            asked = time.perf_counter()
            message = await client.get_messages(
                self.channel, message_ids=transfer.message_id
            )
            if message is None or getattr(message, "empty", False):
                raise FileNotFoundError("The test message is missing")
            found = time.perf_counter()
            await start.wait()
            transfer.started = time.perf_counter()
            blocks = client.stream_media(
                message,
                limit=math.ceil(transfer.size / MIB),
                offset=0,
                use_cache=False,
            )
            async with aclosing(blocks):
                async for block in blocks:
                    offset = transfer.done
                    transfer.moved(offset + len(block))
                    if transfer.first_block is None:
                        # Without the wait for the other accounts.
                        transfer.first_block = (
                            time.perf_counter() - transfer.started + found - asked
                        )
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
        await asyncio.to_thread(write_source, self.source, self._size)
        self._alone = [Transfer(self._accounts[0], self._size, publish=True)]
        await self._run(self._alone, self._send, ALONE_SECONDS)
        # Telegram may have asked nobody to send to the channel now.
        if len(self._accounts) > 1 and not self._channel_waits:
            self._together = [
                Transfer(account, self._size) for account in self._accounts
            ]
            # Without a message, no account could read anything back.
            self._together[1].publish = self._alone[0].message_id is None
        await self._run(self._together, self._send, TOGETHER_SECONDS)
        return [self._report("telegram_upload", self._alone, self._together)]

    async def download(self) -> list[Report]:
        sent = next(
            (
                item
                for item in (*self._alone, *self._together)
                if item.message_id is not None
            ),
            None,
        )
        if sent is None:
            return [
                unmeasured(
                    "telegram_download",
                    "No test file reached Telegram, so none could be read back.",
                )
            ]

        def read(accounts: Iterable[Account]) -> list[Transfer]:
            return [
                Transfer(
                    account, sent.size, nonce=sent.nonce, message_id=sent.message_id
                )
                for account in accounts
            ]

        alone = read([sent.account])
        together = read(item.account for item in self._together)
        await self._run(alone, self._receive, ALONE_SECONDS)
        await self._run(together, self._receive, TOGETHER_SECONDS)
        stages = [self._report("telegram_download", alone, together)]
        if (first := alone[0].first_block) is not None:
            stages.append(
                measured(
                    "telegram_first_block",
                    first * 1000,
                    "The wait before a file that is not cached can start.",
                )
            )
        return stages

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
        active = [item for item in together if item.mbps is not None]
        joint = together_mbps(active) if len(active) > 1 else None
        # If only one account works, it is not the first one that ran alone.
        single = together_mbps(alone) or (None if joint else together_mbps(active))
        value = max((speed for speed in (single, joint) if speed), default=None)
        transfers = together or alone
        problems = sorted({item.problem for item in (*alone, *together)} - {""})
        if value is None:
            reason = "; ".join(problems) or "no bytes arrived"
            return unmeasured(
                part, f"No test file came through: {reason}.", problem=True
            )
        sentences = []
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
        if self._left_out:
            sentences.append(self._left_out)
        if self._total == 1 and RULES[part].verdict(value) == "good":
            sentences.append("Add a second bot to see whether it gets faster.")
        return measured(
            part,
            value,
            " ".join(sentences),
            advice=advice,
            verdict=verdict,
            speeds=[
                {
                    "label": label,
                    "accounts": accounts,
                    "value": rounded(speed),
                    "result": format_value(speed, "Mbps"),
                }
                for label, accounts, speed in (
                    ("One account", 1, single),
                    (self._several(len(active)), len(active), joint),
                )
                if speed is not None
            ],
            accounts=[
                {
                    "label": item.account.label,
                    "value": None if item.mbps is None else rounded(item.mbps),
                    "result": "No result"
                    if item.mbps is None
                    else format_value(item.mbps, "Mbps"),
                    "problem": item.problem,
                }
                for item in transfers
            ],
            accounts_connected=self._total,
            large_file_accounts=self._large_file_accounts,
            failed=sum(bool(item.problem) for item in transfers),
            waits=dict(self._waiting),
        )

    def _several(self, accounts: int) -> str:
        if accounts < self._total:
            return f"{accounts} of {self._total} accounts"
        return "Both accounts" if accounts == 2 else f"All {accounts} accounts"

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

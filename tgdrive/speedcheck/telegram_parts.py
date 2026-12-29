"""Measure the connection of each account to Telegram.

Every account works alone, one after the other, for the same few seconds. That is the
only fair comparison, and the average says what one account can do here. Nothing else
runs meanwhile: uploads were 9 % slower while another account was reading.

A real file is faster than one account, because several share its parts, and slower
than all of them together. So one more measurement works like a file of 1 GB: with the
split that the upload planner chooses, and with the read-ahead of a real download. It
is only used for the answers about files.

Only one small upload becomes a message, which every account then reads again and
again. The others end before that, so a check neither fills the channel nor holds
back other uploads. Everything uses the app's own accounts, slots, speed limits and
waits, at the lowest priority. The bytes are random and encrypted like every upload,
the message never enters the catalog, and the cleanup record names it before
Telegram can publish it.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import secrets
import time
from bisect import bisect_left
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from itertools import pairwise
from operator import itemgetter
from pathlib import Path
from statistics import mean, median
from typing import Any

from tgdrive.core import encryption, heap
from tgdrive.core.concurrency import owned_cpu
from tgdrive.media.media_scheduler import media_priority
from tgdrive.media.port import stored_document
from tgdrive.speedcheck.answers import LARGE_FILE_BYTES
from tgdrive.speedcheck.cleanup_record import MAX_ATTEMPTS, CleanupRecord, TestMessage
from tgdrive.speedcheck.report import (
    Report,
    format_value,
    measured,
    rounded,
    unmeasured,
)
from tgdrive.speedcheck.sizes import SOURCE_BYTES, Sizes
from tgdrive.transfers.multipart_transfer import STANDARD_SPLIT_MIB, planned_part_size

logger = logging.getLogger(__name__)

MIB = 1024 * 1024
# Names the transfers of the check among all others at the accounts.
REQUEST = "speed-check"
CAPTION = "TGDrive speed check. TGDrive removes this message automatically."
FILE_NAME = "tgdrive-speed-check.bin"
# The message that is read back is what an account sends in this time.
MESSAGE_SECONDS = 1.5
MESSAGE_LIMIT_SECONDS = 10.0
# A bot cannot start a larger file. No account sends that much in a few seconds.
LARGEST_PART = 1900 * MIB
# The C library keeps memory that is free again, and fast transfers can fill a small
# server with it in seconds. Below the first amount it must give that back. If this
# does not help, the measurement ends below the second one.
LITTLE_MEMORY, LEAST_MEMORY = 128 * MIB, 48 * MIB
CLEANUP_SECONDS = 15.0
WAIT_LOOK_SECONDS = 0.25
# Telegram slows a fast account down by asking for pauses of a second or two. They
# belong to its speed, as in every long transfer. A longer wait ends its part.
SHORT_WAIT = 3
# The parts of a file begin together, but not later than this after the first one is
# ready, and the first one must be ready after the longer time.
START_SECONDS, LATEST_START_SECONDS = 2.0, 8.0
# The start is no part of a speed: connections open and grow then.
SETTLE_SECONDS = 1.0
# A speed is the mean of the middle half of these equal pieces of the time.
PIECES = 8
# A download in which nothing arrived for so long stood still.
STANDSTILL_SECONDS = 1.0
# An account is called slow below this share of what the others usually reach, if
# there are enough others.
SLOW_SHARE, OTHERS = 0.5, 3
# Transfers of others count when they were there for this share of a measurement.
OTHERS_SHARE = 0.25


@dataclass(frozen=True, slots=True)
class Account:
    name: str
    label: str


@dataclass(slots=True)
class Transfer:
    """What one account moves, with the bytes that are confirmed so far."""

    # Nothing until the pool chose one, or when the accounts share the work.
    account: Account | None = None
    # Of the published message only.
    size: int = 0
    message_id: int | None = None
    document_id: int | None = None
    nonce: str = field(default_factory=encryption.new_nonce)
    started: float | None = None
    ended: float | None = None
    # When how many bytes had arrived.
    steps: list[tuple[float, int]] = field(default_factory=list)
    first_block: float | None = None
    problem: str = ""
    # Telegram asked this account for a short pause.
    slowed: bool = False
    damaged: bool = False

    @property
    def done(self) -> int:
        return self.steps[-1][1] if self.steps else 0

    @property
    def mbps(self) -> float | None:
        return usual_mbps([self], self.started, self.ended)

    def done_at(self, moment: float) -> float:
        """The bytes until then; between two steps they grow evenly."""
        if self.started is None or moment <= self.started or not self.steps:
            return 0.0
        place = bisect_left(self.steps, moment, key=itemgetter(0))
        if place == len(self.steps):
            return self.done
        before, done = self.steps[place - 1] if place else (self.started, 0)
        when, total = self.steps[place]
        return done + (total - done) * (moment - before) / (when - before)


def usual_mbps(
    transfers: Iterable[Transfer], started: float | None, ended: float | None
) -> float | None:
    """The speed that these transfers usually had together in this time.

    The time after the start is cut into equal pieces, and the mean of the middle half
    of them counts. A pause of a second therefore changes little, but an account that
    stops for longer, or is always slow, gets a low number.
    """
    transfers = list(transfers)
    if started is None or ended is None or ended <= started:
        return None
    begin = started + min(SETTLE_SECONDS, (ended - started) / 4)
    length = (ended - begin) / PIECES
    done = [
        sum(item.done_at(begin + number * length) for item in transfers)
        for number in range(PIECES + 1)
    ]
    pieces = sorted(after - before for before, after in pairwise(done))
    middle = pieces[PIECES // 4 : PIECES - PIECES // 4]
    if usual := sum(middle) / len(middle):
        return usual * 8 / 1e6 / length
    # Too few parts arrived for that. All of them still say something.
    return done[-1] * 8 / 1e6 / (ended - started) or None


@dataclass(slots=True)
class LargeFile:
    """What a real file of 1 GB would get, for the answers about such files."""

    mbps: float
    accounts: int


def slow_accounts(transfers: Iterable[Transfer]) -> dict[str, float]:
    """The accounts far below the others, with what the others usually reached."""
    speeds = {
        item.account.label: item.mbps
        for item in transfers
        if item.account is not None and item.mbps is not None and not item.problem
    }
    found = {}
    for label, speed in speeds.items():
        others = [value for other, value in speeds.items() if other != label]
        if len(others) >= OTHERS and speed < SLOW_SHARE * (usual := median(others)):
            found[label] = usual
    return found


def _checksum(block: bytes) -> bytes:
    return hashlib.sha256(block).digest()


def _note(transfer: Transfer, others: float | None) -> str:
    """What explains the number of an account."""
    notes = []
    if others is not None:
        notes.append(
            "much slower than the others, which usually reached "
            + format_value(others, "Mbps")
        )
    if transfer.slowed:
        notes.append("Telegram asked for a short pause")
    return "; ".join(notes)


class _Phase:
    """Let some transfers begin together and end together.

    The late ones begin a little later. All end after the same time, or as soon as
    they moved the most that is allowed for all of them.
    """

    def __init__(self, accounts: int, seconds: float, most: int) -> None:
        self.most = most
        self._missing, self._seconds, self._left = accounts, seconds, most
        self._begun = asyncio.Event()
        self._full = asyncio.Event()
        self.started: float | None = None
        self.ended: float | None = None

    @property
    def begun_at(self) -> float:
        assert self.started is not None
        return self.started

    def ready(self) -> None:
        """One account is ready, or it failed."""
        self._missing -= 1
        if self._missing <= 0:
            self._begun.set()

    async def begin(self, transfer: Transfer) -> None:
        self.ready()
        with suppress(TimeoutError):
            async with asyncio.timeout(START_SECONDS):
                await self._begun.wait()
        self._begun.set()
        transfer.started = time.perf_counter()
        if self.started is None:
            self.started = transfer.started

    def moved(self, transfer: Transfer, size: int) -> None:
        now = time.perf_counter()
        transfer.steps.append((now, transfer.done + size))
        self._left -= size
        if self._left <= 0:
            self.stop()

    def stop(self) -> None:
        self.ended = self.ended or time.perf_counter()
        self._full.set()

    async def over(self) -> None:
        try:
            async with asyncio.timeout(LATEST_START_SECONDS):
                await self._begun.wait()
            async with asyncio.timeout(self._seconds):
                await self._full.wait()
        except TimeoutError:
            self.ended = self.ended or time.perf_counter()


def write_source(path: Path, size: int) -> list[bytes]:
    """Write random bytes, and return the checksum of each MiB."""
    checksums = []
    with path.open("xb") as target:
        for _ in range(0, size, MIB):
            block = secrets.token_bytes(MIB)
            target.write(block)
            checksums.append(hashlib.sha256(block).digest())
    return checksums


class TelegramCheck:
    def __init__(
        self,
        pool: Any,
        channel: int,
        record: CleanupRecord,
        folder: Path,
        *,
        sizes: Sizes,
        free_memory: Callable[[], int | None] = lambda: None,
        limits: dict[str, float | None] | None = None,
        split_mib: int = STANDARD_SPLIT_MIB,
        tell: Callable[[str], None] = lambda _step: None,
    ) -> None:
        self.pool, self.channel, self.record = pool, channel, record
        self.source = folder / "telegram.bin"
        self._sizes = sizes
        self._free_memory, self._split_mib = free_memory, split_mib
        self._limits = limits or {}
        # Gets a sentence about what runs now.
        self._tell = tell
        # All accounts, and those that can work now.
        self._all: list[Account] = []
        self._accounts: list[Account] = []
        self._named: dict[str, Account] = {}
        # Why an account was not measured.
        self._missing: dict[str, str] = {}
        # How many parts of a large file are sent at the same time.
        self._senders = 1
        self._waiting: dict[str, int] = {}
        self._channel_waits = False
        self._short_of_memory = False
        self._checksums: list[bytes] = []
        self._message: Transfer | None = None
        self._message_problem = ""
        self._tries = 2
        # Whether other transfers took a part of the line in any measurement.
        self.disturbed = False
        self.sent_bytes = self.received_bytes = 0

    # ------------------------------------------------------------ accounts

    async def find_accounts(self) -> None:
        """Healthy accounts that Telegram has not told to wait."""
        kinds = {"bot": "bot", "user": "Premium"}
        for number, row in enumerate(await self.pool.status(), 1):
            # Names can identify the owner, so the report only has numbers.
            account = Account(row.name, f"Account {number} ({kinds[row.kind]})")
            self._all.append(account)
            self._named[account.name] = account
            if not row.healthy:
                self._missing[account.label] = "not connected"
            elif (waits := await self._wait_left(account)) > SHORT_WAIT:
                self._missing[account.label] = self._must_wait(account, waits)
            else:
                self._accounts.append(account)
        # The same decision as for an upload, with the same numbers.
        places = await self.pool.media_capacity(allow_users=True)
        part = planned_part_size(
            LARGE_FILE_BYTES,
            limit=STANDARD_SPLIT_MIB * MIB,
            configured_mib=self._split_mib,
            accounts=places,
        )
        self._senders = max(1, min(places, math.ceil(LARGE_FILE_BYTES / part)))

    async def _wait_left(self, account: Account | None) -> int:
        """Seconds that Telegram still asks this account to wait; 0 when it is free."""
        if account is None:  # The pool only gives work to accounts that are free.
            return 0
        left = await self.pool.account_retry_at(account.name) - time.time()
        return max(1, round(left)) if left > 0 else 0

    # ----------------------------------------------------------- transfers

    async def _run(
        self,
        transfers: list[Transfer],
        move: Callable[[Transfer, _Phase], Awaitable[None]],
        phase: _Phase,
    ) -> bool:
        """Run the transfers; true when others used the line at the same time."""

        async def asked_to_wait(transfer: Transfer) -> int:
            """An upload waits by itself when Telegram asks for it; notice that."""
            while (waits := await self._wait_left(transfer.account)) <= SHORT_WAIT:
                transfer.slowed |= waits > 0
                await asyncio.sleep(WAIT_LOOK_SECONDS)
            return waits

        async def one(transfer: Transfer) -> None:
            media_priority.set("preload")
            waits = await self._wait_left(transfer.account)
            if waits > SHORT_WAIT:
                assert transfer.account is not None
                transfer.problem = self._must_wait(transfer.account, waits)
                phase.ready()
                return
            work = asyncio.ensure_future(move(transfer, phase))
            asked = asyncio.create_task(asked_to_wait(transfer))
            over = asyncio.create_task(phase.over())
            try:
                await asyncio.wait({work, asked, over}, return_when="FIRST_COMPLETED")
                if work.done():
                    await work
                elif asked.done():
                    assert transfer.account is not None
                    transfer.problem = self._must_wait(transfer.account, asked.result())
                elif transfer.started is None:
                    transfer.problem = "no free place or no answer in time"
                elif not transfer.done:
                    transfer.problem = "nothing arrived in time"
            except Exception as error:
                transfer.problem = self._explain(error, transfer.account)
            finally:
                transfer.ended = phase.ended or time.perf_counter()
                for task in (work, asked, over):
                    task.cancel()
                await asyncio.gather(work, asked, over, return_exceptions=True)
                if transfer.started is None:
                    phase.ready()  # The others need not wait for it.

        async def watch() -> None:
            looks = seen = 0
            while True:
                await asyncio.sleep(WAIT_LOOK_SECONDS)
                if not await self._memory_left():
                    self._short_of_memory = True
                    phase.stop()
                looks += 1
                seen += self.pool.other_transfers(REQUEST) > 0
                # One small preview in between takes nothing away.
                share[0] = seen / looks

        share = [0.0]
        watching = asyncio.create_task(watch())
        try:
            async with asyncio.TaskGroup() as group:
                for transfer in transfers:
                    group.create_task(one(transfer))
        finally:
            watching.cancel()
            phase.ended = phase.ended or time.perf_counter()
        return share[0] >= OTHERS_SHARE

    async def _memory_left(self) -> bool:
        """Keep memory free for everything else that the server does."""
        for last_look in (False, True):
            free = await asyncio.to_thread(self._free_memory)
            if free is None or free >= LITTLE_MEMORY:
                return True
            if not last_look:
                await asyncio.to_thread(heap.trim)
        return free >= LEAST_MEMORY

    def _must_wait(self, account: Account, seconds: int) -> str:
        self._waiting[account.label] = max(1, seconds)
        return f"Telegram asked for a wait of {seconds} s"

    def _explain(self, error: Exception, account: Account | None) -> str:
        found = self.pool.classify_error(error)
        if account and found is not None and found.kind == "flood_wait":
            if getattr(error, "tgdrive_channel_flood", False):
                self._channel_waits = True
            return self._must_wait(account, found.seconds)
        logger.warning("Speed check transfer failed: %s", type(error).__name__)
        return "the transfer failed"

    async def _send(self, transfer: Transfer, phase: _Phase) -> None:
        """Send one long part, the test file again and again, but make no message."""

        def confirmed(done: int, _total: int) -> None:
            phase.moved(transfer, done - transfer.done)

        async with self.pool.lease(
            client_name=transfer.account.name if transfer.account else None,
            allow_users=True,
            prefer_premium=True,
            media=True,
            request_id=REQUEST,
            priority="preload",
        ) as client:
            transfer.account = self._named.get(client.name)
            await phase.begin(transfer)
            await client.send_unpublished(
                self.source,
                size=min(phase.most, LARGEST_PART),
                nonce=transfer.nonce,
                progress=confirmed,
            )

    async def _publish(self, transfer: Transfer, phase: _Phase) -> None:
        """Send the start of the test file as the message that is read back."""
        random_id = secrets.randbits(63)
        assert transfer.account is not None
        name = transfer.account.name

        async def before_dispatch() -> None:
            # From here on Telegram can publish the message.
            await asyncio.to_thread(self.record.sending, name, random_id)

        async with self.pool.lease(
            client_name=name,
            allow_users=True,
            media=True,
            request_id=REQUEST,
            priority="preload",
        ) as client:
            await phase.begin(transfer)
            message = await client.send_staged(
                self.channel,
                self.source,
                size=transfer.size,
                nonce=transfer.nonce,
                file_name=FILE_NAME,
                random_id=random_id,
                caption=CAPTION,
                before_dispatch=before_dispatch,
                generate_thumbnail=False,
            )
            self.sent_bytes += transfer.size
            await asyncio.to_thread(self.record.sent, random_id, message.id)
            transfer.message_id = message.id
            document = getattr(getattr(message, "native", message), "document", None)
            transfer.document_id = getattr(document, "id", None)

    async def _receive(self, transfer: Transfer, phase: _Phase) -> None:
        """Let one account read the test message again and again."""
        sent = self._message
        assert sent is not None and transfer.account is not None

        def right(index: int, block: bytes) -> bool:
            plain = encryption.crypt(sent.nonce, index * MIB, block)
            return hashlib.sha256(plain).digest() == self._checksums[index]

        async with self.pool.lease(
            client_name=transfer.account.name,
            allow_users=True,
            download=True,
            respect_cooldown=True,
            request_id=REQUEST,
            priority="preload",
        ) as client:
            asked = time.perf_counter()
            message = await client.get_messages(
                self.channel, message_ids=sent.message_id
            )
            found = time.perf_counter()
            if message is None or getattr(message, "empty", False):
                raise FileNotFoundError("The test message is missing")
            await phase.begin(transfer)
            started = time.perf_counter()
            count = sent.size // MIB
            while True:
                blocks = client.stream_media(
                    message,
                    limit=count,
                    offset=0,
                    use_cache=False,
                    repeat=math.ceil(phase.most / sent.size),
                    progress=lambda size: phase.moved(transfer, size),
                )
                index = 0
                try:
                    async with aclosing(blocks):
                        async for block in blocks:
                            if transfer.first_block is None:
                                now = time.perf_counter()
                                transfer.first_block = now - started + found - asked
                            if not await asyncio.to_thread(right, index, block):
                                transfer.damaged = True
                                transfer.problem = "Telegram returned different bytes"
                                return
                            index = (index + 1) % count
                    if index or not transfer.done:
                        raise EOFError("The test message ended early")
                    return
                except Exception as error:
                    pause = self.pool.classify_error(error)
                    if (
                        pause is None
                        or pause.kind != "flood_wait"
                        or pause.seconds > SHORT_WAIT
                    ):
                        raise
                    transfer.slowed = True
                    await asyncio.sleep(pause.seconds + 0.25)

    async def _receive_file(self, transfer: Transfer, phase: _Phase) -> None:
        """Read the test message like a download of one long file, but keep nothing.

        ``intake`` is the way of a download without its cache, at the lowest priority.
        """
        from tgdrive.media.media_reader import stream_pooled_media

        sent = self._message
        assert sent is not None
        part = {
            "message_id": sent.message_id,
            "document_id": sent.document_id,
            "size": sent.size,
        }
        stored = stored_document(self.pool, self.channel, part)
        if stored is None:
            raise LookupError("The test message has no document")
        count = sent.size // MIB
        await phase.begin(transfer)
        blocks = stream_pooled_media(
            self.pool,
            None,
            stored,
            channel=self.channel,
            limit=count,
            offset=0,
            request_id=REQUEST,
            transfer="intake",
            nonce=sent.nonce,
            repeat=math.ceil(phase.most / sent.size),
            # One slow account can hold back the next block for seconds. The ones
            # after it still arrive, and then all of them are delivered at once.
            progress=lambda size: phase.moved(transfer, size),
        )
        number = 0
        async with aclosing(blocks):
            async for block in blocks:
                if transfer.first_block is None:
                    transfer.first_block = time.perf_counter() - phase.begun_at
                checksum = await owned_cpu(len(block), _checksum, block)
                if checksum != self._checksums[number % count]:
                    transfer.damaged = True
                    transfer.problem = "Telegram returned different bytes"
                    return
                number += 1

    # --------------------------------------------------------------- parts

    async def measure(self) -> list[Report]:
        """Both directions of every account, and one large file."""
        await self.find_accounts()
        if not self._accounts:
            return [
                unmeasured("telegram_upload", self._nobody_ready(), problem=True),
                unmeasured("telegram_download", self._nobody_ready()),
            ]
        self._checksums = await asyncio.to_thread(
            write_source, self.source, SOURCE_BYTES
        )
        until = time.monotonic() + self._sizes.longest(len(self._all))
        sent, received = await self._turns(until)
        if len(self._accounts) == 1:  # It sends and reads every file alone.
            sent_file, received_file = sent, received
        else:
            # Afterwards, because these accounts then need a rest. A download also
            # knows by now which accounts are slow, as in a drive that is in use.
            self._tell("Sending like one large file")
            sent_file = await self._file([None] * self._senders, self._send)
            received_file = []
            if self._message is not None:
                self._tell("Reading like one large file")
                received_file = await self._file([None], self._receive_file)
        first = next((item.first_block for item in received_file), None)
        reports = [
            self._report("telegram_upload", sent, self._large_file(sent_file)),
            self._report(
                "telegram_download",
                received,
                self._large_file(received_file, download=True),
            ),
        ]
        if first is not None:
            reports.append(
                measured(
                    "telegram_first_block",
                    first * 1000,
                    "The wait before a file that is not cached can start.",
                )
            )
        return reports

    async def _turns(self, until: float) -> tuple[list[Transfer], list[Transfer]]:
        """Each account alone: it sends for a while, and then it reads."""
        sent: list[Transfer] = []
        received: list[Transfer] = []
        to_read: list[Account] = []
        for number, account in enumerate(self._accounts, 1):
            if time.monotonic() > until:
                break
            self._tell(f"Testing account {number} of {len(self._accounts)}")
            sent.append(await self._turn(account, self._send))
            to_read.append(account)
            if self._message is None:
                await self._make_message(sent)
            # Without a message yet, this account reads after a later one sent it.
            while self._message is not None and to_read:
                received.append(await self._turn(to_read.pop(0), self._receive))
        return sent, received

    async def _turn(
        self, account: Account, move: Callable[[Transfer, _Phase], Awaitable[None]]
    ) -> Transfer:
        [found] = await self._measure(
            [account], move, self._sizes.turn_seconds, self._sizes.turn_bytes
        )
        return found

    async def _file(
        self,
        accounts: Sequence[Account | None],
        move: Callable[[Transfer, _Phase], Awaitable[None]],
    ) -> list[Transfer]:
        return await self._measure(
            accounts, move, self._sizes.file_seconds, self._sizes.file_bytes
        )

    def _large_file(
        self, transfers: Sequence[Transfer], *, download: bool = False
    ) -> LargeFile | None:
        """The speed that a file of 1 GB gets, from the first seconds of one."""
        began = [item.started for item in transfers if item.started is not None]
        ended = [item.ended for item in transfers if item.ended is not None]
        moved = sum(item.done for item in transfers)
        if not began or not ended or not moved:
            return None
        if any(item.damaged for item in transfers):
            return None
        # Telegram's pauses count, because a real file cannot leave them out.
        begin, end = min(began), max(ended)
        lost = 0.0
        if download:
            # A block at a very slow account holds back all others until it arrives.
            # The download then uses that account less, so this happens about once.
            moments = [begin, *(when for item in transfers for when, _ in item.steps)]
            gaps = (after - before for before, after in pairwise([*moments, end]))
            lost = sum(gap for gap in gaps if gap >= STANDSTILL_SECONDS)
        mbps = moved * 8 / 1e6 / max(0.001, end - begin - lost)
        size = LARGE_FILE_BYTES * 8 / 1e6
        # A download reads with every account that is free.
        used = {item.account for item in transfers if item.done}
        count = len(self._accounts) if None in used else len(used)
        return LargeFile(size / (lost + size / mbps), count)

    async def _measure(
        self,
        accounts: Sequence[Account | None],
        move: Callable[[Transfer, _Phase], Awaitable[None]],
        seconds: float,
        most: int,
    ) -> list[Transfer]:
        transfers = [Transfer(account) for account in accounts]
        # A short wait left over from the last measurement would delay the start.
        concerned = self._accounts if None in accounts else accounts
        waits = [await self._wait_left(item) for item in concerned]
        await asyncio.sleep(max((s for s in waits if s <= SHORT_WAIT), default=0))
        self.disturbed |= await self._run(
            transfers, move, _Phase(len(transfers), seconds, most)
        )
        moved = sum(item.done for item in transfers)
        if move == self._send:
            self.sent_bytes += moved
        else:
            self.received_bytes += moved
        return transfers

    async def _make_message(self, measured: Iterable[Transfer]) -> None:
        """Let the fastest account send the message; another one if it cannot."""
        speeds = {
            item.account: item.mbps
            for item in measured
            if item.account is not None and item.mbps is not None and not item.problem
        }
        for account in sorted(speeds, key=speeds.__getitem__, reverse=True):
            # If an answer was lost, one message is enough. A channel that must wait
            # accepts none, whoever sends it.
            if not self._tries or self.record.messages or self._channel_waits:
                return
            self._tries -= 1
            self._tell("Sending the file that is read back")
            size = int(speeds[account] * 1e6 / 8 * MESSAGE_SECONDS) // MIB * MIB
            transfer = Transfer(account, max(MIB, min(size, SOURCE_BYTES)))
            phase = _Phase(1, MESSAGE_LIMIT_SECONDS, SOURCE_BYTES)
            await self._run([transfer], self._publish, phase)
            if transfer.message_id is not None:
                self._message = transfer
                return
            self._message_problem = transfer.problem

    def _nobody_ready(self) -> str:
        if self._waiting:
            return (
                "Telegram asked every connected account to wait, up to "
                f"{max(self._waiting.values())} seconds."
            )
        return "No Telegram account is connected."

    def _report(
        self, part: str, transfers: list[Transfer], file: LargeFile | None
    ) -> Report:
        """The average of the accounts that worked, and the speed of each."""
        worked = [item for item in transfers if not item.problem]
        speeds = [speed for item in worked if (speed := item.mbps) is not None]
        if part == "telegram_download" and self._message is None:
            reason = self._message_problem
            return unmeasured(
                part,
                "No test file reached Telegram, so none could be read back"
                + (f": {reason}." if reason else "."),
            )
        late = {item.label for item in self._accounts}
        late -= {item.account.label for item in transfers if item.account}
        problems = self._missing | dict.fromkeys(late, "no time was left")
        for item in transfers:
            if item.account is not None and (item.problem or item.mbps is None):
                problems[item.account.label] = item.problem or "nothing arrived"
        if not speeds:
            reason = "; ".join(sorted(set(problems.values()))) or "no bytes arrived"
            return unmeasured(
                part, f"No test file came through: {reason}.", problem=True
            )
        value = mean(speeds)
        total = len(self._all)
        slow = {} if self.disturbed else slow_accounts(transfers)
        sentences = []
        if total > 1:
            sentences.append(
                f"The average of {len(speeds)} accounts, each tested alone."
                if len(speeds) == total
                else f"The average of {len(speeds)} of {total} accounts, each tested "
                f"alone. {total - len(speeds)} could not be tested; the list says why."
            )
        if self.disturbed:
            sentences.append(
                "Other transfers of this drive ran at the same time, so these speeds "
                "are lower than usual."
            )
        if slow:
            sentences.append(
                (
                    f"{next(iter(slow))} was"
                    if len(slow) == 1
                    else f"{len(slow)} accounts were"
                )
                + " much slower than the others. Repeat the check to see whether that "
                "stays so."
            )
        if self._short_of_memory:
            sentences.append(
                "A measurement ended early, because the server had little free memory."
            )
        rows = {item.account: item for item in transfers if item.account is not None}
        missing = [item for item in self._all if item.label in problems]
        tested = [item for item in self._all if item in rows and item not in missing]
        # With many accounts, the ones that need a look must not be far down.
        tested.sort(key=lambda item: rows[item].mbps or 0)
        report = measured(
            part,
            value,
            " ".join(sentences),
            advice=self._advice(part, value),
            verdict="problem" if any(item.damaged for item in transfers) else None,
            accounts=[
                {
                    "label": item.label,
                    "value": None,
                    "result": "No result",
                    "problem": problems[item.label],
                    "note": "",
                }
                for item in missing
            ]
            + [
                {
                    "label": item.label,
                    "value": rounded(speed),
                    "result": format_value(speed, "Mbps"),
                    "problem": "",
                    "note": _note(rows[item], slow.get(item.label)),
                }
                for item in tested
                if (speed := rows[item].mbps) is not None
            ],
            accounts_connected=total,
            failed=len(problems),
            waits=dict(self._waiting),
        )
        if file is not None:
            report["file"] = {
                "value": rounded(file.mbps),
                "accounts": file.accounts,
                "connected": total,
            }
        return report

    def _advice(self, part: str, value: float) -> str | None:
        limit = self._limits.get(part)
        if limit is not None and value >= 0.8 * limit:
            return (
                f"Your own speed limit of {format_value(limit, 'Mbps')} sets this "
                "speed. Change it in Settings, Transfer limits."
            )
        if self._waiting:
            return "Wait until Telegram accepts requests again, then repeat the check."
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

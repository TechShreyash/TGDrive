"""One best-effort progress message and one summary per chat for Bot Imports.

Imports never wait for this module. It reads the durable import records, so a
rate-limited, failed or lost chat message cannot change an import's result.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from telethon import Button
from telethon.errors import (
    ButtonUrlInvalidError,
    FloodPremiumWaitError,
    FloodWaitError,
    MessageIdInvalidError,
    MessageNotModifiedError,
    RandomIdDuplicateError,
)

from tgdrive.core.workers import write_thread
from tgdrive.settings.bot_settings import BotSettings
from tgdrive.transfers.lifecycle import bot_cleanup_pending_for
from tgdrive.transfers.tasks import (
    BOT_RESTART_GUIDANCE,
    TransferRecord,
    TransferStatus,
)

if TYPE_CHECKING:
    from tgdrive.telegram.clients import Client
    from tgdrive.transfers.tasks import TransferRegistry

logger = logging.getLogger(__name__)

TICK_SECONDS = 1.0
SETTLE_SECONDS = 2.0  # A burst of forwarded files arrives within this gap.
MAX_SETTLE_SECONDS = 10.0
# Long batches need fewer edits: (after this many seconds, one edit per seconds).
EDIT_SECONDS = ((600.0, 30.0), (60.0, 10.0), (0.0, 5.0))
MAX_SLOWDOWN = 16  # Each rate limit doubles the time between edits, up to this.
RATE_WINDOW_SECONDS = 30.0
RATE_MIN_SECONDS = 8.0
SEND_TIMEOUT_SECONDS = 60.0
STOP_SECONDS = 5
RETRY_SECONDS = 30.0
MAX_FAILURES = 5
CONFIRM_SECONDS = 60.0
# Telegram allows 4,096 UTF-16 units after parsing; markup only shortens that.
MESSAGE_UNITS = 3800

_WAITS = (
    (
        frozenset({"retry_wait", "waiting_for_telegram"}),
        "Waiting for Telegram. It continues automatically.",
    ),
    (
        frozenset({"waiting_for_staging"}),
        "Waiting for temporary storage on the server.",
    ),
)
_SLOT = "Waiting for an upload slot."
_WAITING_PHASES = frozenset().union(*(phases for phases, _ in _WAITS))
_RESEND = "Send these files again. TGDrive restarted before they were saved."
_RESEND_ONE = "Send this file again. TGDrive restarted before it was saved."
_REVIEW = "Open Transfers in TGDrive and choose Review temporary copy."

# Callback data for the buttons below; the router acts on it.
CANCEL, CANCEL_ALL, KEEP, RETRY = (
    b"cancel",
    b"cancel-all",
    b"keep-importing",
    b"retry-failed",
)


def size_label(value: float) -> str:
    """Match the website's 1024-based byte labels."""
    exponent = 0
    while value >= 1024 and exponent < 4:
        value /= 1024
        exponent += 1
    unit = ("B", "KB", "MB", "GB", "TB")[exponent]
    return f"{value:.0f} {unit}" if exponent == 0 else f"{value:.1f} {unit}"


def _files(count: int) -> str:
    return f"{count} file" if count == 1 else f"{count} files"


def _time_left(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute left"
    if minutes < 60:
        return f"about {minutes} min left"
    hours, minutes = divmod(minutes, 60)
    return f"about {hours} h {minutes} min left" if minutes else f"about {hours} h left"


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass(slots=True)
class _Member:
    """The latest view of one import, kept after its record is archived."""

    state: str = "active"
    name: str = "File"
    size: int = 0
    fraction: float = 0.0
    phase: str = "queued"
    folder: str = ""
    path: str = ""
    encrypted: bool = True
    reason: str = ""
    resend: bool = False
    archived: bool = False
    # What this view was read from, so unchanged imports cost almost nothing.
    source: tuple[Any, ...] = ()


@dataclass(slots=True)
class _Chat:
    id: int
    started_at: float
    opened: float
    first_newer: float | None = None
    last_newer: float = 0.0
    message_id: int | None = None
    # Replaced progress messages which Telegram has not yet removed.
    stale: list[int] = field(default_factory=list)
    # How many messages Telegram accepted, and whether one more may be there. Its
    # ID is lost when TGDrive stops or the connection drops during the reply.
    sent: int = 0
    sending: bool = False
    earlier: Counter[str] = field(default_factory=Counter)
    members: dict[str, _Member] = field(default_factory=dict)
    samples: deque[tuple[float, float]] = field(default_factory=deque)
    received: float = 0.0
    shown: str | None = None
    confirm_until: float = 0.0
    urgent: bool = False  # A tapped button should not wait for the next edit.
    edited_at: float = 0.0
    retry_at: float = 0.0
    slowdown: int = 1
    failures: int = 0
    saved: dict[str, Any] | None = None
    save_at: float = 0.0
    task: asyncio.Task[None] | None = None

    def counts(self) -> Counter[str]:
        return self.earlier + Counter(row.state for row in self.members.values())

    @property
    def finished(self) -> bool:
        return all(row.state != "active" for row in self.members.values())

    def document(self) -> dict[str, Any]:
        archived = self.earlier + Counter(
            row.state for row in self.members.values() if row.archived
        )
        return {
            "started_at": self.started_at,
            "message_id": self.message_id,
            "stale": list(self.stale),
            "earlier": dict(archived),
            "sent": self.sent,
            "sending": self.sending,
        }


class ImportChats:
    """Own every progress and summary message for this Main Bot's imports."""

    def __init__(
        self,
        *,
        client: Client,
        registry: Callable[[], TransferRegistry],
        folder_settings: BotSettings,
    ) -> None:
        self.client = client
        self._registry = registry
        self.folder_settings = folder_settings
        self.clock = time.monotonic
        self._chats: dict[int, _Chat] = {}
        self._changed = asyncio.Event()
        self._worker: asyncio.Task[None] | None = None
        self._loaded = False
        self._refused_site: str | None = None

    # Lifecycle

    def start(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="bot-chat")

    async def stop(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
            self._worker = None
        tasks = [chat.task for chat in self._chats.values()]
        running = [task for task in tasks if task is not None and not task.done()]
        if running:
            # A message Telegram accepted must be saved, or no restart can remove it.
            _, running = await asyncio.wait(running, timeout=STOP_SECONDS)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    async def settle(self) -> None:
        """Send the last summaries before this bot disconnects, if Telegram lets it."""
        if self._worker is None or self._worker.done():
            return
        self.wake()
        for chat in self._chats.values():
            chat.last_newer = self.clock() - SETTLE_SECONDS
        with suppress(TimeoutError):
            async with asyncio.timeout(STOP_SECONDS):
                while any(chat.finished for chat in self._chats.values()):
                    if getattr(self.client, "is_connected", None) is False:
                        return
                    self._changed.set()
                    await asyncio.sleep(TICK_SECONDS / 10)

    def wake(self) -> None:
        """Note new, retried or finished imports without waiting for Telegram."""
        try:
            self._observe()
        except Exception:
            logger.exception("Could not read bot import progress")
        self._changed.set()

    def touch(self, chat_id: object) -> None:
        """Something newer than the progress message appeared in this chat."""
        chat = self._chats.get(chat_id) if type(chat_id) is int else None
        if chat is not None:
            now = self.clock()
            chat.last_newer = now
            if chat.first_newer is None:
                chat.first_newer = now
            self._changed.set()

    # Controls

    def is_progress(self, chat_id: int, message_id: int) -> bool:
        chat = self._chats.get(chat_id)
        return chat is not None and message_id in {chat.message_id, *chat.stale}

    def unfinished(self, chat_id: int) -> list[TransferRecord]:
        """Imports from this chat which can still be cancelled."""
        return [
            row
            for row in self._records()
            if row.context["bot_source"]["chat_id"] == chat_id
            and not row.terminal
            and row.status is not TransferStatus.CANCELLING
            and not row.context.get("metadata_committed")
        ]

    def retryable(self, chat_id: int) -> list[TransferRecord]:
        return [
            row
            for row in self._records()
            if row.context["bot_source"]["chat_id"] == chat_id
            and row.committed.status is TransferStatus.ERROR
            and row.committed.retryable
            and not row.history_hidden
        ]

    def confirming(self, chat_id: int) -> bool:
        chat = self._chats.get(chat_id)
        return chat is not None and self.clock() < chat.confirm_until

    def ask(self, chat_id: int, *, confirm: bool) -> None:
        """Show or withdraw the question before several imports are cancelled."""
        chat = self._chats.get(chat_id)
        if chat is not None:
            chat.confirm_until = self.clock() + CONFIRM_SECONDS if confirm else 0.0
            chat.urgent = True
            self._changed.set()

    async def _run(self) -> None:
        while True:
            self._changed.clear()
            try:
                if not self._loaded:
                    await self._restore()
                self._observe()
                for chat in list(self._chats.values()):
                    if chat.task is None or chat.task.done():
                        chat.task = asyncio.create_task(
                            self._update(chat), name="bot-chat-update"
                        )
            except Exception:
                logger.warning("Bot chat progress is unavailable", exc_info=True)
                await asyncio.sleep(RETRY_SECONDS)
            busy = bool(self._chats) or not self._loaded
            with suppress(TimeoutError):
                async with asyncio.timeout(TICK_SECONDS if busy else None):
                    await self._changed.wait()
            if busy:
                # Bursts of wake-ups still produce at most one pass per tick.
                await asyncio.sleep(TICK_SECONDS / 10)

    # Import state

    def _records(self) -> list[TransferRecord]:
        account = self.client.name
        return [
            row
            for row in self._registry().list()
            if isinstance(source := row.context.get("bot_source"), dict)
            and source.get("account") == account
            and type(source.get("chat_id")) is int
        ]

    def _observe(self) -> None:
        if self._registry()._shutting_down:
            return
        now = self.clock()
        seen: set[str] = set()
        for row in self._records():
            seen.add(row.id)
            chat_id = row.context["bot_source"]["chat_id"]
            chat = self._chats.get(chat_id)
            if not row.committed.terminal and chat is None:
                chat = self._chats[chat_id] = _Chat(
                    id=chat_id,
                    started_at=time.time(),
                    opened=now,
                    first_newer=now,
                    last_newer=now,
                )
            if chat is None:
                continue
            if (
                row.id not in chat.members
                and row.committed.terminal
                and (
                    chat.saved is None
                    or (row.committed.finished_at or 0) < chat.started_at
                )
            ):
                continue  # An earlier summary already covered this import.
            self._read(chat, row)
        for chat in self._chats.values():
            for identity, member in list(chat.members.items()):
                if identity in seen:
                    continue
                if member.state == "active":
                    del chat.members[identity]
                else:
                    member.archived = True
            if self._waiting(chat) not in {None, _SLOT}:
                chat.samples.clear()  # A long pause would distort the next rate.
            if chat.samples and chat.samples[-1][0] >= now:
                chat.samples.pop()
            chat.samples.append((now, chat.received))
            while chat.samples[0][0] < now - RATE_WINDOW_SECONDS:
                chat.samples.popleft()

    @staticmethod
    def _read(chat: _Chat, row: TransferRecord) -> None:
        context = row.context
        member = chat.members.get(row.id)
        copying = row.task is not None and not row.task.done()
        source = (
            row._changed_at,
            row.status,
            row.phase,
            row.current,
            row.total,
            copying,
        )
        if member is not None and member.source == source:
            return
        committed = row.committed
        # New and retried imports set a baseline which is not recent throughput.
        baseline = member is None or (
            member.state != "active" and not committed.terminal
        )
        if member is None:
            member = chat.members[row.id] = _Member()
        member.source = source
        member.name = str(context.get("name") or "File")
        member.folder = str(context.get("bot_folder_label") or "")
        member.path = str(context.get("destination") or "/")
        member.encrypted = context.get("bot_encrypt") is not False
        member.phase = row.phase
        if copying and not member.encrypted and row.phase == "queued":
            member.phase = "copying"  # Unencrypted imports have no byte progress.
        member.size = row.total
        fraction = 0.0
        if committed.terminal:
            member.state = {
                TransferStatus.COMPLETED: "saved",
                TransferStatus.CANCELLED: "cancelled",
            }.get(committed.status, "failed")
            if member.state == "saved":
                fraction = 1.0
            review = row.bot_intake_copy_uncertain and bot_cleanup_pending_for(
                row.lifecycle
            )
            member.resend = (
                committed.requires_new_upload
                and committed.bot_restart_guidance == BOT_RESTART_GUIDANCE
                and not review
            )
            member.reason = str(committed.error or "The import stopped.")
            if review:
                member.reason += " " + _REVIEW
        else:
            member.state = "active"
            if member.encrypted and row.total:
                # Receiving and uploading move the same bytes, one after the other.
                uploading = (
                    context.get("kind") == "upload" and row.phase != "downloading"
                )
                fraction = (uploading + min(1.0, row.current / row.total)) / 2
        if baseline:
            member.fraction = fraction
        elif fraction > member.fraction:
            chat.received += (fraction - member.fraction) * member.size
            member.fraction = fraction

    @staticmethod
    def _waiting(chat: _Chat) -> str | None:
        phases = {row.phase for row in chat.members.values() if row.state == "active"}
        if not phases or phases - _WAITING_PHASES - {"queued"}:
            return None
        for waiting, reason in _WAITS:
            if phases & waiting:
                return reason
        return _SLOT

    # Text

    @staticmethod
    def _folder(rows: list[_Member]) -> str:
        labels = {row.folder for row in rows if row.folder}
        if len(labels) != 1:
            return "Several folders" if labels else ""
        label = labels.pop()
        label = label if len(label) <= 160 else "…" + label[-159:]
        return f"<code>{escape(label)}</code>"

    @staticmethod
    def _tally(counts: Counter[str]) -> str:
        return " · ".join(
            f"{counts[state]} {state}"
            for state in ("saved", "failed", "cancelled")
            if counts[state] or state == "saved"
        )

    def _progress_text(self, chat: _Chat, confirming: bool = False) -> str:
        rows = list(chat.members.values())
        counts = chat.counts()
        # Failed and cancelled files leave the total; nothing more will be saved.
        kept = [row for row in rows if row.state in {"active", "saved"}]
        total = sum(row.size for row in kept)
        done = sum(row.size * row.fraction for row in kept)
        title = f"<b>Importing {_files(counts.total())}</b>"
        lines = []
        if total:
            title += f" · {int(done * 100 // total)}%"
            whole, part = size_label(total), size_label(done)
            if part.split()[1] == whole.split()[1]:
                part = part.split()[0]
            lines.append(f"{part} of {whole}")
        waiting = self._waiting(chat)
        left = None if waiting else self._remaining(chat, total - done)
        if left is not None and lines:
            lines[0] += " · " + left
        if waiting:
            lines.append(waiting)
        lines.append(self._tally(counts))
        active = [row for row in rows if row.state == "active"] or rows
        modes = {row.encrypted for row in active}
        encryption = "Mixed" if len(modes) > 1 else "On" if modes == {True} else "Off"
        folder = self._folder(active)
        lines.append(
            (f"Folder · {folder}\n" if folder else "") + f"Encryption · {encryption}"
        )
        if confirming:
            lines.append(
                f"\n<b>Cancel {_files(counts['active'])}?</b> "
                "Files already saved stay in your drive."
            )
        return "\n".join([title, *lines])

    @staticmethod
    def _remaining(chat: _Chat, amount: float) -> str | None:
        if len(chat.samples) < 2:
            return None
        (began, first), (ended, last) = chat.samples[0], chat.samples[-1]
        if ended - began < RATE_MIN_SECONDS or last <= first:
            return None
        return _time_left(amount * (ended - began) / (last - first))

    def _summary_text(self, chat: _Chat) -> str:
        counts = chat.counts()
        rows = list(chat.members.values())
        failed = [row for row in rows if row.state == "failed"]
        folder = self._folder([row for row in rows if row.state == "saved"] or rows)
        if counts.total() == 1 and rows:
            row = rows[0]
            title = {
                "saved": "Saved ✓",
                "failed": "Import failed",
                "cancelled": "Import cancelled",
            }[row.state]
            text = f"<b>{title}</b>\n<code>{escape(_short(row.name, 200))}</code>\n"
            text += " · ".join(
                part
                for part in (size_label(row.size) if row.size else "", folder)
                if part
            )
            if row.state == "failed":
                text += "\n\n" + escape(_RESEND_ONE if row.resend else row.reason)
            return text
        title = (
            "Import finished"
            if counts["saved"]
            else "Import failed"
            if counts["failed"]
            else "Import cancelled"
        )
        text = f"<b>{title}</b>\n{self._tally(counts)}"
        if folder and counts["saved"]:
            text += f"\nFolder · {folder}"
        groups: dict[str, list[_Member]] = {}
        for row in sorted(failed, key=lambda item: not item.resend):
            reason = _RESEND if row.resend else row.reason
            groups.setdefault(reason, []).append(row)
        listed = 0
        rest = "\n\nOpen Transfers in TGDrive to see {} more."
        for reason, members in groups.items():
            heading = f"\n\n<b>{escape(_short(reason, 300))}</b>"
            for row in members:
                line = f"{heading}\n• <code>{escape(_short(row.name, 100))}</code>"
                if _units(text + line + rest) > MESSAGE_UNITS:
                    return text + rest.format(counts["failed"] - listed)
                text += line
                heading = ""
                listed += 1
        if listed < counts["failed"]:
            text += rest.format(counts["failed"] - listed)
        return text

    def _site(self) -> str | None:
        """The website address for buttons, unless Telegram refuses it."""
        site = self.folder_settings.site_url
        return None if site == self._refused_site else site

    def _summary_buttons(self, chat: _Chat) -> list[list[Any]] | None:
        site = self._site()
        rows = []
        if any(row.id in chat.members for row in self.retryable(chat.id)):
            rows.append([Button.inline("Retry failed", RETRY)])
        if site is None:
            return rows or None
        saved = {row.path for row in chat.members.values() if row.state == "saved"}
        folder = saved.pop().rstrip("/").rsplit("/", 1)[-1] if len(saved) == 1 else ""
        query = "?" + urlencode({"path": "/" + folder}) if folder else ""
        buttons = [Button.url("Open in TGDrive", f"{site}/{query}")]
        if chat.counts()["failed"]:
            buttons.append(Button.url("Open Transfers", site + "/?view=activity"))
        return [buttons, *rows]

    def _progress_buttons(self, chat: _Chat, confirming: bool) -> list[list[Any]]:
        if confirming:
            return [
                [
                    Button.inline(
                        f"Cancel {_files(chat.counts()['active'])}", CANCEL_ALL
                    ),
                    Button.inline("Keep importing", KEEP),
                ]
            ]
        buttons: list[Any] = [Button.inline("Cancel remaining", CANCEL)]
        if site := self._site():
            buttons.insert(0, Button.url("Open Transfers", site + "/?view=activity"))
        return [buttons]

    # Telegram

    async def _update(self, chat: _Chat) -> None:
        """Bring one chat up to date; a slow or limited chat delays no other."""
        now = self.clock()
        if (
            now < chat.retry_at
            or self._registry()._shutting_down
            or getattr(self.client, "is_connected", None) is False
        ):
            return
        try:
            if chat.sending and chat.finished:
                # Learn the ID of a message whose reply was lost, to remove it.
                await self._send_progress(chat, self._progress_text(chat), False)
            await self._save(chat)
            await self._remove_stale(chat)
            quiet = now - chat.last_newer >= SETTLE_SECONDS
            if chat.finished:
                if quiet:
                    await self._finish(chat)
            else:
                await self._show_progress(chat, now, quiet)
            chat.failures = 0
        except ButtonUrlInvalidError:
            # Telegram refuses private addresses, such as http://localhost.
            self._refused_site = self.folder_settings.site_url
            chat.shown = None
            chat.urgent = True
            self._changed.set()
        except (FloodWaitError, FloodPremiumWaitError) as error:
            chat.retry_at = self.clock() + max(1, error.seconds) + 0.25
            chat.slowdown = min(chat.slowdown * 2, MAX_SLOWDOWN)
            logger.info("Bot chat updates paused for %s seconds", error.seconds)
        except Exception as error:
            chat.failures += 1
            chat.retry_at = self.clock() + RETRY_SECONDS * chat.failures
            logger.warning(
                "Could not update a bot chat (%s); imports are unaffected",
                type(error).__name__,
            )
            if chat.failures >= MAX_FAILURES and chat.finished:
                # The sender may have blocked the bot. Transfers keeps the result.
                await self._forget(chat)

    async def _show_progress(self, chat: _Chat, now: float, quiet: bool) -> None:
        if chat.message_id is None or chat.first_newer is not None:
            if not quiet and (
                chat.first_newer is None or now - chat.first_newer < MAX_SETTLE_SECONDS
            ):
                return
            chat.urgent, confirming = False, self.confirming(chat.id)
            newer = chat.last_newer
            await self._send_progress(
                chat, self._progress_text(chat, confirming), confirming
            )
            if chat.last_newer == newer:
                chat.first_newer = None
            await self._save(chat)
            await self._remove_stale(chat)
            return
        interval = chat.slowdown * next(
            seconds for after, seconds in EDIT_SECONDS if now - chat.opened >= after
        )
        if now - chat.edited_at < interval and not chat.urgent:
            return
        chat.urgent, confirming = False, self.confirming(chat.id)
        text = self._progress_text(chat, confirming)
        if text == chat.shown:
            return
        try:
            await self._call(
                self.client.edit_chat(
                    chat.id,
                    chat.message_id,
                    text,
                    buttons=self._progress_buttons(chat, confirming),
                )
            )
        except MessageNotModifiedError:
            pass
        except MessageIdInvalidError:
            chat.message_id = None  # The sender deleted it; show a new one.
        chat.shown, chat.edited_at = text, self.clock()

    async def _send_progress(self, chat: _Chat, text: str, confirming: bool) -> None:
        """Send one progress message; a second try cannot leave two in the chat."""
        repeated, chat.sending = chat.sending, True
        await self._save(chat)
        try:
            sent = await self._call(
                self.client.send_chat(
                    chat.id,
                    text,
                    buttons=self._progress_buttons(chat, confirming),
                    silent=True,
                    random_id=self._random_id(chat, f"progress:{chat.sent}"),
                )
            )
        except RandomIdDuplicateError:
            # It arrived, but Telegram no longer names it. Use a new identity.
            chat.sent, chat.sending = chat.sent + 1, False
            raise
        if chat.message_id is not None:
            chat.stale.append(chat.message_id)
        chat.message_id, chat.edited_at = sent, self.clock()
        # A repeated request returns the first message, with its older text.
        chat.shown = None if repeated else text
        chat.sent, chat.sending = chat.sent + 1, False

    def _random_id(self, chat: _Chat, purpose: str) -> int:
        """Telegram stores one message per ID, however often it is requested."""
        name = f"{self._identity(chat)}:{chat.started_at}:{purpose}"
        digest = hashlib.blake2b(name.encode(), digest_size=8).digest()
        return int.from_bytes(digest, "big", signed=True)

    async def _finish(self, chat: _Chat) -> None:
        reported, finished_at = set(chat.members), time.time()
        if chat.counts().total():
            text = self._summary_text(chat)
            with suppress(RandomIdDuplicateError):  # The sender has it already.
                await self._call(
                    self.client.send_chat(
                        chat.id,
                        text,
                        buttons=self._summary_buttons(chat),
                        silent=False,
                        random_id=self._random_id(chat, "summary:" + text),
                    )
                )
        # Imports accepted or retried while that was sending form a new batch.
        members = {
            identity: row
            for identity, row in chat.members.items()
            if identity not in reported or row.state == "active"
        }
        if chat.message_id is not None:
            chat.stale.append(chat.message_id)
        chat.message_id = chat.shown = None
        chat.confirm_until = 0.0
        chat.members, chat.earlier = members, Counter()
        chat.sent, chat.slowdown = 0, 1
        chat.samples.clear()
        chat.started_at, chat.opened = finished_at, self.clock()
        await self._save(chat)
        await self._remove_stale(chat)
        if not chat.members:
            await self._forget(chat)

    async def _remove_stale(self, chat: _Chat) -> None:
        while chat.stale:
            identity = chat.stale[0]
            try:
                await self._call(self.client.delete_messages(chat.id, identity))
            except FloodWaitError, FloodPremiumWaitError, OSError:
                raise  # Includes timeouts and lost connections: try again later.
            except Exception:
                # Telegram can refuse to delete old messages, but not to edit them.
                with suppress(Exception):
                    await self._call(
                        self.client.edit_chat(
                            chat.id, identity, "Progress moved to a newer message."
                        )
                    )
            chat.stale.pop(0)
            await self._save(chat)

    @staticmethod
    async def _call(request: Awaitable[Any]) -> Any:
        async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
            return await request

    # Saved chat state, so a restart can replace an old progress message

    @property
    def _backend(self) -> Any:
        return self.folder_settings.runtime.mongo

    def _identity(self, chat: _Chat) -> str:
        return f"{self.client.name}:{chat.id}"

    async def _restore(self) -> None:
        def read() -> list[dict[str, Any]]:
            rows = self._backend.db.bot_chats.find({"account": self.client.name})
            return list(rows)

        rows = await asyncio.to_thread(read)
        now = self.clock()
        for row in rows:
            state = row["document"]
            # Files sent while this was loading may already have opened the chat.
            chat = self._chats.setdefault(
                row["chat_id"],
                _Chat(
                    id=row["chat_id"],
                    started_at=state["started_at"],
                    opened=now,
                    last_newer=now - SETTLE_SECONDS,
                ),
            )
            chat.started_at = min(chat.started_at, state["started_at"])
            chat.message_id = state["message_id"]
            chat.stale = list(state["stale"])
            chat.earlier = Counter(state["earlier"])
            chat.sent = state["sent"]
            chat.sending = state["sending"]
            chat.saved = state
        self._add_interrupted(now)
        self._loaded = True

    def _add_interrupted(self, now: float) -> None:
        """Report imports that this start ended before their chat was saved.

        It is not saved yet when TGDrive stops right after a file arrives, or when
        the imports began in a version without progress messages.
        """
        ended = self._registry().bot_imports_ended
        for row in self._records():
            if row.id not in ended or not row.terminal or row.history_hidden:
                continue
            chat_id = row.context["bot_source"]["chat_id"]
            finished_at = row.finished_at or time.time()
            chat = self._chats.get(chat_id)
            if chat is None:
                chat = self._chats[chat_id] = _Chat(
                    id=chat_id,
                    started_at=finished_at,
                    opened=now,
                    last_newer=now - SETTLE_SECONDS,
                )
            chat.started_at = min(chat.started_at, finished_at)
            if chat.saved is None:
                chat.saved = {}

    async def _save(self, chat: _Chat) -> None:
        document = chat.document()
        if document == chat.saved or self.clock() < chat.save_at:
            return
        backend, identity = self._backend, self._identity(chat)
        try:
            await write_thread(
                backend.write,
                backend.db.bot_chats,
                "replace_one",
                {"_id": identity},
                {
                    "_id": identity,
                    "account": self.client.name,
                    "chat_id": chat.id,
                    "document": document,
                },
                upsert=True,
            )
        except Exception:
            # The chat stays correct while running; only a restart would miss this.
            logger.warning("Could not save bot chat progress", exc_info=True)
            chat.save_at = self.clock() + RETRY_SECONDS
            return
        chat.saved = document

    async def _forget(self, chat: _Chat) -> None:
        backend, identity = self._backend, self._identity(chat)
        if self._chats.get(chat.id) is chat:
            del self._chats[chat.id]
        try:
            await write_thread(
                backend.write, backend.db.bot_chats, "delete_one", {"_id": identity}
            )
        except Exception:
            logger.warning("Could not clear bot chat progress", exc_info=True)
        # A new batch may have opened while the old state was being cleared.
        reopened = self._chats.get(chat.id)
        if reopened is not None:
            reopened.saved = None

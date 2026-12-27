"""Forward-to-save Telegram interface with a website-managed upload folder."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from telethon.errors import ChatForwardsRestrictedError, FloodWaitError, TimedOutError

from tgdrive.core.config import Settings
from tgdrive.core.security import safe_name
from tgdrive.media.port import MEDIA_BLOCK_BYTES as BLOCK
from tgdrive.media.port import extract_media
from tgdrive.recovery.backup import BackupError
from tgdrive.settings.bot_settings import BotSettings
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.bot_chat import ImportChats
from tgdrive.telegram.bot_commands import COMMANDS, BotCommandRouter
from tgdrive.telegram.bot_intake import BotIntake, for_each_import
from tgdrive.telegram.clients import Client, _block_identity
from tgdrive.telegram.connection_errors import (
    TelegramConnectionError,
    connection_problem,
)
from tgdrive.telegram.main_bot import PERMISSIONS_HELP
from tgdrive.telegram.shared_intake import (
    COPY_UNCERTAIN,
    IntakeUnavailable,
    SharedIntakeError,
    cleanup_shared,
    download_shared,
    intake_plan,
    stage_media,
)
from tgdrive.transfers.lifecycle import bot_cleanup_pending_for
from tgdrive.transfers.manager import TransferCancelled, TransferError
from tgdrive.transfers.staging import StorageUnavailable, reserve_staging
from tgdrive.transfers.tasks import TransferCapacityError, TransferStatus

if TYPE_CHECKING:
    from tgdrive.telegram.client_pool import PoolHealth

Message = Any

logger = logging.getLogger(__name__)
_TELEGRAM_TIMEOUTS = (TimeoutError, TimedOutError)
_TELEGRAM_TIMEOUT_MESSAGE = "Telegram timed out. Try again."
# Below this size, reading a pooled copy costs more requests than it saves.
SHARED_COPY_MIN_BYTES = 20 * 1024 * 1024
_REPLY_SECONDS = 20
_RETIRE_SECONDS = 30
_REFUSAL_SECONDS = 5  # A burst of forwarded files arrives well within this.
_SENDER_REMOVED = (
    "This sender is no longer an Allowed User. "
    "The owner can add them in Settings → Bot imports. Then send the file again."
)


class _ImportFailed(Exception):
    pass


# These say what happened and what to do; other errors stay in the log.
_EXPLAINED = (
    _ImportFailed,
    SettingsProblem,
    TransferError,
    TransferCapacityError,
    StorageUnavailable,
)


class _TelegramTimeout(_ImportFailed):
    pass


class _SendAgain(_ImportFailed):
    """The original can no longer be read, so retrying cannot work."""


class BotMode:
    def __init__(
        self,
        *,
        client: Client,
        settings: Settings,
        store: MongoStore,
        before_write: Callable[[], Awaitable[None] | None] | None = None,
        before_delete: Callable[[], Awaitable[None]] | None = None,
        folder_settings: BotSettings | None = None,
        transfers: Any = None,
    ) -> None:
        self.client = client
        self.transfers = transfers
        self.settings = settings
        self.store = store
        self.before_write = before_write
        self.before_delete = before_delete
        self._active_handlers = 0
        self.intake = (
            BotIntake(transfers, self._process_queued, self._cleanup_intake)
            if transfers
            else None
        )
        if transfers is not None:
            transfers._bot_intake = self.intake
        if folder_settings is None:
            from tgdrive.storage.mongo import for_settings

            folder_settings = BotSettings(
                settings, SimpleNamespace(store=store, mongo=for_settings(settings))
            )
        self.folder_settings = folder_settings
        self.chats = (
            ImportChats(
                client=client,
                registry=lambda: self.transfers.registry,
                folder_settings=folder_settings,
            )
            if self.intake is not None
            else None
        )
        if self.intake is not None and self.chats is not None:
            self.intake.listener = self.chats.wake
        self._registered = False
        self._started = False
        self._accepting = asyncio.Lock()
        self._retired = False
        self.access_problem: TelegramConnectionError | None = None
        self.commands = BotCommandRouter(
            folder_settings=self.folder_settings,
            get_transfers=lambda: self.transfers,
            operation_id=self._operation_id,
            chats=self.chats,
        )
        self._menu_task: asyncio.Task[None] | None = None
        # Files refused for one reason since the sender was last told, by sender.
        self._refusals: dict[tuple[int, str], int] = {}
        self._refusal_tasks: set[asyncio.Task[None]] = set()
        self._answered_strangers = self.commands._answered_strangers
        if self.intake is not None and transfers is not None:
            self.intake.refused = self._refused
            transfers.registry.bot_access.refusal = self._retry_refusal
            transfers.registry.refresh_bot_retries()
        self.folder_settings.changed = self._settings_changed

    async def start(self) -> None:
        if self._started:
            return
        # Messages are checked against this list, so read it before listening.
        await self.folder_settings.load()
        if not self._registered:
            # Telegram sends missed messages at once. The client holds them.
            self.client.register_bot(self)
            self._registered = True
        await self.client.start()
        try:
            await self.verify_access()
        except BaseException:
            await self.client.stop()
            raise
        self._started = True
        if self.intake is not None:
            self.intake.start()
        if self.chats is not None:
            self.chats.start()
        # Only now can a bot without permissions no longer accept files.
        self.client.accept_messages()
        self._menu_task = asyncio.create_task(
            self._publish_commands(), name="bot-command-menu"
        )
        logger.info("Telegram bot mode started")

    @property
    def started(self) -> bool:
        return self._started

    async def verify_access(self) -> None:
        """Require the storage channel permissions every Storage Bot needs."""
        try:
            async with asyncio.timeout(30):
                problem = await self.client.storage_channel_problem(
                    self.settings.storage_channel, require_pin=False
                )
        except ValueError:
            # Telethon cannot find a channel this bot does not belong to.
            problem = ("TELEGRAM_CHANNEL_ACCESS", PERMISSIONS_HELP)
        except Exception as error:
            failure = connection_problem(error, "bot")
            if failure is None or failure.code != "TELEGRAM_CHANNEL_ACCESS":
                raise
            problem = (failure.code, PERMISSIONS_HELP)
        self.access_problem = (
            TelegramConnectionError(problem[1], problem[0]) if problem else None
        )
        if self.access_problem is not None:
            raise self.access_problem

    async def renew_token(self, token: str) -> None:
        """Keep serving the same bot, and its pending imports, with a new token."""
        try:
            await self.client.renew_token(token)
        except BaseException:
            self._started = False  # A later start connects it again.
            raise
        if self._started:
            self.client.accept_messages()

    async def _publish_commands(self) -> None:
        try:
            async with asyncio.timeout(_REPLY_SECONDS):
                await self.client.set_commands(COMMANDS)
        except Exception as error:
            logger.warning(
                "Could not update the bot command menu (%s)", type(error).__name__
            )

    async def stop(self) -> None:
        background = [*self._refusal_tasks]
        if self._menu_task is not None:
            background.append(self._menu_task)
            self._menu_task = None
        for task in background:
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        self._refusals.clear()
        if self.chats is not None:
            await self.chats.stop()
        if self.intake is not None:
            await self.intake.stop()
        if self._started or getattr(self.client, "is_connected", False):
            await self.client.stop()
        self._started = False
        logger.info("Telegram bot mode stopped")

    def close(self) -> None:
        """Folder preferences have no open local handles."""

    def allows(self, user_id: int | None) -> bool:
        return self.folder_settings.allows(user_id)

    def _refused(self, record) -> bool:
        """Whether this queued import's sender lost access before it started."""
        source = record.context.get("bot_source")
        return (
            record.context.get("kind") == "receiving"
            and isinstance(source, dict)
            and not self.allows(source.get("sender_id"))
        )

    def _retry_refusal(self, record) -> str | None:
        source = record.context.get("bot_source")
        if not isinstance(source, dict):
            return None
        if (
            source.get("account") != self.client.name
            # Received already; uploading needs no particular bot.
            and record.context.get("kind") != "upload"
        ):
            return "This file was sent to a different bot. Send it to the new one."
        return None if self.allows(source.get("sender_id")) else _SENDER_REMOVED

    def _settings_changed(self) -> None:
        # Someone removed again should be told their ID, not ignored.
        self._answered_strangers.clear()
        if self.intake is not None:
            self.transfers.registry.refresh_bot_retries()
            self.intake.wake()

    @staticmethod
    def _menu() -> list[list[Any]]:
        return BotCommandRouter.menu()

    async def _command(self, handler, client: Client, message: Message) -> None:
        try:
            await handler(client, message)
        finally:
            self._touch(message)

    def _touch(self, message: Message) -> None:
        if self.chats is not None:
            native = getattr(message, "native", None)
            self.chats.touch(getattr(native, "chat_id", None))

    async def _help(self, client: Client, message: Message) -> None:
        await self._command(self.commands.help, client, message)

    async def _set_folder(self, client: Client, message: Message) -> None:
        await self._command(self.commands.set_folder, client, message)

    async def _cancel(self, client: Client, message: Message) -> None:
        await self._command(self.commands.cancel, client, message)

    async def _folder_query(self, client: Client, message: Message) -> None:
        await self._command(self.commands.folder_query, client, message)

    async def _current_folder(self, client: Client, message: Message) -> None:
        await self._command(self.commands.current_folder, client, message)

    async def _button(self, _client: Client, event: Any) -> None:
        async def answer(text: str) -> None:
            try:
                async with asyncio.timeout(_REPLY_SECONDS):
                    await event.answer(text)
            except Exception as error:
                logger.info("Could not answer a bot button (%s)", type(error).__name__)

        if event.chat_id != event.sender_id or not self.allows(event.sender_id):
            await answer("Only Allowed Users can use these buttons.")
            return
        await self.commands.button(event.chat_id, event.message_id, event.data, answer)

    async def _unauthorized(self, _client: Client, message: Message) -> None:
        await self.commands.unauthorized(_client, message)

    async def _reply(self, message: Message, text: str) -> None:
        """Answer one message; Telegram's chat limits never reach an import."""
        try:
            async with asyncio.timeout(_REPLY_SECONDS):
                await message.reply_text(
                    text, reply_markup=self._menu(), parse_mode="html"
                )
        except Exception as error:
            logger.warning("Could not send a bot reply (%s)", type(error).__name__)

    async def retire(self) -> None:
        """Take no more files and settle everything only this bot can settle."""
        async with self._accepting:  # A file being queued right now is included.
            self._retired = True
        if self.intake is None or self.chats is None:
            return
        self.intake.closing = True
        # A cancelled import whose copy was already sent still needs one more turn.
        self.intake.start()
        # Waiting imports only change their record, so they need no time limit.
        await for_each_import(
            [row for row in self.intake.pending() if not self._running(row)],
            self.transfers.cancel_job,
        )
        with suppress(TimeoutError):
            async with asyncio.timeout(_RETIRE_SECONDS):
                await self._cancel_pending()
        await self.intake.stop()
        for record in self.intake.pending():
            if record.task is None or record.task.done():
                await self.transfers.registry.update(
                    record.id,
                    status=TransferStatus.ERROR,
                    error="Cancelling could not be confirmed. "
                    "Check your drive before sending the file again.",
                )
        await asyncio.gather(
            self.chats.settle(),
            *(
                self._release_copy(record)
                for record in self.transfers.registry.list()
                if bot_cleanup_pending_for(record.committed.lifecycle)
                and record.context["bot_intake"].get("account") == self.client.name
            ),
        )

    async def _cancel_pending(self) -> None:
        assert self.intake is not None
        while rows := self.intake.pending():
            await for_each_import(
                [
                    row
                    for row in rows
                    if not row.cancel_event.is_set()
                    or not (self._running(row) or row.context.get("send_started"))
                ],
                # One that is already saved refuses this and only finishes.
                self.transfers.cancel_job,
            )
            await asyncio.sleep(0.1)

    @staticmethod
    def _running(record) -> bool:
        return record.task is not None and not record.task.done()

    async def _release_copy(self, record) -> None:
        """Remove one Temporary Copy, or leave it for the owner to review."""
        plan = record.context["bot_intake"]
        if (
            getattr(self.client, "is_connected", None) is not False
            and await self._cleanup_intake(record)
        ) or record.bot_intake_copy_uncertain:
            return
        plan["cleaned" if plan.get("deleted") else "review_required"] = True
        await self.transfers.registry.persist(record)

    @property
    def active_imports(self):
        pending = len(self.intake.pending()) if self.intake is not None else 0
        return max(self._active_handlers, pending)

    async def _file(self, _client: Client, message: Message) -> None:
        self._touch(message)
        try:
            await self._queue_file(_client, message)
        except Exception as error:
            if isinstance(error, _EXPLAINED):
                logger.warning("Bot intake refused a file (%s)", type(error).__name__)
                detail = str(error)
            else:
                logger.exception("Bot intake could not be queued")
                detail = "Open TGDrive and check the destination and connections."
            await self._refuse(message, detail)
        finally:
            self._touch(message)

    async def _refuse(self, message: Message, detail: str) -> None:
        """Explain a refused file once, however many were forwarded with it."""
        key = message.from_user.id, detail
        if key in self._refusals:
            self._refusals[key] += 1
            return
        self._refusals[key] = 0
        task = asyncio.create_task(self._report_refusals(message, key))
        self._refusal_tasks.add(task)
        task.add_done_callback(self._refusal_tasks.discard)
        await self._reply(message, f"<b>Import not queued</b>\n{escape(detail)}")

    async def _report_refusals(self, message: Message, key: tuple[int, str]) -> None:
        reported = -1
        while reported != self._refusals[key]:
            reported = self._refusals[key]
            await asyncio.sleep(_REFUSAL_SECONDS)
        if count := self._refusals.pop(key):
            files = "1 more file was" if count == 1 else f"{count} more files were"
            await self._reply(
                message,
                f"<b>{files} not queued</b>\n{escape(key[1])}",
            )
            self._touch(message)

    async def _queue_file(self, _client: Client, message: Message) -> None:
        if self.intake is None:
            await self._reply(
                message, "<b>Upload paused</b>\nOpen TGDrive before resending."
            )
            return
        if not self.allows(message.from_user.id):
            await self._unauthorized(_client, message)
            return
        if self.access_problem is not None:
            # A Refresh found missing permissions; they may be fixed by now.
            try:
                await self.verify_access()
            except TelegramConnectionError:
                raise _ImportFailed(
                    "The bot is missing storage channel permissions. "
                    "Open Connections in TGDrive to see how to fix it."
                ) from None
        if self.before_write is not None:
            result = self.before_write()
            if inspect.isawaitable(result):
                await result
        media = self._media(message)
        if media is None:
            raise _ImportFailed("The message contains no file.")
        native = getattr(message, "native", message)
        payload = getattr(native, "document", None) or getattr(native, "photo", None)
        document_id = getattr(payload, "id", None)
        chat_id = getattr(native, "chat_id", None)
        if (
            type(chat_id) is not int
            or chat_id != message.from_user.id
            or type(message.id) is not int
            or message.id <= 0
            or type(document_id) is not int
            or document_id <= 0
        ):
            raise _ImportFailed("Telegram did not confirm a private file identity.")
        choices = await self.folder_settings.current()
        encrypted = choices.encrypt
        size = getattr(media, "file_size", 0) or 0
        if (
            type(size) is not int
            or size < 0
            or (encrypted and (size == 0 or size > self.settings.upload_limit))
        ):
            raise _ImportFailed(
                "The file size is unavailable or exceeds the upload limit."
            )
        path, label = await self.folder_settings.destination()
        binding = await asyncio.to_thread(self.store.upload_destination, path)
        operation = self._operation_id(message)
        target = (
            self.settings.resolved_cache_dir / "bot-imports" / (operation + ".part")
        )
        context: dict[str, Any] = dict(
            kind="receiving",
            source_kind="telegram",
            destination=binding["path"],
            destination_id=binding["id"],
            name=self._media_name(media, message),
            local_path=str(target),
            staging_size=0,
            staging_written=0,
            bot_encrypt=encrypted,
            bot_avoid_copy=encrypted and choices.avoid_temporary_copies,
            bot_operation_id=operation,
            bot_folder_label=label,
            bot_source=dict(
                chat_id=chat_id,
                message_id=message.id,
                document_id=document_id,
                sender_id=message.from_user.id,
                account=self.client.name,
            ),
        )
        async with self._accepting:
            if self._retired:
                raise _ImportFailed(
                    "This bot is being turned off or replaced in TGDrive."
                )
            record = await self.intake.submit(operation[:32], size, context)
        if record.terminal:
            # After a restart Telegram can deliver a message a second time. The
            # chat's summary already covers its result, so do not repeat it.
            logger.info("Bot message was already handled id=%s", record.id)

    async def _background_pause(self, record):
        if record.cancel_event.is_set():
            raise TransferCancelled("Transfer cancelled")
        try:
            await asyncio.wait_for(record.cancel_event.wait(), 0.25)
        except TimeoutError:
            return
        raise TransferCancelled("Transfer cancelled")

    async def _yield_to_previews(self, record):
        pool = getattr(self.transfers, "pool", None)
        background = getattr(pool, "background", None)
        if getattr(background, "pending_previews", 0) or getattr(
            pool, "preview_waiting", False
        ):
            # Private receipt uses the main bot. Give waiting previews a turn,
            # without freezing this independent source for the whole playback.
            await self._background_pause(record)

    async def _defer_bot(self, record, seconds):
        if record.context.get("kind") == "receiving":
            record.context.update(staging_size=0, staging_written=0)
        record.context["bot_retry_at"] = time.time() + max(1, seconds) + 0.25
        await self.transfers.registry.update(
            record.id,
            status=TransferStatus.QUEUED,
            phase="waiting_for_telegram",
            error="Telegram requested a pause.",
        )

    async def _cleanup_intake(self, record):
        return await cleanup_shared(self, record)

    async def _fail_timed_out_import(self, record):
        await self.transfers.registry.update(
            record.id,
            status=TransferStatus.ERROR,
            phase="bot_intake_timeout",
            error=_TELEGRAM_TIMEOUT_MESSAGE,
        )

    async def _process_queued(self, record):
        try:
            await self._run_queued(record)
        except Exception as error:
            sent = record.context.get("send_started")
            # A cancelled download can also end with a network or file error.
            if isinstance(error, TransferCancelled) or (
                record.cancel_event.is_set() and not sent and not record.terminal
            ):
                await self._finish_cancelled(record, sent=bool(sent))
            elif isinstance(error, (_TelegramTimeout, *_TELEGRAM_TIMEOUTS)):
                await self._fail_timed_out_import(record)
            else:
                if isinstance(error, _SendAgain):
                    record.context["bot_resend"] = True
                raise

    async def _finish_cancelled(self, record, *, sent: bool) -> None:
        if sent:
            await self.transfers.registry.update(
                record.id,
                status=TransferStatus.ERROR,
                error="The Telegram copy outcome requires review before retrying.",
            )
            return
        await asyncio.to_thread(
            Path(record.context["local_path"]).unlink, missing_ok=True
        )
        record.context.update(staging_size=0, staging_written=0)
        await self.transfers.registry.update(
            record.id,
            status=TransferStatus.CANCELLED,
            phase="cancelled",
            error="Transfer cancelled",
        )

    async def _run_queued(self, record):
        source = record.context["bot_source"]
        if not isinstance(source, dict) or any(
            type(source.get(key)) is not int or not 0 < source[key] < 2**63
            for key in ("chat_id", "message_id", "document_id", "sender_id")
        ):
            raise _ImportFailed("The queued Telegram source identity is invalid.")
        if source["chat_id"] != source["sender_id"]:
            raise _ImportFailed("The queued source is not a private sender chat.")
        # An earlier bot's received file can still be uploaded after a switch.
        bot_id = str(source.get("account")).removeprefix("bot-mode-")
        operation = hashlib.sha256(
            f"bot:{bot_id}:{source['chat_id']}:{source['message_id']}".encode()
        ).hexdigest()
        if (
            record.id != operation[:32]
            or record.context.get("bot_operation_id") != operation
            or type(record.context.get("bot_encrypt")) is not bool
        ):
            raise _ImportFailed("The queued Telegram request identity changed.")
        expected = (
            self.settings.resolved_cache_dir / "bot-imports" / (operation + ".part")
        )
        actual = Path(record.context["local_path"])
        valid_path = actual == expected and await asyncio.to_thread(
            lambda: (
                not actual.is_symlink()
                and expected.parent.resolve().is_relative_to(
                    self.settings.resolved_cache_dir.resolve()
                )
            )
        )
        if not valid_path:
            raise _ImportFailed(
                "The queued temporary-file path is invalid. Preserve it for review."
            )
        # Telegram can deliver a message again after a restart. An encrypted import
        # is catalogued under its transfer ID once its upload has started.
        encrypted = record.context["bot_encrypt"]
        if (not encrypted or record.context.get("kind") == "receiving") and (
            await asyncio.to_thread(
                self.store.has_file_operation, record.id if encrypted else operation
            )
        ):
            record.context["metadata_committed"] = True
            await self.transfers.registry.update(
                record.id,
                status=TransferStatus.COMPLETED,
                phase="completed",
                current=record.total,
            )
            return
        if record.context.get("kind") == "upload":
            await self.transfers._upload_path(
                record,
                actual,
                record.context["destination"],
                record.context["name"],
                record.context["size"],
            )
            return
        if source["account"] != self.client.name:
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            raise _ImportFailed(
                "The original bot account is required to read this file."
            )
        while True:
            if not self.allows(source["sender_id"]):
                raise _ImportFailed(_SENDER_REMOVED)
            if getattr(self.client, "is_connected", None) is not False:
                break
            issue = getattr(self.client, "connection_error", None)
            if getattr(issue, "code", None) in {
                "TELEGRAM_CREDENTIALS_REVOKED",
                "TELEGRAM_CONNECTION_UNAVAILABLE",
            }:
                raise _ImportFailed("Restore the original bot account before retrying.")
            if record.phase != "waiting_for_telegram":
                await self.transfers.registry.update(
                    record.id, phase="waiting_for_telegram"
                )
            await self._background_pause(record)
        try:
            async with asyncio.timeout(45):
                message = await self.client.get_messages(
                    source["chat_id"], message_ids=source["message_id"]
                )
        except FloodWaitError as error:
            await self._defer_bot(record, error.seconds)
            return
        except _TELEGRAM_TIMEOUTS:
            await self._fail_timed_out_import(record)
            return
        native = getattr(message, "native", message)
        media = getattr(native, "document", None) or getattr(native, "photo", None)
        if (
            message is None
            or getattr(message, "empty", False)
            or getattr(media, "id", None) != source["document_id"]
            or getattr(message, "id", None) != source["message_id"]
        ):
            raise _SendAgain(
                "The original file is missing or changed. Send the file again."
            )
        try:
            await self._execute_file(self.client, message, record)
        except BaseException:
            if record.status in {TransferStatus.COMPLETED, TransferStatus.CANCELLED}:
                return
            if (
                not record.context["bot_encrypt"]
                and record.context.get("send_started")
                and not self.transfers.registry._shutting_down
            ):
                committed = await asyncio.to_thread(
                    self.store.has_file_operation, record.context["bot_operation_id"]
                )
                if committed:
                    record.context["metadata_committed"] = True
                    await self.transfers.registry.update(
                        record.id,
                        status=TransferStatus.COMPLETED,
                        phase="completed",
                        current=record.total,
                    )
                else:
                    removed = record.context.get("bot_copy_deleted")
                    await self.transfers.registry.update(
                        record.id,
                        status=TransferStatus.CANCELLED
                        if removed and record.cancel_event.is_set()
                        else TransferStatus.ERROR,
                        error="The Telegram copy outcome requires review. "
                        "Check the drive before resending; the source is preserved.",
                    )
                return
            raise

    async def _execute_file(self, _client, message, record):
        self._active_handlers += 1
        try:
            await self._import_file(_client, message, record)
        finally:
            self._active_handlers -= 1

    async def _import_file(self, _client: Client, message: Message, record) -> None:
        assert self.transfers is not None
        operation_id = self._operation_id(message)
        copied: Message | None = None
        metadata_started = False
        try:
            if self.before_write is not None:
                check = self.before_write()
                if inspect.isawaitable(check):
                    await check
            encrypted = record.context["bot_encrypt"]
            path = await self.transfers._resolve_upload_destination(
                record, record.context["destination"]
            )
            if path is None:
                raise RuntimeError("The upload destination is unavailable")
            if encrypted:
                await self._encrypted_import(message, operation_id, record)
                return
            if record.context.get("bot_copy_deleted"):
                raise _ImportFailed(
                    "The earlier copy was removed. Send the file again."
                )
            copy_id = record.context.get("bot_copy_message_id")
            if copy_id:
                copied = await self.client.get_messages(
                    self.settings.storage_channel, message_ids=copy_id
                )
            else:
                if record.context.get("send_started"):
                    raise _ImportFailed(
                        "The earlier copy was not confirmed. "
                        "Check TGDrive before resending."
                    )
                if record.cancel_event.is_set():
                    raise TransferCancelled("Transfer cancelled")
                record.context["send_started"] = True
                await self.transfers.registry.persist(record)
                copied = await message.copy(
                    self.settings.storage_channel,
                    disable_notification=True,
                )
                if copied is not None:
                    record.context["bot_copy_message_id"] = copied.id
                    await self.transfers.registry.persist(record)
            if copied is None:
                raise RuntimeError("Telegram did not return the copied message")
            media = self._media(copied)
            if media is None:
                raise RuntimeError("copied message contains no media")
            filename = self._media_name(media, copied)
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            if self.before_write is not None:
                check = self.before_write()
                if inspect.isawaitable(check):
                    await check
            metadata_started = True
            item = await asyncio.to_thread(
                self.store.add_file,
                path,
                filename,
                copied.id,
                getattr(media, "file_size", 0) or 0,
                operation_id=operation_id,
                keep_both=True,
            )
        except Exception as error:
            if isinstance(error, FloodWaitError):
                if copied is None:
                    # A FloodWait is a provider rejection, not an ambiguous send.
                    record.context.pop("send_started", None)
                await self._defer_bot(record, error.seconds)
                return
            if isinstance(error, ChatForwardsRestrictedError) and copied is None:
                # Protected-chat rejection is definitive; nothing was copied.
                record.context.pop("send_started", None)
            rolled_back = copied is None and not record.context.get("send_started")
            # A failed acknowledgement can follow a successful catalog commit.
            if copied is not None and not metadata_started:
                try:
                    if self.before_delete is not None:
                        await self.before_delete()
                    if not await asyncio.to_thread(
                        self.store.has_file_operation, operation_id
                    ):
                        await self.client.delete_messages(
                            self.settings.storage_channel, copied.id
                        )
                        rolled_back = True
                        record.context["bot_copy_deleted"] = True
                        await self.transfers.registry.persist(record)
                except Exception:
                    logger.exception("Failed to roll back copied bot-mode media")
            if isinstance(error, TransferCancelled):
                raise
            logger.exception("Bot-mode upload failed")
            if rolled_back and isinstance(error, _TELEGRAM_TIMEOUTS):
                await self._fail_timed_out_import(record)
                raise _TelegramTimeout(_TELEGRAM_TIMEOUT_MESSAGE) from error
            protected = isinstance(error, ChatForwardsRestrictedError) and rolled_back
            raise (_SendAgain if protected else _ImportFailed)(
                self._failure_reason(record, error, rolled_back=rolled_back)
            ) from None
        record.context["name"] = item.get("name", record.context.get("name"))
        record.context["metadata_committed"] = True
        await self.transfers.registry.update(
            record.id,
            status=TransferStatus.COMPLETED,
            phase="completed",
            current=item.get("size", record.total),
            total=item.get("size", record.total),
        )

    @staticmethod
    def _failure_reason(record, error: Exception, *, rolled_back: bool) -> str:
        """Say what happened and what to do; the chat and Transfers both show it."""
        if record.bot_intake_copy_uncertain:
            return (
                str(error) if isinstance(error, SharedIntakeError) else COPY_UNCERTAIN
            )
        if not rolled_back:
            return (
                "The upload could not be confirmed. "
                "Check your drive in TGDrive before sending the file again."
            )
        if isinstance(error, SettingsProblem):
            return f"{error} Open TGDrive to resolve this, then try again."
        if isinstance(error, BackupError):
            return (
                "Drive protection needs attention. Open Storage and Backups in "
                "TGDrive, then try again."
            )
        if isinstance(
            error, (_ImportFailed, SharedIntakeError, TransferError, StorageUnavailable)
        ):
            return str(error)
        if isinstance(error, ChatForwardsRestrictedError):
            return (
                "This chat protects its files. Send the original file as a new "
                "attachment if you have it."
            )
        return (
            "The upload failed. Try again. "
            "If this repeats, check Connections in TGDrive."
        )

    def _operation_id(self, message: Message, message_id: int | None = None) -> str:
        source_chat = getattr(
            getattr(message, "native", None), "chat_id", message.from_user.id
        )
        token = self.settings.main_bot_token_value
        if token is None:
            raise RuntimeError("Bot mode is not configured")
        bot_id = token.split(":", 1)[0]
        incoming_id = message.id if message_id is None else message_id
        return hashlib.sha256(
            f"bot:{bot_id}:{source_chat}:{incoming_id}".encode()
        ).hexdigest()

    async def _encrypted_import(self, message, operation_id, record) -> None:
        """Download the forwarded file, then upload it encrypted like a web upload."""
        media = self._media(message)
        if media is None:
            raise RuntimeError("message contains no media")
        directory = self.settings.resolved_cache_dir / "bot-imports"
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        # The suffix stops Telethon from appending the media's own extension.
        staged = directory / f"{operation_id}.part"

        async def download(target, progress) -> None:
            async def received(current, total):
                if current > record.total:
                    raise _ImportFailed("Telegram returned more bytes than advertised.")
                await progress(current, total)

            pool = getattr(self.transfers, "pool", None)
            health: Callable[[], Awaitable[PoolHealth]] | None = getattr(
                pool, "health", None
            )
            previous = record.context.get("bot_intake") or {}
            if (
                self.intake is not None
                and record.total >= SHARED_COPY_MIN_BYTES
                and not record.context.get("bot_avoid_copy")
                and health is not None
                and callable(getattr(self.client, "copy_media", None))
                and (await health()).healthy_clients > 1
                and not record.bot_intake_copy_uncertain
                and not bot_cleanup_pending_for(record.committed.lifecycle)
                and not self.intake.cleanup_backlog()
            ):
                record.context["bot_intake"] = intake_plan(
                    operation_id,
                    self.settings.storage_channel,
                    self.client.name,
                    previous.get("attempt", -1) + 1 if previous.get("cleaned") else 0,
                    same_channel=True,
                )
                try:
                    await download_shared(self, record, message, target, received)
                    return
                except IntakeUnavailable:
                    # The original private message remains the source of truth.
                    # Keep any dispatch and confirmed ID in the journal.
                    await asyncio.to_thread(target.unlink, missing_ok=True)
                    if record.context.get("staging_written"):
                        await received(0, record.total)
            await self._yield_to_previews(record)

            async def private_progress(current, total):
                await received(current, total)
                await self._yield_to_previews(record)

            block = _block_identity(message, 0)
            if block is not None and block[0][2] == "document":
                size = record.total
                stream = self.client.stream_media(
                    message,
                    offset=0,
                    limit=(size + BLOCK - 1) // BLOCK,
                    use_cache=False,
                )
                await stage_media(stream, target, size, private_progress)
            else:
                await self.client.download_media(
                    message, file_name=str(target), progress=private_progress
                )
                if (await asyncio.to_thread(target.stat)).st_size != record.total:
                    raise _ImportFailed("Telegram returned a partial file.")

        await asyncio.to_thread(staged.unlink, missing_ok=True)
        record.context["staging_written"] = 0

        def publish(size: int) -> None:
            record.context["staging_size"] = size

        while True:
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            try:
                reserve_staging(
                    self.settings,
                    self.transfers,
                    record.total,
                    publish,
                    exclude=record.id,
                )
            except StorageUnavailable:
                if record.phase != "waiting_for_staging":
                    await self.transfers.registry.update(
                        record.id, phase="waiting_for_staging"
                    )
                try:
                    await asyncio.wait_for(record.cancel_event.wait(), 1)
                except TimeoutError:
                    continue
                raise TransferCancelled("Transfer cancelled") from None
            break
        await self.transfers.registry.persist(record)

        await self.transfers._receive_telegram_file(record, download)
        if record.status is not TransferStatus.COMPLETED:
            raise _ImportFailed(record.error or "The encrypted upload did not finish.")

    @staticmethod
    def _media(message: Message) -> Any | None:
        return extract_media(message)

    @staticmethod
    def _media_name(media: Any, message: Message) -> str:
        explicit = getattr(media, "file_name", None)
        if explicit:
            return safe_name(explicit)
        kind = getattr(getattr(message, "media", None), "value", "file")
        timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        extensions = {
            "photo": ".jpg",
            "voice": ".ogg",
            "video": ".mp4",
            "video_note": ".mp4",
            "animation": ".mp4",
            "sticker": ".webp",
        }
        return f"{kind}-{timestamp}-{message.id}{extensions.get(kind, '')}"

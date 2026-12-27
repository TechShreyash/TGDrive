"""Telegram bot chat command dispatch separated from durable import execution."""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from html import escape
from typing import TYPE_CHECKING, Any

from telethon import Button
from telethon.errors import ButtonUrlInvalidError

from tgdrive.recovery.backup import BackupError
from tgdrive.settings.bot_settings import BotSettings
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.telegram.bot_chat import CANCEL, CANCEL_ALL, KEEP, RETRY
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.tasks import TransferStatus

if TYPE_CHECKING:
    from tgdrive.telegram.bot_chat import ImportChats
    from tgdrive.transfers.tasks import TransferRecord

Message = Any
Answer = Callable[[str], Awaitable[None]]

logger = logging.getLogger(__name__)

# Shown by Telegram's own command menu.
COMMANDS = (
    ("current_folder", "Show where files are saved"),
    ("set_folder", "Change the folder on the website"),
    ("cancel", "Reply to a file or the progress message to cancel"),
    ("help", "Show how to use this bot"),
)


def _imports(count: int) -> str:
    return f"{count} import" if count == 1 else f"{count} imports"


class BotCommandRouter:
    """Handle Telegram bot slash commands, menu buttons, and unauthorized replies."""

    def __init__(
        self,
        *,
        folder_settings: BotSettings,
        get_transfers: Callable[[], Any],
        operation_id: Callable[[Message, int | None], str],
        chats: ImportChats | None = None,
    ) -> None:
        self.chats = chats
        self.folder_settings = folder_settings
        self._transfers = get_transfers
        self._operation_id = operation_id
        self._answered_strangers: deque[int] = deque(maxlen=1024)

    @property
    def transfers(self) -> Any:
        return self._transfers()

    @staticmethod
    def menu() -> list[list[Any]]:
        return [
            [
                Button.text("Current folder", resize=True, persistent=True),
                Button.text("Help", resize=True, persistent=True),
            ]
        ]

    async def help(self, _client: Any, message: Message) -> None:
        value = await self.folder_settings.snapshot()
        encryption = (
            "On · encrypted through this server"
            if value["encrypt"]
            else "Off · readable by channel members"
        )
        text = (
            "<b>TGDrive</b>\nSend or forward a file to save it.\n\n"
            f"<b>Folder</b> · <code>{escape(value['folder_label'])}</code>\n"
            f"<b>Encryption</b> · {encryption}"
        )
        words = message.text.split()
        command = words[0].split("@")[0].lower() if words else ""
        if command == "/start":
            text += "\n\nUse Help for commands."
        else:
            text += (
                "\n\n<b>Commands</b>\n"
                "/current_folder · show the destination\n"
                "/set_folder · change it on the website\n"
                "/cancel · reply to a file to cancel it, or to the progress message "
                "to cancel everything left"
                "\n\nRetry failed appears on the summary when a retry can work.\n"
                "Send photos as files to keep full quality."
            )
        await message.reply_text(text, reply_markup=self.menu(), parse_mode="html")

    async def set_folder(self, _client: Any, message: Message) -> None:
        value = await self.folder_settings.snapshot()
        text = (
            f"<b>Upload folder</b>\n<code>{escape(value['folder_label'])}</code>\n\n"
            "Change it in TGDrive under Settings → Bot imports.\n"
            "New files use the updated folder."
        )
        if value["settings_url"]:
            link = [[Button.url("Change folder", value["settings_url"])]]
            # Telegram refuses private addresses, such as http://localhost.
            with suppress(ButtonUrlInvalidError):
                await message.reply_text(text, reply_markup=link, parse_mode="html")
                return
        await message.reply_text(text, reply_markup=self.menu(), parse_mode="html")

    async def cancel(self, _client: Any, message: Message) -> None:
        reply_id = getattr(getattr(message, "native", None), "reply_to_msg_id", None)
        text = (
            "<b>Cancel a bot import</b>\n"
            "Reply with /cancel to a file to cancel it, or to the progress message "
            "to cancel everything left."
        )
        chat_id = getattr(getattr(message, "native", None), "chat_id", None)
        if (
            self.chats is not None
            and type(chat_id) is int
            and type(reply_id) is int
            and self.chats.is_progress(chat_id, reply_id)
        ):
            answers: list[str] = []

            async def answer(value: str) -> None:
                answers.append(value)

            asked = await self._cancel_remaining(self.chats, chat_id, answer)
            # The progress message moves below this command with the question.
            if not asked:
                await message.reply_text(answers[0], reply_markup=self.menu())
            return
        if self.transfers is not None and type(reply_id) is int and reply_id > 0:
            identity = self._operation_id(message, reply_id)[:32]
            try:
                record = self.transfers.registry.get(identity)
                if record.context.get("source_kind") != "telegram":
                    raise KeyError(identity)
                if record.status.value in {"completed", "cancelled"}:
                    text = "<b>Import finished</b>\nCheck Transfers in TGDrive."
                else:
                    await self.transfers.cancel_job(identity)
                    text = (
                        "<b>Cancellation requested</b>\n"
                        "Check Transfers in TGDrive for cleanup or copy review. "
                        "Saved files are kept."
                    )
            except KeyError:
                text = (
                    "<b>No matching bot import</b>\nCheck Transfers in TGDrive. "
                    "A dispatched copy may need review before retrying."
                )
            except BackupError, SettingsProblem, TransferError, ValueError:
                text = (
                    "<b>Cancellation unavailable</b>\n"
                    "Check Transfers in TGDrive for its current state."
                )
        await message.reply_text(
            text,
            reply_markup=self.menu(),
            parse_mode="html",
        )

    async def button(
        self, chat_id: int, message_id: int, data: bytes, answer: Answer
    ) -> None:
        """Act on this chat's own imports; repeated or old taps change nothing."""
        chats = self.chats
        if chats is None or self.transfers is None:
            await answer("Open TGDrive to manage this import.")
        elif data == RETRY:
            await self._retry_failed(chats, chat_id, answer)
        elif data not in {CANCEL, CANCEL_ALL, KEEP}:
            await answer("This button no longer works.")
        elif not chats.is_progress(chat_id, message_id):
            await answer(
                "This message is out of date. Use the newest progress message."
                if chats.unfinished(chat_id)
                else "Nothing is left to cancel."
            )
        elif data == KEEP:
            chats.ask(chat_id, confirm=False)
            await answer("Your imports continue.")
        else:
            await self._cancel_remaining(
                chats,
                chat_id,
                answer,
                confirmed=data == CANCEL_ALL and chats.confirming(chat_id),
            )

    async def _cancel_remaining(
        self,
        chats: ImportChats,
        chat_id: int,
        answer: Answer,
        *,
        confirmed: bool = False,
    ) -> bool:
        """Cancel this chat's imports, or return True after asking to confirm."""
        rows = chats.unfinished(chat_id)
        if not rows:
            await answer("Nothing is left to cancel.")
            return False
        if len(rows) > 1 and not confirmed:
            chats.ask(chat_id, confirm=True)
            await answer(f"Confirm to cancel {_imports(len(rows))}.")
            return True
        chats.ask(chat_id, confirm=False)
        await answer(
            f"Cancelling {_imports(len(rows))}. Saved files stay in your drive."
        )
        # Waiting imports go first, so cancelling one never starts the next.
        for row in sorted(
            rows,
            key=lambda row: (
                row.task is not None and not row.task.done(),
                -row.created_at,
            ),
        ):
            await self._each(row, self.transfers.cancel_job)
        return False

    async def _retry_failed(
        self, chats: ImportChats, chat_id: int, answer: Answer
    ) -> None:
        rows = chats.retryable(chat_id)
        await answer(
            f"Retrying {_imports(len(rows))}."
            if rows
            else "No failed import can be retried now. Send a missing file again."
        )
        for row in reversed(rows):
            if row.status is TransferStatus.ERROR:
                await self._each(row, self.transfers.retry_job)

    @staticmethod
    async def _each(
        row: TransferRecord, action: Callable[[str], Awaitable[Any]]
    ) -> None:
        try:
            await action(row.id)
        except Exception as error:
            # One finished or refused import must not stop the others.
            logger.info(
                "A bot button skipped import id=%s (%s)", row.id, type(error).__name__
            )

    async def folder_query(self, _client: Any, message: Message) -> None:
        words = message.text.split()
        link = any(word.startswith(("http://", "https://")) for word in words)
        await message.reply_text(
            "<b>Send a file to save it</b>\n"
            "Files, photos, video and audio are supported.\n"
            + (
                "To save a link, open TGDrive and choose New → Upload from URL."
                if link
                else "Text is not saved. Use Help for commands."
            ),
            reply_markup=self.menu(),
            parse_mode="html",
        )

    async def current_folder(self, _client: Any, message: Message) -> None:
        value = await self.folder_settings.snapshot()
        await message.reply_text(
            f"<b>Upload folder</b>\n<code>{escape(value['folder_label'])}</code>"
            "\n\nUse /set_folder to change it.",
            reply_markup=self.menu(),
            parse_mode="html",
        )

    async def unauthorized(self, _client: Any, message: Message) -> None:
        if message.from_user.id in self._answered_strangers:
            return
        self._answered_strangers.append(message.from_user.id)
        await message.reply_text(
            "<b>Private TGDrive bot</b>\n"
            f"Your Telegram ID: <code>{escape(str(message.from_user.id))}</code>\n"
            "Only Allowed Users can send files. "
            "The owner can add this ID in TGDrive under Settings → Bot imports.",
            parse_mode="html",
        )

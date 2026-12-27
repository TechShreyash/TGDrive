"""Telegram bot chat command dispatch separated from durable import execution."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from html import escape
from typing import Any

from telethon import Button

from tgdrive.recovery.backup import BackupError
from tgdrive.settings.bot_settings import BotSettings
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.transfers.manager import TransferError

Message = Any


class BotCommandRouter:
    """Handle Telegram bot slash commands, menu buttons, and unauthorized replies."""

    def __init__(
        self,
        *,
        folder_settings: BotSettings,
        get_transfers: Callable[[], Any],
        operation_id: Callable[[Message, int | None], str],
    ) -> None:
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
                "/cancel · reply to the original file to cancel an import"
                "\n\nCancel imports in Transfers on the website.\n"
                "Send photos as files to keep full quality."
            )
        await message.reply_text(text, reply_markup=self.menu(), parse_mode="html")

    async def set_folder(self, _client: Any, message: Message) -> None:
        value = await self.folder_settings.snapshot()
        text = (
            f"<b>Upload folder</b>\n<code>{escape(value['folder_label'])}</code>\n\n"
            "Change it in TGDrive: Configuration → Transfer limits → Bot uploads.\n"
            "New files use the updated folder."
        )
        await message.reply_text(
            text,
            reply_markup=(
                [[Button.url("Change folder", value["settings_url"])]]
                if value["settings_url"]
                else self.menu()
            ),
            parse_mode="html",
        )

    async def cancel(self, _client: Any, message: Message) -> None:
        reply_id = getattr(getattr(message, "native", None), "reply_to_msg_id", None)
        text = (
            "<b>Cancel a bot import</b>\n"
            "Reply to the original file with /cancel, or use Transfers in TGDrive."
        )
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
            "Ask the owner to add it to <code>TELEGRAM_ADMIN_IDS</code>.",
            parse_mode="html",
        )

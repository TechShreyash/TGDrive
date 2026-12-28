"""A synthetic private bot chat which behaves like Telegram's message list."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from telethon.errors import MessageIdInvalidError, MessageNotModifiedError


@dataclass
class ChatMessage:
    id: int
    text: str
    buttons: Any
    silent: bool


class ChatLog:
    """Record what a sender would see, including edits, deletions and order."""

    def __init__(self) -> None:
        self.messages: dict[int, list[ChatMessage]] = {}
        self.history: list[tuple[str, int, str]] = []
        self.before: Callable[[str, int], Any] | None = None
        # Runs after Telegram stored a message, such as to lose its reply.
        self.after: Callable[[int], Any] | None = None
        self.requests: dict[int, int] = {}
        self._next = 5000

    async def _admit(self, action: str, chat: int) -> None:
        if self.before is not None:
            pending = self.before(action, chat)
            if pending is not None:
                await pending

    def visible(self, chat: int = 1) -> list[ChatMessage]:
        return self.messages.setdefault(chat, [])

    def texts(self, chat: int = 1) -> list[str]:
        """Every version of every bot message this chat has shown."""
        return [text for _, owner, text in self.history if owner == chat]

    def _find(self, chat: int, identity: int) -> ChatMessage:
        for message in self.visible(chat):
            if message.id == identity:
                return message
        raise MessageIdInvalidError(request=None)

    async def send(
        self, chat: int, text: str, buttons: Any, silent: bool, random_id: int
    ) -> int:
        await self._admit("send", chat)
        if (stored := self.requests.get(random_id)) is not None:
            return stored  # Telegram stores one message for one request ID.
        self._next += 1
        identity = self.requests[random_id] = self._next
        self.visible(chat).append(ChatMessage(identity, text, buttons, silent))
        self.history.append(("send", chat, text))
        if self.after is not None:
            await self.after(identity)
        return identity

    async def edit(self, chat: int, identity: int, text: str, buttons: Any) -> None:
        await self._admit("edit", chat)
        message = self._find(chat, identity)
        if message.text == text:
            raise MessageNotModifiedError(request=None)
        message.text, message.buttons = text, buttons
        self.history.append(("edit", chat, text))

    async def delete(self, chat: int, identity: int) -> None:
        await self._admit("delete", chat)
        self.messages[chat] = [row for row in self.visible(chat) if row.id != identity]

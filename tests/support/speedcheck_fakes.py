"""Telegram accounts that keep test messages in memory, for the speed check."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from tgdrive.core import encryption

MIB = 1024 * 1024
PART = MIB // 2


class FakeTelegram:
    """The storage channel: one message per account and random ID, like Telegram."""

    def __init__(self) -> None:
        self.messages: dict[int, bytes] = {}
        self.requests: dict[tuple[str, int], int] = {}
        self.captions: set[str] = set()
        # Bytes that became a message, and bytes of uploads that ended before that.
        self.uploaded = self.unpublished = 0
        self.downloaded = 0
        self.deletions_fail = False
        # Deletions wait here until a test lets them continue.
        self.may_delete = asyncio.Event()
        self.may_delete.set()
        self.deleting = asyncio.Event()

    def publish(self, account: str, random_id: int, content: bytes) -> int:
        key = (account, random_id)
        if key not in self.requests:
            self.requests[key] = 1000 + len(self.requests)
            self.messages[self.requests[key]] = content
            self.uploaded += len(content)
        return self.requests[key]


class FakeAccount:
    """The part of a Telegram client that the speed check uses."""

    def __init__(
        self,
        name: str,
        telegram: FakeTelegram,
        *,
        seconds_per_mib: float = 0.001,
        error: Exception | None = None,
        lose_answer: bool = False,
        damage: bool = False,
    ) -> None:
        self.name, self.telegram = name, telegram
        self.seconds_per_mib = seconds_per_mib
        self.error, self.lose_answer, self.damage = error, lose_answer, damage
        self.is_connected = False
        self.published = asyncio.Event()

    async def start(self) -> None:
        self.is_connected = True

    async def stop(self) -> None:
        self.is_connected = False

    async def _upload(
        self,
        size: int,
        progress: Callable[[int, int], object] | None,
    ) -> None:
        if self.error is not None:
            raise self.error
        for done in range(PART, size + 1, PART):
            await asyncio.sleep(self.seconds_per_mib / 2)
            if progress is not None:
                progress(done, size)

    async def send_unpublished(
        self,
        path: Path,
        *,
        size: int,
        nonce: str,
        progress: Callable[[int, int], object] | None = None,
    ) -> None:
        assert nonce and path.stat().st_size >= size
        await self._upload(size, progress)
        self.telegram.unpublished += size

    async def send_staged(
        self,
        channel: int,
        path: Path,
        *,
        file_name: str,
        random_id: int,
        caption: str,
        size: int,
        offset: int = 0,
        generate_thumbnail: bool,
        progress: Callable[[int, int], object] | None = None,
        before_dispatch: Callable[[], Awaitable[None]] | None = None,
        nonce: str | None = None,
    ) -> Any:
        assert not generate_thumbnail
        content = path.read_bytes()[offset : offset + size]
        assert len(content) == size
        await self._upload(size, progress)
        if before_dispatch is not None:
            await before_dispatch()
        identity = self.telegram.publish(
            self.name, random_id, encryption.crypt(nonce, 0, content)
        )
        self.telegram.captions.add(caption)
        self.published.set()
        if self.lose_answer and before_dispatch is not None:
            await asyncio.Event().wait()
        return SimpleNamespace(id=identity)

    async def get_messages(self, channel: int, *, message_ids: int) -> Any:
        if message_ids not in self.telegram.messages:
            return None
        return SimpleNamespace(id=message_ids)

    async def stream_media(
        self, message: Any, *, limit: int, offset: int, use_cache: bool
    ) -> AsyncIterator[bytes]:
        assert not use_cache and offset == 0
        content = self.telegram.messages[message.id]
        if self.damage:
            content = bytes(len(content))
        for index in range(limit):
            await asyncio.sleep(self.seconds_per_mib)
            block = content[index * MIB : (index + 1) * MIB]
            self.telegram.downloaded += len(block)
            yield block

    async def delete_messages(self, channel: int, message_ids: list[int]) -> None:
        self.telegram.deleting.set()
        await self.telegram.may_delete.wait()
        if self.telegram.deletions_fail:
            raise ConnectionError("synthetic")
        for identity in message_ids:
            self.telegram.messages.pop(identity, None)

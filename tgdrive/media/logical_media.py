"""Bounded logical reads across immutable Telegram document parts."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import AbstractAsyncContextManager, aclosing
from typing import Any, NotRequired, TypedDict, cast

from tgdrive.core import encryption
from tgdrive.core.concurrency import finish_owned
from tgdrive.media.media_metadata import get_message
from tgdrive.media.media_scheduler import (
    MediaPriority,
    MediaTransfer,
    effective_priority,
    media_priority,
)
from tgdrive.media.port import (
    TelegramFileNotFound,
    TelegramMediaPort,
    classify_media_error,
    extract_media,
    is_retryable_media_error,
    stored_document,
)
from tgdrive.media.ranges import ByteRange, plan_telegram_chunks


class _ReadPart(TypedDict):
    message_id: int
    size: int
    document_id: NotRequired[int]
    sha256: NotRequired[str]
    nonce: NotRequired[str]


type _PartSpan = tuple[_ReadPart, ByteRange]


def part_ranges(
    parts: list[dict[str, Any]],
    selected: ByteRange,
) -> list[_PartSpan]:
    spans: list[_PartSpan] = []
    for part in parts:
        start = max(selected.start, part["offset"])
        end = min(selected.end, part["offset"] + part["size"] - 1)
        if start <= end:
            spans.append(
                (
                    cast(_ReadPart, part),
                    ByteRange(
                        start - part["offset"],
                        end - part["offset"],
                        part["size"],
                        is_partial=True,
                    ),
                )
            )
    if sum(interval.length for _, interval in spans) != selected.length:
        raise TelegramFileNotFound("Stored file parts do not cover this byte range")
    return spans


class PartLease:
    """One selected part, with owned release even if HTTP cancellation repeats."""

    def __init__(
        self,
        pool: TelegramMediaPort,
        channel: int,
        part: _ReadPart,
        *,
        authorize: Callable[[], Awaitable[None]] | None = None,
        request_id: str | None = None,
        background: bool = False,
        transfer: MediaTransfer | None = None,
        cache: Any = None,
    ):
        self.pool, self.channel, self.part = pool, channel, part
        self.authorize, self.request_id = authorize, request_id
        self.transfer: MediaTransfer | None = transfer
        self.background = background
        self.cache = cache
        self.lease: AbstractAsyncContextManager[Any] | None = None
        self.client: Any = None
        self.message: Any = None
        self._release_task: asyncio.Task[bool | None] | None = None

    async def _fetch(self) -> None:
        if self.authorize is not None:
            await self.authorize()
        token = media_priority.set("preload") if self.background else None
        try:
            self.message = await get_message(
                self.client,
                self.channel,
                self.part["message_id"],
                playback=not self.background and self.transfer == "playback",
            )
        finally:
            if token is not None:
                media_priority.reset(token)
        media = extract_media(self.message)
        if (
            self.message is None
            or getattr(self.message, "empty", False)
            or media is None
        ):
            raise TelegramFileNotFound("A stored file part is missing from Telegram")
        actual = getattr(media, "file_size", None)
        if type(actual) is not int or actual != self.part["size"]:
            raise TelegramFileNotFound("A stored file part has changed size")
        if "document_id" in self.part:
            native = getattr(self.message, "native", self.message)
            document_id = getattr(getattr(native, "document", None), "id", None)
            if document_id != self.part["document_id"]:
                raise TelegramFileNotFound(
                    "A stored file part was replaced in Telegram"
                )

    async def _acquire(self, *, prefer_premium: bool = False) -> None:
        priority: MediaPriority = "preload" if self.background else "demand"
        if not self.background and (
            self.transfer in {"preview", "playback"}
            or effective_priority(media_priority.get()) == "playback"
        ):
            priority = "playback"
        lease = self.pool.lease(
            prefer_premium=prefer_premium,
            respect_cooldown=True,
            priority=priority,
            download=self.background,
        )
        client = await lease.__aenter__()
        # A context that never yielded owns no client lease to release.
        self.lease, self.client = lease, client
        self._release_task = None

    async def open(self) -> PartLease:
        self.message = stored_document(self.pool, self.channel, self.part)
        if self.message is not None:
            # Cached blocks need no account; a missing one leases its own.
            return self
        await self._acquire(prefer_premium=True)
        try:
            for attempt in range(3):
                try:
                    await self._fetch()
                    break
                except Exception as error:
                    if not is_retryable_media_error(self.pool, error):
                        raise
                    problem = await self.pool.report_failure(self.client, error)
                    info = classify_media_error(self.pool, error)
                    if info is not None and info.kind == "flood_wait":
                        await self.pool.defer_client(
                            self.client.name,
                            time.time() + max(1, info.seconds),
                        )
                    elif isinstance(error, TimeoutError):
                        await self.pool.defer_client(self.client.name, time.time() + 2)
                    elif problem is None and self.pool.kind_of(self.client) != "user":
                        raise
                    if attempt == 2:
                        if problem is not None:
                            raise problem from None
                        raise
                    await self.close()
                    self.lease = None
                    await self._acquire()
            from tgdrive.media.media_reader import pooled_block_identity

            if pooled_block_identity(self.pool, self.message) is not None:
                await self.close()
            return self
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        if self.lease is None:
            return
        if self._release_task is None:
            self._release_task = asyncio.create_task(
                self.lease.__aexit__(None, None, None),
            )
        _result, interrupted = await finish_owned(self._release_task)
        if interrupted:
            raise asyncio.CancelledError

    async def read(self, selected: ByteRange) -> AsyncGenerator[bytes]:
        plan = plan_telegram_chunks(selected)
        from tgdrive.media.media_reader import stream_pooled_media

        iterator = stream_pooled_media(
            self.pool,
            self.client,
            self.message,
            channel=self.channel,
            limit=plan.part_count,
            offset=plan.offset // plan.chunk_size,
            authorize=self.authorize,
            request_id=self.request_id,
            background=self.background,
            transfer=self.transfer,
            cache=self.cache,
        )
        whole_part = selected.start == 0 and selected.length == self.part["size"]
        sha256 = self.part.get("sha256") if whole_part else None
        digest = hashlib.sha256() if sha256 is not None else None
        nonce = self.part.get("nonce")
        try:
            for planned in plan.iter_chunks():
                chunk = await anext(iterator, b"")
                expected = min(planned.limit, self.part["size"] - planned.offset)
                if len(chunk) != expected:
                    raise OSError(
                        "Telegram read did not match the declared block length"
                    )
                chunk = encryption.crypt(nonce, planned.offset, chunk)
                selected_bytes = chunk[planned.cut_start : planned.cut_end]
                if digest is not None:
                    digest.update(selected_bytes)
                    if (
                        planned.offset + expected == self.part["size"]
                        and digest.hexdigest() != sha256
                    ):
                        # Withhold the last block so an incorrect full part can never
                        # satisfy Content-Length and appear to download successfully.
                        raise OSError("Telegram file part failed its checksum")
                yield selected_bytes
        finally:
            await iterator.aclose()


async def read_logical_range(
    pool: TelegramMediaPort,
    channel_id: int,
    spans: Iterable[_PartSpan],
    *,
    authorize: Callable[[], Awaitable[None]] | None = None,
    request_id: str | None = None,
    background: bool = False,
    transfer: MediaTransfer | None = None,
    first: PartLease | None = None,
    cache: Any = None,
) -> AsyncGenerator[bytes]:
    """Stream selected parts in order, each with its own lease and read window."""
    for index, (part, interval) in enumerate(spans):
        lease = first
        if index != 0 or lease is None:
            lease = await PartLease(
                pool,
                channel_id,
                part,
                authorize=authorize,
                request_id=request_id,
                background=background,
                transfer=transfer,
                cache=cache,
            ).open()
        try:
            async with aclosing(lease.read(interval)) as stream:
                async for chunk in stream:
                    yield chunk
        finally:
            await lease.close()


async def read_logical_prefix(
    *,
    pool: TelegramMediaPort,
    channel_id: int,
    parts: list[dict[str, Any]],
    size: int,
    limit: int,
    cache: Any = None,
) -> bytes:
    """Fetch only a bounded prefix, including tiny parts crossing that prefix."""
    if not 0 < limit <= 1024 * 1024:
        raise ValueError("Logical prefix limit must be between 1 byte and 1 MiB")
    selection = ByteRange(0, min(size, limit) - 1, size, is_partial=False)
    output = bytearray()
    async with aclosing(
        read_logical_range(pool, channel_id, part_ranges(parts, selection), cache=cache)
    ) as stream:
        async for chunk in stream:
            output.extend(chunk)
    return bytes(output)

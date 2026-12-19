"""Journaled same-channel relay for encrypted bot imports."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import logging
import os
import time
from contextlib import aclosing
from typing import Any

from telethon.errors import ChatForwardsRestrictedError, FloodWaitError, RPCError

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.media.media_reader import BLOCK, media_cache_for, stream_pooled_media
from tgdrive.media.port import MediaQueueFull
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram.client_pool import ClientPoolError
from tgdrive.telegram.clients import _block_identity
from tgdrive.transfers.tasks import BOT_INTAKE_CLEANUP_PENDING as CLEANUP_PENDING

logger = logging.getLogger(__name__)
_worker = owned_worker
COPY_UNCERTAIN = (
    "Telegram did not confirm the temporary copy. Review the channel in Telegram."
)


class SharedIntakeError(RuntimeError):
    pass


class IntakeUnavailable(SharedIntakeError):
    """Use the private source while preserving any cleanup obligation."""


def intake_plan(operation, channel, account, attempt=0, *, same_channel=False):
    random_id = int.from_bytes(
        hashlib.blake2b(
            f"tgdrive-intake:{operation}:{channel}:{attempt}".encode(), digest_size=8
        ).digest(),
        "big",
        signed=True,
    )
    plan: dict[str, Any] = dict(
        channel=channel, account=account, random_id=random_id, attempt=attempt
    )
    if same_channel:
        plan["marker"] = f"TGDrive temporary intake {random_id & (2**64 - 1):016x}"
    return plan


def _plan(mode, record):
    plan = record.context.get("bot_intake")
    if not isinstance(plan, dict):
        raise SharedIntakeError("The temporary intake plan is invalid; preserve it.")
    channel = plan.get("channel")
    expected = intake_plan(
        record.context["bot_operation_id"],
        channel,
        mode.client.name,
        plan.get("attempt", 0),
        same_channel="marker" in plan,
    )
    if (
        type(plan.get("attempt")) is not int
        or plan["attempt"] < 0
        or type(channel) is not int
        or channel >= 0
        or ("marker" not in plan and channel == mode.settings.storage_channel)
        or ("marker" in plan and plan["marker"] != expected["marker"])
        or plan.get("account") != mode.client.name
        or type(plan.get("random_id")) is not int
        or plan["random_id"] != expected["random_id"]
        or record.context.get("bot_encrypt") is not True
        or any(
            key in plan and type(plan[key]) is not bool
            for key in ("dispatched", "deleted", "cleaned")
        )
        or (
            "message_id" in plan
            and (
                not plan.get("dispatched")
                or type(plan["message_id"]) is not int
                or not 0 < plan["message_id"] < 2**63
            )
        )
    ):
        raise SharedIntakeError("The temporary intake identity changed; preserve it.")
    _cache_prefix(record, plan)
    return plan


def _cache_prefix(record, plan) -> tuple | None:
    prefix = plan.get("cache_prefix")
    if prefix is None:
        return None
    source = record.context.get("bot_source")
    channel = plan.get("channel")
    message_id = plan.get("message_id")
    if not (
        isinstance(prefix, list)
        and len(prefix) in (5, 6)
        and record.context.get("bot_encrypt") is True
        and plan.get("dispatched") is True
        and type(channel) is int
        and channel < 0
        and type(message_id) is int
        and 0 < message_id < 2**63
        and type(prefix[0]) is int
        and type(prefix[1]) is int
        and prefix[:2] == [channel, message_id]
        and isinstance(source, dict)
        and type(prefix[3]) is int
        and prefix[3] == source.get("document_id")
        and type(prefix[-1]) is int
        and prefix[-1] == record.total
        and (
            (len(prefix) == 5 and prefix[2] == "document")
            or (
                len(prefix) == 6
                and prefix[2] == "photo"
                and isinstance(prefix[4], str)
                and len(prefix[4]) <= 64
            )
        )
    ):
        raise SharedIntakeError("The temporary cache identity changed; preserve it.")
    return tuple(prefix)


async def _channel_guard(mode, plan, *, deleting=False):
    runtime = mode.folder_settings.runtime
    replica = getattr(runtime, "replica", None)
    if replica is not None:
        config = await _worker(replica.journal.get, "config")
        if config and config.get("channel") == plan["channel"]:
            raise SharedIntakeError(
                "The intake channel is now a backup channel. Preserve it for review."
            )
    guard = mode.before_delete if deleting else mode.before_write
    if guard is not None:
        result = guard()
        if inspect.isawaitable(result):
            await result
    if deleting:
        return
    async with asyncio.timeout(45):
        problem = await mode.client.storage_channel_problem(
            plan["channel"], require_pin=False
        )
    if problem:
        raise SharedIntakeError(
            "The main bot needs Post and Delete Messages rights in the storage channel."
        )


def _media_identity(message):
    native = getattr(message, "native", message)
    media = getattr(native, "document", None) or getattr(native, "photo", None)
    return getattr(media, "id", None)


def _validate_copy(mode, record, message, *, allow_missing=False):
    if message is None or getattr(message, "empty", False):
        if allow_missing:
            return False
        raise SharedIntakeError("The temporary intake copy is missing.")
    plan = _plan(mode, record)
    native = getattr(message, "native", message)
    if (
        getattr(message, "id", None) != plan["message_id"]
        or getattr(native, "chat_id", None) != plan["channel"]
        or ("marker" in plan and getattr(native, "raw_text", None) != plan["marker"])
        or _media_identity(message) != record.context["bot_source"]["document_id"]
        or getattr(mode._media(message), "file_size", None) != record.total
    ):
        raise SharedIntakeError(
            "The temporary intake copy changed. Preserve it for review."
        )
    return True


@journalled
async def _copy(mode, record, source):
    plan = _plan(mode, record)
    if plan.get("dispatched") and not plan.get("message_id"):
        raise IntakeUnavailable(COPY_UNCERTAIN)
    if (
        "marker" not in plan
        or plan["channel"] != mode.settings.storage_channel
        or plan.get("dispatched")
        or plan.get("message_id")
    ):
        raise IntakeUnavailable("The temporary copy cannot be dispatched again.")
    try:
        await _channel_guard(mode, plan)
    except FloodWaitError:
        raise
    except (SharedIntakeError, OSError, RPCError) as error:
        raise IntakeUnavailable("The storage channel could not be verified.") from error
    if record.cancel_event.is_set():
        from tgdrive.transfers.manager import TransferCancelled

        raise TransferCancelled("Transfer cancelled")
    plan["dispatched"] = True
    await mode.transfers.registry.persist(record)

    async def confirm(identity):
        if type(identity) is not int or not 0 < identity < 2**63:
            raise IntakeUnavailable(COPY_UNCERTAIN)
        plan["message_id"] = identity
        await mode.transfers.registry.persist(record)

    try:
        async with asyncio.timeout(45):
            result = await mode.client.copy_media(
                plan["channel"],
                getattr(source, "native", source),
                random_id=plan["random_id"],
                caption=plan["marker"],
                on_confirmed=confirm,
            )
    except FloodWaitError as error:
        if plan.get("message_id"):
            raise IntakeUnavailable("The confirmed copy could not be read.") from error
        # Only a SendMedia rejection proves the dispatch sent nothing.
        if getattr(error, "tgdrive_channel_flood", False):
            plan.pop("dispatched", None)
            await mode.transfers.registry.persist(record)
            raise
        raise IntakeUnavailable(COPY_UNCERTAIN) from error
    except DatabaseUnavailable:
        raise
    except ChatForwardsRestrictedError as error:
        if not plan.get("message_id"):
            plan.pop("dispatched", None)
            await mode.transfers.registry.persist(record)
        raise IntakeUnavailable("Copying the original is restricted.") from error
    except Exception as error:
        raise IntakeUnavailable(COPY_UNCERTAIN) from error
    if not plan.get("message_id"):
        await confirm(getattr(result, "id", None))
    try:
        _validate_copy(mode, record, result)
    except SharedIntakeError as error:
        raise IntakeUnavailable(str(error)) from error
    return result


async def purge_legacy_intake_cache(pool, record, plan) -> None:
    """Remove only this legacy copy's disk blocks without consulting Telegram."""
    prefix = _cache_prefix(record, plan)
    if prefix is None:
        return
    disk = media_cache_for(pool).disk
    if disk is None:
        raise OSError("The temporary media cache location is unavailable")
    count = (record.total + BLOCK - 1) // BLOCK
    await _worker(
        disk.remove_known_blocks, ((*prefix, index) for index in range(count))
    )


@journalled
async def cleanup_shared(mode, record):
    """Keep the obligation even when the public transfer is already terminal."""
    plan = record.context["bot_intake"]
    try:
        plan = _plan(mode, record)
        if plan.get("cleaned") or not plan.get("dispatched"):
            return True
        if not plan.get("message_id") or plan.get("review_required"):
            return False
        if not plan.get("deleted"):
            await _channel_guard(mode, plan, deleting=True)
            async with asyncio.timeout(45):
                message = await mode.client.get_messages(
                    plan["channel"], message_ids=plan["message_id"]
                )
                if _validate_copy(mode, record, message, allow_missing=True):
                    await mode.client.delete_messages(
                        plan["channel"], plan["message_id"]
                    )
            plan["deleted"] = True
            await mode.transfers.registry.persist(record)
        if plan.get("cache_prefix") is not None or "marker" not in plan:
            cache = media_cache_for(mode.transfers.pool)
            identity = cache._file_identity(
                plan["channel"], plan["message_id"], record.total, None
            )
            await purge_legacy_intake_cache(mode.transfers.pool, record, plan)
            await cache.clear(identity)
        plan.update(cleaned=True, retry_at=0)
        await mode.transfers.registry.persist(record)
        if not record.terminal and record.error == CLEANUP_PENDING:
            await mode.transfers.registry.update(
                record.id,
                error=None,
                phase="queued",
            )
        return True
    except SharedIntakeError:
        plan["review_required"] = True
        await mode.transfers.registry.persist(record)
        logger.warning("Temporary Telegram copy needs owner review id=%s", record.id)
        return False
    except Exception as error:
        delay = max(30, getattr(error, "seconds", 0))
        record.context["bot_intake"]["retry_at"] = time.time() + delay
        await mode.transfers.registry.persist(record)
        logger.warning(
            "Temporary Telegram copy cleanup deferred id=%s reason=%s",
            record.id,
            type(error).__name__,
        )
        return False


async def stage_media(stream, target, size, progress):
    fd = None

    def open_target():
        nonlocal fd
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

    async with aclosing(stream):
        output = None
        try:
            # Keep ownership even when cancellation races the worker's open.
            await _worker(open_target)
            assert fd is not None
            output = os.fdopen(fd, "wb")
            received = 0
            async for data in stream:
                if received + len(data) > size:
                    raise SharedIntakeError("The Telegram file exceeded its size.")
                await _worker(output.write, data)
                received += len(data)
                await progress(received, size)
            if received != size:
                raise SharedIntakeError("The Telegram file ended before its full size.")
        finally:
            if output is not None:
                await _worker(output.close)
            elif fd is not None:
                await _worker(os.close, fd)


async def download_shared(mode, record, source, target, progress):
    copied = await _copy(mode, record, source)
    plan = _plan(mode, record)
    if record.cancel_event.is_set():
        from tgdrive.transfers.manager import TransferCancelled

        raise TransferCancelled("Transfer cancelled")
    if _block_identity(copied, 0) is None:
        raise IntakeUnavailable("The temporary copy lacks a pooled media identity.")
    stream = stream_pooled_media(
        mode.transfers.pool,
        mode.client,
        copied,
        channel=plan["channel"],
        limit=(record.total + BLOCK - 1) // BLOCK,
        offset=0,
        transfer="intake",
        request_id=f"bot-intake-{record.id}",
    )

    async def relay_blocks():
        async with aclosing(stream):
            try:
                async for block in stream:
                    yield block
            except (ClientPoolError, MediaQueueFull, OSError, RPCError) as error:
                raise IntakeUnavailable(
                    "Pooled Telegram receipt is unavailable."
                ) from error

    await stage_media(relay_blocks(), target, record.total, progress)

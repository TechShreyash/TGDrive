"""Durable multipart upload coordinator; one catalog file, bounded Telegram pieces."""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import secrets
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from telethon.errors import FloodPremiumWaitError, FloodWaitError, RPCError

from tgdrive.core import encryption
from tgdrive.core.concurrency import await_owned, owned_worker
from tgdrive.core.errors import (
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.media.port import MediaQueueFull
from tgdrive.storage.file_parts import (
    MAX_POSTER_BYTES,
    MAX_STORYBOARD_BYTES,
    MAX_THUMBNAIL_BYTES,
    STORYBOARD_META_KEYS,
    validate_parts,
    validate_preview_failures,
    validate_sha256,
    validate_storyboard_meta,
)
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.store import ROOT_ID
from tgdrive.telegram.client_pool import ClientPoolNotRunning, NoClientAvailable
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.transfers.bandwidth import payload_timeout
from tgdrive.transfers.manager import (
    TransferCancelled,
    TransferEmptyFile,
    TransferError,
    _media_from_message,
    _worker,
)
from tgdrive.transfers.staging import (
    StorageUnavailable,
    check_staging_capacity,
    staging_usage,
)
from tgdrive.transfers.tasks import (
    TransferStatus,
    _retry_after_restart,
    upload_effects,
)

# Optional previews may hold back an otherwise stored file for about this long.
SIDECAR_RETRY_SECONDS = 60
MIB = 1024**2
# The setting's largest and standard value: TGDrive chooses the split itself.
STANDARD_SPLIT_MIB = 2000
# Measured with 1 GiB on 2 CPUs: 2 parts are 1.7 times and 4 parts 2.7 times as
# fast as one. Six and eight parts were slower than four, also with 11 accounts:
# each part is a message, and the channel gets only about one message a second.
PARALLEL_PARTS = 4
PARALLEL_PART_BYTES = 128 * MIB
# A job that waited longer than this checks its folder before it sends any bytes.
DESTINATION_RECHECK_SECONDS = 60
_DESTINATION_ERRORS = (
    NotFoundError,
    NotDirectoryError,
    TrashedItemError,
    ValidationError,
)


class StagedFileChanged(TransferError):
    """The staged bytes are not the bytes that were accepted."""

    def __init__(self) -> None:
        super().__init__("Staged file changed. Reselect the source.")


def upload_image_paths(path):
    return (
        path.with_name(path.name + ".thumb.jpg"),
        path.with_name(path.name + ".poster.jpg"),
    )


def upload_storyboard_path(path):
    return path.with_name(path.name + ".storyboard.jpg")


def discard_upload_images(path):
    for image in (*upload_image_paths(path), upload_storyboard_path(path)):
        image.unlink(missing_ok=True)


def discard_upload_stage(path: Path, cache_dir: Path) -> None:
    if path.parent.resolve().is_relative_to(cache_dir.resolve()):
        discard_upload_images(path)
        path.unlink(missing_ok=True)


def _stage_image(path, content, *, settings=None, outstanding_bytes=0):
    if settings is not None:
        check_staging_capacity(
            settings, path.parent, len(content), outstanding_bytes=outstanding_bytes
        )
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".upload-image-")
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _read_image(path, maximum):
    try:
        if path.is_symlink() or path.stat().st_size > maximum:
            return None
        with path.open("rb") as source:
            content = source.read(maximum + 1)
        if 0 < len(content) <= maximum and content.startswith(b"\xff\xd8\xff"):
            return content
    except OSError:
        pass
    return None


def planned_part_size(
    size: int, *, limit: int, configured_mib: int, accounts: int
) -> int:
    """Bytes for each Telegram document of a new upload.

    An owner's smaller size is used as it is. With the standard size, a large file
    is divided between a few accounts that can send at the same time: one account
    alone is much slower than the server.
    """
    if configured_mib and configured_mib < STANDARD_SPLIT_MIB:
        return min(limit, configured_mib * MIB)
    parts = min(PARALLEL_PARTS, accounts, size // PARALLEL_PART_BYTES)
    if parts < 2:
        return limit
    # Whole blocks: a download never needs two parts for one block.
    return min(limit, math.ceil(size / parts / MIB) * MIB)


def fingerprint(
    path: Path,
    size: int,
    part_size: int,
    *,
    cancel_event=None,
    stop_event=None,
) -> tuple[str, list[dict[str, Any]]]:
    """One bounded sequential pass computes whole-file and per-part checksums."""
    if path.stat().st_size != size:
        raise StagedFileChanged
    whole = hashlib.sha256()
    parts = []
    with path.open("rb") as source:
        offset = 0
        while offset < size:
            length = min(part_size, size - offset)
            digest = whole if size <= part_size else hashlib.sha256()
            remaining = length
            while remaining:
                if (cancel_event is not None and cancel_event.is_set()) or (
                    stop_event is not None and stop_event.is_set()
                ):
                    raise TransferCancelled("Transfer cancelled")
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise StagedFileChanged
                whole.update(chunk)
                if digest is not whole:
                    digest.update(chunk)
                remaining -= len(chunk)
            parts.append(
                dict(
                    index=len(parts),
                    offset=offset,
                    size=length,
                    sha256=digest.hexdigest(),
                    nonce=encryption.new_nonce(),
                    random_id=secrets.randbits(63),
                    sender=None,
                    send_started=False,
                    message_id=None,
                    confirmed=False,
                )
            )
            offset += length
        if source.read(1):
            raise StagedFileChanged
    return whole.hexdigest(), parts


async def _fingerprint_owned(path, size, part_size, cancel_event):
    """Drain cooperative hashing before releasing its concurrency/staging ownership."""
    stop = threading.Event()
    work = asyncio.create_task(
        asyncio.to_thread(
            fingerprint,
            path,
            size,
            part_size,
            cancel_event=cancel_event,
            stop_event=stop,
        )
    )
    return await await_owned(work, on_cancel=stop.set, cancel_on_exception=True)


def _validate_plan(plan: Any, size: int, checksum: Any) -> None:
    if not isinstance(plan, dict) or plan.get("version") != 1:
        raise TransferError("The multipart journal is invalid")
    parts = plan.get("parts")
    if plan.get("kind") != "bot" or not isinstance(parts, list) or not parts:
        raise TransferError("The multipart journal is invalid")
    try:
        # This validates immutable ordering/offsets/sizes/checksums before any effect.
        validate_parts(
            [
                dict(
                    index=p["index"],
                    offset=p["offset"],
                    size=p["size"],
                    message_id=p["index"] + 1,
                    sha256=p["sha256"],
                )
                for p in parts
            ],
            size=size,
            message_id=1,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise TransferError("The multipart journal is invalid") from exc
    try:
        validate_sha256(checksum, optional=False)
    except ValueError as exc:
        raise TransferError("The multipart checksum is missing") from exc
    random_ids = set()
    for name, expected_index, max_bytes in (
        ("poster", -1, MAX_POSTER_BYTES),
        ("thumbnail", -2, MAX_THUMBNAIL_BYTES),
        ("storyboard", -3, MAX_STORYBOARD_BYTES),
    ):
        sidecar = plan.get(name)
        if sidecar is not None:
            if (
                not isinstance(sidecar, dict)
                or type(sidecar.get("index")) is not int
                or type(sidecar.get("offset")) is not int
                or sidecar.get("index") != expected_index
                or sidecar.get("offset") != 0
                or type(sidecar.get("size")) is not int
                or not 0 < sidecar["size"] <= max_bytes
            ):
                raise TransferError(f"The {name} journal is invalid")
            if name == "storyboard":
                try:
                    validate_storyboard_meta(sidecar)
                except ValueError as exc:
                    raise TransferError("The storyboard journal is invalid") from exc
            try:
                validate_sha256(sidecar.get("sha256"), optional=False)
            except ValueError as exc:
                raise TransferError(f"The {name} checksum is invalid") from exc
    if "preview_failures" in plan:
        try:
            validate_preview_failures(plan["preview_failures"])
        except ValueError as exc:
            raise TransferError("The preview failure journal is invalid") from exc
    for part in upload_effects(plan):
        if (
            type(part.get("random_id")) is not int
            or not -(2**63) <= part["random_id"] < 2**63
        ):
            raise TransferError("The multipart request identity is invalid")
        if part["random_id"] in random_ids:
            raise TransferError("Multipart parts cannot reuse a request identity")
        random_ids.add(part["random_id"])
        if "document_id" in part and (
            type(part["document_id"]) is not int
            or part["document_id"] == 0
            or not -(2**63) <= part["document_id"] < 2**63
        ):
            raise TransferError("The multipart document identity is invalid")
        if part.get("message_id") is not None and (
            type(part["message_id"]) is not int or part["message_id"] <= 0
        ):
            raise TransferError("The multipart message identity is invalid")
        if (
            type(part.get("send_started")) is not bool
            or type(part.get("confirmed")) is not bool
        ):
            raise TransferError("The multipart effect journal is invalid")
        if part.get("send_started") and not isinstance(part.get("sender"), str):
            raise TransferError("The multipart sender identity is missing")
        if part.get("confirmed") and not part.get("message_id"):
            raise TransferError("The multipart confirmation is missing")


async def upload_multipart(manager, record, local_path, destination, file_name, size):
    """Send one staged file to Telegram and add it to the catalog.

    The job is saved only where a restart needs it to continue without storing
    anything twice: before each message is published, after each part of a file with
    several parts, and when the file is finished. Everything between is published to
    Transfers from memory and travels with the next save.
    """
    context = record.context
    context.update(
        kind="upload",
        local_path=str(local_path),
        destination=destination,
        name=file_name,
        size=size,
    )
    registry = manager.registry

    def check_journal():
        # A save that failed put the last saved state back. Work that still holds
        # the old state must stop, and the whole job is tried again.
        if record.context is not context:
            raise DatabaseUnavailable("The upload journal changed; retry the transfer")

    async def persist():
        check_journal()
        await registry.persist(record)
        check_journal()

    async def pause(seconds, *, sent):
        """Wait, but let a cancellation end it while nothing was published."""
        if sent:
            await asyncio.sleep(seconds)
        else:
            with suppress(TimeoutError):
                await asyncio.wait_for(record.cancel_event.wait(), seconds)

    cleanup = False
    try:
        if size <= 0:
            raise TransferEmptyFile("Empty files cannot be uploaded to Telegram")
        if manager._ensure_channel is not None:
            await manager._ensure_channel()
        if manager._check_upload_allowed is not None and not context.get(
            "multipart_plan"
        ):
            await _worker(manager._check_upload_allowed)
        else:
            await manager._verify_lineage(record)
        if time.time() - record.created_at > DESTINATION_RECHECK_SECONDS:
            await manager._check_destination_or_cancel(record, destination)
        if "multipart_plan" not in context:
            if record.cancel_event.is_set():
                raise TransferCancelled("Transfer cancelled")
            bot_limit = manager.settings.bot_upload_limit
            # Premium affects account selection, never new document boundaries.
            part_size = planned_part_size(
                size,
                limit=bot_limit,
                configured_mib=getattr(
                    manager.settings, "upload_split_mib", STANDARD_SPLIT_MIB
                ),
                accounts=await manager.pool.media_capacity(allow_users=True),
            )
            await registry.update(
                record.id,
                phase="verifying",
                status=TransferStatus.RUNNING,
                save=False,
            )
            async with manager._hash_slots:
                checksum, parts = await _fingerprint_owned(
                    local_path,
                    size,
                    part_size,
                    record.cancel_event,
                )
            if context.get("sha256") and context["sha256"] != checksum:
                raise StagedFileChanged
            record.resumed = False  # Its bytes are the accepted ones.
            context["sha256"] = checksum
            context["multipart_plan"] = dict(
                version=1,
                kind="bot",
                parts=parts,
            )
        plan = context["multipart_plan"]
        _validate_plan(plan, size, context.get("sha256"))
        parts = plan["parts"]
        thumbnail_path, poster_path = upload_image_paths(local_path)
        storyboard_path = upload_storyboard_path(local_path)
        from tgdrive.media.generated_thumbnails import (
            MAX_BYTES,
            STORYBOARD_TIMEOUT_SECONDS,
            SUPPORTED,
            generate,
            generate_storyboard,
            generate_video_images,
            preview_cache_dir,
            save,
        )
        from tgdrive.media.thumbnail_worker import VIDEO_FORMATS

        suffix = Path(file_name).suffix.lower()
        is_video = suffix in VIDEO_FORMATS
        existing_failures = plan.get("preview_failures") or {}
        needs_previews = (
            suffix in SUPPORTED
            and not plan.get("images_generated")
            and "thumbnail" not in existing_failures
            and (not is_video or "poster" not in existing_failures)
            and not plan.get("thumbnail")
            and (not is_video or not plan.get("poster"))
        )
        needs_storyboard = (
            is_video
            and not plan.get("storyboard_checked")
            and not plan.get("storyboard")
            and "storyboard" not in existing_failures
        )

        def _make_sidecar_plan(
            index: int, content: bytes, extra: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            return dict(
                index=index,
                offset=0,
                size=len(content),
                sha256=hashlib.sha256(content).hexdigest(),
                nonce=encryption.new_nonce(),
                random_id=secrets.randbits(63),
                sender=None,
                send_started=False,
                message_id=None,
                confirmed=False,
                **(extra or {}),
            )

        async def _generate_storyboard() -> tuple[
            str, bytes | None, dict[str, int | float] | None
        ]:
            # Only rendering spends this budget. Time queued behind other uploads'
            # previews must not fail a Storyboard that never got to start.
            remaining = float(STORYBOARD_TIMEOUT_SECONDS)
            for _attempt in range(2):
                started: list[float] = []
                status, image, meta = await generate_storyboard(
                    local_path,
                    file_name,
                    run_timeout=remaining,
                    on_start=lambda started=started: started.append(time.monotonic()),
                )
                if status in {"ok", "skipped"}:
                    return status, image, meta
                if started:
                    remaining -= time.monotonic() - started[0]
                # Do not retry if the attempt consumed the timeout budget.
                if remaining <= 1:
                    break
            return "failed", None, None

        async def _generate_previews() -> tuple[
            bytes | None, bytes | None, dict[str, str]
        ]:
            thumbnail_bytes: bytes | None = None
            poster_bytes: bytes | None = None
            for _attempt in range(2):
                if is_video:
                    thumb, poster_out = await generate_video_images(
                        local_path, file_name, background=True
                    )
                    thumbnail_bytes = thumbnail_bytes or thumb
                    poster_bytes = poster_bytes or poster_out
                    if thumbnail_bytes and poster_bytes:
                        break
                else:
                    thumb = await generate(local_path, file_name, background=True)
                    thumbnail_bytes = thumbnail_bytes or thumb
                    if thumbnail_bytes:
                        break
            failures: dict[str, str] = {}
            if not thumbnail_bytes:
                failures["thumbnail"] = "generation_failed"
            if is_video and not poster_bytes:
                failures["poster"] = "generation_failed"
            return thumbnail_bytes, poster_bytes, failures

        # Restore persisted provider cooldowns before scheduling any new media effect.
        for part in upload_effects(plan):
            if part.get("sender") and part.get("retry_at", 0) > time.time():
                await manager.pool.defer_client(part["sender"], part["retry_at"])
        if context.get("channel_retry_at", 0) > time.time():
            await manager.pool.defer_channel(context["channel_retry_at"])
        in_flight = {}
        active_parts = set()
        await registry.update(
            record.id,
            phase="queued",
            status=TransferStatus.QUEUED,
            current=sum(p["size"] for p in parts if p.get("confirmed")),
            total=size,
            save=False,
        )

        async def report(waiting_phase=None):
            check_journal()
            current = sum(p["size"] for p in parts if p.get("confirmed"))
            current += sum(in_flight.values())
            phase = "finalizing" if current >= size else "uploading"
            if not active_parts and waiting_phase:
                phase = waiting_phase
            if phase == "retry_wait":
                future = [
                    p.get("retry_at", 0)
                    for p in parts
                    if not p.get("confirmed") and p.get("retry_at", 0) > time.time()
                ]
                deadline = max(
                    min(future, default=0),
                    context.get("channel_retry_at", 0),
                )
                if deadline > time.time():
                    context["retry_at"] = deadline
            else:
                context.pop("retry_at", None)
            await registry.update(
                record.id,
                phase=phase,
                status=(
                    TransferStatus.RUNNING
                    if active_parts or current >= size
                    else TransferStatus.QUEUED
                ),
                current=min(size, current),
                total=size,
                save=False,
            )

        async def upload_part(
            part, *, sidecar=False, sidecar_path=None, sidecar_name=""
        ):
            cancelling = record.cancel_event.is_set() or context.get("cancel_requested")
            if part.get("confirmed") or (cancelling and part.get("deleted")):
                return
            while True:
                if record.cancel_event.is_set() and not part.get("send_started"):
                    return
                remaining = part.get("retry_at", 0) - time.time()
                if remaining > 0:
                    await report(waiting_phase="retry_wait")
                    await pause(remaining, sent=part.get("send_started"))
                    if record.cancel_event.is_set() and not part.get("send_started"):
                        return
                try:
                    async with (
                        manager.pool.lease(
                            allow_users=True,
                            prefer_premium=True,
                            client_name=part.get("sender"),
                            media=True,
                            request_id=record.id,
                            priority="preload",
                            upload_size=part["size"],
                        ) as client,
                    ):
                        await registry.update(record.id, error=None, save=False)
                        if part.get("sender") is None:
                            part["sender"] = client.name
                            if not sidecar and part["index"] == 0:
                                context["sender"] = client.name
                                context["random_id"] = part["random_id"]
                        if record.cancel_event.is_set() and not part.get(
                            "send_started"
                        ):
                            return
                        if not sidecar:
                            active_parts.add(part["index"])
                        await report()
                        if part.get("message_id"):
                            message = await client.get_messages(
                                manager.settings.storage_channel,
                                message_ids=part["message_id"],
                            )
                            if (
                                message is None or getattr(message, "empty", False)
                            ) and (
                                record.cancel_event.is_set()
                                or context.get("cancel_requested")
                            ):
                                # A delete can succeed before its local acknowledgement.
                                # Absence completes cleanup, never a catalog upload.
                                part["deleted"] = True
                                active_parts.discard(part["index"])
                                in_flight.pop(part["index"], None)
                                await persist()
                                return
                        else:

                            async def before_dispatch():
                                await manager._check_destination_or_cancel(
                                    record, destination
                                )
                                if record.cancel_event.is_set() and not part.get(
                                    "send_started"
                                ):
                                    raise TransferCancelled("Transfer cancelled")
                                part["send_started"] = True
                                context["send_started"] = True
                                # The account, request identity and part plan must
                                # be saved before Telegram can publish the message:
                                # repeating them is what prevents a duplicate.
                                await persist()

                            async def progress(current, total):
                                if record.cancel_event.is_set() and not part.get(
                                    "send_started"
                                ):
                                    raise TransferCancelled("Transfer cancelled")
                                if not sidecar:
                                    in_flight[part["index"]] = min(
                                        current, part["size"]
                                    )
                                await report()

                            name = (
                                sidecar_name or "tgdrive-poster.jpg"
                                if sidecar
                                else (
                                    file_name
                                    if len(parts) == 1
                                    else (
                                        file_name[:180]
                                        + f".tgdrive-part-{part['index'] + 1:04d}"
                                        + f"-of-{len(parts):04d}"
                                    )
                                )
                            )
                            image_options = {}
                            if getattr(client, "supports_generated_thumbnails", False):
                                image_options["generate_thumbnail"] = False
                                if not sidecar and part["index"] == 0:
                                    image_options["preview_name"] = file_name
                            message = await client.send_staged(
                                manager.settings.storage_channel,
                                sidecar_path if sidecar else local_path,
                                file_name=name,
                                random_id=part["random_id"],
                                progress=progress,
                                offset=part["offset"],
                                size=part["size"],
                                expected_sha256=part["sha256"],
                                nonce=part.get("nonce"),
                                before_dispatch=before_dispatch,
                                **image_options,
                            )
                        if (
                            message is None
                            or type(getattr(message, "id", None)) is not int
                        ):
                            raise TransferError(
                                "Telegram did not confirm the storage message"
                            )
                        if part.get("message_id") and part["message_id"] != message.id:
                            raise TransferError(
                                "Telegram returned a different part message"
                            )
                        document = getattr(
                            getattr(message, "native", message), "document", None
                        )
                        document_id = getattr(document, "id", None)
                        if (
                            part.get("document_id") is not None
                            and document_id != part["document_id"]
                        ):
                            raise TransferError(
                                "Telegram part document identity changed"
                            )
                        if type(document_id) is int and document_id != 0:
                            part["document_id"] = document_id
                        part["message_id"] = message.id
                        if not sidecar and part["index"] == 0:
                            context["remote_message_id"] = message.id
                        if record.cancel_event.is_set() or context.get(
                            "cancel_requested"
                        ):
                            return
                        media = _media_from_message(message)
                        if (
                            media is None
                            or getattr(media, "file_size", part["size"]) != part["size"]
                        ):
                            raise TransferError(
                                "Telegram returned an unexpected part size"
                            )
                        part["confirmed"] = True
                        part.pop("retry_at", None)
                        in_flight.pop(part["index"], None)
                        active_parts.discard(part["index"])
                        if len(parts) > 1 and not sidecar:
                            # A retry must not send the finished parts of a large
                            # file again. One part is saved with the finished job.
                            await persist()
                        await report()
                        return
                except TransferCancelled:
                    active_parts.discard(part["index"])
                    in_flight.pop(part["index"], None)
                    if part.get("send_started"):
                        raise
                    return
                except (FloodWaitError, FloodPremiumWaitError) as exc:
                    active_parts.discard(part["index"])
                    in_flight.pop(part["index"], None)
                    deadline = time.time() + exc.seconds + 0.25
                    if getattr(exc, "tgdrive_channel_flood", False):
                        # Telegram paused sending, not this account's downloads.
                        context["channel_retry_at"] = deadline
                        await persist()
                        await manager.pool.defer_channel(deadline)
                    else:
                        part["retry_at"] = deadline
                        await persist()
                        await manager.pool.defer_client(part["sender"], deadline)
                    await report(waiting_phase="retry_wait")
                except TelegramConnectionError:
                    active_parts.discard(part["index"])
                    in_flight.pop(part["index"], None)
                    if not part.get("send_started") and not part.get("message_id"):
                        # No message dispatch occurred: another account can safely
                        # upload these same bytes without creating a duplicate.
                        part["sender"] = None
                        part.pop("retry_at", None)
                        if part["index"] == 0:
                            context.pop("sender", None)
                        capacity = await manager.pool.media_capacity(allow_users=True)
                        if capacity:
                            continue
                    raise
                except ClientPoolNotRunning, NoClientAvailable, MediaQueueFull:
                    active_parts.discard(part["index"])
                    in_flight.pop(part["index"], None)
                    if record.cancel_event.is_set() and not part.get("send_started"):
                        return
                    await report(waiting_phase="waiting_for_telegram")
                    await registry.update(
                        record.id,
                        error="Waiting for Telegram; retrying automatically. "
                        "Open Connections and Refresh to check the account and "
                        "storage-channel access.",
                        save=False,
                    )
                    await pause(1, sent=part.get("send_started"))

        cursor = 0

        async def worker():
            nonlocal cursor
            while cursor < len(parts):
                part = parts[cursor]
                cursor += 1
                await upload_part(part)

        preview_task = (
            asyncio.create_task(_generate_previews()) if needs_previews else None
        )
        storyboard_task = (
            asyncio.create_task(_generate_storyboard()) if needs_storyboard else None
        )
        workers = set()
        all_workers = set()
        try:
            while workers or cursor < len(parts):
                capacity = max(
                    1,
                    await manager.pool.media_capacity(allow_users=True),
                )
                target = min(capacity, len(workers) + len(parts) - cursor)
                for _ in range(max(0, target - len(workers))):
                    task = asyncio.create_task(worker())
                    workers.add(task)
                    all_workers.add(task)
                if not workers:
                    break
                done, workers = await asyncio.wait(
                    workers, timeout=1, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    task.result()
        except BaseException:
            for bg_task in (preview_task, storyboard_task):
                if bg_task is not None:
                    bg_task.cancel()
                    await asyncio.gather(bg_task, return_exceptions=True)
            for task in all_workers:
                task.cancel()
            await asyncio.gather(*all_workers, return_exceptions=True)
            raise
        try:
            if preview_task is not None:
                try:
                    thumbnail_bytes, poster_bytes, failures = await preview_task
                except Exception:
                    thumbnail_bytes = None
                    poster_bytes = None
                    failures = {"thumbnail": "generation_failed"}
                    if is_video:
                        failures["poster"] = "generation_failed"
                generated_any = False
                if thumbnail_bytes:
                    try:
                        await owned_worker(
                            _stage_image,
                            thumbnail_path,
                            thumbnail_bytes,
                            settings=manager.settings,
                            outstanding_bytes=staging_usage(manager)[1],
                        )
                        plan["thumbnail"] = _make_sidecar_plan(-2, thumbnail_bytes)
                        generated_any = True
                    except OSError, StorageUnavailable:
                        failures["thumbnail"] = "staging_failed"
                if poster_bytes:
                    try:
                        await owned_worker(
                            _stage_image,
                            poster_path,
                            poster_bytes,
                            settings=manager.settings,
                            outstanding_bytes=staging_usage(manager)[1],
                        )
                        plan["poster"] = _make_sidecar_plan(-1, poster_bytes)
                        generated_any = True
                    except OSError, StorageUnavailable:
                        failures["poster"] = "staging_failed"
                if generated_any:
                    plan["images_generated"] = True
                if failures:
                    plan["preview_failures"] = {
                        **(plan.get("preview_failures") or {}),
                        **failures,
                    }
            if storyboard_task is not None:
                try:
                    sb_status, sb_bytes, sb_meta = await storyboard_task
                except Exception:
                    sb_status, sb_bytes, sb_meta = "failed", None, None
                if sb_status == "ok" and sb_bytes and sb_meta:
                    try:
                        await owned_worker(
                            _stage_image,
                            storyboard_path,
                            sb_bytes,
                            settings=manager.settings,
                            outstanding_bytes=staging_usage(manager)[1],
                        )
                        plan["storyboard"] = _make_sidecar_plan(-3, sb_bytes, sb_meta)
                    except OSError, StorageUnavailable:
                        plan["preview_failures"] = {
                            **(plan.get("preview_failures") or {}),
                            "storyboard": "staging_failed",
                        }
                else:
                    # Recording short videos keeps regeneration from downloading
                    # them again just to measure them.
                    plan["preview_failures"] = {
                        **(plan.get("preview_failures") or {}),
                        "storyboard": (
                            "too_short"
                            if sb_status == "skipped"
                            else "generation_failed"
                        ),
                    }
                plan["storyboard_checked"] = True
        finally:
            if storyboard_task is not None and not storyboard_task.done():
                storyboard_task.cancel()
                await asyncio.gather(storyboard_task, return_exceptions=True)
        sidecar_results: dict[str, dict[str, Any]] = {}
        failures_map: dict[str, str] = dict(plan.get("preview_failures") or {})
        retry_until: float | None = None

        async def send_sidecar(sidecar, path, name) -> bool:
            """Send one optional preview; False means finish the file without it."""
            nonlocal retry_until
            delay = 0.0
            while True:
                try:
                    async with payload_timeout(15):
                        await upload_part(
                            sidecar, sidecar=True, sidecar_path=path, sidecar_name=name
                        )
                    return True
                except (
                    OSError,
                    RPCError,
                    TransferError,
                    TelegramConnectionError,
                    TimeoutError,
                    ValueError,
                ) as exc:
                    if not sidecar.get("send_started"):
                        return False
                    if (
                        record.cancel_event.is_set()
                        or context.get("cancel_requested")
                        or record.context is not context
                    ):
                        # Cancellation still owns a message Telegram may have stored.
                        raise
                    # The reply was lost or Telegram asked for a pause. Repeating the
                    # same random_id cannot duplicate a message that did arrive.
                    now = time.monotonic()
                    if retry_until is None:
                        retry_until = now + SIDECAR_RETRY_SECONDS
                    delay = max(2 * delay + 1, sidecar.get("retry_at", 0) - time.time())
                    if not _retry_after_restart(exc) or now + delay > retry_until:
                        return False
                await report(waiting_phase="retry_wait")
                with suppress(TimeoutError):
                    await asyncio.wait_for(record.cancel_event.wait(), delay)

        for kind, sidecar_path, sidecar_name in (
            ("thumbnail", thumbnail_path, "tgdrive-thumbnail.jpg"),
            ("poster", poster_path, "tgdrive-poster.jpg"),
            ("storyboard", storyboard_path, "tgdrive-storyboard.jpg"),
        ):
            sidecar = plan.get(kind)
            if not sidecar:
                continue
            if not await send_sidecar(sidecar, sidecar_path, sidecar_name):
                plan.pop(kind, None)
                failures_map[kind] = "upload_failed"
                plan["preview_failures"] = failures_map
                continue
            if sidecar.get("confirmed"):
                sidecar_results[kind] = sidecar

        async def finish_cancellation():
            nonlocal cleanup
            # The catalog, and a backup of it, may list these messages once adding
            # the file was tried. Keep them; nothing could bring them back.
            if not context.get("catalog_started"):
                await _cleanup_parts(manager, record, upload_effects(plan))
            cleanup = True
            raise TransferCancelled("Transfer cancelled")

        if record.cancel_event.is_set() or context.get("cancel_requested"):
            await finish_cancellation()
        if not all(p.get("confirmed") for p in parts):
            raise TransferError("Telegram has not confirmed every file part")
        manifest = [
            {
                key: p[key]
                for key in (
                    "index",
                    "offset",
                    "size",
                    "message_id",
                    "sha256",
                    "document_id",
                    "nonce",
                )
                if key in p
            }
            for p in parts
        ]
        sidecar_fields: dict[str, Any] = {
            kind: {
                key: doc[key]
                for key in (
                    "message_id",
                    "size",
                    "sha256",
                    "document_id",
                    "nonce",
                    *(STORYBOARD_META_KEYS if kind == "storyboard" else ()),
                )
                if key in doc
            }
            for kind, doc in sidecar_results.items()
        }
        if failures_map:
            sidecar_fields["preview_failures"] = failures_map
        # The folder can move while bytes travel; its identity stays the same.
        folder = context.get("destination_id")
        if folder is not None:
            destination = "/" if folder == ROOT_ID else "/" + folder
        # Read last: a WebDAV client may set the date while the file is on its way.
        facts = {
            key: context[key] for key in ("modified_at", "checksums") if key in context
        }
        webdav_fields: dict[str, Any] = {}
        if (webdav := context.get("webdav")) is not None:
            # Its client can rename, replace or delete a file that is on its way.
            file_name = context["name"]
            webdav_fields = {
                "identity": record.id,
                "replaces": webdav["replaces"],
                "trashed": webdav["trashed"],
            }
        from tgdrive.transfers.archives import check_exposure

        context["catalog_started"] = True
        try:
            # Inside, so that a vanished folder cancels like it does for add_file.
            await check_exposure(manager, record, destination)
            # The operation row in this transaction proves that the file exists, so
            # a restart needs no separate marker in the job.
            item = await asyncio.to_thread(
                manager.store.add_file,
                destination,
                file_name,
                manifest[0]["message_id"],
                size,
                operation_id=record.id,
                keep_both=True,
                parts=manifest,
                sha256=context["sha256"],
                **sidecar_fields,
                **facts,
                **webdav_fields,
            )
        except _DESTINATION_ERRORS:
            if not await asyncio.to_thread(manager._metadata_committed, record):
                context.pop("catalog_started")
            await manager._check_destination_or_cancel(record, destination)
            if record.cancel_event.is_set():
                await finish_cancellation()
            raise
        context.pop("catalog_started")
        context["metadata_committed"] = True
        context["catalog_revision"] = manager.store.revision
        cache_dir = preview_cache_dir(manager.settings.resolved_cache_dir)
        unsent: dict[str, bytes] = {}
        for kind, sidecar_path, maximum in (
            ("thumbnail", thumbnail_path, MAX_BYTES),
            ("poster", poster_path, MAX_POSTER_BYTES),
            ("storyboard", storyboard_path, MAX_STORYBOARD_BYTES),
        ):
            doc = sidecar_results.get(kind)
            if not doc and (
                kind == "storyboard" or failures_map.get(kind) != "upload_failed"
            ):
                continue
            content = await owned_worker(_read_image, sidecar_path, maximum)
            if content and not doc:
                unsent[kind] = content
            elif content and doc:
                with suppress(OSError):
                    await owned_worker(
                        save,
                        cache_dir,
                        manager.settings.storage_channel,
                        doc["message_id"],
                        content,
                        maximum=maximum,
                        storage_settings=manager.settings,
                        min_free_bytes=manager.settings.min_free_bytes,
                        outstanding_bytes=staging_usage(manager)[1],
                    )
        if unsent and manager.keep_previews is not None:
            await manager.keep_previews(item["id"], unsent)
        await manager._finish_committed_upload(record, local_path, size)
    except asyncio.CancelledError:
        # User cancellation before any message effect may safely release local bytes.
        # Startup settles interrupted uploads after their writers have stopped.
        if (
            record.cancel_event.is_set() or context.get("cancel_requested")
        ) and not context.get("send_started"):
            cleanup = True
        raise
    except TransferCancelled:
        # This path is reached only when there is no unpublished ambiguous effect.
        if context.get("send_started") and not cleanup:
            raise
        record.status = TransferStatus.CANCELLED
        record.phase = "cancelled"
        record.error = "Transfer cancelled"
        await persist()
        cleanup = True
    finally:
        if cleanup:
            await manager._release_upload(record, local_path)


async def _cleanup_parts(manager, record, parts):
    """Delete only journalled own messages and retain staging until confirmation."""
    await manager._verify_lineage(record)
    for part in parts:
        if not part.get("message_id") or part.get("deleted"):
            continue
        while not part.get("deleted"):
            remaining = (
                max(
                    part.get("retry_at", 0),
                    record.context.get("channel_retry_at", 0),
                )
                - time.time()
            )
            if remaining > 0:
                await manager.registry.update(record.id, phase="retry_wait")
                await asyncio.sleep(remaining)
            try:
                async with manager.pool.lease(
                    client_name=part["sender"],
                    allow_users=True,
                    media=True,
                ) as client:
                    await manager._verify_lineage(record)
                    if part.get("document_id") is not None:
                        before = await client.get_messages(
                            manager.settings.storage_channel,
                            message_ids=part["message_id"],
                        )
                        document = getattr(
                            getattr(before, "native", before), "document", None
                        )
                        observed = getattr(document, "id", None)
                        if before is not None and observed != part["document_id"]:
                            raise TransferError(
                                "Telegram part document identity changed"
                            )
                    await client.delete_messages(
                        manager.settings.storage_channel,
                        part["message_id"],
                    )
                    if callable(getattr(client, "get_messages", None)):
                        message = await client.get_messages(
                            manager.settings.storage_channel,
                            message_ids=part["message_id"],
                        )
                        if message is not None and not getattr(message, "empty", False):
                            raise TransferError(
                                "Telegram part deletion confirmation is incomplete"
                            )
                    part["deleted"] = True
                    part.pop("retry_at", None)
                    await manager.registry.persist(record)
            except FloodWaitError as exc:
                # Deletion FloodWait conservatively pauses channel writes.
                deadline = time.time() + exc.seconds + 0.25
                part["retry_at"] = deadline
                record.context["channel_retry_at"] = deadline
                await manager.registry.persist(record)
                await manager.pool.defer_channel(deadline)
                await manager.pool.defer_client(part["sender"], deadline)
            except ClientPoolNotRunning, NoClientAvailable, MediaQueueFull:
                await manager.registry.update(record.id, phase="waiting_for_telegram")
                await asyncio.sleep(1)

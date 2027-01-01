"""Browser uploads: bounded staging and resumable chunks, verified before use.

Offsets and checksums live in memory. A receipt is saved when it opens, every ten
seconds while a long upload arrives, at a planned stop, and when it ends. A saved
offset names only bytes that the disk has confirmed, so an upload continues from it
after a restart. The browser may have to send a little again, but never everything.
An upload that received every byte belongs to its job.
"""

from __future__ import annotations

import asyncio
import copy
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from weakref import WeakValueDictionary

from pymongo.errors import PyMongoError

from tgdrive.core import sizing
from tgdrive.core.concurrency import ResizableSemaphore, journalled, owned_worker
from tgdrive.core.errors import (
    DriveError,
    NotDirectoryError,
    NotFoundError,
    TrashedItemError,
    ValidationError,
)
from tgdrive.core.security import safe_name
from tgdrive.storage.client_facts import ContentDigests
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.store import (
    FolderUploadDestinationError,
    folder_upload_at_destination,
)
from tgdrive.transfers.staging import (
    StorageUnavailable,
    capture_staging,
    check_staging_capacity,
    reserve_staging,
)
from tgdrive.transfers.tasks import UPLOAD_RESTART_ERROR, TransferRecord
from tgdrive.web.schemas import FolderUploadMetadata

logger = logging.getLogger(__name__)
_worker = owned_worker

CHUNK_SIZE = 8 * 1024 * 1024
_ACTIVE = {"receiving", "queued", "cancelling"}
_SETTLED = {"finished", "cancelled", "failed"}
_ID = re.compile(r"[0-9a-f]{32}")
# After a crash the browser sends at most about this many seconds again.
_SAVE_SECONDS = 10.0
# The disk confirms bytes in steps of this size, so one step never takes long.
_SYNC_BYTES = 64 * 1024 * 1024
# Uploads up to this size are saved only when they open and at a planned stop.
_SMALL_UPLOAD_BYTES = 4 * CHUNK_SIZE
_STOP_SECONDS = 10.0
# An upload that restarts interrupt again and again replaces all earlier tries.
_MAX_REPLACED = 20
# An upload of unknown size reserves this much space ahead of its bytes.
_RESERVED_AHEAD = 8 * CHUNK_SIZE
_DATABASE_ERRORS = (DriveError, PyMongoError, DatabaseUnavailable)
_FOLDER_ERRORS = (
    NotFoundError,
    NotDirectoryError,
    TrashedItemError,
    ValidationError,
)
_FOLDER_UNAVAILABLE = (
    "The destination folder is unavailable. Restore it or cancel this upload."
)


def _request_content(
    name: str, parent_id: str, total_size: int, folder_upload: dict[str, Any] | None
) -> str:
    """Identify what one creation request asks for, without keeping its text."""
    folder_id = folder_upload.get("id") if folder_upload else None
    content = json.dumps([name, parent_id, total_size, folder_id])
    return hashlib.sha256(content.encode()).hexdigest()


@dataclass(slots=True)
class _Progress:
    """How far the disk and the database have confirmed a receipt."""

    synced: int = 0
    saved: int = -1  # Never.
    saved_at: float = 0.0


class UploadError(ValueError):
    def __init__(
        self, message: str, status: int = 409, *, code: str = "UPLOAD_ERROR"
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _receiving_failure(error: OSError) -> Exception:
    """What a failed write means for the browser."""
    if error.errno in {errno.ENOSPC, errno.EDQUOT}:
        return UploadError(
            "Upload storage filled while receiving data. "
            "Free disk space, then resume this upload.",
            507,
        )
    return error


class ResumableUploads:
    def __init__(self, settings: Any, manager: Any) -> None:
        self.settings = settings
        self.manager = manager
        self.root = settings.resolved_cache_dir / "receipts"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        settings.resolved_data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        from tgdrive.storage.mongo import for_settings

        backend = for_settings(settings)
        self._mongo_backend = backend
        self._mongo = backend.db.receipts
        self._items: dict[str, dict[str, Any]] = {}
        self._terminal_expiry: dict[str, float] = {}
        self._progress: dict[str, _Progress] = {}
        # Checksums of the bytes so far. They are not saved: after a restart the
        # check of the whole file makes them again.
        self._digests: dict[str, ContentDigests] = {}
        # Ended receipts whose last save failed. The next new upload saves them.
        self._unsaved: set[str] = set()
        for row in self._mongo.find({}):
            self._items[row["_id"]] = row["data"]
            if "purge_at" in row:
                self._terminal_expiry[row["_id"]] = row["purge_at"].timestamp()
        # The newest receipt of each creation request that a client may repeat.
        self._requests: dict[str, str] = {}
        requested = [item for item in self._items.values() if "request" in item]
        for item in sorted(requested, key=lambda item: item["created_at"]):
            self._remember_request(item)
        # Held contexts and waiting tasks own locks; idle entries retain no lock.
        self.locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self.slots = ResizableSemaphore(sizing.transfer_slots(settings))
        # Checking a large file reads all of it. This limit is separate from the one
        # for receiving bytes, so a check never holds up another upload's chunks.
        self._verifying = ResizableSemaphore(sizing.current().checksums)
        self._reconcile_lock = asyncio.Lock()
        self._pending: dict[str, dict[str, Any]] = {}
        self._reconcile_finished()
        # Uploads whose job may continue, until startup has checked their bytes.
        self.accepted_on_open: set[str] = set()
        self._interrupted_on_open: set[str] = set()
        # Receipts that continue, until their kept bytes match their checksums.
        self._unchecked: set[str] = set()
        for identity, item in self._items.items():
            if item["state"] in _ACTIVE:
                record = self._existing_job(identity)
                if record is not None and record.accepted_upload:
                    self.accepted_on_open.add(identity)
                elif record is not None or not self._continue_receiving(identity):
                    self._interrupted_on_open.add(identity)
        self._interrupted_recorded: set[str] = set()

    def _continue_receiving(self, identity: str) -> bool:
        """Keep a receipt from before the restart whose saved bytes are still here."""
        item = self._items[identity]
        if (
            item["state"] != "receiving"
            or item.get("webdav")  # Its client starts again from the first byte.
            or item["expires_at"] <= time.time()
            or not _ID.fullmatch(identity)
        ):
            return False
        offset = item["offset"]
        path = self.root / (identity + ".part")
        try:
            data = path.lstat()
            if not stat.S_ISREG(data.st_mode) or data.st_size < offset:
                return False
            # The disk never confirmed the bytes after the saved offset.
            os.truncate(path, offset)
        except OSError:
            return False
        self._progress[identity] = _Progress(offset, offset, time.monotonic())
        if offset:
            self._unchecked.add(identity)
        return True

    async def _check_kept(self, upload_id: str) -> None:
        """Compare the bytes of a continued receipt with their checksums, once.

        Another or a damaged file costs one read here. Found only after the last
        byte, it would cost the whole upload.
        """
        if upload_id not in self._unchecked:
            return

        def check() -> None:
            try:
                with (self.root / (upload_id + ".part")).open("rb") as handle:
                    self._check_chunks(item, handle)
            except (UploadError, OSError) as exc:
                logger.warning(
                    "Staged bytes changed during the restart id=%s reason=%s; "
                    "upload the file again",
                    upload_id,
                    type(exc).__name__,
                )
                self._interrupted_on_open.add(upload_id)
            self._unchecked.discard(upload_id)

        async with self.locks.setdefault(upload_id, asyncio.Lock()):
            item = self.get_unchecked(upload_id)
            if item["state"] != "receiving":
                self._unchecked.discard(upload_id)
            if upload_id in self._unchecked:
                async with self._verifying:
                    await owned_worker(check)
        if upload_id in self._interrupted_on_open:
            # The browser sends the file again now and needs this space for it.
            await self.settle_interrupted()

    def owns_interrupted(self, identity: str) -> bool:
        return identity in self._interrupted_on_open

    def settle_accepted(self, identity: str, *, keep: bool) -> None:
        """Let a job from before the restart continue, or end it as interrupted."""
        if identity in self.accepted_on_open:
            self.accepted_on_open.discard(identity)
            if not keep:
                self._interrupted_on_open.add(identity)

    async def settle_interrupted(self, *, report_failures: bool = True) -> None:
        """Fail receipts left by a restart and release their staging.

        Receipts whose staging cannot be removed keep their reservation, so the
        governor calls this again until cleanup succeeds.
        """
        for identity in tuple(self._interrupted_on_open):
            item = self.get_unchecked(identity)
            if item["state"] in _ACTIVE:
                # Record the failure once: a retry must not restore a history row
                # that expired while cleanup was still pending.
                if identity not in self._interrupted_recorded:
                    await self._record_interrupted(item)
                    self._interrupted_recorded.add(identity)
                if not await self._discard_interrupted(
                    identity, report_failures=report_failures
                ):
                    continue
            self._interrupted_on_open.discard(identity)
            self._interrupted_recorded.discard(identity)
            self.manager.registry.upload_staging_reclaimed(identity)

    async def _record_interrupted(self, item: dict[str, Any]) -> None:
        identity = item["id"]
        if self._existing_job(identity) is not None:
            await self.manager.registry.fail_interrupted_upload(identity)
            return
        if item.get("webdav"):
            return  # Its client saw the upload fail and shows that itself.
        context = dict(
            kind="upload",
            name=item.get("name") or "Upload",
            destination=item.get("parent_id") or "/",
            destination_id=item.get("parent_node_id"),
            local_path=str(self.root / (identity + ".part")),
        )
        if item.get("folder_upload") is not None:
            context["folder_upload"] = item["folder_upload"]
        await self.manager.registry.fail_interrupted_upload(
            identity,
            receipt_record=TransferRecord(
                id=identity,
                phase="interrupted",
                current=item["offset"],
                total=item["total_size"],
                context=context,
            ),
        )

    async def _discard_interrupted(
        self, identity: str, *, report_failures: bool
    ) -> bool:
        from tgdrive.transfers.multipart_transfer import discard_upload_stage

        async with self.locks.setdefault(identity, asyncio.Lock()):
            item = self.get_unchecked(identity)
            if item["state"] not in _ACTIVE:
                return True
            path = self.root / (identity + ".part")
            try:
                await owned_worker(discard_upload_stage, path, self.root)
            except OSError:
                if report_failures:
                    logger.warning(
                        "Could not reclaim interrupted receipt staging id=%s; "
                        "TGDrive will retry cleanup",
                        identity,
                    )
                return False
            record = self._existing_job(identity)
            saved = record is not None and str(record.status) == "completed"
            item["state"] = "finished" if saved else "failed"
            await owned_worker(self._save, item)
            return True

    def close(self) -> None:
        """The shared MongoDB backend owns its connection lifecycle."""

    def _all(self):
        self._prune_terminal()
        # Pending receipts reserve space before their first worker await,
        # including for URL/multipart admissions sharing the same budget.
        items = dict(self._pending)
        items.update(self._items)
        return copy.deepcopy(list(items.values()))

    def reservations(self):
        self._prune_terminal()
        items = self._pending.copy()
        items.update(self._items.copy())
        return [
            {key: item[key] for key in ("id", "state", "total_size", "offset")}
            for item in items.values()
            if item["state"] in _ACTIVE
        ]

    def _prune_terminal(self, upload_id: str | None = None) -> None:
        """Expire only settled cached receipts, using their durable TTL deadline."""
        now = time.time()
        if upload_id is None:
            candidates = tuple(self._terminal_expiry.items())
        else:
            deadline = self._terminal_expiry.get(upload_id)
            candidates = () if deadline is None else ((upload_id, deadline),)
        for upload_id, deadline in candidates:
            if (
                deadline > now
                or upload_id in self._pending
                or self.locks.get(upload_id) is not None
                or self._items[upload_id]["state"] not in _SETTLED
            ):
                continue
            record = self._existing_job(upload_id)
            if record is not None:
                settled = str(record.status) in {"completed", "cancelled"} or (
                    self._items[upload_id]["state"] == "failed"
                    and record.requires_new_upload
                )
                if not settled or (record.task is not None and not record.task.done()):
                    continue
            item = self._items.pop(upload_id)
            request = item.get("request")
            if request and self._requests.get(request["key"]) == upload_id:
                del self._requests[request["key"]]
            del self._terminal_expiry[upload_id]
            self._progress.pop(upload_id, None)
            self._digests.pop(upload_id, None)

    def _save(self, item: dict[str, Any]) -> None:
        from datetime import UTC, datetime

        saved = self._confirmed(item) if item["state"] == "receiving" else item
        document = {"_id": item["id"], "data": saved}
        if item["state"] in _SETTLED:
            purge_at = time.time() + 86400
            if item["state"] != "failed":
                purge_at = max(item["expires_at"], purge_at)
            document["purge_at"] = datetime.fromtimestamp(purge_at, UTC)
        self._mongo_backend.write(
            self._mongo, "replace_one", {"_id": item["id"]}, document, upsert=True
        )
        if "purge_at" in document:
            self._terminal_expiry[item["id"]] = document["purge_at"].timestamp()
            self._digests.pop(item["id"], None)
        else:
            self._terminal_expiry.pop(item["id"], None)
        progress = self._progress_of(item["id"])
        progress.saved, progress.saved_at = saved["offset"], time.monotonic()
        self._unsaved.discard(item["id"])
        self._items[item["id"]] = copy.deepcopy(item)

    def _progress_of(self, upload_id: str) -> _Progress:
        return self._progress.setdefault(upload_id, _Progress())

    def _confirmed(self, item: dict[str, Any]) -> dict[str, Any]:
        """The receipt with only the bytes that the disk has confirmed."""
        synced = self._progress_of(item["id"]).synced
        if synced >= item["offset"]:
            return item
        chunks = [chunk for chunk in item["checksums"] if chunk["offset"] < synced]
        return item | {"offset": synced, "checksums": chunks}

    def _remember_request(self, item: dict[str, Any]) -> None:
        if request := item.get("request"):
            self._requests[request["key"]] = item["id"]

    def _existing_job(self, upload_id: str) -> Any | None:
        try:
            return self.manager.registry.get(upload_id).committed
        except KeyError:
            return None

    def _reconcile_finished(self) -> None:
        for item in self._all():
            if item["state"] not in _ACTIVE:
                continue
            record = self._existing_job(item["id"])
            if record is None:
                continue
            if str(record.status) in {"completed", "cancelled"}:
                path = self.root / (item["id"] + ".part")
                path.unlink(missing_ok=True)
                item["state"] = (
                    "cancelled" if str(record.status) == "cancelled" else "finished"
                )
                self._save(item)
            elif item["state"] == "receiving":
                # The saved job proves that it owns the bytes; no save is needed.
                self._items[item["id"]]["state"] = "queued"

    def get_unchecked(self, upload_id: str) -> dict[str, Any]:
        if not isinstance(upload_id, str) or not _ID.fullmatch(upload_id):
            raise UploadError("Upload session not found", 404)
        self._prune_terminal(upload_id)
        item = copy.deepcopy(self._items.get(upload_id))
        if item is None:
            raise UploadError("Upload session not found", 404)
        if item.get("id") != upload_id or item.get("state") not in _ACTIVE | _SETTLED:
            raise UploadError("Stored upload session is invalid", 500)
        return item

    def _destination(self, item: dict[str, Any]) -> str:
        try:
            binding = self.manager.store.upload_destination(
                item["parent_id"],
                directory_id=item.get("parent_node_id"),
            )
        except DriveError as exc:
            raise UploadError(_FOLDER_UNAVAILABLE) from exc
        item.update(parent_node_id=binding["id"], parent_id=binding["path"])
        if folder_upload := item.get("folder_upload"):
            item["folder_upload"] = folder_upload_at_destination(
                folder_upload, binding["path"]
            )
        return binding["path"]

    def _open_item(self, upload_id: str) -> dict[str, Any]:
        """A receipt that can still take bytes or be completed."""
        item = self.get_unchecked(upload_id)
        if item["state"] == "failed" or upload_id in self._interrupted_on_open:
            raise UploadError(UPLOAD_RESTART_ERROR, 410, code="UPLOAD_INTERRUPTED")
        return item

    def _expired(self, item: dict[str, Any]) -> bool:
        return (
            item["state"] == "receiving"
            and item["expires_at"] <= time.time()
            and self._existing_job(item["id"]) is None
        )

    async def _active_item(self, upload_id: str) -> dict[str, Any]:
        """Read a receipt from memory; the caller holds its lock."""
        item = self._open_item(upload_id)
        if self._expired(item):
            await owned_worker(self._cancel_receiving, item)
            raise UploadError("Upload session expired. Select the file again.", 410)
        return item

    def get(self, upload_id: str) -> dict[str, Any]:
        # Server callers hold the receipt lock through any expiry cleanup.
        item = self._open_item(upload_id)
        # Inspection remains available when a folder is trashed/deleted, so owners
        # can cancel the receipt; complete and the catalog enforce the binding.
        with suppress(UploadError):
            self._destination(item)
        if item["state"] == "receiving" and item["expires_at"] <= time.time():
            record = self._existing_job(upload_id)
            if record is not None:
                item["state"] = {
                    "completed": "finished",
                    "cancelled": "cancelled",
                }.get(str(record.status), "queued")
                return item
            self._cancel_receiving(item)
            raise UploadError("Upload session expired. Select the file again.", 410)
        return item

    async def inspect(self, upload_id: str) -> dict[str, Any]:
        await self._check_kept(upload_id)
        async with self.locks.setdefault(upload_id, asyncio.Lock()):
            return await owned_worker(self.get, upload_id)

    def path(self, upload_id: str) -> Path:
        self.get_unchecked(upload_id)
        return self.root / (upload_id + ".part")

    def create(
        self,
        name: str,
        parent_id: str,
        total_size: int,
        *,
        folder_upload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self._reconcile_finished()
        for item in self._all():
            lock = self.locks.get(item["id"])
            if (
                item["id"] not in self._pending
                and item["state"] == "receiving"
                and item["expires_at"] <= time.time()
                and (lock is None or not lock.locked())
            ):
                self._cancel_receiving(item)
        item = self._prepare(name, parent_id, total_size, folder_upload)
        with self._reserve(item) as remaining:
            self._open_receipt(item, outstanding_bytes=remaining)
        return item

    def _prepare(
        self,
        name: str,
        parent_id: str,
        total_size: int,
        folder_upload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if type(total_size) is not int or total_size <= 0:
            raise UploadError("File size must be a positive integer", 422)
        if total_size > self.settings.upload_limit:
            raise UploadError("File exceeds the configured upload limit", 413)
        if folder_upload is not None:
            try:
                folder_upload = FolderUploadMetadata.model_validate(
                    folder_upload
                ).model_dump()
            except ValueError:
                raise UploadError("Invalid folder upload metadata", 422) from None
            try:
                binding, folder_upload = self.manager.store.bind_folder_upload(
                    parent_id, folder_upload
                )
            except FolderUploadDestinationError as exc:
                raise UploadError(str(exc), 422) from exc
        else:
            binding = self.manager.store.upload_destination(parent_id)
        upload_id = secrets.token_hex(16)
        item = {
            "id": upload_id,
            "name": safe_name(name),
            "parent_id": binding["path"],
            "parent_node_id": binding["id"],
            "total_size": total_size,
            "offset": 0,
            "checksums": [],
            "chunk_size": CHUNK_SIZE,
            "state": "receiving",
            "created_at": time.time(),
            "expires_at": time.time() + self.settings.upload_session_ttl_seconds,
        }
        if folder_upload is not None:
            item["folder_upload"] = folder_upload
        return item

    @contextmanager
    def _reserve(self, item: dict[str, Any]) -> Iterator[int]:
        # Settings and shared reservations may change during catalog lookup.
        if item["total_size"] > self.settings.upload_limit:
            raise UploadError("File exceeds the configured upload limit", 413)
        upload_id = item["id"]

        def publish(_size: int) -> None:
            self._pending[upload_id] = item

        try:
            remaining = reserve_staging(
                self.settings, self.manager, item["total_size"], publish, receipts=self
            )
        except StorageUnavailable as exc:
            raise UploadError(str(exc), exc.status) from None
        try:
            yield remaining
        finally:
            self._pending.pop(upload_id, None)

    def _open_receipt(self, item: dict[str, Any], *, outstanding_bytes=0) -> None:
        try:
            check_staging_capacity(
                self.settings,
                self.root,
                item["total_size"],
                outstanding_bytes=outstanding_bytes,
            )
        except StorageUnavailable as error:
            raise UploadError(str(error), error.status) from error
        upload_id = item["id"]
        path = self.root / (upload_id + ".part")
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        self._remember_request(item)
        try:
            self._save(item)
        except BaseException:
            # A lost acknowledgement is not evidence of rollback. Keep the
            # file and reservation until expiry/reconciliation; a committed
            # cloud receipt must never point at a file we just deleted.
            self._items[upload_id] = copy.deepcopy(item)
            raise
        logger.debug(
            "Device receipt opened id=%s bytes=%s", upload_id, item["total_size"]
        )

    async def _save_ended(self) -> None:
        """Save the end of receipts whose earlier save failed."""
        for upload_id in tuple(self._unsaved):
            item = self._items.get(upload_id)
            if item is None:
                self._unsaved.discard(upload_id)
                continue
            await owned_worker(self._save, copy.deepcopy(item))

    async def _reconcile_for_creation(self) -> None:
        await self._save_ended()
        for snapshot in self.reservations():
            upload_id = snapshot["id"]
            if upload_id in self._pending:
                continue
            lock = self.locks.setdefault(upload_id, asyncio.Lock())
            if lock.locked():
                # An active append/complete/cancel owns this receipt's state.
                continue
            async with lock:
                item = self.get_unchecked(upload_id)
                record = self._existing_job(upload_id)
                state = item["state"]
                if record is not None and str(record.status) in {
                    "completed",
                    "cancelled",
                }:
                    item["state"] = (
                        "cancelled" if str(record.status) == "cancelled" else "finished"
                    )
                elif (
                    record is None
                    and item["state"] == "receiving"
                    and item["expires_at"] <= time.time()
                ):
                    item["state"] = "cancelled"
                if item["state"] == state:
                    # Active jobs release their own receipt. Saving a queued
                    # snapshot here could race that synchronous terminal save.
                    continue

                def reconcile(
                    item: dict[str, Any] = item, upload_id: str = upload_id
                ) -> None:
                    if item["state"] in {"finished", "cancelled"}:
                        (self.root / (upload_id + ".part")).unlink(missing_ok=True)
                    self._save(item)

                # Job inspection and receipt locking stay on the event loop;
                # only immutable receipt work reaches the cloud worker.
                await owned_worker(reconcile)

    async def create_async(
        self,
        name: str,
        parent_id: str,
        total_size: int,
        *,
        folder_upload: dict[str, Any] | None = None,
        request_key: str | None = None,
        replaces: str | None = None,
        modified_at: str | None = None,
        webdav: bool = False,
    ) -> dict[str, Any]:
        """Open a receipt. Repeating a request with its key returns the same one.

        ``replaces`` names the receipt of the same file that a restart ended.
        ``modified_at`` is the file's own date. A ``webdav`` client keeps its exact
        file name and never resumes a receipt.
        """
        ended = [replaces] if replaces else []
        if earlier := self._items.get(replaces or ""):
            ended += earlier.get("replaces", ())
        ended = ended[:_MAX_REPLACED]
        if request_key is None:
            return await self._create(
                name,
                parent_id,
                total_size,
                folder_upload,
                replaces=ended,
                modified_at=modified_at,
                webdav=webdav,
            )
        request = {
            "key": request_key,
            "content": _request_content(name, parent_id, total_size, folder_upload),
        }
        async with self.locks.setdefault(request_key, asyncio.Lock()):
            return await self._requested(request) or await self._create(
                name,
                parent_id,
                total_size,
                folder_upload,
                request,
                ended,
                modified_at,
            )

    async def _requested(self, request: dict[str, str]) -> dict[str, Any] | None:
        """The receipt that this request opened before, while it can still be used."""
        upload_id = self._requests.get(request["key"])
        if upload_id is None:
            return None
        await self._check_kept(upload_id)
        async with self.locks.setdefault(upload_id, asyncio.Lock()):
            item = copy.deepcopy(self._items.get(upload_id))
            if item is None:
                return None
            if item["request"]["content"] != request["content"]:
                raise UploadError(
                    "This request ID was already used for a different upload",
                    code="UPLOAD_REQUEST_CONFLICT",
                )
            if (
                item["state"] in {"cancelled", "failed"}
                or upload_id in self._interrupted_on_open
            ):
                return None
            if self._expired(item):
                await owned_worker(self._cancel_receiving, item)
                return None
            if item["state"] == "receiving" and self._progress_of(upload_id).saved < 0:
                # Its first save had no answer, so a restart might not know it.
                await owned_worker(self._save, item)
            return item

    async def _create(
        self,
        name: str,
        parent_id: str,
        total_size: int,
        folder_upload: dict[str, Any] | None,
        request: dict[str, str] | None = None,
        replaces: Sequence[str] = (),
        modified_at: str | None = None,
        webdav: bool = False,
    ) -> dict[str, Any]:
        # Refuse before the browser sends any bytes, not after all of them.
        self.manager.registry.require_room(
            waiting=sum(item["state"] == "receiving" for item in self.reservations())
        )
        async with self._reconcile_lock:
            await self._reconcile_for_creation()
        item = await _worker(
            self._prepare,
            name,
            parent_id,
            total_size,
            copy.deepcopy(folder_upload),
        )
        if request is not None:
            item["request"] = request
        if replaces:
            item["replaces"] = list(replaces)
        if modified_at is not None:
            item["modified_at"] = modified_at
        if webdav:
            item |= {"name": name, "webdav": True}
        with self._reserve(item) as remaining:
            await owned_worker(
                lambda: self._open_receipt(item, outstanding_bytes=remaining)
            )
        return item

    def ensure_receiving(self, upload_id: str) -> None:
        """Fail fast before reading a chunk body if the receipt is closed."""
        item = self._open_item(upload_id)
        if item["state"] != "receiving":
            raise UploadError(
                "This upload no longer accepts chunks", code="UPLOAD_CLOSED"
            )

    async def resize(self, upload_id: str, received: int, *, ended: bool) -> None:
        """Set the size of an upload that did not announce one.

        ``received`` counts its bytes including the next chunk. Until the last one it
        reserves some space ahead, like an upload that names its size at the start.
        """
        async with self.locks.setdefault(upload_id, asyncio.Lock()):
            item = await self._active_item(upload_id)
            if item["state"] != "receiving" or received < item["offset"]:
                raise UploadError(
                    "This upload no longer accepts chunks", code="UPLOAD_CLOSED"
                )
            limit = self.settings.upload_limit
            if received > limit - (not ended):
                raise UploadError("File exceeds the configured upload limit", 413)
            if not ended and received + CHUNK_SIZE <= item["total_size"]:
                return

            def publish(size: int) -> None:
                self._items[upload_id] = item | {"total_size": size}

            if ended:
                publish(received)  # Never more than is reserved already.
                return
            for ahead in (_RESERVED_AHEAD, CHUNK_SIZE):
                try:
                    reserve_staging(
                        self.settings,
                        self.manager,
                        min(limit, received + ahead),
                        publish,
                        receipts=self,
                        exclude=upload_id,
                        written=item["offset"],
                    )
                    return
                except StorageUnavailable as exc:
                    refused = UploadError(str(exc), exc.status)
            raise refused

    async def append(
        self, upload_id: str, offset: int, body: bytes | bytearray
    ) -> dict[str, Any]:
        """Store the next chunk. Receiving never waits for uploads to Telegram."""
        await self._check_kept(upload_id)
        async with self.slots, self.locks.setdefault(upload_id, asyncio.Lock()):
            item = await self._active_item(upload_id)
            if item["state"] != "receiving":
                raise UploadError(
                    "This upload no longer accepts chunks", code="UPLOAD_CLOSED"
                )
            if type(offset) is not int or offset != item["offset"]:
                raise UploadError(
                    "Upload offset changed. Read the current offset and resume.",
                    code="UPLOAD_OFFSET_CHANGED",
                )
            if (
                not body
                or len(body) > CHUNK_SIZE
                or offset + len(body) > item["total_size"]
            ):
                raise UploadError("Invalid upload chunk length", 413)
            if len(body) != CHUNK_SIZE and offset + len(body) != item["total_size"]:
                raise UploadError(
                    "Only the last chunk may be smaller than chunk_size", 422
                )
            path = self.root / (upload_id + ".part")
            # Capture live journals on the event loop; the disk worker receives
            # only an immutable copy, excluding this receipt.
            claims = capture_staging(self.manager, receipts=self, exclude=upload_id)

            def write() -> str:
                if not path.exists() or path.stat().st_size < offset:
                    raise UploadError(
                        "Staged bytes are missing. Cancel and select the file again."
                    )
                try:
                    check_staging_capacity(
                        self.settings,
                        self.root,
                        item["total_size"] - offset,
                        outstanding_bytes=claims.measure()[1],
                    )
                except StorageUnavailable as error:
                    raise UploadError(str(error), error.status) from error
                with path.open("r+b") as handle:
                    # Drop bytes that an earlier, failed write left behind.
                    handle.truncate(offset)
                    handle.seek(offset)
                    handle.write(body)
                if offset == 0:
                    self._digests[upload_id] = ContentDigests()
                digests = self._digests.get(upload_id)
                if digests is not None:
                    if digests.size == offset:
                        digests.update(body)
                    else:  # A chunk was written before but not counted.
                        del self._digests[upload_id]
                return hashlib.sha256(body).hexdigest()

            work = asyncio.get_running_loop().run_in_executor(None, write)
            cancelled = False
            while True:
                try:
                    checksum = await asyncio.shield(work)
                    break
                except OSError as exc:
                    raise _receiving_failure(exc) from None
                except asyncio.CancelledError:
                    if work.cancelled():
                        raise
                    # Repeated disconnect/shutdown cancellation still cannot
                    # release this lock while an OS write is in progress.
                    cancelled = True
            item["checksums"].append(
                {"offset": offset, "size": len(body), "sha256": checksum}
            )
            item["offset"] = offset + len(body)
            item["expires_at"] = time.time() + self.settings.upload_session_ttl_seconds
            self._items[upload_id] = item
            if cancelled:
                raise asyncio.CancelledError
            await self._keep_progress(item)
            return copy.deepcopy(item)

    async def _keep_progress(self, item: dict[str, Any]) -> None:
        """Let a long upload survive a crash, without a save for every chunk."""
        if (
            item["total_size"] <= _SMALL_UPLOAD_BYTES
            or item["offset"] == item["total_size"]  # Completion follows at once.
        ):
            return
        progress = self._progress_of(item["id"])
        now = time.monotonic()
        save = now - progress.saved_at >= _SAVE_SECONDS
        if not save and item["offset"] - progress.synced < _SYNC_BYTES:
            return
        if save:
            progress.saved_at = now
        try:
            await self._confirm(item, save=save)
        except _DATABASE_ERRORS as exc:
            # The bytes are staged and counted. The next save includes them. It has
            # its full distance, because each attempt can wait for a timeout.
            progress.saved_at = time.monotonic()
            logger.warning(
                "Could not save upload progress id=%s reason=%s",
                item["id"],
                type(exc).__name__,
            )
        except OSError as exc:
            raise _receiving_failure(exc) from None

    async def _confirm(self, item: dict[str, Any], *, save: bool) -> None:
        """Wait until the disk has the received bytes; then the offset may be saved."""
        upload_id = item["id"]
        progress = self._progress_of(upload_id)

        def confirm() -> None:
            try:
                with (self.root / (upload_id + ".part")).open("r+b") as handle:
                    os.fsync(handle.fileno())
            except OSError:
                # The system reports a lost write once, so a later success would
                # prove nothing. The browser sends everything unconfirmed again.
                self._items[upload_id] = copy.deepcopy(self._confirmed(item))
                raise
            progress.synced = item["offset"]
            if save:
                self._save(item)

        await owned_worker(confirm)

    async def save_progress(self) -> None:
        """Before a planned stop, save exactly how much of each upload arrived."""
        waiting = [
            upload_id
            for upload_id, item in self._items.items()
            if item["state"] == "receiving"
            and upload_id not in self._interrupted_on_open
            and item["offset"] > self._progress_of(upload_id).saved
        ]
        # A receipt in use may be busy with a long check; the others come first.
        waiting.sort(key=lambda upload_id: self.locks.get(upload_id) is not None)
        saved = 0
        try:
            async with asyncio.timeout(_STOP_SECONDS):
                for upload_id in waiting:
                    async with self.locks.setdefault(upload_id, asyncio.Lock()):
                        item = self.get_unchecked(upload_id)
                        if item["state"] != "receiving":
                            continue
                        try:
                            await self._confirm(item, save=True)
                            saved += 1
                        except OSError as exc:
                            logger.warning(
                                "Could not keep upload progress id=%s reason=%s",
                                upload_id,
                                type(exc).__name__,
                            )
        except (TimeoutError, *_DATABASE_ERRORS) as exc:
            logger.warning(
                "Some uploads continue from an earlier position after the restart: %s",
                type(exc).__name__,
            )
        if saved:
            logger.info("Saved the position of %s unfinished uploads", saved)

    def received_checksums(self, upload_id: str) -> dict[str, str] | None:
        """MD5 and SHA-1 of everything that arrived, if no restart was between."""
        digests, item = self._digests.get(upload_id), self._items.get(upload_id)
        if digests is None or item is None or digests.size != item["offset"]:
            return None
        return digests.result()

    @staticmethod
    def _check_chunks(
        item: dict[str, Any], handle: BinaryIO, digests: ContentDigests | None = None
    ) -> str:
        """Compare staged bytes with the received ones; return their checksum."""
        expected_offset = 0
        whole = hashlib.sha256()
        single = len(item["checksums"]) == 1
        for chunk in item["checksums"]:
            if (
                chunk["offset"] != expected_offset
                or not 0 < chunk["size"] <= CHUNK_SIZE
            ):
                raise UploadError("Upload checksum journal is inconsistent")
            content = handle.read(chunk["size"])
            if (
                len(content) != chunk["size"]
                or hashlib.sha256(content).hexdigest() != chunk["sha256"]
            ):
                raise UploadError("Staged file checksum failed. Select the file again.")
            expected_offset += len(content)
            if digests is not None:
                digests.update(content)
            if not single:
                whole.update(content)
        if expected_offset != item["offset"]:
            raise UploadError("Upload checksum journal is incomplete")
        return item["checksums"][0]["sha256"] if single else whole.hexdigest()

    @classmethod
    def _verify(
        cls, item: dict[str, Any], path: Path, digests: ContentDigests | None = None
    ) -> str:
        """Check a file whose bytes have all arrived; return its checksum."""
        if (
            not path.is_file()
            or not item["offset"] == item["total_size"] == path.stat().st_size
        ):
            raise UploadError(
                "Staged bytes are missing or incomplete. Select the file again."
            )
        with path.open("r+b") as handle:
            checksum = cls._check_chunks(item, handle, digests)
            # The browser may leave now, so the bytes must survive a power loss.
            os.fsync(handle.fileno())
        return checksum

    def check_staged(self, upload_id: str) -> None:
        """Check a staged file against a receipt that lists all of its chunks."""
        item = self._items.get(upload_id)
        if item is not None and item["offset"] == item["total_size"]:
            self._verify(item, self.root / (upload_id + ".part"))

    @journalled
    async def complete(
        self, upload_id: str, *, webdav: dict[str, Any] | None = None
    ) -> Any:
        await self._check_kept(upload_id)
        started = time.monotonic()
        async with self.locks.setdefault(upload_id, asyncio.Lock()):
            item = await self._active_item(upload_id)
            if item["state"] in {"cancelled", "cancelling"}:
                raise UploadError("Upload was cancelled")
            existing = self._existing_job(upload_id)
            if existing is not None:
                if item["state"] == "receiving":
                    self._items[upload_id]["state"] = "queued"
                return existing
            if item["state"] == "finished":
                raise UploadError("Completed upload history expired", 410)
            if item["offset"] != item["total_size"]:
                raise UploadError("Upload is incomplete")
            verification_started = time.monotonic()
            verification = asyncio.create_task(self._verify_staged(item))
            cancelled = False
            while True:
                try:
                    checksum, checksums = await asyncio.shield(verification)
                    break
                except asyncio.CancelledError:
                    if verification.cancelled():
                        raise  # The event loop is closing; waiting would never end.
                    # All bytes already belong to the server. A browser leaving
                    # during verification must not strand a complete receipt, or
                    # release its lock while its disk worker is still reading.
                    cancelled = True
                except UploadError:
                    logger.warning(
                        "Device upload verification failed id=%s bytes=%s; "
                        "cancel this receipt and upload the original file again",
                        upload_id,
                        item["total_size"],
                    )
                    raise
            verification_seconds = time.monotonic() - verification_started
            # From here the job owns the bytes, also after a restart. This is not
            # saved: the saved job proves that the receipt was handed over.
            self._items[upload_id]["state"] = "queued"
            try:
                record = await self.manager.enqueue_upload(
                    self.path(upload_id),
                    item["parent_id"],
                    item["name"],
                    item["total_size"],
                    transfer_id=upload_id,
                    destination_id=item["parent_node_id"],
                    sha256=checksum,
                    checksums=checksums,
                    modified_at=item.get("modified_at"),
                    **({} if webdav is None else {"webdav": webdav}),
                    **(
                        {"folder_upload": copy.deepcopy(item["folder_upload"])}
                        if item.get("folder_upload") is not None
                        else {}
                    ),
                )
            except BaseException as exc:
                if self._existing_job(upload_id) is None:
                    self._items[upload_id]["state"] = "receiving"
                if isinstance(exc, _FOLDER_ERRORS):
                    raise UploadError(_FOLDER_UNAVAILABLE) from exc
                raise
            accepted = {"parent_id": record.context["destination"]}
            if "folder_upload" in item:
                accepted["folder_upload"] = record.context["folder_upload"]
            self._items[upload_id].update(accepted)
            logger.info(
                "Device upload accepted id=%s job_id=%s bytes=%s "
                "receipt_age_seconds=%s "
                "verify_seconds=%.3f handoff_seconds=%.3f",
                upload_id,
                record.id,
                item["total_size"],
                (
                    f"{max(0.0, time.time() - item['created_at']):.3f}"
                    if type(item.get("created_at")) in (int, float)
                    else "unknown"
                ),
                verification_seconds,
                time.monotonic() - started,
            )
            await self._mark_replaced(item.get("replaces", ()), record)
            if cancelled:
                raise asyncio.CancelledError
            return record

    async def _mark_replaced(self, ended: Sequence[str], record: Any) -> None:
        """The failed tries of an accepted file need no attention any more."""
        for identity in ended:
            try:
                await self.manager.registry.mark_replaced(identity, record)
            except _DATABASE_ERRORS as exc:
                # The file itself is safe; its old row only keeps showing Failed.
                logger.warning(
                    "Could not mark an interrupted upload as sent again id=%s "
                    "reason=%s",
                    identity,
                    type(exc).__name__,
                )

    async def _verify_staged(self, item: dict[str, Any]) -> tuple[str, dict[str, str]]:
        checksums = self.received_checksums(item["id"])
        path = self.path(item["id"])
        async with self._verifying:
            if checksums is not None:
                return await _worker(self._verify, item, path), checksums
            digests = ContentDigests()
            sha256 = await _worker(self._verify, item, path, digests)
            return sha256, digests.result()

    def _cancel_receiving(self, item: dict[str, Any]) -> None:
        (self.root / (item["id"] + ".part")).unlink(missing_ok=True)
        item["state"] = "cancelled"
        self._save(item)

    async def cancel(self, upload_id: str) -> dict[str, Any]:
        async with self.locks.setdefault(upload_id, asyncio.Lock()):
            item = self.get_unchecked(upload_id)
            if item["state"] in _SETTLED or upload_id in self._interrupted_on_open:
                return item
            if item["state"] == "receiving" and self._existing_job(upload_id) is None:
                await owned_worker(self._cancel_receiving, item)
            else:
                cancel = getattr(
                    self.manager, "cancel_job", self.manager.registry.cancel
                )
                # The manager checks committed metadata before mutating the
                # receipt or job; a protected file must never enter cleanup.
                record = await cancel(upload_id)
                # The job may have released its receipt during the call above.
                item = self.get_unchecked(upload_id)
                if item["state"] not in _SETTLED:
                    if str(record.status) == "cancelled":
                        item["state"] = "cancelled"
                        await owned_worker(self._save, item)
                    else:
                        item["state"] = "cancelling"
                        self._items[upload_id] = copy.deepcopy(item)
            return item

    def release(self, upload_id: str, *, failed: bool = False) -> None:
        """End a receipt whose job no longer needs its staged bytes."""
        try:
            item = self.get_unchecked(upload_id)
        except UploadError as exc:
            if exc.status == 404:
                return
            raise
        if item["state"] == "failed":
            return
        if failed:
            item["state"] = "failed"
        elif item["state"] in {"cancelled", "cancelling"}:
            item["state"] = "cancelled"
        else:
            item["state"] = "finished"
        self._items[upload_id] = copy.deepcopy(item)
        self._unsaved.add(upload_id)
        try:
            self._save(item)
        except _DATABASE_ERRORS as exc:
            # The file is stored or removed already. This must not fail its job.
            logger.warning(
                "Could not save the end of an upload receipt id=%s reason=%s; "
                "TGDrive will try again with the next upload",
                upload_id,
                type(exc).__name__,
            )

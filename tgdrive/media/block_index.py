"""Persistent JSON file-to-block index for MediaReadCache."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tgdrive.core import encryption
from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.media.media_cache import DiskMediaCache, write_checked_atomic
from tgdrive.media.port import MEDIA_BLOCK_BYTES
from tgdrive.storage import pacing

BLOCK = MEDIA_BLOCK_BYTES
logger = logging.getLogger(__name__)


class CachedSourceUnavailable(Exception):
    """A cache-only derivative must stop rather than fetch missing payloads."""


@dataclass(frozen=True)
class CachedSourceVersion:
    file_id: str
    revision: int
    generation: int

    @property
    def data_revision(self) -> tuple[str, int] | None:
        # Registering metadata/HEAD alone must not invalidate a cached miss.
        return (self.file_id, self.revision) if self.revision else None


class MediaBlockIndex:
    """Own the JSON file-to-block inventory, metadata backfill, and block lookups."""

    def __init__(
        self,
        directory: Path | None,
        disk: DiskMediaCache | None,
        *,
        storage_settings: Any = None,
        min_free_bytes: int = 0,
    ) -> None:
        self.directory = directory
        self.disk = disk
        self.storage_settings = storage_settings
        self.min_free_bytes = min_free_bytes
        self.files: dict[str, dict[str, Any]] = {}
        self.blocks: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.file_lookup: dict[tuple[Any, ...], tuple[str, int]] = {}
        self.dirty = False
        self.lock = asyncio.Lock()
        self.metadata_task: asyncio.Task[None] | None = None
        self.metadata_seen: set[str] = set()
        self.load()
        self.data_revision = max(
            (row.get("_data_revision", 0) for row in self.files.values()), default=0
        )

    def load(self) -> None:
        if self.directory is None or self.disk is None:
            return
        try:
            path = self.directory / "inventory.json"
            index_limit = max(16 * BLOCK, min(128 * BLOCK, self.disk.max_entries * 512))
            if path.is_symlink() or path.stat().st_size > index_limit:
                return
            value = json.loads(path.read_text())
            for row in value.get("files", []):
                if not (
                    isinstance(row, dict)
                    and isinstance(row.get("id"), str)
                    and isinstance(row.get("name"), str)
                    and type(row.get("message_id")) is int
                    and type(row.get("size")) is int
                    and row["size"] >= 0
                    and isinstance(row.get("channel_id"), (int, type(None)))
                    and isinstance(row.get("parts"), list)
                    and isinstance(row.get("_representations", {}), dict)
                ):
                    raise ValueError("Invalid disposable cache index")
                if row["parts"]:
                    from tgdrive.storage.file_parts import validate_parts

                    row["parts"] = validate_parts(
                        row["parts"], size=row["size"], message_id=row["message_id"]
                    )
                downloaded = row.get("last_download", 0)
                row["last_download"] = (
                    downloaded
                    if type(downloaded) in (int, float)
                    and math.isfinite(downloaded)
                    and downloaded >= 0
                    else 0
                )
                revision = row.get("_data_revision", 0)
                row["_data_revision"] = (
                    revision if type(revision) is int and revision >= 0 else 0
                )
                if not isinstance(row.get("purpose"), str) or row["purpose"] not in {
                    "original",
                    "poster",
                    "thumbnail",
                    "storyboard",
                    "unknown",
                }:
                    row["purpose"] = "unknown"
                self.files[row["id"]] = row
            for row in value.get("blocks", []):
                key = tuple(row["key"])
                if not (
                    len(key) in (6, 7)
                    and all(isinstance(v, (str, int, type(None))) for v in key)
                    and row["file_id"] in self.files
                    and type(row["start"]) is int
                    and type(row["end"]) is int
                    and 0
                    <= row["start"]
                    < row["end"]
                    <= self.files[row["file_id"]]["size"]
                ):
                    raise ValueError("Invalid disposable cache block index")
                self.blocks[key] = {
                    "file_id": row["file_id"],
                    "start": row["start"],
                    "end": row["end"],
                }
            for row in self.files.values():
                self.bind_file(row)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            RecursionError,
        ):
            self.files, self.blocks = {}, {}
            self.file_lookup = {}

    def bind_file(self, row: dict[str, Any]) -> None:
        parts = row["parts"] or [
            {"message_id": row["message_id"], "offset": 0, "size": row["size"]}
        ]
        for part in parts:
            self.file_lookup[(row["channel_id"], part["message_id"], part["size"])] = (
                row["id"],
                part["offset"],
            )

    @staticmethod
    def file_identity(
        channel_id: Any,
        message_id: Any,
        size: Any,
        parts: Any,
        representation: Any = None,
    ) -> str:
        value: tuple[Any, ...] = (
            channel_id,
            message_id,
            size,
            [(p["message_id"], p["offset"], p["size"]) for p in (parts or [])],
        )
        if representation is not None:
            value += (representation,)
        return hashlib.sha256(repr(value).encode()).hexdigest()[:24]

    def register_file(
        self,
        *,
        channel_id: Any,
        message_id: Any,
        size: Any,
        name: str = "",
        parts: Any = None,
        representation: Any = None,
        purpose: str = "unknown",
    ) -> str:
        if not isinstance(purpose, str) or purpose not in {
            "original",
            "poster",
            "thumbnail",
            "storyboard",
            "unknown",
        }:
            raise ValueError("Invalid cached source purpose")
        identity = self.file_identity(
            channel_id, message_id, size, parts, representation
        )
        row = self.files.get(identity, {})
        self.files[identity] = {
            "id": identity,
            "name": name or row.get("name", ""),
            "purpose": purpose
            if purpose != "unknown"
            else row.get("purpose", "unknown"),
            "channel_id": channel_id,
            "message_id": message_id,
            "size": size,
            "parts": parts or [],
            "last_access": time.time(),
            "last_download": row.get("last_download", 0),
            "_data_revision": row.get("_data_revision", 0),
            "_representations": row.get("_representations", {}),
        }
        self.bind_file(self.files[identity])
        if len(self.files) > max(1024, len(self.blocks)) + 64:
            owners = {block["file_id"] for block in self.blocks.values()}
            keep = owners | set(list(self.files)[-1024:])
            self.files = {key: row for key, row in self.files.items() if key in keep}
            self.file_lookup = {
                key: value
                for key, value in self.file_lookup.items()
                if value[0] in keep
            }
        self.dirty = True
        return identity

    def register_block(self, key: Any, expected: int) -> None:
        channel, message_id = key[0], key[1]
        owner = None
        logical_offset = 0
        binding = self.file_lookup.get((channel, message_id, key[-2]))
        if binding is not None:
            owner = self.files.get(binding[0])
            logical_offset = binding[1]
        representation = list(key[2:-1])
        if owner is not None:
            previous = owner.get("_representations", {}).get(str(message_id))
            if previous is not None and previous != representation:
                identity = self.register_file(
                    channel_id=channel,
                    message_id=message_id,
                    size=key[-2],
                    name=owner["name"],
                    representation=representation,
                    purpose=owner.get("purpose", "unknown"),
                )
                owner, logical_offset = self.files[identity], 0
        if owner is None:
            identity = self.register_file(
                channel_id=channel, message_id=message_id, size=key[-2]
            )
            owner = self.files[identity]
        owner.setdefault("_representations", {})[str(message_id)] = representation
        self.blocks[key] = {
            "file_id": owner["id"],
            "start": logical_offset + key[-1] * BLOCK,
            "end": logical_offset + key[-1] * BLOCK + expected,
        }
        self.dirty = True

    def record_download(self, key: Any) -> None:
        block = self.blocks.get(key)
        owner = self.files.get(block["file_id"]) if block else None
        if owner is not None:
            owner["last_download"] = time.time()
            self.data_revision += 1
            owner["_data_revision"] = self.data_revision
            self.dirty = True

    def backfill_metadata(
        self,
        store: Any,
        channel_id: Any,
        *,
        generation: int,
        is_closed: Callable[[], bool],
        current_generation: Callable[[], int],
        persist: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        if is_closed() or not callable(getattr(store, "cache_metadata_page", None)):
            return
        if self.metadata_task is not None and not self.metadata_task.done():
            return
        self.metadata_seen.intersection_update(self.files)
        pending = {
            identity: row
            for identity, row in self.files.items()
            if row["channel_id"] == channel_id
            and identity not in self.metadata_seen
            and (not row["name"] or row.get("purpose", "unknown") == "unknown")
        }
        if not pending:
            return
        self.metadata_seen.update(pending)
        self.metadata_task = asyncio.create_task(
            self._backfill_metadata(
                store,
                pending,
                generation,
                is_closed=is_closed,
                current_generation=current_generation,
                persist=persist,
            ),
            name="tgdrive-cache-labels",
        )

    async def _backfill_metadata(
        self,
        store: Any,
        pending: dict[str, dict[str, Any]],
        generation: int,
        *,
        is_closed: Callable[[], bool],
        current_generation: Callable[[], int],
        persist: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        wanted = {(row["message_id"], row["size"]) for row in pending.values()}
        candidates: dict[tuple[Any, Any], tuple[str, str] | None] = {}
        after_id = None
        try:
            while not is_closed() and generation == current_generation():
                # One find and up to 64 single-document cursor batches.
                await pacing.background.wait(65)
                last_id, matches = await owned_worker(
                    store.cache_metadata_page, after_id, wanted
                )
                if last_id is None:
                    break
                for key, label in matches.items():
                    if key not in wanted:
                        continue
                    candidates[key] = (
                        label
                        if key not in candidates or candidates[key] == label
                        else None
                    )
                after_id = last_id
                await asyncio.sleep(0)
            if is_closed() or generation != current_generation():
                return
            for identity, row in pending.items():
                if self.files.get(identity) is not row:
                    continue
                key = row["message_id"], row["size"]
                if key not in candidates:
                    continue
                name, purpose = candidates[key] or ("", "unknown")
                if (row["name"], row.get("purpose", "unknown")) != (name, purpose):
                    row.update(name=name, purpose=purpose)
                    self.dirty = True
            await journalled(persist)()
        except asyncio.CancelledError:
            raise
        except Exception:
            # Labels are optional; failures must neither expose queries nor retry
            # a catalog scan on every UI poll. Future reads register fresh labels.
            logger.warning("Cached source labels could not be recovered")

    async def stop_metadata(self) -> None:
        task, self.metadata_task = self.metadata_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    def cached_source_version(
        self,
        *,
        channel_id: Any,
        message_id: Any,
        size: Any,
        parts: Any = None,
        generation: int,
    ) -> CachedSourceVersion | None:
        identity = self.file_identity(channel_id, message_id, size, parts)
        row = self.files.get(identity)
        if row is None:
            return None
        return CachedSourceVersion(identity, row.get("_data_revision", 0), generation)

    async def cached_file_blocks(
        self,
        *,
        channel_id: Any,
        message_id: Any,
        size: Any,
        parts: Any = None,
        version: CachedSourceVersion | None,
        max_bytes: int,
        authorize: Callable[[], Awaitable[None]] | None = None,
        is_closed: Callable[[], bool],
        current_generation: Callable[[], int],
        disk_ready: Callable[[list[Any]], Awaitable[set[Any]]],
        has_memory_or_pending: Callable[[Any], bool],
        read_block: Callable[[Any, int], Awaitable[bytes | None]],
    ) -> AsyncGenerator[bytes]:
        """Yield a complete original from retained blocks; never start/join origin I/O.

        Readiness is checked before the first yield, then actual disk reads verify
        every digest. Eviction, clearing or source replacement aborts the copy.
        """
        from tgdrive.storage.file_parts import validate_parts

        async def current() -> None:
            if authorize is not None:
                await authorize()
            if (
                is_closed()
                or version is None
                or self.cached_source_version(
                    channel_id=channel_id,
                    message_id=message_id,
                    size=size,
                    parts=parts,
                    generation=current_generation(),
                )
                != version
            ):
                raise CachedSourceUnavailable

        await current()
        if not 0 < size <= max_bytes:
            raise CachedSourceUnavailable
        assert version is not None
        documents = (
            validate_parts(parts, size=size, message_id=message_id)
            if parts
            else [{"message_id": message_id, "offset": 0, "size": size}]
        )
        row = self.files[version.file_id]
        plan: list[tuple[dict[str, Any], list[tuple[tuple[Any, ...], int]]]] = []
        for part in documents:
            representation = row.get("_representations", {}).get(
                str(part["message_id"])
            )
            if (
                not isinstance(representation, (list, tuple))
                or len(representation) not in (3, 4)
                or not all(
                    isinstance(value, (str, int, type(None)))
                    for value in representation
                )
                or representation[-1] != part["size"]
            ):
                raise CachedSourceUnavailable
            blocks: list[tuple[tuple[Any, ...], int]] = []
            for index in range(math.ceil(part["size"] / BLOCK)):
                expected = min(BLOCK, part["size"] - index * BLOCK)
                key = (channel_id, part["message_id"], *representation, index)
                start = part["offset"] + index * BLOCK
                if self.blocks.get(key) != {
                    "file_id": version.file_id,
                    "start": start,
                    "end": start + expected,
                }:
                    raise CachedSourceUnavailable
                blocks.append((key, expected))
            plan.append((part, blocks))
        keys = [key for _, blocks in plan for key, _ in blocks]
        disk_keys = await disk_ready(keys)
        await current()
        # Expire RAM hits here as well; an old inventory entry is not proof that
        # the complete original is still retained.
        if any(not has_memory_or_pending(key) and key not in disk_keys for key in keys):
            raise CachedSourceUnavailable
        for part, blocks in plan:
            checksum = hashlib.sha256()
            position = 0
            for key, expected in blocks:
                await current()
                payload = await read_block(key, expected)
                await current()
                if payload is None or len(payload) != expected:
                    raise CachedSourceUnavailable
                # The cache holds Telegram's bytes; derivatives need plaintext.
                payload = encryption.crypt(part.get("nonce"), position, payload)
                position += expected
                checksum.update(payload)
                yield payload
                await current()
            if part.get("sha256") and checksum.hexdigest() != part["sha256"]:
                raise CachedSourceUnavailable

    async def persist(
        self,
        *,
        outstanding_bytes: int = 0,
        write_index: Callable[..., None] | None = None,
    ) -> None:
        async with self.lock:
            await self.persist_locked(
                outstanding_bytes=outstanding_bytes, write_index=write_index
            )

    async def persist_locked(
        self,
        *,
        outstanding_bytes: int = 0,
        write_index: Callable[..., None] | None = None,
    ) -> None:
        if self.disk is not None and self.dirty:
            # Clear before yielding so registrations/downloads arriving during
            # the write keep their own dirty flag and get a subsequent snapshot.
            self.dirty = False
            written = False
            try:
                disk_keys = set(
                    await asyncio.to_thread(self.disk.ready, list(self.blocks))
                )
                blocks = [
                    {"key": key, **row}
                    for key, row in self.blocks.items()
                    if key in disk_keys
                ]
                owners = {row["file_id"] for row in blocks}
                value = {
                    "files": [row for key, row in self.files.items() if key in owners],
                    "blocks": blocks,
                }
                await asyncio.to_thread(
                    write_index or self.write_index,
                    value,
                    outstanding_bytes=outstanding_bytes,
                )
                written = True
            except OSError:
                pass
            finally:
                if not written:
                    self.dirty = True

    def write_index(self, value: dict[str, Any], *, outstanding_bytes: int = 0) -> None:
        if self.directory is None:
            return
        payload = json.dumps(value, separators=(",", ":")).encode()
        write_checked_atomic(
            self.directory / "inventory.json",
            payload,
            storage_settings=self.storage_settings,
            min_free_bytes=self.min_free_bytes,
            outstanding_bytes=outstanding_bytes,
            prefix=".inventory-",
        )

    def prune(self, live_keys: set[Any]) -> None:
        self.blocks = {
            key: value for key, value in self.blocks.items() if key in live_keys
        }

    def keys_for_file(self, file_id: str | None = None) -> list[tuple[Any, ...]]:
        return [
            key
            for key, row in self.blocks.items()
            if file_id is None or row["file_id"] == file_id
        ]

    def clear_entries(self, file_id: str | None = None) -> list[tuple[Any, ...]]:
        keys = self.keys_for_file(file_id)
        for key in keys:
            self.blocks.pop(key, None)
        if file_id is None:
            self.files.clear()
            self.file_lookup.clear()
        else:
            self.files.pop(file_id, None)
            self.file_lookup = {
                key: value
                for key, value in self.file_lookup.items()
                if value[0] != file_id
            }
        self.dirty = True
        return keys

    def reconfigure(self, *, min_free_bytes: int, storage_settings: Any = None) -> None:
        self.min_free_bytes = min_free_bytes
        if storage_settings is not None:
            self.storage_settings = storage_settings

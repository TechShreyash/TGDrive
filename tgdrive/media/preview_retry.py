"""Send previews again that Telegram did not take together with their file.

The pictures stay encrypted on this disk for a few days, so a later try neither
downloads the file nor renders it again. Losing them costs only the picture; an
owner-started rebuild can still make it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from tgdrive.core.concurrency import owned_worker
from tgdrive.core.errors import NotFileError, NotFoundError, TrashedItemError
from tgdrive.media import generated_thumbnails as covers
from tgdrive.media.media_cache import write_checked_atomic
from tgdrive.media.media_scheduler import media_priority
from tgdrive.media.thumbnail_rebuild import ThumbnailRebuild
from tgdrive.media.thumbnail_worker import MAX_POSTER_BYTES
from tgdrive.storage import pacing

logger = logging.getLogger(__name__)

KINDS = {"thumbnail": covers.MAX_BYTES, "poster": MAX_POSTER_BYTES}
MAX_PICTURES = 200
KEEP_SECONDS = 3 * 24 * 3600
FIRST_WAIT_SECONDS = 10 * 60
LONGEST_WAIT_SECONDS = 6 * 3600
# Telegram is probably unavailable after this many files; wait instead.
FAILURES_PER_ROUND = 3
ATTEMPT_SECONDS = 10 * 60


class PreviewRetry:
    def __init__(
        self, settings: Any, runtime: Callable[[], Any], rebuild: ThumbnailRebuild
    ) -> None:
        self.settings, self.runtime, self.rebuild = settings, runtime, rebuild
        self.directory: Path = settings.resolved_cache_dir / "unsent-previews"
        self.wait_seconds: float = FIRST_WAIT_SECONDS
        self._pending = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    async def start(self) -> None:
        """Continue with the pictures of an earlier run, if there are any."""
        self._closed = False
        if await asyncio.to_thread(self.directory.is_dir):
            self._wake()

    def _wake(self) -> None:
        self._pending.set()
        if self._task is None and not self._closed:
            self._task = asyncio.create_task(self._run(), name="tgdrive-preview-retry")

    async def close(self) -> None:
        # Uploads that still finish keep their pictures for the next start.
        self._closed = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def keep(self, item_id: str, pictures: dict[str, bytes]) -> None:
        """Remember previews of a file that was saved without them."""
        try:
            await owned_worker(self._write, item_id, pictures)
        except Exception as error:
            logger.info("An unsent preview was not kept: %s", type(error).__name__)
        else:
            self._wake()

    def _write(self, item_id: str, pictures: dict[str, bytes]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if sum(1 for _ in self.directory.iterdir()) >= MAX_PICTURES:
            return
        for kind, content in pictures.items():
            write_checked_atomic(
                self.directory / f"{item_id}.{kind}",
                covers.seal(content),
                storage_settings=self.settings,
                min_free_bytes=self.settings.min_free_bytes,
                prefix=".unsent-",
            )

    def _waiting(self) -> dict[str, dict[str, Path]]:
        """Kept pictures by file; those that waited too long are deleted."""
        waiting: dict[str, dict[str, Path]] = {}
        oldest = time.time() - KEEP_SECONDS
        with suppress(FileNotFoundError):
            for path in sorted(self.directory.iterdir()):
                item_id, _, kind = path.name.partition(".")
                if path.lstat().st_mtime < oldest:
                    path.unlink(missing_ok=True)
                elif item_id and kind in KINDS and not path.is_symlink():
                    waiting.setdefault(item_id, {})[kind] = path
        return waiting

    @staticmethod
    def _read(paths: dict[str, Path]) -> dict[str, bytes]:
        pictures = {}
        for kind, path in paths.items():
            with suppress(OSError):
                content = covers.unseal(path.read_bytes())
                if len(content) <= KINDS[kind] and content.startswith(covers.JPEG):
                    pictures[kind] = content
        return pictures

    @staticmethod
    def _delete(paths: dict[str, Path]) -> None:
        for path in paths.values():
            path.unlink(missing_ok=True)

    async def _run(self) -> None:
        media_priority.set("preload")
        while True:
            await self._pending.wait()
            await asyncio.sleep(self.wait_seconds)
            # Cleared first, so a picture kept during the round is not forgotten.
            self._pending.clear()
            try:
                remaining = await self.send_waiting()
            except Exception:
                logger.warning("Could not send kept previews", exc_info=True)
                remaining = True
            if remaining:
                self._pending.set()
                self.wait_seconds = min(2 * self.wait_seconds, LONGEST_WAIT_SECONDS)
            else:
                self.wait_seconds = FIRST_WAIT_SECONDS

    async def send_waiting(self) -> bool:
        """Try every kept picture once; True if some must wait for a later round."""
        waiting = await owned_worker(self._waiting)
        rebuilding = self.rebuild.task is not None and not self.rebuild.task.done()
        if waiting and rebuilding:
            return True  # It may be making the same pictures now.
        failures = 0
        for item_id, paths in waiting.items():
            while self.rebuild.busy():  # noqa: ASYNC110 - as quiet as a rebuild.
                await asyncio.sleep(5)
            if await self._send(item_id, paths):
                await owned_worker(self._delete, paths)
                continue
            failures += 1
            if failures == FAILURES_PER_ROUND:
                break
        return failures > 0

    async def _send(self, item_id: str, paths: dict[str, Path]) -> bool:
        """False keeps the pictures for a later round."""
        try:
            await pacing.background.wait()
            data = await asyncio.to_thread(self.runtime().store.get_file, "/" + item_id)
            pictures = await owned_worker(self._read, paths)
            missing = {
                kind: content
                for kind, content in pictures.items()
                if data.get(kind) is None
            }
            if not missing:
                return True
            async with asyncio.timeout(ATTEMPT_SECONDS):
                *_, failures = await self.rebuild.store_assets(data, missing)
            return not failures
        except NotFoundError, NotFileError, TrashedItemError:
            return True
        except Exception as error:
            logger.info("A kept preview was not sent: %s", type(error).__name__)
            return False

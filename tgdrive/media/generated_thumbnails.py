"""Small derivatives from staged uploads or complete verified local cache data."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import signal
import stat
import sys
import threading
import time
import weakref
from collections import OrderedDict
from contextlib import suppress
from pathlib import Path

from tgdrive.core import encryption
from tgdrive.core.concurrency import await_owned, finish_owned, owned_worker
from tgdrive.media.media_cache import write_checked_atomic
from tgdrive.media.thumbnail_worker import (
    MAX_POSTER_BYTES,
    MAX_STORYBOARD_BYTES,
    NO_ARTWORK_EXIT,
    REASON,
    STORYBOARD_HEADER,
    STORYBOARD_MAGIC,
    VIDEO_FORMATS,
    VIDEO_IMAGES_HEADER,
    VIDEO_IMAGES_MAGIC,
)
from tgdrive.storage.capacity import (
    measure_capacity,
    probe_for_directory,
    require_headroom,
)

logger = logging.getLogger(__name__)
MAX_BYTES = 64 * 1024
JPEG = b"\xff\xd8\xff"
# An encrypted cache file: this mark, 16 nonce bytes, then the encrypted image.
SEAL = b"TGDP"
SEAL_BYTES = len(SEAL) + 16
DISK_BYTES = 512 * 1024**2
MAX_REPAIR_ATTEMPTS = 4096
_slots = weakref.WeakKeyDictionary()
_background_slots = weakref.WeakKeyDictionary()
_lru_lock = threading.Lock()
_last_lru_ns = 0
_cache_lock = threading.Lock()
_cache_bytes: dict[Path, int] = {}
PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
SUPPORTED = {
    ".mp3",
    ".flac",
    ".m4a",
    ".ogg",
    ".opus",
    ".wav",
    ".aac",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".svg",
    ".heic",
    ".heif",
    ".mp4",
    ".m4v",
    ".mov",
    ".avif",
    ".mkv",
    ".webm",
    ".avi",
    ".wmv",
    ".asf",
    ".mpeg",
    ".mpg",
    ".pdf",
}
REPAIR_SOURCE_BYTES = 128 * 1024**2
REPAIR_SECONDS = 8
NATIVE_ADMISSION_SECONDS = 2


class ThumbnailRendererBusy(Exception):
    """No native renderer was admitted; the source has not failed to decode."""


class NoArtwork(Exception):
    """The audio file is readable and has no embedded picture to show."""


_finish_owned = finish_owned
_owned_task = await_owned
_owned_disk_call = owned_worker


class CachedThumbnailRepair:
    """One bounded local repair; missing bytes never initiate Telegram reads."""

    def __init__(
        self, directory: Path, *, storage_settings=None, remaining_staging_bytes=None
    ):
        self.directory = directory
        self.storage_settings = storage_settings
        self.remaining_staging_bytes = remaining_staging_bytes
        self._slot = asyncio.Lock()
        self._attempts = weakref.WeakKeyDictionary()

    async def start(self):
        with suppress(OSError):
            await _owned_disk_call(self._cleanup_stale_sources)
        with suppress(OSError):
            await _owned_disk_call(adopt_old_caches, self.directory)

    def _cleanup_stale_sources(self):
        if self.directory.is_symlink():
            return
        try:
            import fcntl
        except ImportError:
            fcntl = None
        for path in self.directory.glob(".repair-*.source"):
            token = path.name.removeprefix(".repair-").removesuffix(".source")
            if len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
                continue
            try:
                descriptor = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
                with os.fdopen(descriptor, "r+b") as previous:
                    info = os.fstat(previous.fileno())
                    if not stat.S_ISREG(info.st_mode) or (
                        hasattr(os, "getuid") and info.st_uid != os.getuid()
                    ):
                        continue
                    if fcntl is not None:
                        # An active renderer holds this lock through native
                        # decoding. A crash releases it without running cleanup.
                        try:
                            fcntl.flock(previous, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            continue
                    elif info.st_mtime > time.time() - 60:
                        continue
                    path.unlink(missing_ok=True)
            except OSError:
                continue

    def _outstanding_staging(self):
        return self.remaining_staging_bytes() if self.remaining_staging_bytes else 0

    def _open_source(self, size, reserve, *, outstanding_bytes=0):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.directory.is_symlink():
            raise OSError("Thumbnail directory must not be a symbolic link")
        self._cleanup_stale_sources()
        require_headroom(
            measure_capacity(
                self.directory,
                probe_directory=probe_for_directory(
                    self.storage_settings, self.directory
                ),
            ),
            size,
            reserve_bytes=max(
                reserve, getattr(self.storage_settings, "min_free_bytes", 0)
            ),
            outstanding_bytes=outstanding_bytes,
        )
        path = self.directory / (".repair-" + secrets.token_hex(16) + ".source")
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
        output = os.fdopen(descriptor, "w+b")
        try:
            import fcntl

            fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            pass
        except BaseException:
            self._cleanup_source(output, path)
            raise
        return output, path

    def _write_source(
        self, output, content, remaining, reserve, *, outstanding_bytes=0
    ):
        require_headroom(
            measure_capacity(
                self.directory,
                probe_directory=probe_for_directory(
                    self.storage_settings, self.directory
                ),
            ),
            remaining,
            reserve_bytes=max(
                reserve, getattr(self.storage_settings, "min_free_bytes", 0)
            ),
            outstanding_bytes=outstanding_bytes,
        )
        return output.write(content)

    @staticmethod
    def _cleanup_source(output, path):
        try:
            output.close()
        finally:
            path.unlink(missing_ok=True)

    async def render_image(self, content, *, authorize, background=False):
        from tgdrive.media.thumbnails import ThumbnailBusy

        await authorize()
        if not (
            isinstance(content, bytes)
            and 0 < len(content) <= MAX_POSTER_BYTES
            and content.startswith(b"\xff\xd8\xff")
            and content.endswith(b"\xff\xd9")
        ):
            return None
        try:
            if background:
                await self._slot.acquire()
            else:
                await asyncio.wait_for(self._slot.acquire(), timeout=0.05)
        except TimeoutError as error:
            raise ThumbnailBusy from error
        output = path = None
        try:
            async with asyncio.timeout(None if background else REPAIR_SECONDS):
                opening = asyncio.create_task(
                    asyncio.to_thread(
                        self._open_source,
                        len(content),
                        64 * 1024**2,
                        outstanding_bytes=self._outstanding_staging(),
                    )
                )
                opened, interrupted = await _finish_owned(opening)
                if opened is not None:
                    output, path = opened
                if interrupted:
                    raise asyncio.CancelledError
                assert output is not None and path is not None
                written = await _owned_disk_call(
                    self._write_source,
                    output,
                    content,
                    len(content),
                    64 * 1024**2,
                    outstanding_bytes=self._outstanding_staging(),
                )
                if written != len(content):
                    raise OSError("Thumbnail source ended early")
                await _owned_disk_call(output.flush)
                await authorize()
                result = await generate(
                    path, "cover.jpg", background=background, raise_busy=True
                )
                await authorize()
                return result
        except (OSError, TimeoutError, ThumbnailRendererBusy) as error:
            raise ThumbnailBusy from error
        finally:
            try:
                if output is not None:
                    await _owned_disk_call(self._cleanup_source, output, path)
            finally:
                self._slot.release()

    async def get(self, cache, *, source, name, version, authorize):
        from tgdrive.media.media_reader import CachedSourceUnavailable
        from tgdrive.media.thumbnails import ThumbnailBusy

        if (
            version is None
            or Path(name).suffix.lower() not in SUPPORTED
            or not 0 < source["size"] <= REPAIR_SOURCE_BYTES
        ):
            return None
        attempts = self._attempts.setdefault(cache, OrderedDict())
        if attempts.get(version.file_id) == version.revision:
            return None
        # Optional work never forms another long queue behind the sole renderer.
        deadline = asyncio.get_running_loop().time() + REPAIR_SECONDS
        try:
            await asyncio.wait_for(self._slot.acquire(), timeout=0.05)
        except TimeoutError as exc:
            raise ThumbnailBusy from exc
        output = path = None
        rendering = False
        rendered = False

        def remember_failure():
            attempts[version.file_id] = version.revision
            attempts.move_to_end(version.file_id)
            while len(attempts) > MAX_REPAIR_ATTEMPTS:
                attempts.popitem(last=False)

        def native_started():
            nonlocal rendering
            rendering = True

        try:
            if attempts.get(version.file_id) == version.revision:
                return None
            async with asyncio.timeout_at(deadline):
                written = 0
                async for block in cache.cached_file_blocks(
                    **source,
                    version=version,
                    max_bytes=REPAIR_SOURCE_BYTES,
                    authorize=authorize,
                ):
                    if output is None:
                        opening = asyncio.create_task(
                            asyncio.to_thread(
                                self._open_source,
                                source["size"],
                                max(64 * 1024**2, cache.policy.min_free_bytes),
                                outstanding_bytes=self._outstanding_staging(),
                            )
                        )
                        opened, interrupted = await _finish_owned(opening)
                        if opened is not None:
                            output, path = opened
                        if interrupted:
                            raise asyncio.CancelledError
                    if output is None or path is None:
                        raise CachedSourceUnavailable
                    count = await _owned_disk_call(
                        self._write_source,
                        output,
                        block,
                        source["size"] - written,
                        max(64 * 1024**2, cache.policy.min_free_bytes),
                        outstanding_bytes=self._outstanding_staging(),
                    )
                    assert count is not None
                    if count != len(block):
                        raise CachedSourceUnavailable
                    written += count
                if output is None or path is None or written != source["size"]:
                    raise CachedSourceUnavailable
                await _owned_disk_call(output.flush)
                if await _owned_disk_call(lambda: path.stat().st_size) != written:
                    raise CachedSourceUnavailable
                await authorize()
                cover = await generate(
                    path, name, raise_busy=True, on_start=native_started
                )
                rendered = True
                await authorize()
                if cache.cached_source_version(**source) != version:
                    raise CachedSourceUnavailable
                if cover:
                    await _owned_disk_call(
                        save,
                        self.directory,
                        source["channel_id"],
                        source["message_id"],
                        cover,
                        storage_settings=self.storage_settings,
                        min_free_bytes=getattr(
                            self.storage_settings, "min_free_bytes", 0
                        ),
                        outstanding_bytes=self._outstanding_staging(),
                    )
                    await authorize()
                    if cache.cached_source_version(**source) != version:
                        raise CachedSourceUnavailable
                elif rendering:
                    remember_failure()
                else:
                    # A transient spawn failure never tested this source.
                    raise ThumbnailRendererBusy
                return cover
        except asyncio.CancelledError:
            # A disconnected request can retry; an unsuccessful completed
            # repair stays suppressed until this file receives new cached data.
            if attempts.get(version.file_id) == version.revision:
                attempts.pop(version.file_id, None)
            raise
        except CachedSourceUnavailable as exc:
            if cache.cached_source_version(**source) != version:
                raise ThumbnailBusy from exc
            return None
        except ThumbnailRendererBusy as exc:
            raise ThumbnailBusy from exc
        except TimeoutError as exc:
            if rendering and not rendered:
                remember_failure()
                return None
            raise ThumbnailBusy from exc
        except OSError as exc:
            raise ThumbnailBusy from exc
        except ValueError:
            return None
        except BaseException:
            # Authorization/catalog failures belong to this request, not to
            # the immutable source's ability to render for another viewer.
            if attempts.get(version.file_id) == version.revision:
                attempts.pop(version.file_id, None)
            raise
        finally:
            try:
                if output is not None:
                    with suppress(OSError):
                        await _owned_disk_call(self._cleanup_source, output, path)
            finally:
                self._slot.release()


async def generate(
    path: Path,
    name: str,
    *,
    raise_busy=False,
    on_start=None,
    background=False,
    remote_url=None,
    source_size=None,
    raise_no_artwork=False,
) -> bytes | None:
    return await _generate(
        path,
        name,
        raise_busy=raise_busy,
        on_start=on_start,
        background=background,
        remote_url=remote_url,
        source_size=source_size,
        raise_no_artwork=raise_no_artwork,
    )


async def generate_video_images(
    path: Path,
    name: str,
    *,
    raise_busy=False,
    on_start=None,
    background=False,
    remote_url=None,
    source_size=None,
) -> tuple[bytes | None, bytes | None]:
    """Render a video's two sizes from one picture; other files keep one cover."""
    suffix = Path(name).suffix.lower()
    images = suffix in VIDEO_FORMATS
    content = await _generate(
        path,
        name,
        raise_busy=raise_busy,
        on_start=on_start,
        background=background,
        remote_url=remote_url,
        source_size=source_size,
        images=images,
    )
    if not images:
        return content, None
    if not content or len(content) < VIDEO_IMAGES_HEADER.size:
        return None, None
    magic, small_size, poster_size = VIDEO_IMAGES_HEADER.unpack_from(content)
    if (
        magic != VIDEO_IMAGES_MAGIC
        or small_size > MAX_BYTES
        or poster_size > MAX_POSTER_BYTES
        or len(content) != VIDEO_IMAGES_HEADER.size + small_size + poster_size
    ):
        return None, None
    small_end = VIDEO_IMAGES_HEADER.size + small_size
    small = content[VIDEO_IMAGES_HEADER.size : small_end]
    poster = content[small_end:]
    if any(
        image
        and not (image.startswith(b"\xff\xd8\xff") and image.endswith(b"\xff\xd9"))
        for image in (small, poster)
    ):
        return None, None
    return small or None, poster or None


STORYBOARD_TIMEOUT_SECONDS = 60


def _log_failure(suffix: str, messages: bytes, returncode: int | None) -> None:
    """Log why a file has no preview, without its name or any text from it."""
    for line in messages.decode(errors="replace").splitlines():
        if line.startswith(REASON):
            reason = line.removeprefix(REASON)
            break
    else:
        # The rest is a Python traceback, which can hold the file's path.
        if returncode in {0, NO_ARTWORK_EXIT}:
            return
        reason = f"the renderer stopped with exit status {returncode}"
    logger.warning("No preview for a %s file: %s", suffix, reason)


async def _run_worker(
    args: list[str],
    *,
    slot: asyncio.Semaphore,
    run_timeout: float,
    maximum: int,
    on_start=None,
    raise_busy: bool = False,
    acquire_timeout: float | None = None,
) -> tuple[bytes | None, int | None]:
    """Run thumbnail_worker in an isolated process group under slot and timeout."""
    try:
        if acquire_timeout is None:
            await slot.acquire()
        else:
            await asyncio.wait_for(slot.acquire(), timeout=acquire_timeout)
    except TimeoutError as exc:
        if raise_busy:
            raise ThumbnailRendererBusy from exc
        return None, None
    try:
        process = None
        try:
            async with asyncio.timeout(run_timeout):
                opening = asyncio.create_task(
                    asyncio.create_subprocess_exec(
                        sys.executable,
                        "-m",
                        "tgdrive.media.thumbnail_worker",
                        *args,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        start_new_session=os.name == "posix",
                        env={
                            "PATH": os.defpath,
                            "LANG": "C.UTF-8",
                            "PYTHONPATH": PROJECT_ROOT,
                        },
                    )
                )
                process, interrupted = await _finish_owned(opening)
                if interrupted:
                    raise asyncio.CancelledError
                assert process is not None
                assert process.stdout is not None and process.stderr is not None
                if on_start is not None:
                    on_start()
                content = bytearray()
                while block := await process.stdout.read(8192):
                    content.extend(block)
                    if len(content) > maximum:
                        return None, None
                data = bytes(content)
                # A failed worker ends with one short line, well below the pipe size.
                messages = await process.stderr.read(64 * 1024)
                await process.wait()
                _log_failure(args[1], messages, process.returncode)
                return data, process.returncode
        except TimeoutError:
            logger.warning(
                "No preview for a %s file: the renderer ran longer than %d seconds",
                args[1],
                run_timeout,
            )
        except OSError:
            pass
        finally:
            if process is not None:
                with suppress(ProcessLookupError):
                    if os.name == "posix":
                        os.killpg(process.pid, signal.SIGKILL)
                    elif process.returncode is None:
                        process.kill()
                await _owned_task(asyncio.create_task(process.wait()))
    finally:
        slot.release()
    return None, None


async def generate_storyboard(
    path: Path,
    name: str,
    *,
    run_timeout: float = STORYBOARD_TIMEOUT_SECONDS,
    on_start=None,
) -> tuple[str, bytes | None, dict[str, int | float] | None]:
    """Generate a JPEG Storyboard via an isolated worker process.

    Returns ("ok", jpeg_bytes, meta), ("skipped", None, None) for videos < 15 s
    or non-video files, or ("failed", None, None) on timeout/error. run_timeout
    covers rendering only; waiting behind other previews does not count.
    """
    suffix = Path(name).suffix.lower()
    if suffix not in VIDEO_FORMATS:
        return "skipped", None, None
    slot = _background_slots.setdefault(
        asyncio.get_running_loop(), asyncio.Semaphore(1)
    )
    resolved = str(await asyncio.to_thread(path.resolve))
    data, returncode = await _run_worker(
        [resolved, suffix, "storyboard"],
        slot=slot,
        run_timeout=run_timeout,
        maximum=STORYBOARD_HEADER.size + 4096 + MAX_STORYBOARD_BYTES,
        on_start=on_start,
    )
    if returncode != 0 or data is None or len(data) < STORYBOARD_HEADER.size:
        return "failed", None, None
    try:
        magic, meta_len, jpeg_len = STORYBOARD_HEADER.unpack_from(data)
        if (
            magic != STORYBOARD_MAGIC
            or meta_len > 4096
            or jpeg_len > MAX_STORYBOARD_BYTES
            or len(data) != STORYBOARD_HEADER.size + meta_len + jpeg_len
        ):
            return "failed", None, None
        meta_end = STORYBOARD_HEADER.size + meta_len
        meta = json.loads(data[STORYBOARD_HEADER.size : meta_end])
        if not isinstance(meta, dict):
            return "failed", None, None
        if meta.get("skipped") is True and jpeg_len == 0:
            return "skipped", None, None
        image = data[meta_end:]
        if (
            0 < len(image) <= MAX_STORYBOARD_BYTES
            and image.startswith(b"\xff\xd8\xff")
            and image.endswith(b"\xff\xd9")
        ):
            return "ok", image, meta
    except ValueError:
        pass
    return "failed", None, None


async def _generate(
    path: Path,
    name: str,
    *,
    raise_busy=False,
    on_start=None,
    background=False,
    remote_url=None,
    source_size=None,
    images=False,
    raise_no_artwork=False,
) -> bytes | None:
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED:
        return None
    slots = _background_slots if background else _slots
    slot = slots.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(1))
    args = [
        remote_url or str(await asyncio.to_thread(path.resolve)),
        suffix,
        *(
            ["remote", str(source_size)]
            if remote_url
            else ["background"]
            if background
            else []
        ),
        *(["images"] if images else []),
    ]
    maximum = (
        VIDEO_IMAGES_HEADER.size + MAX_BYTES + MAX_POSTER_BYTES if images else MAX_BYTES
    )
    # shortcut: outer hang guard above the worker's stall rule; tune if real
    # slow-network renders hit it.
    data, returncode = await _run_worker(
        args,
        slot=slot,
        run_timeout=900 if remote_url else 180,
        maximum=maximum,
        on_start=on_start,
        raise_busy=raise_busy,
        acquire_timeout=(
            None if (background or not raise_busy) else NATIVE_ADMISSION_SECONDS
        ),
    )
    if (
        returncode == 0
        and data is not None
        and (images or data.startswith(b"\xff\xd8\xff"))
    ):
        return data
    if raise_no_artwork and returncode == NO_ARTWORK_EXIT:
        raise NoArtwork
    return None


def _touch_lru(path: Path) -> None:
    """Advance the entry's mtime strictly so reads refresh LRU recency on disk."""
    global _last_lru_ns
    with _lru_lock:
        now = max(time.time_ns(), _last_lru_ns + 1)
        _last_lru_ns = now
    with suppress(OSError):
        os.utime(path, ns=(now, now))


def preview_cache_dir(cache_dir: Path) -> Path:
    """Unified 512 MiB disk LRU cache for Thumbnails, Posters, and Storyboards."""
    return cache_dir / "previews"


def _seal(image: bytes) -> bytes:
    """Encrypt an image for the disk, where it can outlive its deleted file."""
    if not encryption.configured():  # Only tests and tools run without a key.
        return image
    nonce = encryption.new_nonce()
    return SEAL + bytes.fromhex(nonce) + encryption.crypt(nonce, 0, image)


def _unseal(data: bytes) -> bytes:
    if data.startswith(SEAL) and encryption.configured():
        nonce = data[len(SEAL) : SEAL_BYTES].hex()
        return encryption.crypt(nonce, 0, data[SEAL_BYTES:])
    return data


def _seal_old_images(directory: Path) -> None:
    """Encrypt images that earlier versions cached as plain files."""
    if not encryption.configured():
        return
    for path in directory.glob("*.jpg"):
        with suppress(OSError):
            if len(path.stem) != 64 or path.is_symlink():
                continue
            with path.open("rb") as source:
                if source.read(len(JPEG)) != JPEG:
                    continue
            info = path.stat()
            write_checked_atomic(
                path,
                _seal(path.read_bytes()),
                min_free_bytes=64 * 1024**2,
                prefix=".thumbnail-",
            )
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))


def adopt_old_caches(directory: Path) -> None:
    """Move v2.2's separate thumbnail and poster caches into the shared cache.

    The file names are unchanged, so upgraded drives keep their images, and the
    old folders stop holding disk space outside the shared limit. Images from
    earlier versions are encrypted in place.
    """
    for name in ("thumbnails", "posters"):
        old = directory.parent / name
        if old.is_symlink() or not old.is_dir():
            continue
        images = [
            path
            for path in old.glob("*.jpg")
            if len(path.stem) == 64 and not path.is_symlink()
        ]
        if not images:
            continue
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        for path in images:
            target = directory / path.name
            with suppress(OSError):
                if target.exists():
                    path.unlink()
                else:
                    path.replace(target)
        with suppress(OSError):
            old.rmdir()  # Keeps the folder when it holds anything else.
    _seal_old_images(directory)
    _cache_bytes.pop(directory, None)
    _enforce_cache_limit(directory)


def location(directory: Path, channel: int, message: int, *, version=None) -> Path:
    value = f"{channel}:{message}"
    if version is not None:
        value += f":{version!r}"
    identity = hashlib.sha256(value.encode()).hexdigest()
    return directory / (identity + ".jpg")


def read(
    directory: Path, channel: int, message: int, *, maximum=MAX_BYTES, version=None
) -> bytes | None:
    path = location(directory, channel, message, version=version)
    try:
        if path.is_symlink() or path.stat().st_size > maximum + SEAL_BYTES:
            return None
        with path.open("rb") as source:
            data = _unseal(source.read(maximum + SEAL_BYTES + 1))
        if 0 < len(data) <= maximum and data.startswith(JPEG):
            _touch_lru(path)
            return data
        return None
    except OSError:
        return None


def save(
    directory: Path,
    channel: int,
    message: int,
    data: bytes,
    *,
    maximum=MAX_BYTES,
    version=None,
    backing_capacity_dir=None,
    storage_settings=None,
    min_free_bytes=0,
    outstanding_bytes=0,
) -> None:
    if not 0 < len(data) <= maximum or not data.startswith(JPEG):
        return
    data = _seal(data)
    target = location(directory, channel, message, version=version)
    try:
        write_checked_atomic(
            target,
            data,
            storage_settings=storage_settings,
            backing_capacity_dir=backing_capacity_dir,
            min_free_bytes=max(
                64 * 1024**2,
                min_free_bytes,
                getattr(storage_settings, "min_free_bytes", 0)
                if storage_settings is not None
                else 0,
            ),
            outstanding_bytes=outstanding_bytes,
            prefix=".thumbnail-",
        )
    except OSError:
        return
    _touch_lru(target)
    _enforce_cache_limit(directory, added=len(data))


def _enforce_cache_limit(directory: Path, *, added: int = 0) -> None:
    """Keep the shared disposable LRU cache of generated images within its limit.

    The folder is listed only on first use and when the running total reaches the
    limit. Replaced or externally removed files only make that total too high, and
    the next listing corrects it.
    """
    with _cache_lock:
        known = _cache_bytes.get(directory)
        if known is not None and known + added <= DISK_BYTES:
            _cache_bytes[directory] = known + added
            return
        entries = []
        for path in directory.glob("*.jpg"):
            try:
                if len(path.stem) == 64 and not path.is_symlink():
                    info = path.stat()
                    entries.append((info.st_mtime_ns, path, info.st_size))
            except FileNotFoundError:
                continue
        total = sum(row[2] for row in entries)
        # Free some room at once, so a full cache is not listed on every save.
        target = DISK_BYTES if total <= DISK_BYTES else DISK_BYTES * 95 // 100
        for _, path, size in sorted(entries):
            if total <= target:
                break
            with suppress(FileNotFoundError):
                path.unlink()
            total -= size
        _cache_bytes[directory] = total

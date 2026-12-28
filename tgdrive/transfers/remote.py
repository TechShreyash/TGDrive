"""Bounded, SSRF-resistant remote file inspection and downloading."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import logging
import mimetypes
import os
import re
import socket
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from email.message import Message
from functools import partial as bind
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import SplitResult, unquote, urljoin, urlsplit, urlunsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import DefaultResolver

from tgdrive import __version__
from tgdrive.core import sizing
from tgdrive.core.concurrency import await_owned
from tgdrive.storage.capacity import (
    measure_capacity,
    probe_for_directory,
    require_headroom,
)

if TYPE_CHECKING:
    from tgdrive.transfers.bandwidth import FileBandwidth
    from tgdrive.transfers.remote_partial import PartialFile
    from tgdrive.transfers.remote_ranges import RangePolicy

DEFAULT_MAX_BYTES = 4 * 1024 * 1024 * 1024
DEFAULT_CHUNK_SIZE = 1024 * 1024
REMOTE_MAX_ATTEMPTS = 4
# This much new data since the last failure starts a new count of attempts.
RETRY_PROGRESS_BYTES = 1024 * 1024
# A longer wait gives up the received bytes and the storage they use.
KEEP_PARTIAL_SECONDS = 600.0
# The longest name that Linux filesystems accept, in bytes.
MAX_STAGED_NAME_BYTES = 255
USER_AGENT = f"Mozilla/5.0 (compatible; TGDrive/{__version__})"
# Public-looking addresses that a cloud platform answers only from inside.
_PLATFORM_ADDRESSES = frozenset({"168.63.129.16"})
logger = logging.getLogger(__name__)
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+\d+-\d+/(\d+|\*)$", re.IGNORECASE)
_UNSAFE_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}


class RemoteError(RuntimeError):
    """Base class for safe remote-transfer failures."""


class UnsafeRemoteURL(RemoteError):
    """A URL or resolved address violates the outbound network policy."""


class RemoteResolutionError(RemoteError):
    """DNS resolution failed or returned unusable answers."""


class TooManyRedirects(RemoteError):
    """The configured manual redirect limit was exceeded."""


class RemoteHTTPError(RemoteError):
    def __init__(
        self, status: int, url: str, *, retry_after: str | None = None
    ) -> None:
        self.status = status
        self.url = url
        self.retry_after = retry_after
        super().__init__(f"remote server returned HTTP {status}")


class RemoteProtocolError(RemoteError):
    """The response cannot safely represent the requested file."""


class RemoteIncompleteResponse(RemoteProtocolError):
    """A known-length response ended before all promised bytes arrived."""


class RemoteRetriesExhausted(RemoteError):
    """A bounded source-retrieval retry cycle has failed."""


class RemoteTooLarge(RemoteError):
    def __init__(self, limit: int, observed: int | None = None) -> None:
        self.limit = limit
        self.observed = observed
        detail = f" ({observed} bytes observed)" if observed is not None else ""
        super().__init__(f"remote file exceeds the {limit}-byte limit{detail}")


class RemoteCancelled(RemoteError):
    """The supplied cancellation event was set."""


class RemoteTimeout(RemoteError):
    """The connect/read/total timeout budget expired."""


class RemoteDestinationExists(RemoteError):
    """The safe destination name already exists and overwrite is disabled."""


type ProgressCallback = Callable[[int, int | None], Awaitable[None] | None]
# Receives the name under which the file will be saved, before its first byte.
type NameCallback = Callable[[str], None]
# Next attempt, delay in seconds, failure, and how many received bytes stay staged.
type RetryCallback = Callable[[int, float, Exception, int], Awaitable[None] | None]


def source_retryable(error: BaseException) -> bool:
    # Invalid URLs, unsafe redirects, certificate failures, size/storage errors
    # and permanent HTTP responses must not become automatic request loops.
    if isinstance(error, aiohttp.ClientSSLError):
        return False
    if isinstance(error, RemoteHTTPError):
        return error.status in {408, 429, 500, 502, 503, 504}
    return isinstance(
        error,
        (
            aiohttp.ClientConnectionError,
            aiohttp.ClientPayloadError,
            ConnectionError,
            TimeoutError,
            RemoteResolutionError,
            RemoteTimeout,
            RemoteIncompleteResponse,
        ),
    )


class HTTPSessionLike(Protocol):
    def request(self, method: str, url: str, **kwargs: Any) -> Awaitable[Any]: ...

    def close(self) -> Awaitable[None] | None: ...


type SessionFactory = Callable[
    [AbstractResolver, aiohttp.ClientTimeout],
    HTTPSessionLike | Awaitable[HTTPSessionLike],
]


@dataclass(frozen=True, slots=True)
class RemoteTimeouts:
    connect: float = 10.0
    # Seconds without new bytes before a source counts as stalled.
    read: float = 30.0
    # No overall deadline by default: slow sources run as long as bytes arrive.
    total: float | None = None

    def __post_init__(self) -> None:
        if (
            self.connect <= 0
            or self.read <= 0
            or (self.total is not None and self.total <= 0)
        ):
            raise ValueError("remote timeouts must be positive")

    def to_aiohttp(self) -> aiohttp.ClientTimeout:
        return aiohttp.ClientTimeout(
            total=self.total,
            sock_connect=self.connect,
            sock_read=self.read,
        )


@dataclass(frozen=True, slots=True)
class RemoteFileInfo:
    url: str
    filename: str
    size: int | None
    content_type: str | None
    etag: str | None


@dataclass(frozen=True, slots=True)
class DownloadResult:
    path: Path
    url: str
    filename: str
    size: int
    content_type: str | None


def address_is_forbidden(address: str) -> bool:
    """Return whether an IP belongs to a non-public address category."""

    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError as error:
        raise RemoteResolutionError("DNS returned a non-IP address") from error

    addresses = [parsed]
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        addresses.append(parsed.ipv4_mapped)

    return any(
        # Shared address space (100.64.0.0/10) is neither private nor reserved
        # in ipaddress, but can reach internal services and cloud metadata.
        not ip.is_global
        or str(ip) in _PLATFORM_ADDRESSES
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
        for ip in addresses
    )


class ValidatingResolver(AbstractResolver):
    """Validate every DNS answer before aiohttp may connect to it.

    Installing this resolver in the connector is important: a separate DNS
    preflight alone would remain vulnerable to DNS rebinding between the check
    and the connection.
    """

    def __init__(
        self,
        resolver: AbstractResolver,
        *,
        allow_private: bool = False,
    ) -> None:
        self._resolver = resolver
        self.allow_private = allow_private
        self._closed = False

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_INET,
    ) -> list[ResolveResult]:
        try:
            answers = await self._resolver.resolve(host, port, family)
        except UnsafeRemoteURL:
            raise
        except Exception as error:
            raise RemoteResolutionError(f"could not resolve host {host!r}") from error

        if not answers:
            raise RemoteResolutionError(f"host {host!r} returned no DNS answers")
        if not self.allow_private:
            for answer in answers:
                address = answer.get("host")
                if not isinstance(address, str) or address_is_forbidden(address):
                    raise UnsafeRemoteURL(
                        f"host {host!r} resolves to a non-public address"
                    )
        return answers

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        result = self._resolver.close()
        if inspect.isawaitable(result):
            await result


def shorten_name(name: str, limit: int, *, length: Callable[[str], int] = len) -> str:
    """Cut a name's stem to fit ``limit``, keeping an ordinary extension."""
    if length(name) <= limit:
        return name
    stem, dot, extension = name.rpartition(".")
    extension = dot + extension
    if not stem or length(extension) > min(limit - 1, 20):
        stem, extension = name, ""
    while stem and length(stem + extension) > limit:
        stem = stem[:-1]
    return stem.rstrip(". ") + extension


def staged_name(name: str) -> str:
    """A name for the staged copy. The job keeps the complete name."""
    return shorten_name(
        name, MAX_STAGED_NAME_BYTES, length=lambda text: len(os.fsencode(text))
    )


def _literal_address(host: str) -> str | None:
    try:
        return str(ipaddress.ip_address(host.split("%", 1)[0]))
    except ValueError:
        return None


def safe_filename(
    content_disposition: str | None,
    url: str,
    content_type: str | None = None,
    *,
    fallback: str = "download.bin",
    max_length: int = 200,
) -> str:
    """Derive a cross-platform basename without trusting remote path data."""

    candidate: str | None = None
    if content_disposition:
        message = Message()
        message["content-disposition"] = content_disposition
        candidate = message.get_filename()

    if not candidate:
        candidate = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    return clean_filename(
        unquote(candidate or ""), content_type, fallback=fallback, max_length=max_length
    )


def clean_filename(
    name: str,
    content_type: str | None = None,
    *,
    fallback: str = "download.bin",
    max_length: int = 200,
) -> str:
    """Make a name safe on every platform. Its text is used as it is, not decoded."""
    candidate = name.replace("\\", "/").rsplit("/", 1)[-1]
    candidate = _UNSAFE_FILENAME_CHARS.sub("_", candidate).strip().rstrip(". ")

    if candidate in ("", ".", ".."):
        extension = mimetypes.guess_extension((content_type or "").split(";", 1)[0])
        candidate = f"download{extension}" if extension else fallback

    stem = candidate.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        candidate = f"_{candidate}"

    if max_length <= 0:
        raise ValueError("max_length must be positive")
    return shorten_name(candidate, max_length).rstrip(". ") or fallback


@dataclass(slots=True)
class _Source:
    """What one download remembers between its attempts."""

    parallel: bool
    ranges: bool = True
    partial: PartialFile | None = None

    @property
    def kept(self) -> int:
        """Received bytes that the next attempt can continue from."""
        partial = self.partial
        if not self.ranges or partial is None or not partial.resumable:
            return 0
        return partial.written

    def retryable(self, error: Exception) -> bool:
        if source_retryable(error):
            return True
        # An expired link is renewed once from the owner's URL.
        return (
            isinstance(error, RemoteHTTPError)
            and self.partial is not None
            and self.partial.renew
            and self.kept > 0
        )


class RemoteClient:
    """Inspect and adaptively retrieve remote files with strict network limits."""

    def __init__(
        self,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_redirects: int = 5,
        min_free_bytes: int = 0,
        backing_capacity_dir: Path | None = None,
        storage_settings: Any = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        timeouts: RemoteTimeouts | None = None,
        allow_private: bool = False,
        resolver: AbstractResolver | None = None,
        session: HTTPSessionLike | None = None,
        session_factory: SessionFactory | None = None,
        range_policy: RangePolicy | None = None,
        download_concurrency: int = 2,
        bandwidth: FileBandwidth | None = None,
    ) -> None:
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        if max_redirects < 0:
            raise ValueError("max_redirects cannot be negative")
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        if session is not None and session_factory is not None:
            raise ValueError("provide either session or session_factory, not both")

        self._resolver = (
            None
            if resolver is None
            else (
                resolver
                if isinstance(resolver, ValidatingResolver)
                else ValidatingResolver(resolver, allow_private=allow_private)
            )
        )
        self.allow_private = allow_private
        self.bandwidth = bandwidth
        self.max_bytes = max_bytes
        self.min_free_bytes = min_free_bytes
        self.backing_capacity_dir = backing_capacity_dir
        self.storage_settings = storage_settings
        self._capacity_check: ContextVar[Callable[[int], Awaitable[None]] | None] = (
            ContextVar("remote_capacity_check", default=None)
        )
        self.max_redirects = max_redirects
        self.chunk_size = chunk_size
        self.timeouts = timeouts or RemoteTimeouts()
        self._session = session
        self._session_factory = session_factory
        self._owns_session = session is None
        self._owns_resolver = resolver is None
        self._closed = False
        self._session_lock = asyncio.Lock()
        # One import's own session, so that imports never share cookies.
        self._import_session: ContextVar[HTTPSessionLike | None] = ContextVar(
            "remote_import_session", default=None
        )
        # Slow disk writes wait here instead of in the pool that serves pages.
        self._disk = ThreadPoolExecutor(
            sizing.current().disk_threads, "tgdrive-staging"
        )
        from tgdrive.transfers.remote_ranges import RangePolicy

        self.range_policy = range_policy or RangePolicy()
        self._range_slots = asyncio.Semaphore(sizing.current().range_connections)
        from tgdrive.transfers.remote_scheduler import URLDownloadScheduler

        self.scheduler = URLDownloadScheduler(download_concurrency)
        self._download_ticket: ContextVar[Any] = ContextVar(
            "url_download", default=None
        )

    async def __aenter__(self) -> RemoteClient:
        await self._get_session()
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._session_lock:
            if self._closed:
                return
            self._closed = True
            session = self._session if self._owns_session else None
            resolver = self._resolver if self._owns_resolver else None
        try:
            if session is not None:
                result = session.close()
                if inspect.isawaitable(result):
                    await result
        finally:
            if resolver is not None:
                await resolver.close()

    async def inspect(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RemoteFileInfo:
        """Inspect headers without downloading a response body."""

        try:
            async with self._own_session(), asyncio.timeout(self.timeouts.total):
                return await self._inspect(url, cancel_event=cancel_event)
        except TimeoutError as error:
            raise RemoteTimeout("remote inspection timed out") from error

    async def download(
        self,
        url: str,
        output_dir: str | Path,
        *,
        filename: str | None = None,
        overwrite: bool = False,
        cancel_event: asyncio.Event | None = None,
        progress: ProgressCallback | None = None,
        max_bytes: int | None = None,
        single_threaded: bool = False,
        can_promote: Callable[[], bool | None] | None = None,
        mode_changed: Callable[[str], Awaitable[None] | None] | None = None,
        retry: RetryCallback | None = None,
        retry_not_before: float = 0,
        check_capacity: Callable[[int], Awaitable[None]] | None = None,
        named: NameCallback | None = None,
    ) -> DownloadResult:
        """Retry temporary source failures within one shared operation budget.

        Received bytes are kept between attempts while the source proves that it
        still serves the same version. Otherwise the next attempt starts again.
        """
        from tgdrive.transfers.remote_ranges import RangeFallback

        source = _Source(parallel=not single_threaded)
        capacity_token = self._capacity_check.set(check_capacity)
        try:
            async with self._own_session(), asyncio.timeout(self.timeouts.total):
                if retry_not_before:
                    await self._wait_for_retry(
                        max(0, retry_not_before - time.time()), cancel_event
                    )
                attempt = 1
                counted = 0
                while True:
                    self._raise_if_cancelled(cancel_event)
                    try:
                        async with self.scheduler.admit(
                            lambda wait: self._cancelable(wait, cancel_event),
                            can_promote,
                            mode_changed,
                        ) as ticket:
                            token = self._download_ticket.set(ticket)
                            try:
                                return await self._download(
                                    url,
                                    Path(output_dir),
                                    source,
                                    filename=filename,
                                    overwrite=overwrite,
                                    cancel_event=cancel_event,
                                    progress=progress,
                                    max_bytes=self.max_bytes
                                    if max_bytes is None
                                    else max_bytes,
                                    named=named,
                                )
                            finally:
                                self._download_ticket.reset(token)
                    except RangeFallback as error:
                        # This can happen once: a restarted source never uses
                        # ranges again, so it does not count as an attempt.
                        source.ranges = False
                        failure: Exception = error
                        attempt -= 1
                        delay = 0.0
                    except Exception as error:
                        if not source.retryable(error):
                            raise
                        failure = error
                        kept = source.kept
                        if kept - counted >= RETRY_PROGRESS_BYTES:
                            attempt, counted = 1, kept
                        delay = self._retry_delay(error, attempt)
                    if attempt >= REMOTE_MAX_ATTEMPTS:
                        raise RemoteRetriesExhausted(
                            "Source download failed after 4 attempts. "
                            "Try again later or use another source link."
                        ) from failure
                    self._raise_if_cancelled(cancel_event)
                    if not source.kept or delay > KEEP_PARTIAL_SECONDS:
                        counted = 0
                        await self._discard_partial(source)
                    # The failed response and scheduler slot are released before
                    # callbacks or backoff can block another download.
                    if retry is not None:
                        result = retry(attempt + 1, delay, failure, source.kept)
                        if inspect.isawaitable(result):
                            await result
                    else:
                        logger.info(
                            "Source retry scheduled attempt=%s/%s error_type=%s "
                            "retry_after_seconds=%.3f kept_bytes=%s",
                            attempt + 1,
                            REMOTE_MAX_ATTEMPTS,
                            type(failure).__name__,
                            delay,
                            source.kept,
                        )
                    await self._wait_for_retry(delay, cancel_event)
                    attempt += 1
        except TimeoutError as error:
            raise RemoteTimeout("remote download timed out") from error
        finally:
            await self._discard_partial(source)
            self._capacity_check.reset(capacity_token)

    @staticmethod
    def _retry_delay(error: Exception, attempt: int) -> float:
        from tgdrive.transfers.remote_ranges import _retry_after

        delay = 2.0**attempt
        if isinstance(error, RemoteHTTPError) and error.retry_after is not None:
            delay = max(delay, _retry_after(error.retry_after))
        return delay

    async def _discard_partial(self, source: _Source) -> None:
        partial, source.partial = source.partial, None
        if partial is not None:
            await self._disk_io(partial.discard)

    async def _wait_for_retry(self, delay: float, cancel_event) -> None:
        await self._cancelable(asyncio.sleep(delay), cancel_event)

    async def _inspect(
        self,
        url: str,
        *,
        cancel_event: asyncio.Event | None,
    ) -> RemoteFileInfo:
        response = None
        final_url = url
        try:
            response, final_url = await self._request_following_redirects(
                url,
                headers={"Accept-Encoding": "identity", "Range": "bytes=0-0"},
                cancel_event=cancel_event,
            )
            if response.status not in (200, 206):
                raise RemoteHTTPError(
                    response.status,
                    final_url,
                    retry_after=self._header(response.headers, "Retry-After"),
                )
            content_type = self._header(response.headers, "Content-Type")
            name = self._source_name(response.headers, url, final_url)
            size = self._declared_size(response.status, response.headers)
            if self._body_is_encoded(response.headers, name):
                size = None
            self._enforce_size(size)
            return RemoteFileInfo(
                url=final_url,
                filename=name,
                size=size,
                content_type=(content_type.split(";", 1)[0] if content_type else None),
                etag=self._header(response.headers, "ETag"),
            )
        finally:
            await self._release_response(response)

    async def _download(
        self,
        url: str,
        output_dir: Path,
        source: _Source,
        *,
        filename: str | None,
        overwrite: bool,
        cancel_event: asyncio.Event | None,
        progress: ProgressCallback | None,
        max_bytes: int,
        named: NameCallback | None = None,
    ) -> DownloadResult:
        from tgdrive.transfers.remote_ranges import download_ranges

        response = content = None
        partial = source.partial
        try:
            if partial is None:
                response, content, partial = await self._open_source(
                    url,
                    output_dir,
                    source,
                    filename=filename,
                    overwrite=overwrite,
                    cancel_event=cancel_event,
                    progress=progress,
                    max_bytes=max_bytes,
                    named=named,
                )
            else:
                await self._report_progress(progress, partial.written, partial.size)
            output_dir = partial.path.parent
            size = partial.size
            ticket = self._download_ticket.get()
            while size is None or partial.written < size:
                if response is None or (
                    source.parallel
                    and self.range_policy.max_connections > 1
                    and partial.version is not None
                    and size is not None
                    and size - partial.written >= self.range_policy.minimum_size
                    and (ticket is None or ticket.full_speed)
                ):
                    # A waiting source can switch to parallel ranges in-place
                    # after promotion, keeping its already received prefix.
                    await download_ranges(
                        self,
                        partial,
                        url,
                        output_dir,
                        cancel_event,
                        progress,
                        parallel=source.parallel,
                        initial=response,
                    )
                    break
                chunk = await self._read_chunk(content, cancel_event)
                if not chunk:
                    break
                self._enforce_size(partial.written + len(chunk), max_bytes)
                await self._disk_io(
                    self._write_chunk, partial.file, chunk, output_dir, partial.written
                )
                partial.append(len(chunk))
                await self._report_progress(progress, partial.written, size)

            if size is not None and partial.written != size:
                error_type = (
                    RemoteIncompleteResponse
                    if partial.written < size
                    else RemoteProtocolError
                )
                raise error_type(
                    f"remote stream ended at {partial.written} of {size} bytes"
                )

            partial.file.close()
            final_path = output_dir / staged_name(partial.name)
            await self._disk_io(
                self._publish_temp, partial.path, final_path, overwrite=overwrite
            )
            source.partial = None
            return DownloadResult(
                path=final_path,
                url=partial.url,
                filename=partial.name,
                size=partial.written,
                content_type=partial.content_type,
            )
        finally:
            await self._release_response(response)

    async def _open_source(
        self,
        url: str,
        output_dir: Path,
        source: _Source,
        *,
        filename: str | None,
        overwrite: bool,
        cancel_event: asyncio.Event | None,
        progress: ProgressCallback | None,
        max_bytes: int,
        named: NameCallback | None = None,
    ) -> tuple[Any, Any, PartialFile]:
        """Start a full response, its readable body and its empty staged file."""
        from tgdrive.transfers.remote_encoding import GzipBody
        from tgdrive.transfers.remote_partial import PartialFile, SourceVersion

        response, final_url = await self._request_following_redirects(
            url,
            headers={"Accept-Encoding": "identity"},
            cancel_event=cancel_event,
        )
        opened = False
        try:
            headers = response.headers
            if response.status != 200:
                raise RemoteHTTPError(
                    response.status,
                    final_url,
                    retry_after=self._header(headers, "Retry-After"),
                )
            content_type = self._header(headers, "Content-Type")
            name = (
                self._source_name(headers, url, final_url)
                if filename is None
                else clean_filename(filename, content_type)
            )
            if named is not None:
                named(name)
            size = self._declared_size(response.status, headers)
            # A labelled encoding makes it unclear which bytes a range counts.
            labelled = self._header(headers, "Content-Encoding") or "identity"
            version = (
                SourceVersion.from_headers(headers)
                if source.ranges and labelled.strip().lower() == "identity"
                else None
            )
            content = response.content
            if self._body_is_encoded(headers, name):
                # The stated size counts the compressed bytes.
                content, size = GzipBody(content), None
            self._enforce_size(size, max_bytes)
            output_dir = await self._disk_io(self._prepare_output_dir, output_dir)
            if (output_dir / staged_name(name)).exists() and not overwrite:
                raise RemoteDestinationExists(f"destination {name!r} already exists")

            # The journal owner admits storage before temp-file checks or body
            # reads, including when a restarted source retains an old claim.
            await self._report_progress(progress, 0, size)
            capacity_check = self._capacity_check.get()
            if capacity_check is not None:
                await capacity_check(4096)
            await self._disk_io(self._check_output_capacity, output_dir, 4096)
            file = tempfile.NamedTemporaryFile(  # noqa: SIM115
                mode="wb",
                prefix=".download-",
                suffix=".part",
                dir=output_dir,
                delete=False,
            )
            partial = source.partial = PartialFile(
                path=Path(file.name),
                file=file,
                name=name,
                url=final_url,
                size=size,
                version=version,
                content_type=content_type.split(";", 1)[0] if content_type else None,
            )
            opened = True
            return response, content, partial
        finally:
            if not opened:
                await self._release_response(response)

    async def _request_following_redirects(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        cancel_event: asyncio.Event | None,
    ) -> tuple[Any, str]:
        current = url
        session = await self._get_session()

        for redirect_count in range(self.max_redirects + 1):
            self._raise_if_cancelled(cancel_event)
            current = await self._cancelable(self._validate_url(current), cancel_event)
            response = await self._cancelable(
                session.request(
                    "GET",
                    current,
                    headers=dict(headers),
                    allow_redirects=False,
                    timeout=self.timeouts.to_aiohttp(),
                ),
                cancel_event,
                cleanup=self._release_response,
            )
            if response.status not in _REDIRECT_STATUSES:
                return response, current

            location = self._header(response.headers, "Location")
            await self._release_response(response)
            if not location:
                raise RemoteProtocolError("redirect response omitted Location")
            if redirect_count >= self.max_redirects:
                raise TooManyRedirects(
                    f"remote exceeded {self.max_redirects} redirect(s)"
                )
            current = urljoin(current, location)

        raise AssertionError("redirect loop exhausted unexpectedly")

    def check_url(self, url: str) -> SplitResult:
        """Refuse a link that needs no name lookup to be known as unusable."""
        if not isinstance(url, str) or not url:
            raise UnsafeRemoteURL("remote URL must be a non-empty string")
        if any(ord(character) < 0x20 for character in url):
            raise UnsafeRemoteURL("remote URL contains control characters")

        parsed = urlsplit(url)
        if parsed.scheme.lower() not in ("http", "https"):
            raise UnsafeRemoteURL("only http and https URLs are allowed")
        if parsed.username is not None or parsed.password is not None:
            raise UnsafeRemoteURL("userinfo is not allowed in remote URLs")
        if not parsed.hostname:
            raise UnsafeRemoteURL("remote URL must include a hostname")
        try:
            _ = parsed.port
        except ValueError as error:
            raise UnsafeRemoteURL("remote URL has an invalid port") from error

        if (literal := _literal_address(parsed.hostname)) is None:
            try:
                parsed.hostname.encode("idna")
            except UnicodeError as error:
                raise UnsafeRemoteURL("remote hostname is invalid") from error
        elif not self.allow_private and address_is_forbidden(literal):
            raise UnsafeRemoteURL("remote URL uses a non-public IP address")
        return parsed

    async def _validate_url(self, url: str) -> str:
        parsed = self.check_url(url)
        host = cast(str, parsed.hostname)
        if _literal_address(host) is None:
            resolver = self._resolver
            if resolver is None:
                raise RuntimeError("remote resolver was not initialized")
            port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
            await resolver.resolve(host, port, socket.AF_UNSPEC)
        return urlunsplit(
            (
                parsed.scheme.lower(),
                parsed.netloc,
                parsed.path or "/",
                parsed.query,
                "",
            )
        )

    def _new_session(
        self, connector: aiohttp.BaseConnector, *, owner: bool = True
    ) -> aiohttp.ClientSession:
        return aiohttp.ClientSession(
            connector=connector,
            connector_owner=owner,
            timeout=self.timeouts.to_aiohttp(),
            auto_decompress=False,
            trust_env=False,
            read_bufsize=self.chunk_size,
            headers={"User-Agent": USER_AGENT},
        )

    @asynccontextmanager
    async def _own_session(self) -> AsyncIterator[None]:
        """Give one import empty cookies on the shared, validating connector."""
        shared = await self._get_session()
        if not isinstance(shared, aiohttp.ClientSession) or shared.connector is None:
            yield
            return
        async with self._new_session(shared.connector, owner=False) as session:
            token = self._import_session.set(session)
            try:
                yield
            finally:
                self._import_session.reset(token)

    async def _get_session(self) -> HTTPSessionLike:
        if (own_session := self._import_session.get()) is not None:
            return own_session
        async with self._session_lock:
            if self._closed:
                raise RemoteError("remote client is closed")
            if self._resolver is None:
                self._resolver = ValidatingResolver(
                    DefaultResolver(),
                    allow_private=self.allow_private,
                )
            resolver = self._resolver
            if self._session is not None:
                return self._session

            if self._session_factory is not None:
                value = self._session_factory(resolver, self.timeouts.to_aiohttp())
                self._session = await value if inspect.isawaitable(value) else value
            else:
                self._session = self._new_session(
                    aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False)
                )
            return self._session

    def _check_output_capacity(self, directory, required_bytes):
        try:
            probe = (
                probe_for_directory(self.storage_settings, directory)
                if self.storage_settings is not None
                else self.backing_capacity_dir
            )
            require_headroom(
                measure_capacity(directory, probe_directory=probe),
                required_bytes,
                reserve_bytes=self.min_free_bytes,
            )
        except OSError as error:
            raise RemoteError(
                "Temporary storage is full or its capacity is unavailable. "
                "Check server storage and retry."
            ) from error

    def _write_chunk(
        self, output: Any, chunk: bytes, directory: Path, offset: int
    ) -> None:
        self._check_output_capacity(directory, len(chunk))
        remaining = memoryview(chunk)
        while remaining:
            written = os.pwrite(output.fileno(), remaining, offset)
            if written <= 0:
                raise OSError("remote staging write made no progress")
            remaining = remaining[written:]
            offset += written

    async def _disk_io(
        self, operation: Callable[..., Any], *args: Any, **kwargs: Any
    ) -> Any:
        capacity_check = self._capacity_check.get()
        if operation == self._write_chunk and capacity_check is not None:
            # Range workers inherit the per-download context. Journal owners
            # decide whether these bytes are already covered by their claim.
            await capacity_check(len(args[1]))
        # Cancelling an await does not stop its thread. Drain the write before
        # any worker/file cleanup can close or reuse its descriptor.
        worker = asyncio.get_running_loop().run_in_executor(
            self._disk, bind(operation, *args, **kwargs)
        )
        return await await_owned(worker, cancel_on_exception=True)

    async def _read_chunk(
        self,
        content: Any,
        cancel_event: asyncio.Event | None,
        limit: int | None = None,
    ) -> bytes:
        from tgdrive.transfers.remote_scheduler import WARM_READ_SIZE

        ticket = self._download_ticket.get()
        if ticket is not None:
            await self._cancelable(ticket.pace(), cancel_event)
        size = self.chunk_size if limit is None else limit
        if self.bandwidth is not None:
            size = min(size, self.bandwidth.download.quantum())
        if ticket is not None and not ticket.full_speed:
            size = min(size, WARM_READ_SIZE)
        result = await self._cancelable(content.read(size), cancel_event)
        if self.bandwidth is not None:
            await self._cancelable(
                self.bandwidth.download.acquire(len(result)), cancel_event
            )
        if ticket is not None:
            ticket.received(len(result))
        return result

    async def _cancelable(
        self,
        operation: Awaitable[Any],
        cancel_event: asyncio.Event | None,
        *,
        cleanup: Callable[[Any], Awaitable[None]] | None = None,
    ) -> Any:
        if cancel_event is None:
            return await operation
        read_task = asyncio.ensure_future(operation)
        cancel_task = asyncio.create_task(cancel_event.wait())
        delivered = False
        try:
            await asyncio.wait(
                (read_task, cancel_task),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_event.is_set():
                read_task.cancel()
                raise RemoteCancelled("remote download was cancelled")
            result = await read_task
            delivered = True
            return result
        finally:
            cancel_task.cancel()
            if not read_task.done():
                read_task.cancel()
            await asyncio.gather(read_task, cancel_task, return_exceptions=True)
            if (
                cleanup is not None
                and not delivered
                and not read_task.cancelled()
                and read_task.exception() is None
            ):
                await cleanup(read_task.result())

    @staticmethod
    async def _report_progress(
        callback: ProgressCallback | None,
        current: int,
        total: int | None,
    ) -> None:
        if callback is None:
            return
        value = callback(current, total)
        if inspect.isawaitable(value):
            await value

    @staticmethod
    def _raise_if_cancelled(cancel_event: asyncio.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise RemoteCancelled("remote operation was cancelled")

    def _enforce_size(self, size: int | None, limit: int | None = None) -> None:
        maximum = self.max_bytes if limit is None else limit
        if size is not None and size > maximum:
            raise RemoteTooLarge(maximum, size)

    @classmethod
    def _declared_size(cls, status: int, headers: Mapping[str, str]) -> int | None:
        content_range = cls._header(headers, "Content-Range")
        if content_range:
            match = _CONTENT_RANGE_RE.fullmatch(content_range.strip())
            if match and match.group(1) != "*":
                return int(match.group(1))
        if status == 200:
            content_length = cls._header(headers, "Content-Length")
            if content_length is not None:
                try:
                    value = int(content_length)
                except ValueError as error:
                    raise RemoteProtocolError(
                        "invalid Content-Length header"
                    ) from error
                if value < 0:
                    raise RemoteProtocolError("negative Content-Length header")
                return value
        return None

    @classmethod
    def _source_name(cls, headers: Mapping[str, str], url: str, final_url: str) -> str:
        from tgdrive.transfers.remote_encoding import naming_url

        return safe_filename(
            cls._header(headers, "Content-Disposition"),
            naming_url(url, final_url),
            cls._header(headers, "Content-Type"),
        )

    @classmethod
    def _body_is_encoded(cls, headers: Mapping[str, str], name: str) -> bool:
        """Whether the body must be decoded to get the file the source describes."""
        from tgdrive.transfers.remote_encoding import stored_as_gzip

        encoding = (cls._header(headers, "Content-Encoding") or "").strip().lower()
        if encoding in {"", "identity"}:
            return False
        if encoding not in {"gzip", "x-gzip"}:
            raise RemoteProtocolError("remote ignored identity content encoding")
        return not stored_as_gzip(name, cls._header(headers, "Content-Type"))

    @staticmethod
    def _header(headers: Mapping[str, str], name: str) -> str | None:
        from tgdrive.transfers.remote_partial import header

        return header(headers, name)

    @staticmethod
    async def _release_response(response: Any | None) -> None:
        if response is None:
            return
        release = getattr(response, "release", None)
        if callable(release):
            result = release()
            if inspect.isawaitable(result):
                await result
            return
        close = getattr(response, "close", None)
        if callable(close):
            result = close()
            if inspect.isawaitable(result):
                await result

    @staticmethod
    def _prepare_output_dir(output_dir: Path) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        return output_dir.resolve()

    @staticmethod
    def _publish_temp(temp_path: Path, final_path: Path, *, overwrite: bool) -> None:
        if overwrite:
            os.replace(temp_path, final_path)
        else:
            try:
                os.link(temp_path, final_path)
            except FileExistsError as error:
                raise RemoteDestinationExists(
                    f"destination {final_path.name!r} already exists"
                ) from error
            else:
                temp_path.unlink()

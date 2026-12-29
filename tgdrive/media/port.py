"""Domain port, exceptions, and shared helpers isolating Telegram from media."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from tgdrive.media.media_scheduler import MediaPriority, MediaPriorityScope

type BlockKey = tuple[object, ...]

MEDIA_BLOCK_BYTES = 1024 * 1024
PDF_PREVIEW_BYTES = 256 * 1024**2

MEDIA_ATTRIBUTES = (
    "document",
    "video",
    "audio",
    "photo",
    "sticker",
    "animation",
    "voice",
    "video_note",
)


class MediaError(RuntimeError):
    """Base domain error for media reading, caching, and preview delivery."""


class MediaQueueFull(MediaError):
    """Retryable origin overload; cached delivery does not enter this queue."""

    code = "TELEGRAM_QUEUE_FULL"
    detail = "Telegram origin queue is full; retry shortly"

    def __init__(self, retry_after: int = 1) -> None:
        self.retry_after = max(1, retry_after)
        super().__init__(self.detail)


class MediaConflictError(MediaError):
    """Stored media changed or ended early during a read."""


class MediaUnsupportedError(MediaError):
    """The file format does not support the requested preview."""


class MediaInvalidError(MediaError):
    """The file exceeded preview limits or could not be parsed."""


class MediaUnavailableError(MediaError):
    """Media delivery or rebuild service is not currently ready."""


class TelegramVariantNotFound(ValueError):
    """The requested rendition does not belong to this message."""


class TelegramFileNotFound(FileNotFoundError):
    public_detail = (
        "The stored file is missing or changed in Telegram. Restore it from a "
        "configured channel backup, or upload the original file again. "
        "Do not edit or delete messages in TGDrive's storage channel."
    )
    # Someone with a link can neither restore the file nor needs to know where it is.
    visitor_detail = (
        "This file is unavailable right now. "
        "Ask the person who shared it to restore it."
    )
    code = "TELEGRAM_FILE_MISSING"


@dataclass(frozen=True, slots=True)
class MediaErrorInfo:
    """Transport-neutral classification of a provider error."""

    kind: Literal["flood_wait", "rpc"]
    seconds: int = 0


@dataclass(frozen=True, slots=True)
class StoredDocument:
    """A document the catalog already identifies, before Telegram is asked.

    It gives the same block keys as the message it stands for, so cached blocks
    need no account. The first missing block fetches and compares the message.
    """

    chat_id: int
    id: int
    document_id: int
    size: int

    def block(self, index: int) -> tuple[BlockKey, int] | None:
        expected = min(MEDIA_BLOCK_BYTES, self.size - index * MEDIA_BLOCK_BYTES)
        if expected <= 0:
            return None
        key = (
            self.chat_id,
            self.id,
            "document",
            self.document_id,
            self.size,
            index,
        )
        return key, expected

    def check(self, pool: object, message: object) -> None:
        """Reject a message that no longer holds the document in the catalog."""
        if message is None or getattr(message, "empty", False):
            raise TelegramFileNotFound("A stored file part is missing from Telegram")
        found = block_identity_for(pool, message)
        if found is None or found[0][-2] != self.size:
            raise TelegramFileNotFound("A stored file part has changed size")
        if found[0][2:4] != ("document", self.document_id):
            raise TelegramFileNotFound("A stored file part was replaced in Telegram")


class TelegramMediaClient(Protocol):
    """Minimum media client contract required by TGDrive's media layer."""

    name: str

    async def get_messages(self, channel: int, *, message_ids: int) -> Any: ...

    def stream_media(
        self,
        message: object,
        *,
        limit: int,
        offset: int,
        use_cache: bool = ...,
    ) -> AsyncIterator[bytes]: ...


class TelegramMediaPort(Protocol):
    """Unidirectional boundary between media delivery and Telegram transport."""

    def lease(
        self,
        *,
        premium: bool = False,
        premium_required: bool | None = None,
        prefer_premium: bool = False,
        client_name: str | None = None,
        preferred_download_client: Any = None,
        previous_download_clients: Sequence[Any] = (),
        download_message: object = None,
        position: int | None = None,
        media: bool = False,
        allow_users: bool = False,
        download: bool = False,
        respect_cooldown: bool = False,
        priority: MediaPriority | MediaPriorityScope = "demand",
        request_id: str | None = None,
    ) -> AbstractAsyncContextManager[Any]: ...

    async def download_capacity(self) -> int: ...

    def kind_of(self, client: Any) -> str: ...

    def report_failure(
        self, client: Any, error: BaseException
    ) -> Awaitable[Exception | None]: ...

    def defer_client(self, client_name: str, deadline: float) -> Awaitable[None]: ...

    def classify_error(self, error: BaseException) -> MediaErrorInfo | None: ...

    def block_identity(
        self, message: object, index: int = 0
    ) -> tuple[BlockKey, int] | None: ...


def extract_media(message: object) -> Any | None:
    """Return the first media attribute present on a Telegram message."""
    for attribute in MEDIA_ATTRIBUTES:
        media = getattr(message, attribute, None)
        if media is not None:
            return media
    return None


def classify_media_error(pool: object, error: BaseException) -> MediaErrorInfo | None:
    """Classify a provider error without importing Telethon in media modules."""
    classifier: Callable[[BaseException], MediaErrorInfo | None] | None = getattr(
        pool, "classify_error", None
    )
    if callable(classifier):
        return classifier(error)
    return None


def stored_document(
    pool: object, channel: int, part: Mapping[str, Any]
) -> StoredDocument | None:
    """Describe a catalog part whose blocks can be keyed without Telegram."""
    if part.get("document_id") is None or not (
        callable(getattr(pool, "download_capacity", None))
        and callable(getattr(pool, "block_identity", None))
    ):
        return None
    return StoredDocument(
        channel, part["message_id"], part["document_id"], part["size"]
    )


def is_retryable_media_error(pool: object, error: BaseException) -> bool:
    """True when a media read error may be retried on another account."""
    return isinstance(error, OSError) or classify_media_error(pool, error) is not None


def data_center_of(message: object) -> int | None:
    """The data center that has the file of a Telegram message."""
    native = getattr(message, "native", message)
    media = getattr(native, "document", None) or getattr(native, "photo", None)
    return getattr(media, "dc_id", None)


def reads_directly(client: object, message: object) -> bool:
    """Whether an account can read a file without opening a connection first."""
    check = getattr(client, "reads_directly", None)
    return message is None or not callable(check) or bool(check(message))


def block_identity_for(
    pool: object, message: object, index: int = 0
) -> tuple[BlockKey, int] | None:
    """Resolve an immutable block identity via the pool's media port."""
    if isinstance(message, StoredDocument):
        return message.block(index)
    resolver = getattr(pool, "block_identity", None)
    if callable(resolver):
        return cast(tuple[BlockKey, int] | None, resolver(message, index))
    return None

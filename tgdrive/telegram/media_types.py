"""Telethon media descriptors, selection wrappers, and message protocols."""

from __future__ import annotations

import copy
import hashlib
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Protocol, TypedDict

from telethon import types

if TYPE_CHECKING:
    from tgdrive.telegram.clients import Client

_DOWNLOAD_BLOCK = 1024**2

BlockKey = (
    tuple[int | None, int, str, int, int, int]
    | tuple[int | None, int, str, int, str, int, int]
)
PhotoSizeWithBytes = (
    types.PhotoSize | types.PhotoSizeProgressive | types.PhotoCachedSize
)
MediaTarget = types.Document | types.Photo | object


class MediaDescriptor(TypedDict):
    id: str
    label: str
    width: int | None
    height: int | None
    duration: float | None
    size: int | None
    mime_type: str
    is_original: bool


class MediaDescription(TypedDict):
    original: MediaDescriptor | None
    variants: list[MediaDescriptor]


class ProgressCallback(Protocol):
    def __call__(self, current: int, total: int, /) -> object: ...


class BotModeProtocol(Protocol):
    def allows(self, user_id: int | None, /) -> bool: ...

    async def _button(self, client: Client, event: Any, /) -> None: ...

    async def _unauthorized(
        self, client: Client, message: TelegramMessage, /
    ) -> None: ...

    async def _file(self, client: Client, message: TelegramMessage, /) -> None: ...

    async def _help(self, client: Client, message: TelegramMessage, /) -> None: ...

    async def _set_folder(
        self, client: Client, message: TelegramMessage, /
    ) -> None: ...

    async def _current_folder(
        self, client: Client, message: TelegramMessage, /
    ) -> None: ...

    async def _cancel(self, client: Client, message: TelegramMessage, /) -> None: ...

    async def _folder_query(
        self, client: Client, message: TelegramMessage, /
    ) -> None: ...


def _block_identity(message: object, index: int) -> tuple[BlockKey, int] | None:
    native: Any = getattr(message, "native", message)
    target: Any = (
        message.download_media
        if isinstance(message, TelegramMediaSelection)
        else native
    )
    document = (
        target
        if isinstance(target, types.Document)
        else getattr(target, "document", None)
    )
    if isinstance(document, types.Document):
        doc_key: BlockKey = (
            getattr(native, "chat_id", None),
            native.id,
            "document",
            document.id,
            document.size,
            index,
        )
        size = document.size
        expected = min(_DOWNLOAD_BLOCK, max(0, size - index * _DOWNLOAD_BLOCK))
        return (doc_key, expected) if expected else None
    photo = (
        target if isinstance(target, types.Photo) else getattr(target, "photo", None)
    )
    if not isinstance(photo, types.Photo) or not photo.sizes:
        return None
    rendition = photo.sizes[-1]
    size = _photo_size(rendition)
    if size is None:
        return None
    expected = min(_DOWNLOAD_BLOCK, max(0, size - index * _DOWNLOAD_BLOCK))
    if not expected:
        return None
    photo_key: BlockKey = (
        getattr(native, "chat_id", None),
        native.id,
        "photo",
        photo.id,
        rendition.type,
        size,
        index,
    )
    return (photo_key, expected)


def _variant_id(message: object, identity: str) -> str:
    native: Any = getattr(message, "native", message)
    value = f"{getattr(native, 'chat_id', None)}:{native.id}:{identity}".encode()
    return "v-" + hashlib.sha256(value).hexdigest()[:24]


def _document_info(
    document: types.Document, *, original: bool, identity: str
) -> MediaDescriptor:
    video = next(
        (
            item
            for item in document.attributes
            if isinstance(item, types.DocumentAttributeVideo)
        ),
        None,
    )
    width = video.w if video else None
    height = video.h if video else None
    return MediaDescriptor(
        id=identity,
        label="Original" if original else f"{height}p" if height else "Video variant",
        width=width,
        height=height,
        duration=video.duration if video else None,
        size=document.size,
        mime_type=document.mime_type,
        is_original=original,
    )


def _photo_size(size: types.TypePhotoSize) -> int | None:
    if isinstance(size, types.PhotoSize):
        return size.size
    if isinstance(size, types.PhotoSizeProgressive):
        return max(size.sizes, default=0)
    if isinstance(size, types.PhotoCachedSize):
        return len(size.bytes)
    return None


def _media_options(message: object) -> list[tuple[MediaDescriptor, MediaTarget]]:
    native: Any = getattr(message, "native", message)
    document = getattr(native, "document", None)
    if isinstance(document, types.Document):
        options: list[tuple[MediaDescriptor, MediaTarget]] = [
            (_document_info(document, original=True, identity="original"), native)
        ]
        for alternate in (
            getattr(getattr(native, "media", None), "alt_documents", None) or []
        ):
            if not isinstance(alternate, types.Document) or alternate.id == document.id:
                continue
            identity = _variant_id(message, f"document:{alternate.id}")
            options.append(
                (
                    _document_info(alternate, original=False, identity=identity),
                    alternate,
                )
            )
        return options
    photo = getattr(native, "photo", None)
    if not isinstance(photo, types.Photo):
        return []
    sizes: list[PhotoSizeWithBytes] = [
        size
        for size in photo.sizes
        if isinstance(
            size, (types.PhotoSize, types.PhotoSizeProgressive, types.PhotoCachedSize)
        )
        and _photo_size(size)
    ]
    if not sizes:
        return []
    options = []
    for index, size in enumerate(reversed(sizes)):
        original = index == 0
        identity = (
            "original"
            if original
            else _variant_id(message, f"photo:{photo.id}:{size.type}")
        )
        selected = copy.copy(photo)
        selected_sizes: list[types.TypePhotoSize] = [size]
        selected.sizes = selected_sizes
        info = MediaDescriptor(
            id=identity,
            label="Original" if original else f"{size.w}x{size.h}",
            width=size.w,
            height=size.h,
            duration=None,
            size=_photo_size(size),
            mime_type="image/jpeg",
            is_original=original,
        )
        options.append((info, selected))
    return options


class TelegramMediaSelection:
    """A selected rendition tied to its source message, without changing storage."""

    def __init__(
        self, message: object, descriptor: MediaDescriptor, media: MediaTarget
    ) -> None:
        self.source_message: Any = getattr(message, "source_message", message)
        self.native: Any = getattr(message, "native", message)
        self.variant_id: str = descriptor["id"]
        self.download_media: MediaTarget = media
        self.id: int = self.native.id
        metadata = SimpleNamespace(
            file_size=descriptor["size"],
            file_name=None,
            mime_type=descriptor["mime_type"],
        )
        self.photo = metadata if isinstance(media, types.Photo) else None
        self.document = metadata if self.photo is None else None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.native, name)


class TelegramMessage:
    def __init__(self, client: Client, message: Any) -> None:
        self._client = client
        self.native = message
        self.id = message.id
        self.empty = False
        self.from_user = SimpleNamespace(id=message.sender_id)
        self.text = message.raw_text or ""
        self.command = self.text.split()
        self.photo: SimpleNamespace | None = None
        self.document: SimpleNamespace | None = None
        self.media = SimpleNamespace(value="photo" if message.photo else "document")
        # Telethon also reports the preview picture of a link as the file.
        link = isinstance(getattr(message, "media", None), types.MessageMediaWebPage)
        if message.file and not link:
            media = SimpleNamespace(
                file_size=message.file.size, file_name=message.file.name
            )
            if message.photo:
                self.photo = media
            else:
                self.document = media

    def __getattr__(self, name: str) -> Any:
        return getattr(self.native, name)

    async def reply_text(
        self, text: str, reply_markup: object = None, *, parse_mode: str | None = None
    ) -> TelegramMessage:
        sent = await self.native.reply(
            text, buttons=reply_markup, parse_mode=parse_mode
        )
        return TelegramMessage(self._client, sent)

    async def edit_text(
        self, text: str, reply_markup: object = None, *, parse_mode: str | None = None
    ) -> object:
        return await self.native.edit(text, buttons=reply_markup, parse_mode=parse_mode)

    async def copy(self, channel: int, **_kwargs: object) -> TelegramMessage:
        identity = f"{channel}:{self.native.chat_id}:{self.id}".encode()
        random_id = int.from_bytes(
            hashlib.blake2b(identity, digest_size=8).digest(), "big", signed=True
        )
        return await self._client.copy_media(channel, self.native, random_id=random_id)

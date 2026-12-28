"""Turn the stored bytes of one file in an archive into its content.

Works on a few MiB at a time, whatever the size of the file, and never writes
anything to disk.
"""

from __future__ import annotations

import asyncio
import zlib
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

from tgdrive.media.port import MediaInvalidError

PIECE_BYTES = 1024 * 1024
DAMAGED = "This file is damaged inside the archive. Download the archive instead."


@dataclass(frozen=True, slots=True)
class ArchiveEntry:
    """Where one file lies in an archive, and what the archive says about it."""

    name: str
    size: int
    stored_size: int
    crc: int | None  # A TAR has no checksum of its files.
    deflated: bool
    start: int

    @classmethod
    def from_worker(cls, result: dict[str, Any], *, archive_size: int) -> ArchiveEntry:
        """Check the answer of the process that read the untrusted directory."""
        try:
            entry = cls(**{key: result[key] for key in cls.__slots__})
        except KeyError as error:
            raise MediaInvalidError(DAMAGED) from error
        numbers = entry.size, entry.stored_size, entry.crc or 0, entry.start
        if (
            not isinstance(entry.name, str)
            or type(entry.deflated) is not bool
            or any(type(number) is not int or number < 0 for number in numbers)
            or (entry.crc is None and entry.deflated)
            or entry.start + entry.stored_size > archive_size
        ):
            raise MediaInvalidError(DAMAGED)
        return entry


class _Decoder:
    """Decode in bounded steps and hold the result to the declared size."""

    def __init__(self, entry: ArchiveEntry) -> None:
        self.entry = entry
        self.written = 0
        self._crc = 0
        self._inflate = zlib.decompressobj(-zlib.MAX_WBITS) if entry.deflated else None

    def step(self, data: bytes) -> tuple[bytes, bytes, bool]:
        """One piece, the input left over, and whether more output may wait."""
        left = self.entry.size - self.written
        more = False
        if self._inflate is None:
            piece, rest = data, b""
        else:
            if self._inflate.eof and data:
                raise MediaInvalidError(DAMAGED)
            # One byte beyond the declared size is enough to notice a lie.
            limit = min(PIECE_BYTES, left + 1)
            try:
                piece = self._inflate.decompress(data, limit)
            except zlib.error as error:
                raise MediaInvalidError(DAMAGED) from error
            if self._inflate.unused_data:
                raise MediaInvalidError(DAMAGED)
            rest = self._inflate.unconsumed_tail
            more = bool(rest) or len(piece) == limit
        if len(piece) > left:
            raise MediaInvalidError(DAMAGED)
        self.written += len(piece)
        self._crc = zlib.crc32(piece, self._crc)
        return piece, rest, more

    def check_end(self) -> None:
        if (
            self.written != self.entry.size
            or (self._inflate is not None and not self._inflate.eof)
            or self.entry.crc not in {None, self._crc}
        ):
            raise MediaInvalidError(DAMAGED)


async def read_entry(
    entry: ArchiveEntry, stored: AsyncGenerator[bytes]
) -> AsyncGenerator[bytes]:
    """Yield the content of the file.

    The last piece is held back until the checksum matches, so a damaged file
    never arrives with its full length.
    """
    decoder = _Decoder(entry)
    last = b""
    async with aclosing(stored):
        async for block in stored:
            rest, more = block, True
            while more:
                piece, rest, more = await asyncio.to_thread(decoder.step, rest)
                if decoder.written == entry.size:
                    last += piece
                elif piece:
                    yield piece
    decoder.check_end()
    if last:
        yield last

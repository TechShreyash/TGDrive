"""How much memory a picture's thumbnail needs, read from the start of the file."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from tgdrive.media import heif

MIB = 1024**2
# FFmpeg renders PNG and TIFF pictures up to this size in memory. Larger ones are
# read in pieces; see picture_rows.py.
WHOLE_PICTURE_BYTES = 64 * MIB
# The renderer and FFmpeg themselves, with a safe rest for buffers.
PROGRAMS_BYTES = 48 * MIB
# A large PNG or TIFF is read in small pieces, whatever its size.
PIECES_BYTES = 32 * MIB
# Reduced while decoding, a JPEG above this many pixels saves most of its memory.
LARGE_JPEG_PIXELS = 16_000_000
SHARP_SIDE = 960

JPEG_FRAMES = {*range(0xC0, 0xD0)} - {0xC4, 0xC8, 0xCC}
JPEG_PROGRESSIVE = {0xC2, 0xC6, 0xCA, 0xCE}
PNG_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
TIFF_TYPES = {3: "H", 4: "I"}


@dataclass(frozen=True, slots=True)
class Jpeg:
    width: int
    height: int
    samples: int  # Of all colors together, before any reduction.
    progressive: bool

    @property
    def halvings(self) -> int:
        """FFmpeg can halve a JPEG up to three times while it decodes."""
        if self.width * self.height <= LARGE_JPEG_PIXELS:
            return 0
        side, times = max(self.width, self.height), 0
        while times < 3 and side >> (times + 1) >= SHARP_SIDE:
            times += 1
        return times


def read_jpeg(source: BinaryIO) -> Jpeg | None:
    if source.read(2) != b"\xff\xd8":
        return None
    for _ in range(1000):
        mark = source.read(4)
        if len(mark) < 4 or mark[0] != 0xFF:
            return None
        size = int.from_bytes(mark[2:])
        if mark[1] not in JPEG_FRAMES:
            source.seek(size - 2, 1)
            continue
        frame = source.read(size - 2)
        height, width, colors = struct.unpack_from(">HHB", frame, 1)
        scales = [frame[7 + 3 * color] for color in range(colors)]
        shares = [(scale >> 4) * (scale & 15) for scale in scales]
        samples = width * height * sum(shares) // max(1, *shares)
        return Jpeg(width, height, samples, mark[1] in JPEG_PROGRESSIVE)
    return None


def _jpeg(source: BinaryIO, file_bytes: int) -> int | None:
    picture = read_jpeg(source)
    if picture is None:
        return None
    # A progressive file is complete only at its end, so all its parts are kept.
    kept = 2 * picture.samples if picture.progressive else 0
    return file_bytes + kept + (picture.samples >> (2 * picture.halvings))


@dataclass(frozen=True, slots=True)
class Png:
    width: int
    height: int
    whole_bytes: int  # Of all pixels together.
    interlaced: bool


def read_png(source: BinaryIO) -> Png | None:
    header = source.read(29)
    if header[:8] != b"\x89PNG\r\n\x1a\n" or len(header) < 29:
        return None
    width, height, bits, colors, _, _, interlaced = struct.unpack_from(
        ">IIBBBBB", header, 16
    )
    whole = width * height * bits * PNG_CHANNELS.get(colors, 4) // 8
    return Png(width, height, whole, interlaced == 1)


def _png(source: BinaryIO, file_bytes: int) -> int | None:
    picture = read_png(source)
    if picture is None:
        return None
    if picture.whole_bytes <= WHOLE_PICTURE_BYTES:
        return file_bytes + picture.whole_bytes
    pixels = picture.width * picture.height
    return PIECES_BYTES + (pixels // 4 if picture.interlaced else 0)


def _tiff(source: BinaryIO, file_bytes: int) -> int | None:
    order = {b"II*\0": "<", b"MM\0*": ">"}.get(source.read(4))
    if order is None:
        return None
    source.seek(struct.unpack(order + "I", source.read(4))[0])
    fields, depths = {}, 0
    for _ in range(struct.unpack(order + "H", source.read(2))[0]):
        tag, kind, count, value = struct.unpack(order + "HHI4s", source.read(12))
        if tag == 258 and count > 2:
            depths = struct.unpack(order + "I", value)[0]
        elif kind in TIFF_TYPES:
            fields[tag] = struct.unpack_from(order + TIFF_TYPES[kind], value)[0]
    bits = fields.get(258, 1)
    if depths:  # One for each color, stored somewhere else.
        source.seek(depths)
        bits = struct.unpack(order + "H", source.read(2))[0]
    whole = fields[256] * fields[257] * fields.get(277, 1) * bits // 8
    if whole <= WHOLE_PICTURE_BYTES:
        return file_bytes + whole
    return PIECES_BYTES


def _webp(source: BinaryIO, file_bytes: int) -> int | None:
    header = source.read(30)
    if header[:4] != b"RIFF" or header[8:12] != b"WEBP":
        return None
    if header[12:16] == b"VP8 ":
        width, height = struct.unpack_from("<HH", header, 26)
        return file_bytes + (width & 0x3FFF) * (height & 0x3FFF) * 3 // 2
    if header[12:16] == b"VP8L":
        size = int.from_bytes(header[21:25], "little")
        width, height = (size & 0x3FFF) + 1, (size >> 14 & 0x3FFF) + 1
        return file_bytes + 4 * width * height
    if header[12:16] != b"VP8X":
        return None
    width = int.from_bytes(header[24:27], "little") + 1
    height = int.from_bytes(header[27:30], "little") + 1
    for _ in range(64):
        chunk = source.read(8)
        if len(chunk) < 8 or chunk[:4] == b"VP8L":
            break
        if chunk[:4] == b"VP8 ":
            # Three bytes for two pixels, and one more for the opacity.
            return file_bytes + width * height * 5 // 2
        size = int.from_bytes(chunk[4:], "little")
        source.seek(size + (size & 1), 1)
    return file_bytes + 4 * width * height


def _gif(source: BinaryIO, file_bytes: int) -> int | None:
    header = source.read(10)
    if header[:3] != b"GIF":
        return None
    width, height = struct.unpack_from("<HH", header, 6)
    return min(file_bytes, 8 * MIB) + 4 * width * height


def _bmp(source: BinaryIO, file_bytes: int) -> int | None:
    header = source.read(30)
    if header[:2] != b"BM":
        return None
    width, height, _, bits = struct.unpack_from("<iiHH", header, 18)
    return file_bytes + abs(width * height) * max(bits, 8) // 8


READERS = {
    ".jpg": _jpeg,
    ".jpeg": _jpeg,
    ".png": _png,
    ".tif": _tiff,
    ".tiff": _tiff,
    ".webp": _webp,
    ".gif": _gif,
    ".bmp": _bmp,
}


def bytes_needed(path: Path, suffix: str) -> int | None:
    """None for files whose start does not tell it, such as videos and PDFs."""
    try:
        if suffix in {".heic", ".heif", ".avif"}:
            photo = heif.read_photo(path)
            if photo is None:
                return None
            # The decoder works on up to two pictures of one tile's size.
            samples = photo.tile_width * photo.tile_height * 3 // 2
            return PROGRAMS_BYTES + 2 * samples * (2 if photo.ten_bit else 1)
        reader = READERS.get(suffix)
        if reader is None:
            return None
        with path.open("rb") as source:
            needed = reader(source, path.stat().st_size)
    except OSError, ValueError, LookupError, struct.error, heif.UnreadablePhoto:
        return None  # Damaged. The renderer finds out and names the reason.
    return None if needed is None else PROGRAMS_BYTES + needed

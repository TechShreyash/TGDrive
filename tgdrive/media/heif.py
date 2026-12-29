"""Read how a HEIC, HEIF or AVIF photo is stored, without decoding it.

A phone stores a large photo as many small tiles, each a complete picture of its own.
FFmpeg opens a decoder for every tile, so a 48 megapixel photo needs 300 MB. Given to
FFmpeg as one short video instead, the tiles use a single small decoder in turn.
"""

from __future__ import annotations

import os
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# The app itself reads this part, outside of the limited renderer, so a made-up file
# must not keep it busy or fill its memory. A photo of 100 megapixels has 400 tiles.
MAX_META = 4 * 1024**2
MAX_BOXES = 1000
MAX_TILES = 4096
MAX_EXTENTS = 100_000
START_CODE = b"\0\0\0\1"
AV1_NEW_PICTURE = b"\x12\0"  # A temporal delimiter: the next picture begins.
CODECS = {b"hvc1": (b"hvcC", "hevc"), b"av01": (b"av1C", "obu")}


class UnreadablePhoto(Exception):
    """The file has tiles, but some are missing or their order is unknown."""


@dataclass(frozen=True, slots=True)
class Tile:
    setup: bytes  # What the decoder must know before the picture itself.
    length_bytes: int  # HEVC: the size of the length before each unit.
    extents: tuple[tuple[int, int], ...]  # Where its bytes are: (offset, size).


@dataclass(frozen=True, slots=True)
class Photo:
    demuxer: str  # FFmpeg's name for the format of stream().
    tiles: tuple[Tile, ...]  # Row by row.
    columns: int
    rows: int
    tile_width: int
    tile_height: int
    width: int  # Without the padding of the last column and row.
    height: int
    quarter_turns: int  # Anticlockwise.
    ten_bit: bool


def boxes(data: bytes, start: int = 0) -> Iterator[tuple[bytes, bytes]]:
    """Yield (type, payload) for the ISO media boxes in data[start:]."""
    while start + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, start)
        if size < 8 or start + size > len(data):
            return
        yield kind, data[start + 8 : start + size]
        start += size


class _Reader:
    """Numbers of different sizes, one after the other."""

    def __init__(self, data: bytes, at: int = 0) -> None:
        self.data, self.at = data, at

    def number(self, size: int) -> int:
        end = self.at + size
        if end > len(self.data):
            raise UnreadablePhoto
        value = int.from_bytes(self.data[self.at : end])
        self.at = end
        return value


def _read_meta(source: BinaryIO) -> bytes | None:
    for _ in range(MAX_BOXES):
        if len(header := source.read(8)) < 8:
            return None
        size, kind = struct.unpack(">I4s", header)
        if kind == b"meta":
            return source.read(min(size - 8, MAX_META)) if size > 8 else None
        if size == 1:
            size = int.from_bytes(source.read(8)) - 8
        if size < 8:
            return None
        source.seek(size - 8, os.SEEK_CUR)
    return None


def _item_types(data: bytes) -> dict[int, bytes]:
    types = {}
    for kind, entry in boxes(data, 6 if data[0] == 0 else 8):
        if kind == b"infe" and entry[0] >= 2:
            wide = 4 if entry[0] > 2 else 2
            types[int.from_bytes(entry[4 : 4 + wide])] = entry[6 + wide : 10 + wide]
    return types


def _item_places(data: bytes) -> dict[int, tuple[int, list[tuple[int, int]]]]:
    """For each item: 1 when it is inside the idat box, and its extents."""
    version, reader = data[0], _Reader(data, 4)
    sizes = reader.number(2)
    offset_size, length_size = sizes >> 12, sizes >> 8 & 15
    base_size, index_size = sizes >> 4 & 15, sizes & 15 if version else 0
    wide = 4 if version == 2 else 2
    places = {}
    left = MAX_EXTENTS
    for _ in range(reader.number(wide)):
        item = reader.number(wide)
        inside = reader.number(2) & 15 if version else 0
        reader.number(2)  # Which file the data is in; always this one.
        base = reader.number(base_size)
        extents = []
        count = reader.number(2)
        left -= count
        if left < 0:
            raise UnreadablePhoto
        for _ in range(count):
            reader.number(index_size)
            offset = base + reader.number(offset_size)
            extents.append((offset, reader.number(length_size)))
        places[item] = inside, extents
    return places


def _tile_order(data: bytes, primary: int) -> list[int]:
    wide = 4 if data[0] else 2
    for kind, reference in boxes(data, 4):
        reader = _Reader(reference)
        if kind == b"dimg" and reader.number(wide) == primary:
            return [reader.number(wide) for _ in range(reader.number(2))]
    return []


def _item_properties(data: bytes) -> dict[int, dict[bytes, bytes]]:
    parts = dict(boxes(data))
    shared = list(boxes(parts[b"ipco"]))
    links = parts[b"ipma"]
    wide, link_size = 4 if links[0] else 2, 2 if links[3] & 1 else 1
    reader = _Reader(links, 4)
    properties: dict[int, dict[bytes, bytes]] = {}
    for _ in range(reader.number(4)):
        own = properties.setdefault(reader.number(wide), {})
        for _ in range(reader.number(1)):
            index = reader.number(link_size) & (0x7FFF if link_size == 2 else 0x7F)
            if index:
                kind, value = shared[index - 1]
                own[kind] = value
    return properties


def _hevc_setup(config: bytes) -> bytes:
    """The parameter sets, as they appear in a plain HEVC stream."""
    reader = _Reader(config, 22)
    setup = b""
    for _ in range(reader.number(1)):
        reader.number(1)
        for _ in range(reader.number(2)):
            size = reader.number(2)
            setup += START_CODE + config[reader.at : reader.at + size]
            reader.at += size
    return setup


def _grid(data: bytes) -> tuple[int, int, int, int]:
    reader = _Reader(data, 1)
    size = 4 if reader.number(1) & 1 else 2
    rows, columns = reader.number(1) + 1, reader.number(1) + 1
    return columns, rows, reader.number(size), reader.number(size)


def _describe(source: BinaryIO, meta: dict[bytes, bytes]) -> Photo | None:
    primary_box = meta[b"pitm"]
    primary = int.from_bytes(primary_box[4 : 8 if primary_box[0] else 6])
    types = _item_types(meta[b"iinf"])
    kind = types.get(primary)
    if kind != b"grid" and kind not in CODECS:
        return None
    places = _item_places(meta[b"iloc"])
    properties = _item_properties(meta[b"iprp"])
    columns = rows = 1
    items = [primary]
    width, height = struct.unpack_from(">II", properties[primary][b"ispe"], 4)
    if kind == b"grid":
        inside, [(offset, size), *_] = places[primary]
        if inside:
            data = meta[b"idat"][offset : offset + size]
        else:
            source.seek(offset)
            data = source.read(min(size, 16))
        columns, rows, width, height = _grid(data)
        items = _tile_order(meta[b"iref"], primary)
        if len(items) != columns * rows or len(items) > MAX_TILES:
            raise UnreadablePhoto
    codec = types[items[0]]
    if codec not in CODECS or any(types[item] != codec for item in items):
        raise UnreadablePhoto
    config_name, demuxer = CODECS[codec]
    hevc = codec == b"hvc1"
    setups: dict[bytes, bytes] = {}  # All tiles usually share one.
    tiles = []
    for item in items:
        config = properties[item][config_name]
        inside, extents = places[item]
        if inside or not extents:
            raise UnreadablePhoto
        if config not in setups:
            setups[config] = (
                _hevc_setup(config) if hevc else AV1_NEW_PICTURE + config[4:]
            )
        tiles.append(
            Tile(
                setups[config],
                (config[21] & 3) + 1 if hevc else 0,
                tuple(extents),
            )
        )
    config = properties[items[0]][config_name]
    tile_width, tile_height = struct.unpack_from(
        ">II", properties[items[0]][b"ispe"], 4
    )
    if not (0 < width <= columns * tile_width and 0 < height <= rows * tile_height):
        raise UnreadablePhoto
    return Photo(
        demuxer=demuxer,
        tiles=tuple(tiles),
        columns=columns,
        rows=rows,
        tile_width=tile_width,
        tile_height=tile_height,
        width=width,
        height=height,
        quarter_turns=properties[primary].get(b"irot", b"\0")[0] & 3,
        ten_bit=bool(config[17] & 7 if hevc else config[2] & 0x40),
    )


def read_photo(path: Path) -> Photo | None:
    """Describe the main picture, or None when FFmpeg must read the file itself."""
    with path.open("rb") as source:
        content = _read_meta(source)
        if content is None:
            return None
        try:
            return _describe(source, dict(boxes(content, 4)))
        except (KeyError, IndexError, ValueError, struct.error) as error:
            raise UnreadablePhoto from error


def stream(path: Path, photo: Photo) -> Iterator[bytes]:
    """All tiles as one video, one picture after the other."""
    with path.open("rb") as source:
        for tile in photo.tiles:
            data = b""
            for offset, size in tile.extents:
                source.seek(offset)
                part = source.read(size or -1)
                if not part or len(part) < size:
                    raise UnreadablePhoto
                data += part
            if not tile.length_bytes:
                yield tile.setup + data.removeprefix(AV1_NEW_PICTURE)
                continue
            units, reader = [tile.setup], _Reader(data)
            while reader.at < len(data):
                size = reader.number(tile.length_bytes)
                units.append(START_CODE + data[reader.at : reader.at + size])
                reader.at += size
            yield b"".join(units)

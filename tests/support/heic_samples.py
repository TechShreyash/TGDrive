"""Small HEIC files split into tiles, the way phone cameras store photos."""

from __future__ import annotations

import struct
import subprocess
from pathlib import Path

RGB = tuple[int, int, int]


def _box(kind: bytes, *payload: bytes) -> bytes:
    body = b"".join(payload)
    return struct.pack(">I4s", len(body) + 8, kind) + body


def _full_box(kind: bytes, version: int, flags: int, *payload: bytes) -> bytes:
    return _box(kind, struct.pack(">I", version << 24 | flags), *payload)


def _encode_tiles(ffmpeg: str, colors: list[RGB], tile: int) -> tuple[bytes, list]:
    """Return the shared decoder configuration and one HEVC picture per color."""
    encoded = subprocess.run(  # noqa: S603
        [
            *(ffmpeg, "-hide_banner", "-loglevel", "error"),
            *("-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{tile}x{tile}"),
            *("-r", "1", "-i", "pipe:0", "-c:v", "libx265", "-pix_fmt", "yuv420p"),
            *("-x265-params", "keyint=1:info=0:log-level=none", "-tag:v", "hvc1"),
            *("-movflags", "frag_keyframe+empty_moov+delay_moov", "-f", "mp4"),
            "pipe:1",
        ],
        input=b"".join(bytes(color) * tile * tile for color in colors),
        capture_output=True,
        check=True,
    ).stdout
    at = encoded.index(b"hvcC") - 4
    config = encoded[at : at + struct.unpack_from(">I", encoded, at)[0]]
    raw = subprocess.run(  # noqa: S603
        [
            *(ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0"),
            *("-c", "copy", "-f", "hevc", "pipe:1"),
        ],
        input=encoded,
        capture_output=True,
        check=True,
    ).stdout
    units = [unit.rstrip(b"\0") for unit in raw.split(b"\0\0\1")]
    pictures = [
        struct.pack(">I", len(unit)) + unit
        for unit in units
        if unit and unit[0] >> 1 & 0x3F in {19, 20}
    ]
    assert len(pictures) == len(colors)
    return config, pictures


def write_tiled_heic(
    path: Path,
    ffmpeg: str,
    colors: list[RGB],
    *,
    columns: int,
    width: int,
    height: int,
    tile: int = 128,
    quarter_turns: int = 0,
) -> None:
    """Write row-major tiles, cropped to width x height, turned anticlockwise."""
    config, pictures = _encode_tiles(ffmpeg, colors, tile)
    rows = len(colors) // columns
    grid = struct.pack(">BBBBHH", 0, 0, rows - 1, columns - 1, width, height)
    items = [*pictures, grid]
    primary = len(items)
    properties = [
        config,
        _full_box(b"ispe", 0, 0, struct.pack(">II", tile, tile)),
        _full_box(b"ispe", 0, 0, struct.pack(">II", width, height)),
        _box(b"irot", bytes([quarter_turns])),
    ]

    def meta(offset: int) -> bytes:
        locations = b""
        for item, data in enumerate(items, 1):
            locations += struct.pack(">HHHII", item, 0, 1, offset, len(data))
            offset += len(data)
        entries = b"".join(
            _full_box(
                b"infe",
                2,
                int(item != primary),
                struct.pack(">HH", item, 0),
                b"grid\0" if item == primary else b"hvc1\0",
            )
            for item in range(1, primary + 1)
        )
        tiles = struct.pack(
            f">HH{primary - 1}H", primary, primary - 1, *range(1, primary)
        )
        associations = b"".join(
            struct.pack(">HB", item, 2)
            + (b"\x03\x84" if item == primary else b"\x81\x02")
            for item in range(1, primary + 1)
        )
        return _full_box(
            b"meta",
            0,
            0,
            _full_box(b"hdlr", 0, 0, struct.pack(">I4s12x", 0, b"pict"), b"\0"),
            _full_box(b"pitm", 0, 0, struct.pack(">H", primary)),
            _full_box(b"iloc", 0, 0, struct.pack(">BBH", 0x44, 0, primary), locations),
            _full_box(b"iinf", 0, 0, struct.pack(">H", primary), entries),
            _full_box(b"iref", 0, 0, _box(b"dimg", tiles)),
            _box(
                b"iprp",
                _box(b"ipco", *properties),
                _full_box(b"ipma", 0, 0, struct.pack(">I", primary), associations),
            ),
        )

    header = _box(b"ftyp", b"heic", struct.pack(">I", 0), b"mif1heic")
    offset = len(header) + len(meta(0)) + 8
    path.write_bytes(header + meta(offset) + _box(b"mdat", *items))

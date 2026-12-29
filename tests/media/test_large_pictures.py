"""Large PNG and TIFF pictures and phone photos fit into the smallest server."""

from __future__ import annotations

import asyncio
import shutil
import struct
import subprocess
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from tests.support.heic_samples import RGB, write_tiled_heic
from tgdrive.core import sizing
from tgdrive.media import heif
from tgdrive.media.generated_thumbnails import generate
from tgdrive.media.picture_memory import (
    PIECES_BYTES,
    PROGRAMS_BYTES,
    WHOLE_PICTURE_BYTES,
    bytes_needed,
)

FFMPEG = shutil.which("ffmpeg") or ""
pytestmark = pytest.mark.skipif(not FFMPEG, reason="ffmpeg unavailable")

MIB = 1024**2
RED, GREEN, BLUE, YELLOW = (255, 0, 0), (0, 200, 0), (0, 0, 255), (255, 255, 0)
CORNERS = (RED, GREEN, BLUE, YELLOW)
# With odd sides, so that no block, tile or reduction fits exactly.
WIDTH, HEIGHT = 5231, 4447


@pytest.fixture(autouse=True)
def smallest_server(monkeypatch):
    small = sizing.Server(cores=1, memory_bytes=512 * MIB)
    monkeypatch.setattr(sizing, "_sizes", sizing.choose(small))


def _colors(jpeg: bytes | None, width: int = 480, height: int = 408) -> list[RGB]:
    """The colors in the middle of the four quarters."""
    assert jpeg is not None
    raw = subprocess.run(  # noqa: S603
        [
            *(FFMPEG, "-hide_banner", "-loglevel", "error", "-i", "pipe:0"),
            *("-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"),
        ],
        input=jpeg,
        capture_output=True,
        check=True,
    ).stdout
    assert len(raw) == width * height * 3
    places = [
        (y * width + x) * 3
        for y in (height // 4, 3 * height // 4)
        for x in (width // 4, 3 * width // 4)
    ]
    return [(raw[at], raw[at + 1], raw[at + 2]) for at in places]


def _near(found: list[RGB], expected: Sequence[tuple[int, ...]]) -> bool:
    return all(
        abs(a - b) <= 16
        for one, other in zip(found, expected, strict=True)
        for a, b in zip(one, other, strict=True)
    )


def _write_png(path: Path, pixel: Callable[[RGB], bytes], depth, kind, *, interlaced):
    """Four colors, one for each quarter."""

    def chunk(name: bytes, data: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(name + data))
        return struct.pack(">I", len(data)) + name + data + checksum

    passes = [(0, 0, 1, 1)]
    if interlaced:
        passes = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4)]
        passes += [(0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    packer = zlib.compressobj(1)
    data = b""
    colors = [pixel(color) for color in CORNERS]
    for left, top, across, down in passes:
        near = len(range(left, WIDTH // 2, across))
        far = len(range(left, WIDTH, across)) - near
        lines = [
            b"\0" + colors[half] * near + colors[half + 1] * far for half in (0, 2)
        ]
        for y in range(top, HEIGHT, down):
            data += packer.compress(lines[y >= HEIGHT // 2])
    header = struct.pack(">IIBBBBB", WIDTH, HEIGHT, depth, kind, 0, 0, int(interlaced))
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", data + packer.flush())
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize("interlaced", [False, True], ids=["plain", "interlaced"])
@pytest.mark.parametrize("kind", ["rgb", "rgba", "rgb16", "rgba16"])
def test_large_png(tmp_path: Path, kind: str, interlaced: bool) -> None:
    picture = tmp_path / "scan.png"
    opacity, deep = "a" in kind, "16" in kind

    def pixel(color: RGB) -> bytes:
        channels = (*color, 128) if opacity else color
        return b"".join(bytes([value] * (2 if deep else 1)) for value in channels)

    _write_png(
        picture, pixel, 16 if deep else 8, 6 if opacity else 2, interlaced=interlaced
    )
    assert WIDTH * HEIGHT * len(pixel(RED)) > WHOLE_PICTURE_BYTES
    expected: Sequence[tuple[int, ...]] = CORNERS
    if opacity:  # On white.
        expected = tuple(
            tuple(255 - (255 - value) * 128 // 255 for value in color)
            for color in CORNERS
        )
    assert _near(_colors(asyncio.run(generate(picture, picture.name))), expected)


def _write_tiff(path: Path, *, tile: int = 0, strip: int = 0, deep=False, packed=True):
    """RGB in blocks of rows, or in square tiles."""
    size = 2 if deep else 1
    colors = [bytes(v for value in c for v in [value] * size) for c in CORNERS]
    lines = [
        colors[half] * (WIDTH // 2) + colors[half + 1] * (WIDTH - WIDTH // 2)
        for half in (0, 2)
    ]
    pixel = 3 * size
    blocks = []
    if tile:
        for top in range(0, HEIGHT, tile):
            for left in range(0, WIDTH, tile):
                rows = [
                    lines[y >= HEIGHT // 2][left * pixel : (left + tile) * pixel]
                    if y < HEIGHT
                    else b""
                    for y in range(top, top + tile)
                ]
                blocks.append(b"".join(row.ljust(tile * pixel, b"\0") for row in rows))
    else:
        for top in range(0, HEIGHT, strip):
            rows = range(top, min(top + strip, HEIGHT))
            blocks.append(b"".join(lines[y >= HEIGHT // 2] for y in rows))
    if packed:
        blocks = [zlib.compress(block, 1) for block in blocks]
    offsets, at = [], 8
    for block in blocks:
        offsets.append(at)
        at += len(block)
    count = len(blocks)
    depths = struct.pack("<3H", *[8 * size] * 3)
    places = struct.pack(f"<{count}I", *offsets)
    sizes = struct.pack(f"<{count}I", *(len(block) for block in blocks))
    fields = [(256, 1, WIDTH), (257, 1, HEIGHT), (258, 3, at)]
    fields += [(259, 1, 8 if packed else 1), (262, 1, 2), (277, 1, 3)]
    place = at + len(depths) if count > 1 else offsets[0]
    length = at + len(depths) + len(places) if count > 1 else len(blocks[0])
    if tile:
        fields += [(322, 1, tile), (323, 1, tile)]
        fields += [(324, count, place), (325, count, length)]
    else:
        fields += [(273, count, place), (278, 1, strip), (279, count, length)]
    body = b"".join(
        struct.pack("<HHII", tag, 3 if tag == 258 else 4, number, value)
        for tag, number, value in sorted(fields)
    )
    tail = depths + places + sizes
    header = b"II*\0" + struct.pack("<I", at + len(tail))
    directory = struct.pack("<H", len(fields)) + body + bytes(4)
    path.write_bytes(header + b"".join(blocks) + tail + directory)


@pytest.mark.parametrize(
    "layout",
    [
        {"strip": 100},
        {"strip": 100, "deep": True, "packed": False},
        {"tile": 256},
        {"tile": 512, "deep": True},
        {"strip": HEIGHT, "packed": False},
        {"strip": HEIGHT, "deep": True, "packed": False},
    ],
    ids=["strips", "deep-strips", "tiles", "deep-tiles", "one-strip", "deep-strip"],
)
def test_large_tiff(tmp_path: Path, layout) -> None:
    picture = tmp_path / "scan.tif"
    _write_tiff(picture, **layout)
    assert _near(_colors(asyncio.run(generate(picture, picture.name))), CORNERS)


@pytest.mark.parametrize("name", ["scan.png", "scan.tif"])
def test_a_damaged_large_picture_ends_with_a_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    picture = tmp_path / name
    if name.endswith("png"):
        _write_png(
            picture, lambda color: bytes(color) + b"\xff", 8, 6, interlaced=False
        )
        content = bytearray(picture.read_bytes())
        content[len(content) // 2] ^= 0xFF
    else:
        _write_tiff(picture, strip=100)
        content = bytearray(picture.read_bytes())
        content[8 : 8 + 2000] = bytes(2000)
    picture.write_bytes(content)
    assert asyncio.run(generate(picture, picture.name)) is None
    [record] = caplog.records
    assert record.getMessage() == (
        f"No preview for a {picture.suffix} file: the picture is damaged"
    )


def _photo(path: Path, colors: list[RGB], **layout) -> None:
    try:
        write_tiled_heic(path, FFMPEG, colors, **layout)
    except subprocess.CalledProcessError:
        pytest.skip("native HEVC encoder unavailable")


@pytest.mark.parametrize("turns", range(4))
def test_a_48_megapixel_photo_keeps_its_tiles_in_order(tmp_path: Path, turns) -> None:
    picture = tmp_path / "photo.heic"
    colors = [
        CORNERS[(row >= 6) * 2 + (column >= 8)]
        for row in range(12)
        for column in range(16)
    ]
    _photo(
        picture,
        colors,
        columns=16,
        width=8064,
        height=6048,
        tile=512,
        quarter_turns=turns,
    )
    need = bytes_needed(picture, ".heic")
    assert need is not None and need < 64 * MIB
    order = [(0, 1, 2, 3), (1, 3, 0, 2), (3, 2, 1, 0), (2, 0, 3, 1)][turns]
    size = (360, 480) if turns % 2 else (480, 360)
    found = _colors(asyncio.run(generate(picture, picture.name)), *size)
    assert _near(found, tuple(CORNERS[at] for at in order))


@pytest.mark.parametrize("damage", ["order", "missing"])
def test_a_photo_without_all_its_tiles_has_no_picture(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, damage: str
) -> None:
    picture = tmp_path / "photo.heic"
    _photo(picture, [*CORNERS], columns=2, width=250, height=250)
    content = picture.read_bytes()
    reason = "the picture is damaged"
    if damage == "order":
        picture.write_bytes(content.replace(b"dimg", b"dimx"))
        with pytest.raises(heif.UnreadablePhoto):
            heif.read_photo(picture)
        reason = "the order of the photo's tiles is unknown"
    else:
        photo = heif.read_photo(picture)
        assert photo is not None
        [(offset, size)] = photo.tiles[3].extents
        end = offset + size
        picture.write_bytes(content[:offset] + bytes(size) + content[end:])
    assert asyncio.run(generate(picture, picture.name)) is None
    assert reason in caplog.text


def _jpeg(marker: int, scale: int) -> bytes:
    frame = struct.pack(">BHHB", 8, 6048, 8064, 3)
    frame += bytes([1, scale, 0, 2, 0x11, 0, 3, 0x11, 0])
    segment = b"\xff\xe1" + struct.pack(">H", 100) + bytes(98)
    return b"\xff\xd8" + segment + struct.pack(">BBH", 255, marker, 17) + frame


def _png_start(width: int, height: int, *layout: int) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, *layout)
    return b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + header + bytes(4)


PIXELS = 8064 * 6048
SIDES = (8063).to_bytes(3, "little") + (6047).to_bytes(3, "little")


@pytest.mark.parametrize(
    ("suffix", "start", "picture_bytes"),
    [
        (".jpg", _jpeg(0xC0, 0x22), PIXELS * 3 // 2 // 64),
        (".jpg", _jpeg(0xC2, 0x22), PIXELS * 3 + PIXELS * 3 // 2 // 64),
        (".jpg", _jpeg(0xC2, 0x11), PIXELS * 6 + PIXELS * 3 // 64),
        (".png", _png_start(4032, 3024, 8, 2, 0, 0, 0), 4032 * 3024 * 3),
        (".png", _png_start(8064, 6048, 8, 2, 0, 0, 0), PIECES_BYTES),
        (".png", _png_start(8064, 6048, 16, 6, 0, 0, 1), PIECES_BYTES + PIXELS // 4),
        (
            ".webp",
            b"RIFF\0\0\0\0WEBPVP8 " + bytes(10) + struct.pack("<HH", 8064, 6048),
            PIXELS * 3 // 2,
        ),
        (
            ".webp",
            b"RIFF\0\0\0\0WEBPVP8L\0\0\0\0\x2f"
            + (8063 | 6047 << 14).to_bytes(4, "little")
            + bytes(5),
            PIXELS * 4,
        ),
        (
            ".webp",
            b"RIFF\0\0\0\0WEBPVP8X\x0a\0\0\0" + bytes(4) + SIDES + b"VP8L\0\0\0\0",
            PIXELS * 4,
        ),
        (".gif", b"GIF89a" + struct.pack("<HH", 8064, 6048), PIXELS * 4),
        (
            ".bmp",
            b"BM" + bytes(16) + struct.pack("<iiHH", 8064, -6048, 1, 24),
            PIXELS * 3,
        ),
    ],
)
def test_the_start_of_a_file_tells_how_much_memory_it_needs(
    tmp_path: Path, suffix: str, start: bytes, picture_bytes: int
) -> None:
    picture = tmp_path / f"picture{suffix}"
    picture.write_bytes(start)
    need = bytes_needed(picture, suffix)
    assert need is not None
    assert 0 <= need - PROGRAMS_BYTES - picture_bytes <= len(start)
    # Nothing is known about a damaged file, so the renderer has to try it.
    for length in range(len(start)):
        picture.write_bytes(start[:length])
        bytes_needed(picture, suffix)
    picture.write_bytes(b"something else")
    assert bytes_needed(picture, suffix) is None


def test_the_need_of_a_tiff_comes_from_its_first_picture(tmp_path: Path) -> None:
    picture = tmp_path / "scan.tif"
    _write_tiff(picture, strip=100)
    # 8 bits for three colors are more than FFmpeg may hold, so it is read in pieces.
    assert WIDTH * HEIGHT * 3 > WHOLE_PICTURE_BYTES
    assert bytes_needed(picture, ".tif") == PROGRAMS_BYTES + PIECES_BYTES


def test_only_pictures_tell_their_need(tmp_path: Path) -> None:
    for suffix in (".mp4", ".pdf", ".svg", ".mp3"):
        assert bytes_needed(tmp_path / f"file{suffix}", suffix) is None


def _box(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I4s", len(data) + 8, kind) + data


def test_the_app_never_works_long_on_a_made_up_photo(tmp_path: Path) -> None:
    """The app reads the start of a photo itself, without the renderer's limits."""
    entry = _box(b"infe", struct.pack(">IHH4s", 2 << 24, 1, 0, b"grid"))
    # Each of 60,000 items claims 65,535 places, which take no space in the file.
    places = struct.pack(">IHH", 0, 0, 60_000)
    places += b"".join(struct.pack(">HHH", i, 0, 65_535) for i in range(60_000))
    meta = (
        bytes(4)
        + _box(b"pitm", struct.pack(">IH", 0, 1))
        + _box(b"iinf", struct.pack(">IH", 0, 1) + entry)
        + _box(b"iloc", places)
    )
    photo = tmp_path / "photo.heic"
    photo.write_bytes(_box(b"meta", meta))
    with pytest.raises(heif.UnreadablePhoto):
        heif.read_photo(photo)
    # A file of nothing but empty parts is not read to its end.
    photo.write_bytes(_box(b"free", b"") * 2 * heif.MAX_BOXES + _box(b"meta", meta))
    assert heif.read_photo(photo) is None
    assert bytes_needed(photo, ".heic") is None


def test_tiles_share_the_setup_of_their_decoder(tmp_path: Path) -> None:
    photo = tmp_path / "photo.heic"
    _photo(photo, list(CORNERS), columns=2, width=1000, height=1000, tile=512)
    found = heif.read_photo(photo)
    assert found is not None
    assert len({id(tile.setup) for tile in found.tiles}) == 1

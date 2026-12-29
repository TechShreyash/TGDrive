"""Read very large PNG and TIFF pictures a few rows at a time.

FFmpeg keeps the whole picture in memory: 200 to 400 MB for 48 megapixels. The usual
libpng and libtiff, which FFmpeg's own packages install, give single rows. Only the
renderer process with its fixed limits may use this, because a damaged file can end it.
"""

from __future__ import annotations

import ctypes
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from tgdrive.media.picture_memory import WHOLE_PICTURE_BYTES, read_png

BYTES_AT_ONCE = 1024**2
# A TIFF stores rows in blocks. Larger blocks than this are read row by row.
MAX_BLOCK_BYTES = 32 * 1024**2


@dataclass(slots=True)
class Rows:
    width: int
    height: int
    pixel_format: str  # FFmpeg's name.
    pixel_bytes: int
    # From top to bottom, any number of whole rows at once. The next step reuses
    # the memory of the last one.
    data: Iterator[Any]
    # Colors are already multiplied by their opacity.
    premultiplied: bool = False


class DamagedPicture(Exception):
    pass


def _library(name: str, returns: dict[str, Any]) -> Any:
    """The library, or None where it is not installed."""
    try:
        library = ctypes.CDLL(name)
        for function, kind in returns.items():
            getattr(library, function).restype = kind
    except OSError, AttributeError:
        return None
    return library


def read_rows(path: Path, suffix: str, stop: Callable[[], NoReturn]) -> Rows | None:
    """Open a large picture, or return None when FFmpeg should read the file.

    ``stop`` ends this process: libpng cannot return after it found damage.
    """
    if suffix == ".png":
        return _png_rows(path, stop)
    if suffix in {".tif", ".tiff"}:
        return _tiff_rows(path)
    return None


PNG_ALPHA_LAST = 1


def _png_rows(path: Path, stop: Callable[[], NoReturn]) -> Rows | None:
    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    with path.open("rb") as source:
        picture = read_png(source)
    if picture is None or picture.whole_bytes <= WHOLE_PICTURE_BYTES:
        return None
    if picture.interlaced and min(picture.width, picture.height) < 8:
        return None
    png = _library(
        "libpng16.so.16",
        {
            "png_get_libpng_ver": ctypes.c_char_p,
            "png_create_read_struct": pointer,
            "png_create_info_struct": pointer,
            "png_get_rowbytes": ctypes.c_size_t,
        },
    )
    if png is None:
        return None
    c = ctypes.CDLL(None)
    c.fopen.restype = pointer
    file = pointer(c.fopen(os.fsencode(path), b"rb"))
    if not file:
        return None
    callback = ctypes.CFUNCTYPE(None, pointer, ctypes.c_char_p)
    # libpng calls these later, so they must live as long as the library.
    png.callbacks = callback(lambda *_: stop()), callback(lambda *_: None)
    reader = pointer(
        png.png_create_read_struct(png.png_get_libpng_ver(None), None, *png.callbacks)
    )
    info = pointer(png.png_create_info_struct(reader))

    def close():
        png.png_destroy_read_struct(ctypes.byref(reader), ctypes.byref(info), None)
        c.fclose(file)

    png.png_init_io(reader, file)
    png.png_read_info(reader, info)
    width, height = picture.width, picture.height
    # Every kind of PNG becomes 8-bit red, green, blue and opacity.
    png.png_set_expand(reader)
    png.png_set_scale_16(reader)
    png.png_set_gray_to_rgb(reader)
    png.png_set_add_alpha(reader, number(255), PNG_ALPHA_LAST)
    png.png_read_update_info(reader, info)
    row_bytes = 4 * width
    if png.png_get_rowbytes(reader, info) != row_bytes:
        close()
        return None

    def straight() -> Iterator[Any]:
        try:
            step = max(1, BYTES_AT_ONCE // row_bytes)
            block = (ctypes.c_char * (step * row_bytes))()
            for top in range(0, height, step):
                count = min(step, height - top)
                for row in range(count):
                    place = ctypes.byref(block, row * row_bytes)
                    png.png_read_row(reader, place, None)
                yield memoryview(block)[: count * row_bytes]
        finally:
            close()

    def quarter() -> Iterator[Any]:
        """An interlaced file begins with every fourth pixel of every fourth row."""
        # libpng fills only the start of a short row, but needs a full one.
        full = (ctypes.c_char * row_bytes)()
        view = memoryview(full).cast("B").cast("I")

        def read(rows: int, pixels: int) -> Any:
            part = memoryview(bytearray(4 * rows * pixels)).cast("I")
            for row in range(rows):
                png.png_read_row(reader, full, None)
                part[row * pixels : (row + 1) * pixels] = view[:pixels]
            return part

        try:
            # Its first part has every eighth pixel of every eighth row, the second
            # the pixels between them, and the third the rows between them.
            eighth = (height + 7) // 8
            left, right = (width + 7) // 8, (width + 3) // 8
            first, second = read(eighth, left), read(eighth, right)
            for row in range(eighth):
                pixels = memoryview(bytearray(4 * (left + right))).cast("I")
                pixels[::2] = first[row * left : (row + 1) * left]
                pixels[1::2] = second[row * right : (row + 1) * right]
                yield pixels
                if 8 * row + 4 < height:
                    yield read(1, left + right)
        finally:
            close()

    if picture.interlaced:
        return Rows((width + 3) // 4, (height + 3) // 4, "rgba", 4, quarter())
    return Rows(width, height, "rgba", 4, straight())


WIDTH, HEIGHT, BITS, COLORS, ORIENTATION = 256, 257, 258, 262, 274
CHANNELS, ROWS_PER_STRIP, LAYERS, TILE_WIDTH, TILE_HEIGHT = 277, 278, 284, 322, 323
TOP_LEFT = 1
SIMPLE_FORMATS = {
    # (colors, bits, channels): 1 is grey, 2 is red, green and blue.
    (1, 8, 1): "gray",
    (1, 16, 1): "gray16",
    (2, 8, 3): "rgb24",
    (2, 16, 3): "rgb48",
    (2, 8, 4): "rgba",
    (2, 16, 4): "rgba64",
}


def _tiff_rows(path: Path) -> Rows | None:
    pointer, number = ctypes.c_void_p, ctypes.c_uint32
    tiff = _library(
        "libtiff.so.6",
        {
            "TIFFSetErrorHandler": pointer,
            "TIFFSetWarningHandler": pointer,
            "TIFFOpen": pointer,
            "TIFFScanlineSize": ctypes.c_ssize_t,
        },
    )
    if tiff is None:
        return None
    # Its messages can hold the file's name.
    tiff.TIFFSetErrorHandler(None)
    tiff.TIFFSetWarningHandler(None)
    # Uncompressed files are mapped, so they take no memory of this process.
    file = pointer(tiff.TIFFOpen(os.fsencode(path), b"r"))
    if not file:
        return None

    def field(tag: int, kind: Any = ctypes.c_uint16) -> int:
        value = kind()
        tiff.TIFFGetFieldDefaulted(file, number(tag), ctypes.byref(value))
        return value.value

    width, height = field(WIDTH, number), field(HEIGHT, number)
    bits, channels = field(BITS), field(CHANNELS)
    tiled = tiff.TIFFIsTiled(file)
    block_width = field(TILE_WIDTH, number) if tiled else width
    block_height = field(TILE_HEIGHT if tiled else ROWS_PER_STRIP, number)
    block_height = block_height if tiled else min(block_height, height)
    # The library's own conversion knows every kind of TIFF, but needs a whole block.
    in_blocks = 4 * width * block_height <= MAX_BLOCK_BYTES
    simple = None
    if in_blocks:
        message = ctypes.create_string_buffer(1024)
        known = tiff.TIFFRGBAImageOK(file, message)
    else:
        if field(LAYERS) == 1 and not tiled:
            simple = SIMPLE_FORMATS.get((field(COLORS), bits, channels))
        known = simple is not None
    small = width * height * channels * bits // 8 <= WHOLE_PICTURE_BYTES
    if small or not known or not block_width or not block_height:
        tiff.TIFFClose(file)
        return None
    # FFmpeg ignores a stored rotation, so ignore it here too.
    tiff.TIFFSetField(file, number(ORIENTATION), TOP_LEFT)

    def blocks() -> Iterator[Any]:
        """The library converts each block to RGBA, with its lowest row first."""
        block = (number * (block_width * block_height))()
        pixels = memoryview(block).cast("B").cast("I")
        read = tiff.TIFFReadRGBATileExt if tiled else tiff.TIFFReadRGBAStripExt
        try:
            for top in range(0, height, block_height):
                count = min(block_height, height - top)
                rows = memoryview(bytearray(4 * width * count)).cast("I")
                # Tiles fill their block from the top, strips from the bottom.
                highest = (block_height if tiled else count) - 1
                for left in range(0, width, block_width):
                    place = [number(left)] if tiled else []
                    if not read(file, *place, number(top), block, 1):
                        raise DamagedPicture
                    used = min(block_width, width - left)
                    for row in range(count):
                        start = (highest - row) * block_width
                        at = row * width + left
                        rows[at : at + used] = pixels[start : start + used]
                yield rows
        finally:
            tiff.TIFFClose(file)

    def single_rows() -> Iterator[Any]:
        size = tiff.TIFFScanlineSize(file)
        row_of_pixels = (ctypes.c_char * size)()
        try:
            for row in range(height):
                if tiff.TIFFReadScanline(file, row_of_pixels, number(row), 0) < 0:
                    raise DamagedPicture
                yield row_of_pixels
        finally:
            tiff.TIFFClose(file)

    if simple is not None:
        name = simple + ("" if bits == 8 else "le")
        return Rows(width, height, name, channels * bits // 8, single_rows())
    return Rows(width, height, "rgba", 4, blocks(), premultiplied=True)

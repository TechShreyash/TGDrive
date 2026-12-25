"""Real decoder checks for tiled phone photos and transparent pictures."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from tests.support.heic_samples import RGB, write_tiled_heic
from tgdrive.media.thumbnail_worker import render

FFMPEG = shutil.which("ffmpeg") or ""
pytestmark = pytest.mark.skipif(
    not FFMPEG or not shutil.which("ffprobe"), reason="ffmpeg/ffprobe unavailable"
)

RED, GREEN, BLUE = (255, 0, 0), (0, 200, 0), (0, 0, 255)
YELLOW, MAGENTA, CYAN = (255, 255, 0), (255, 0, 255), (0, 255, 255)
WHITE = (255, 255, 255)


def _pixels(jpeg: bytes, width: int, height: int) -> bytes:
    """Decode to RGB, failing when the picture is not exactly width x height."""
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
    return raw


def _near(raw: bytes, width: int, x: int, y: int, expected: RGB) -> bool:
    at = (y * width + x) * 3
    return all(
        abs(a - b) <= 16 for a, b in zip(raw[at : at + 3], expected, strict=True)
    )


@pytest.mark.parametrize(
    "quarter_turns,size,corners",
    [
        (0, (480, 333), (RED, BLUE, YELLOW, CYAN)),
        (1, (333, 480), (BLUE, CYAN, RED, YELLOW)),
        (2, (480, 333), (CYAN, YELLOW, BLUE, RED)),
        (3, (333, 480), (YELLOW, RED, CYAN, BLUE)),
    ],
    ids=["upright", "left", "upside-down", "right"],
)
def test_tiled_heic_shows_the_whole_photo_upright(
    tmp_path: Path, quarter_turns, size, corners
) -> None:
    photo = tmp_path / "photo.heic"
    try:
        write_tiled_heic(
            photo,
            FFMPEG,
            [RED, GREEN, BLUE, YELLOW, MAGENTA, CYAN],
            columns=3,
            width=360,
            height=250,
            quarter_turns=quarter_turns,
        )
    except subprocess.CalledProcessError:
        pytest.skip("native HEVC encoder unavailable")
    width, height = size
    raw = _pixels(render(photo, ".heic"), width, height)
    points = [
        (x, y) for y in (20, height - 20) for x in (20, width - 20)
    ]  # top-left, top-right, bottom-left, bottom-right
    assert all(
        _near(raw, width, x, y, color)
        for (x, y), color in zip(points, corners, strict=True)
    )


def test_large_tiled_heic_renders_within_the_worker_memory_limit(
    tmp_path: Path,
) -> None:
    import asyncio

    from tgdrive.media.generated_thumbnails import generate

    photo = tmp_path / "48mp.heic"
    try:
        write_tiled_heic(
            photo, FFMPEG, [RED] * 192, columns=16, width=8064, height=6048, tile=512
        )
    except subprocess.CalledProcessError:
        pytest.skip("native HEVC encoder unavailable")
    # generate() runs the real worker process with its address-space limit.
    thumbnail = asyncio.run(generate(photo, photo.name))
    assert thumbnail is not None
    assert _near(_pixels(thumbnail, 480, 360), 480, 240, 180, RED)


@pytest.mark.parametrize("suffix", [".svg", ".png"])
def test_transparent_pictures_use_a_white_background(tmp_path: Path, suffix) -> None:
    """The left half is clear; the right half is red at 50% opacity."""
    picture = tmp_path / f"logo{suffix}"
    if suffix == ".svg":
        picture.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
            '<rect x="100" width="100" height="200" fill="#f00" fill-opacity="0.5"/>'
            "</svg>",
            encoding="utf-8",
        )
    else:
        row = bytes(4 * 100) + bytes((255, 0, 0, 128)) * 100
        subprocess.run(  # noqa: S603
            [
                *(FFMPEG, "-hide_banner", "-loglevel", "error"),
                *("-f", "rawvideo", "-pix_fmt", "rgba", "-s", "200x200"),
                *("-i", "pipe:0", "-frames:v", "1", str(picture)),
            ],
            input=row * 200,
            check=True,
        )
    raw = _pixels(render(picture, suffix), 480, 480)
    assert _near(raw, 480, 120, 240, WHITE)
    assert _near(raw, 480, 360, 240, (255, 127, 127))

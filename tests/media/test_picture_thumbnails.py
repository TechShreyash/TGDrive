"""Real decoder checks for tiled phone photos and transparent pictures."""

from __future__ import annotations

import asyncio
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from tests.support.heic_samples import RGB, write_tiled_heic
from tgdrive.core import sizing
from tgdrive.core.helper_memory import helpers
from tgdrive.media import thumbnail_worker
from tgdrive.media.generated_thumbnails import NoArtwork, _log_failure, generate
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


@pytest.mark.parametrize("mebibytes", [20, 40, 60, 200])
def test_a_tiled_photo_is_never_a_single_tile_when_memory_is_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mebibytes: int
) -> None:
    """A saved crop of one corner would be worse than no preview."""
    photo = tmp_path / "48mp.heic"
    try:
        write_tiled_heic(
            photo, FFMPEG, [RED] * 192, columns=16, width=8064, height=6048, tile=512
        )
    except subprocess.CalledProcessError:
        pytest.skip("native HEVC encoder unavailable")
    monkeypatch.setenv(thumbnail_worker.MEMORY_VARIABLE, str(mebibytes * 1024**2))
    result = _run_worker(photo, "pass")
    if result.stdout:
        assert _near(_pixels(result.stdout, 480, 360), 480, 240, 180, RED)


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


def _large_png(path: Path, width: int, height: int, color: tuple[int, ...]) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        checksum = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + checksum

    packer = zlib.compressobj(1)
    row = b"\0" + bytes(color) * width
    data = b"".join(packer.compress(row) for _ in range(height)) + packer.flush()
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", data)
        + chunk(b"IEND", b"")
    )


def test_48_megapixel_transparent_png_renders_within_the_worker_limit(
    tmp_path: Path,
) -> None:
    picture = tmp_path / "scan.png"
    _large_png(picture, 8064, 6048, (*BLUE, 255))
    thumbnail = asyncio.run(generate(picture, picture.name))
    assert thumbnail is not None
    assert _near(_pixels(thumbnail, 480, 360), 480, 240, 180, BLUE)

    # Keep room to spare, so another FFmpeg build or server fits as well. With an
    # allocator arena for each thread this picture needed 767 of the 768 MiB.
    smaller = thumbnail_worker.ADDRESS_SPACE_BYTES - 100 * 1024**2
    result = _run_worker(picture, f"worker.ADDRESS_SPACE_BYTES = {smaller}")
    assert result.stdout.startswith(b"\xff\xd8\xff"), result.stderr


def _run_worker(picture: Path, change: str) -> subprocess.CompletedProcess[bytes]:
    """Run the real worker process after one change to its settings."""
    script = (
        "from tgdrive.media import thumbnail_worker as worker\n"
        f"{change}\n"
        "worker.main()\n"
    )
    command = [sys.executable, "-c", script, str(picture), picture.suffix]
    return subprocess.run(command, capture_output=True, check=False)  # noqa: S603


def test_worker_names_the_cause_when_memory_runs_out(tmp_path: Path) -> None:
    picture = tmp_path / "private-name.png"
    _large_png(picture, 4032, 3024, (*BLUE, 255))
    result = _run_worker(picture, "worker.IMAGE_MAX_ALLOC = 32 * 1024**2")
    assert result.stdout == b""
    assert b"Cannot allocate memory" in result.stderr
    assert b"private-name" not in result.stderr


@pytest.mark.parametrize("name", ["private-name.png", "private-name.pdf"])
def test_a_failed_render_is_logged_without_private_data(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    picture = tmp_path / name
    picture.write_bytes(b"private text")
    assert asyncio.run(generate(picture, picture.name)) is None
    [record] = [r for r in caplog.records if "No preview" in r.getMessage()]
    message = record.getMessage()
    assert message.startswith(f"No preview for a {picture.suffix} file: ")
    assert "exit status" in message
    assert "private" not in message and str(tmp_path) not in message


def test_a_crashed_worker_never_logs_its_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    traceback = b'Traceback (most recent call last):\n  File "/data/private.png"\n'
    _log_failure(".png", traceback, 1)
    _log_failure(".png", b"", 0)
    _log_failure(".mp3", b"", thumbnail_worker.NO_ARTWORK_EXIT)
    [record] = caplog.records
    assert record.getMessage() == (
        "No preview for a .png file: the renderer stopped with exit status 1"
    )


def test_animated_webp_shows_its_first_frame(tmp_path: Path) -> None:
    frames = []
    for index, color in enumerate(("red", "blue")):
        still = tmp_path / f"{index}.webp"
        result = subprocess.run(  # noqa: S603
            [
                *(FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi"),
                *("-i", f"color={color}:s=120x80", "-frames:v", "1"),
                *("-c:v", "libwebp", "-lossless", "1", str(still)),
            ],
            check=False,
        )
        if result.returncode:
            pytest.skip("native WebP encoder unavailable")
        frames.append(still.read_bytes()[12:])

    def size(value: int) -> bytes:
        return (value - 1).to_bytes(3, "little")

    def chunk(kind: bytes, data: bytes) -> bytes:
        return kind + struct.pack("<I", len(data)) + data + b"\0" * (len(data) & 1)

    canvas = size(120) + size(80)
    body = chunk(b"VP8X", b"\x02\0\0\0" + canvas) + chunk(b"ANIM", bytes(6))
    for frame in frames:
        body += chunk(b"ANMF", bytes(6) + canvas + (100).to_bytes(4, "little") + frame)
    animation = tmp_path / "wave.webp"
    animation.write_bytes(b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body)
    raw = _pixels(render(animation, ".webp"), 480, 320)
    assert _near(raw, 480, 240, 160, RED)


def test_only_readable_audio_is_reported_as_having_no_artwork(tmp_path: Path) -> None:
    song = tmp_path / "song.wav"
    samples = bytes(1600)
    song.write_bytes(
        b"RIFF"
        + struct.pack("<I", 36 + len(samples))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
        + b"data"
        + struct.pack("<I", len(samples))
        + samples
    )
    with pytest.raises(NoArtwork):
        asyncio.run(generate(song, song.name, raise_no_artwork=True))
    assert asyncio.run(generate(song, song.name)) is None
    # Damaged audio stays an ordinary failure, so a later run tries it again.
    song.write_bytes(b"not audio")
    assert asyncio.run(generate(song, song.name, raise_no_artwork=True)) is None


async def test_the_smallest_server_renders_photos_one_at_a_time(
    tmp_path, monkeypatch, caplog
):
    """A 512 MB container previews large photos and skips an extreme one at once."""
    small = sizing.Server(cores=1, memory_bytes=512 * 1024**2)
    monkeypatch.setattr(sizing, "_sizes", sizing.choose(small))
    usual, large = tmp_path / "photo.png", tmp_path / "scan.png"
    _large_png(usual, 4032, 3024, (*BLUE, 255))
    _large_png(large, 8064, 6048, (*BLUE, 255))
    extreme = tmp_path / "scan.bmp"
    extreme.write_bytes(b"BM" + bytes(16) + struct.pack("<iiHH", 30000, 30000, 1, 24))
    most = 0

    async def watch():
        nonlocal most
        while True:
            most = max(most, helpers.running)
            await asyncio.sleep(0.005)

    watcher = asyncio.create_task(watch())
    photo, scan, background, refused = await asyncio.gather(
        generate(usual, usual.name),
        generate(large, large.name),
        generate(usual, usual.name, background=True),
        generate(extreme, extreme.name),
    )
    watcher.cancel()
    assert photo is not None and photo == background
    assert scan is not None and refused is None
    assert "needs 2622 MiB of memory" in caplog.text
    assert most == 1
    assert helpers.running == helpers.reserved == 0

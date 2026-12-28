"""Optional local thumbnail renderer. Original bytes are never rewritten."""

from __future__ import annotations

# Native tools run with fixed argument lists and no shell; see render().
import collections
import contextlib
import json
import math
import os
import secrets
import struct
import subprocess  # nosec B404
import sys
import threading
import time
from pathlib import Path

IMAGE_CODECS = {
    ".jpg": "mjpeg",
    ".jpeg": "mjpeg",
    ".png": "png",
    ".webp": "webp",
    ".gif": "gif",
    ".bmp": "bmp",
    ".tif": "tiff",
    ".tiff": "tiff",
    ".svg": "librsvg",
}
IMAGE_FORMATS = {
    ".heic": "mov",
    ".heif": "mov",
    ".avif": "mov",
}
# JPEG has no transparency, so these are drawn on white before encoding.
ALPHA_SUFFIXES = {".png", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".svg"}
VIDEO_FORMATS = {
    ".mp4": "mov",
    ".m4v": "mov",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "matroska",
    ".avi": "avi",
    ".wmv": "asf",
    ".asf": "asf",
    ".mpeg": "mpeg",
    ".mpg": "mpeg",
}
AUDIO_FORMATS = {
    ".mp3": "mp3",
    ".flac": "flac",
    ".m4a": "mov",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".wav": "wav",
    ".aac": "aac",
}
MAX_BYTES = 64 * 1024
MAX_POSTER_BYTES = 1024 * 1024
MAX_STORYBOARD_BYTES = 1024 * 1024
# New sheets stay below the smaller limit of earlier versions, so a drive can
# still go back to one of them.
STORYBOARD_TARGET_BYTES = 512 * 1024
MAX_HEIF_META = 4 * 1024**2
MAX_WEBP_FRAME = 64 * 1024**2
# One 48 MP RGBA picture needs 192 MiB; ADDRESS_SPACE_BYTES still bounds the total.
IMAGE_MAX_ALLOC = 256 * 1024**2
# Exit status for audio that was read successfully and has no embedded artwork.
NO_ARTWORK_EXIT = 3
STORYBOARD_MIN_DURATION = 15.0
# 16:10, like Grid tiles.
STORYBOARD_TILE_W = 240
STORYBOARD_TILE_H = 150
STORYBOARD_MAX_COLS = 10
STORYBOARD_MAX_FRAMES = 100
STORYBOARD_MIN_INTERVAL = 5.0
VIDEO_IMAGES_MAGIC = b"TGDRVIMG"
VIDEO_IMAGES_HEADER = struct.Struct("!8sII")
STORYBOARD_MAGIC = b"TGDRVSTB"
STORYBOARD_HEADER = struct.Struct("!8sII")
ADDRESS_SPACE_BYTES = 768 * 1024**2
# A small server gives a renderer less memory than the limit above.
THREAD_STACK_BYTES = 1024 * 1024
MEMORY_VARIABLE = "TGDRIVE_RENDERER_MEMORY"
LOCAL_SECONDS = 60
STALL_SECONDS = 30
# shortcut: fixed hang guard per remote attempt, replace if real renders need longer.
REMOTE_CEILING_SECONDS = 600
# Starts the one stderr line that says why nothing was rendered.
REASON = "tgdrive-preview: "
# Causes that may be repeated in the server log, as FFmpeg and Poppler word them.
# Their other output can hold file names or text from the file, so it never is.
KNOWN_CAUSES = (
    "Cannot allocate memory",
    "Resource temporarily unavailable",
    "Invalid data found when processing input",
    "Error while decoding",
    "Decoding error",
    "Decoder not found",
    "Encoder not found",
    "Filter not found",
    "Function not implemented",
    "matches no streams",
    "received no packets",
    "End of file",
    "Permission denied",
    "No such file or directory",
    "Input/output error",
    "Incorrect password",
    "May not be a PDF file",
    "Couldn't read xref table",
    "Couldn't find trailer dictionary",
)
# One worker process renders one file, so this holds only that file's attempts.
failures: list[str] = []


def note_failure(command, result=None) -> None:
    """Remember why an attempt made no picture; without a result it timed out."""
    if result is None:
        cause = "timed out"
    else:
        output = (getattr(result, "stderr", None) or b"").decode(errors="replace")
        known = [cause for cause in KNOWN_CAUSES if cause in output]
        cause = ", ".join([f"exit status {result.returncode}", *known])
    failures.append(f"{command[0]} {cause}")


def report_failure() -> None:
    if failures:
        reason = "; ".join(dict.fromkeys(failures))
        print(REASON + reason[:400], file=sys.stderr, flush=True)


def video_duration(path: Path | str, suffix: str, *, remote=False) -> float | None:
    """Return finite positive duration in seconds via ffprobe, or None."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-max_alloc",
        "67108864",
        "-protocol_whitelist",
        "http,tcp" if remote else "file,pipe",
        "-f",
        VIDEO_FORMATS[suffix],
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        "-i",
        str(path),
    ]
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10 if remote else 1.5,
            check=False,
        )
        duration = float(result.stdout) if result.returncode == 0 else 0
        if math.isfinite(duration) and duration > 0:
            return duration
    except OSError, ValueError, subprocess.TimeoutExpired:
        pass
    return None


def video_seek_time(path: Path | str, suffix: str, *, remote=False) -> str:
    """Pick between 40% and 60%; unavailable duration keeps a bounded fallback."""
    duration = video_duration(path, suffix, remote=remote)
    if duration is not None:
        return f"{duration * (40 + secrets.randbelow(21)) / 100:.3f}"
    return "10"


def _heif_boxes(data: bytes, start: int = 0):
    """Yield (type, payload) for the ISO media boxes in data[start:]."""
    while start + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, start)
        if size < 8 or start + size > len(data):
            return
        yield kind, data[start + 8 : start + size]
        start += size


def heif_quarter_turns(path: Path) -> int:
    """Anticlockwise quarter turns of the primary picture; ffprobe 7 omits them."""
    with path.open("rb") as source:
        while True:
            size, kind = struct.unpack(">I4s", source.read(8))
            if kind == b"meta":
                meta = dict(_heif_boxes(source.read(min(size, MAX_HEIF_META)), 4))
                break
            if size == 1:
                size = struct.unpack(">Q", source.read(8))[0] - 8
            if size < 8:
                return 0
            source.seek(size - 8, os.SEEK_CUR)
    wide_id = meta[b"pitm"][0] > 0
    primary = struct.unpack_from(">I" if wide_id else ">H", meta[b"pitm"], 4)[0]
    properties = dict(_heif_boxes(meta[b"iprp"]))
    transforms = list(_heif_boxes(properties[b"ipco"]))
    links = properties[b"ipma"]
    item_format = ">IB" if links[0] else ">HB"
    link_format = ">H" if links[3] & 1 else ">B"
    index_mask = 0x7FFF if links[3] & 1 else 0x7F
    at = 8
    for _ in range(struct.unpack_from(">I", links, 4)[0]):
        item, count = struct.unpack_from(item_format, links, at)
        at += struct.calcsize(item_format)
        for _ in range(count):
            index = struct.unpack_from(link_format, links, at)[0] & index_mask
            at += struct.calcsize(link_format)
            if item == primary and index and transforms[index - 1][0] == b"irot":
                return transforms[index - 1][1][0] & 3
    return 0


def webp_first_frame(path: Path) -> bytes | None:
    """Repack an animation's first frame as a still; FFmpeg 7 cannot read ANMF."""
    try:
        with path.open("rb") as source:
            header = source.read(12)
            if header[:4] != b"RIFF" or header[8:] != b"WEBP":
                return None
            while len(chunk := source.read(8)) == 8:
                kind, size = struct.unpack("<4sI", chunk)
                if kind != b"ANMF":
                    source.seek(size + (size & 1), os.SEEK_CUR)
                    continue
                if not 16 < size <= MAX_WEBP_FRAME:
                    return None
                frame = source.read(size)
                if len(frame) != size:
                    return None
                # Frame position, size, duration and flags precede the image chunks.
                # The frame size uses the same encoding as VP8X's canvas size.
                body = (
                    struct.pack("<4sIB3x", b"VP8X", 10, 0x10) + frame[6:12] + frame[16:]
                )
                return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body
    except OSError, struct.error:
        pass
    return None


def has_no_artwork(source: Path | str, suffix: str, *, remote=False) -> bool:
    """True only when the audio was readable and really carries no picture."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-max_alloc",
        "67108864",
        "-protocol_whitelist",
        "http,tcp" if remote else "file,pipe",
        "-f",
        AUDIO_FORMATS[suffix],
        "-show_entries",
        "stream=codec_type",
        "-of",
        "csv=p=0",
        "-i",
        str(source),
    ]
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=STALL_SECONDS if remote else 10,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return False
    kinds = {line.strip(b",") for line in result.stdout.split()}
    return result.returncode == 0 and b"audio" in kinds and b"video" not in kinds


def _memory_is_limited() -> bool:
    """True when a small server gave this renderer less memory than it may need."""
    try:
        import resource
    except ImportError:
        return False
    return resource.getrlimit(resource.RLIMIT_DATA)[0] != resource.RLIM_INFINITY


class UnknownTiles(Exception):
    """Memory ran out before the photo's tiles were known."""


def tile_grid(path: Path, suffix: str) -> dict | None:
    """Describe a photo stored as separate tiles, as phone cameras do, or None."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-max_alloc",
        "67108864",
        "-protocol_whitelist",
        "file,pipe",
        "-f",
        IMAGE_FORMATS[suffix],
        "-show_stream_groups",
        "-of",
        "json",
        "-i",
        str(path),
    ]
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if result.returncode and _memory_is_limited():
            raise UnknownTiles
        group = next(
            group
            for group in json.loads(result.stdout)["stream_groups"]
            if group["type"] == "Tile Grid" and group["disposition"]["default"]
        )
        grid = group["components"][0]
        rows: dict[int, list[tuple[int, int]]] = {}
        for tile in grid["subcomponents"]:
            rows.setdefault(tile["tile_vertical_offset"], []).append(
                (tile["tile_horizontal_offset"], tile["stream_index"])
            )
        turns = 0
        with contextlib.suppress(OSError, KeyError, IndexError, struct.error):
            turns = heif_quarter_turns(path)
        return {
            "rows": [[index for _, index in sorted(rows[y])] for y in sorted(rows)],
            "coded": (grid["coded_width"], grid["coded_height"]),
            "crop": (
                grid["width"],
                grid["height"],
                grid["horizontal_offset"],
                grid["vertical_offset"],
            ),
            "quarter_turns": turns,
        }
    except (
        OSError,
        ValueError,
        KeyError,
        IndexError,
        StopIteration,
        subprocess.TimeoutExpired,
    ):
        return None


def join_tiles(
    path: Path, suffix: str, grid: dict
) -> tuple[bytes, tuple[int, int], str] | None:
    """Return shrunken RGB pixels, their size, and the crop/rotation still to apply.

    Every tile needs its own decoder, so decoding the whole photo at once exceeds
    the address-space limit. One row at a time stays inside it.
    """
    rows, (coded_width, coded_height) = grid["rows"], grid["coded"]
    columns = len(rows[0])
    if any(len(row) != columns for row in rows):
        return None
    tile_width, tile_height = coded_width // columns, coded_height // len(rows)
    shrink = 1
    while (
        max(coded_width, coded_height) // (shrink * 2) >= 960
        and tile_width % (shrink * 2) == tile_height % (shrink * 2) == 0
    ):
        shrink *= 2
    width, height = coded_width // shrink, tile_height // shrink
    pixels = bytearray()
    deadline = time.monotonic() + LOCAL_SECONDS
    for row in rows:
        pads = "".join(f"[0:{index}]" for index in row)
        stack = f"hstack=inputs={columns}," if columns > 1 else ""
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "1",
            "-filter_complex_threads",
            "1",
            "-max_alloc",
            "67108864",
            "-protocol_whitelist",
            "file,pipe",
            "-f",
            IMAGE_FORMATS[suffix],
            "-i",
            str(path),
            "-filter_complex",
            f"{pads}{stack}scale={width}:{height},format=rgb24[row]",
            "-map",
            "[row]",
            "-frames:v",
            "1",
            "-threads",
            "1",
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        try:
            # Fixed tool/flags and a resolved path; no shell parses input.
            result = subprocess.run(  # noqa: S603  # nosec B603
                command,
                capture_output=True,
                timeout=max(0, deadline - time.monotonic()),
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            note_failure(command)
            return None
        if result.returncode != 0 or len(result.stdout) != width * height * 3:
            note_failure(command, result)
            return None
        pixels += result.stdout
    crop = ":".join(str(value // shrink) for value in grid["crop"])
    turn = {1: "transpose=cclock,", 2: "hflip,vflip,", 3: "transpose=clock,"}
    transform = f"crop={crop},{turn.get(grid['quarter_turns'], '')}"
    return bytes(pixels), (width, height * len(rows)), transform


def read_counter(pid):
    """Bytes ffmpeg has read, including its socket; None off Linux."""
    try:
        with open(f"/proc/{pid}/io", "rb") as io:
            return io.readline()
    except OSError:
        return None


def run_remote(command):
    """Stop ffmpeg only after STALL_SECONDS without output, progress or reads."""
    # Fixed tool/flags and a validated loopback URL; no shell interprets input.
    with subprocess.Popen(  # noqa: S603  # nosec B603
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        output = []
        # Errors come last; earlier lines are progress reports.
        messages = collections.deque(maxlen=16)
        last = [time.monotonic()]

        def pump(stream, kept):
            for chunk in iter(lambda: stream.read1(65536), b""):
                last[0] = time.monotonic()
                kept.append(chunk)

        threads = [
            threading.Thread(target=pump, args=(process.stdout, output), daemon=True),
            threading.Thread(target=pump, args=(process.stderr, messages), daemon=True),
        ]
        for thread in threads:
            thread.start()
        started = time.monotonic()
        counter = None
        while True:
            try:
                process.wait(timeout=min(1, STALL_SECONDS))
                break
            except subprocess.TimeoutExpired:
                now = time.monotonic()
                if (current := read_counter(process.pid)) != counter:
                    counter, last[0] = current, now
                if (
                    now - last[0] > STALL_SECONDS
                    or now - started > REMOTE_CEILING_SECONDS
                ):
                    process.kill()
                    process.wait()
                    for thread in threads:
                        thread.join()
                    raise subprocess.TimeoutExpired(command, STALL_SECONDS) from None
        for thread in threads:
            thread.join()
        return subprocess.CompletedProcess(
            command, process.returncode, b"".join(output), b"".join(messages)
        )


def render(
    path: Path,
    suffix: str,
    *,
    remote_url=None,
    source_size=None,
    poster=False,
    image_data=None,
) -> bytes:
    source_name = remote_url or str(path)
    cover_input = image_data
    joined_size = None
    transform = ""
    grid = None
    if suffix in IMAGE_FORMATS and not remote_url:
        try:
            grid = tile_grid(path, suffix)
        except UnknownTiles:
            failures.append("ffprobe Cannot allocate memory")
            return b""
    if grid:
        joined = join_tiles(path, suffix, grid)
        if joined is None:
            # The first tile alone would be a misleading crop of the photo.
            return b""
        cover_input, joined_size, transform = joined
    elif suffix in ALPHA_SUFFIXES:
        if suffix == ".webp" and cover_input is None and not remote_url:
            cover_input = webp_first_frame(path)
        # librsvg hands over colors already multiplied by their opacity.
        alpha = "premultiplied" if suffix == ".svg" else "straight"
        # Shrink before the RGBA copies, which would multiply a large image's memory.
        transform = (
            "scale=w='min(iw,1920)':h='min(ih,1920)':"
            "force_original_aspect_ratio=decrease,format=rgba,split[picture][canvas];"
            "[canvas]drawbox=color=white:t=fill:replace=1[white];"
            f"[white][picture]overlay=format=auto:alpha={alpha},"
        )
    # Force known demuxers/codecs. A disguised HLS/concat playlist must not turn
    # an uploaded file into arbitrary file or network reads.
    if suffix == ".pdf":
        command = [
            "pdftoppm",
            "-f",
            "1",
            "-l",
            "1",
            "-singlefile",
            "-scale-to",
            "480",
            "-jpeg",
            "-jpegopt",
            "quality=70",
            "-hide-annotations",
            str(path),
        ]
    elif (
        suffix in IMAGE_CODECS
        or suffix in IMAGE_FORMATS
        or suffix in VIDEO_FORMATS
        or suffix in AUDIO_FORMATS
    ):
        command = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-max_alloc",
            str(IMAGE_MAX_ALLOC if suffix in IMAGE_CODECS else 64 * 1024**2),
            "-protocol_whitelist",
            "http,tcp" if remote_url else "file,pipe",
        ]
        if remote_url:
            # Progress lines keep the stall watchdog in run_remote() alive.
            command += ["-progress", "pipe:2", "-nostats"]
        if joined_size is not None:
            size = "{}x{}".format(*joined_size)
            command += ["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", size]
        elif suffix in IMAGE_CODECS:
            command += ["-f", "image2pipe" if cover_input is not None else "image2"]
            if cover_input is None:
                command += ["-pattern_type", "none"]
            command += ["-c:v", IMAGE_CODECS[suffix]]
        else:
            command += ["-f", (IMAGE_FORMATS | VIDEO_FORMATS | AUDIO_FORMATS)[suffix]]
            if suffix in VIDEO_FORMATS:
                command += [
                    "-ss",
                    video_seek_time(
                        source_name if remote_url else path,
                        suffix,
                        **({"remote": True} if remote_url else {}),
                    ),
                ]
        if (
            suffix in {".jpg", ".jpeg"}
            and (
                len(cover_input)
                if cover_input is not None
                else (source_size or 0)
                if remote_url
                else path.stat().st_size
            )
            > 8 * 1024**2
        ):
            # Decode large JPEGs at one-eighth resolution before scaling; a
            # full-resolution RGB allocation can exceed the worker's budget.
            command += ["-lowres", "3"]
        if suffix in VIDEO_FORMATS:
            # A cover needs one picture; keyframes decode without reference chains.
            command += ["-skip_frame", "nokey"]
        command += [
            "-i",
            "pipe:0" if cover_input is not None else source_name,
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            transform
            + (
                "scale=w='min(iw,1920)':h='min(ih,1080)':"
                "force_original_aspect_ratio=decrease"
                if poster
                else "scale=480:480:force_original_aspect_ratio=decrease"
            ),
            "-threads",
            "1",
            "-q:v",
            "3" if poster else "6",
            "-f",
            "image2pipe",
            "-c:v",
            "mjpeg",
            "pipe:1",
        ]
    else:
        return b""
    qualities = (
        ("3",)
        if poster
        else ("70", "55", "40")
        if suffix == ".pdf"
        else ("6", "10", "15")
    )
    limit = MAX_POSTER_BYTES if poster else MAX_BYTES
    # A costly or damaged seek can time out or emit an incomplete frame even
    # when decoding the first frame is cheap; retry from the first frame.
    for attempt in range(2 if "-ss" in command else 1):
        if attempt:
            command[command.index("-ss") + 1] = "0"
        for quality in qualities:
            if suffix == ".pdf":
                command[command.index("-jpegopt") + 1] = f"quality={quality}"
            else:
                command[command.index("-q:v") + 1] = quality
            try:
                if remote_url:
                    result = run_remote(command)
                else:
                    # Fixed tool/flags and resolved path; no shell parses input.
                    result = subprocess.run(  # noqa: S603  # nosec B603
                        command,
                        input=cover_input,
                        capture_output=True,
                        timeout=LOCAL_SECONDS,
                        check=False,
                    )
            except subprocess.TimeoutExpired:
                note_failure(command)
                break
            except OSError:
                failures.append(f"{command[0]} could not start")
                return b""
            data = result.stdout
            if not (
                result.returncode == 0
                and data.startswith(b"\xff\xd8\xff")
                and data.endswith(b"\xff\xd9")
            ):
                note_failure(command, result)
                break
            if len(data) <= limit:
                return data
        else:
            failures.append("the picture stayed above its size limit")
    return b""


def render_video_images(
    path: Path, suffix: str, *, remote_url=None, source_size=None
) -> tuple[bytes, bytes]:
    if suffix not in VIDEO_FORMATS:
        return render(path, suffix, remote_url=remote_url, source_size=source_size), b""
    poster = render(
        path, suffix, remote_url=remote_url, source_size=source_size, poster=True
    )
    if not poster:
        return render(path, suffix, remote_url=remote_url, source_size=source_size), b""
    # Reuse this exact picture without reading or decoding the movie a second time.
    thumbnail = render(Path("poster.jpg"), ".jpg", image_data=poster)
    return thumbnail, poster


def storyboard_layout(duration: float) -> dict[str, int | float]:
    """Compute Storyboard grid layout for a video >= 15 s."""
    interval_sec = max(STORYBOARD_MIN_INTERVAL, duration / STORYBOARD_MAX_FRAMES)
    count = min(STORYBOARD_MAX_FRAMES, max(1, math.floor(duration / interval_sec)))
    cols = min(STORYBOARD_MAX_COLS, count)
    rows = math.ceil(count / cols)
    return {
        "cols": cols,
        "rows": rows,
        "count": count,
        "interval_sec": round(interval_sec, 3),
        "tile_w": STORYBOARD_TILE_W,
        "tile_h": STORYBOARD_TILE_H,
    }


def storyboard_command(source: list[str], filters: str, quality: int) -> list[str]:
    return [
        *("ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"),
        *("-threads", "1", "-filter_threads", "1", "-max_alloc", "67108864"),
        *("-protocol_whitelist", "file,pipe"),
        *source,
        *("-map", "0:v:0", "-an", "-sn", "-dn", "-vf", filters),
        *("-frames:v", "1", "-threads", "1", "-q:v", str(quality)),
        *("-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"),
    ]


def render_storyboard(
    path: Path, suffix: str
) -> tuple[str, bytes, dict[str, int | float] | None]:
    """Generate one JPEG Storyboard for videos >= 15 s."""
    if suffix not in VIDEO_FORMATS:
        return "skipped", b"", None
    duration = video_duration(path, suffix)
    if duration is None:
        return "failed", b"", None
    if duration < STORYBOARD_MIN_DURATION:
        return "skipped", b"", None
    meta = storyboard_layout(duration)
    width, height = STORYBOARD_TILE_W, STORYBOARD_TILE_H
    video = ["-f", VIDEO_FORMATS[suffix], "-skip_frame", "nokey", "-i", str(path)]
    tiles = (
        f"fps=1/{meta['interval_sec']}:start_time=0:eof_action=pass,"
        # Fill the tile and crop the overflow, using the displayed shape.
        f"scale=w='ceil(max({width},{height}*dar))':h='ceil(max({height},{width}/dar))',"
        f"crop={width}:{height},setsar=1,"
        # The last key frame can come long before the end. Repeat it instead of
        # leaving black tiles.
        "tpad=stop=-1:stop_mode=clone,"
        f"tile={meta['cols']}x{meta['rows']}"
    )
    # The video is decoded once. A sheet above the size limit is only encoded
    # again, and a very noisy one is blurred, so there is always a result.
    soften = "scale=iw/2:ih/2,scale=iw*2:ih*2"
    attempts = [(video, tiles, 4)]
    attempts += [(["-f", "mjpeg", "-i", "pipe:0"], "null", q) for q in (7, 11, 16, 24)]
    attempts += [(["-f", "mjpeg", "-i", "pipe:0"], soften, q) for q in (16, 31)]
    deadline = time.monotonic() + LOCAL_SECONDS
    sheet = None
    for source, filters, quality in attempts:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "failed", b"", None
        command = storyboard_command(source, filters, quality)
        try:
            # Fixed tool/flags and a resolved staged path; no shell parses input.
            result = subprocess.run(  # noqa: S603  # nosec B603
                command,
                input=sheet,
                capture_output=True,
                timeout=remaining,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            note_failure(command)
            return "failed", b"", None
        data = result.stdout
        if (
            result.returncode != 0
            or not data.startswith(b"\xff\xd8\xff")
            or not data.endswith(b"\xff\xd9")
        ):
            note_failure(command, result)
            return "failed", b"", None
        if len(data) <= STORYBOARD_TARGET_BYTES:
            return "ok", data, meta
        sheet = sheet or data
    failures.append("the Storyboard stayed above its size limit")
    return "failed", b"", None


def main():
    mode = sys.argv[3] if len(sys.argv) > 3 else ""
    images = len(sys.argv) > 3 and sys.argv[-1] == "images"
    storyboard = len(sys.argv) > 3 and sys.argv[-1] == "storyboard"
    try:
        import resource

        # Shared libraries and UHD reference frames count toward virtual memory.
        resource.setrlimit(
            resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES)
        )
        if memory := os.environ.get(MEMORY_VARIABLE):
            resource.setrlimit(resource.RLIMIT_DATA, (int(memory), int(memory)))
            # Every FFmpeg thread reserves this much, usually 8 MiB, of that limit.
            _, most = resource.getrlimit(resource.RLIMIT_STACK)
            resource.setrlimit(resource.RLIMIT_STACK, (THREAD_STACK_BYTES, most))
        cpu_limit = 60 if storyboard else 30
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    except ImportError:
        pass
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as oom:
        oom.write("1000")
    # Native tools inherit only a minimal environment, not Telegram credentials.
    os.environ.clear()
    # Each thread's malloc arena would reserve 64 MiB of the address-space limit,
    # which left almost none for a 48 MP picture.
    os.environ.update(PATH=os.defpath, LANG="C.UTF-8", MALLOC_ARENA_MAX="1")
    if mode in {"remote", "background", "storyboard"} and hasattr(os, "nice"):
        os.nice(10)
    if storyboard:
        status, image, meta = render_storyboard(Path(sys.argv[1]), sys.argv[2])
        payload_meta = (
            json.dumps({"skipped": True}).encode()
            if status == "skipped"
            else json.dumps(meta).encode()
            if status == "ok"
            else b""
        )
        if status == "failed":
            report_failure()
            sys.exit(1)
        sys.stdout.buffer.write(
            STORYBOARD_HEADER.pack(STORYBOARD_MAGIC, len(payload_meta), len(image))
            + payload_meta
            + image
        )
        return
    renderer = render_video_images if images else render
    if mode == "remote":
        from urllib.parse import urlsplit

        url = urlsplit(sys.argv[1])
        if (
            url.scheme != "http"
            or url.hostname != "127.0.0.1"
            or not url.port
            or url.username
            or url.password
        ):
            return
        result = renderer(
            Path("remote"),
            sys.argv[2],
            remote_url=sys.argv[1],
            source_size=int(sys.argv[4]),
        )
    else:
        result = renderer(Path(sys.argv[1]), sys.argv[2])
    if (
        not result
        and sys.argv[2] in AUDIO_FORMATS
        and has_no_artwork(sys.argv[1], sys.argv[2], remote=mode == "remote")
    ):
        sys.exit(NO_ARTWORK_EXIT)
    if not (result[0] if isinstance(result, tuple) else result):
        report_failure()
    if isinstance(result, tuple):
        thumbnail, poster = result
        sys.stdout.buffer.write(
            VIDEO_IMAGES_HEADER.pack(VIDEO_IMAGES_MAGIC, len(thumbnail), len(poster))
            + thumbnail
            + poster
        )
    else:
        sys.stdout.buffer.write(result)


if __name__ == "__main__":
    main()

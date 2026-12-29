"""What the readings of a speed check mean for everyday work.

Each answer follows only from measured values. An answer whose readings are missing
is left out. Only the standard library is used here, like in the report.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# The website counts 1024 bytes to a KB, so its files of 1 GB have this size.
LARGE_FILE_BYTES = 1024**3
# What a stream needs, with some room for scenes with more movement.
QUALITIES = (("4K", 25), ("Full HD", 8), ("HD", 4))
FULL_HD_MBPS = dict(QUALITIES)["Full HD"]
# A long transfer is slower than a test of some seconds, because Telegram then asks a
# fast account for pauses. One bot sent 1 GiB in 64 s and read it in 61 s, although it
# reached 158 and 169 Mbps in the test. Four bots sent it in 19 to 20 s: checksums and
# the last step at Telegram took the rest of the time.
LONG_TRANSFER_MBPS = 140
UPLOAD_EXTRA_SECONDS = 5

TELEGRAM = ("telegram_upload", "telegram_download")

type Answer = dict[str, str]


def about_time(seconds: float) -> str:
    if seconds < 0.95:
        return "under 1 second"
    if seconds < 57.5:
        count = round(seconds) if seconds < 10 else 5 * round(seconds / 5)
        return f"about {count} {'second' if count == 1 else 'seconds'}"
    if seconds < 57.5 * 60:
        count = max(1, round(seconds / 60))
        return f"about {count} {'minute' if count == 1 else 'minutes'}"
    hours = seconds / 3600
    text = f"{round(hours, 1 if hours < 9.95 else 0):,g}"
    return f"about {text} {'hour' if text == '1' else 'hours'}"


def _short(time: str) -> str:
    """The same time for a small line: 7 min instead of about 7 minutes."""
    for long, short in ((" second", " s"), (" minute", " min"), (" hour", " h")):
        time = time.removesuffix("s") if time.endswith(long + "s") else time
        time = time.replace(long, short)
    return time.removeprefix("about ")


def file_seconds(size: int, mbps: float) -> float:
    return size * 8 / 1e6 / mbps


def _file_mbps(stage: Mapping[str, Any]) -> float:
    """What a real file of 1 GB gets, measured with all accounts that share it."""
    file = stage["file"]
    return min(file["value"], LONG_TRANSFER_MBPS * file["accounts"])


def _helpers(stage: Mapping[str, Any]) -> str:
    used, connected = stage["file"]["accounts"], stage["file"]["connected"]
    if connected == 1:
        return ""
    if used == connected:
        return f" with all {used} accounts"
    return f" with {used} of your {connected} accounts"


def _number(value: float) -> str:
    return f"{value:.1f}".removesuffix(".0") if value < 10 else f"{value:,.0f}"


def _viewers(mbps: float) -> str:
    count = int(mbps / FULL_HD_MBPS)
    if count < 1:
        return "none"
    if count < 10:
        return f"about {count}"
    step = 5 if count < 100 else 10 if count < 1000 else 100
    return f"about {count // step * step:,}"


def answers(stages: Iterable[Mapping[str, Any]]) -> list[Answer]:
    # Reports of older versions have no such file.
    found = {
        stage["id"]: stage
        for stage in stages
        if stage["value"] and (stage["id"] not in TELEGRAM or stage.get("file"))
    }
    results: list[Answer] = []

    def add(identity: str, label: str, result: str, reason: str) -> None:
        results.append(
            {"id": identity, "label": label, "result": result, "reason": reason}
        )

    if {"browser_upload", "telegram_upload"} <= found.keys():
        first = file_seconds(LARGE_FILE_BYTES, found["browser_upload"]["value"])
        then = UPLOAD_EXTRA_SECONDS + file_seconds(
            LARGE_FILE_BYTES, _file_mbps(found["telegram_upload"])
        )
        add(
            "upload",
            "Upload a 1 GB file",
            about_time(first + then),
            f"{_short(about_time(first))} to the server, "
            f"{_short(about_time(then))} to Telegram"
            + _helpers(found["telegram_upload"]),
        )
    if {"browser_download", "telegram_download"} <= found.keys():
        # Both ways work at the same time, so the slower one decides.
        telegram, browser = found["telegram_download"], found["browser_download"]
        speed = _file_mbps(telegram)
        reason = f"Telegram to server: {_number(speed)} Mbps{_helpers(telegram)}"
        if browser["value"] < speed:
            speed = browser["value"]
            reason = f"{browser['label']}: {_number(speed)} Mbps"
        add(
            "download",
            "Download a 1 GB file",
            about_time(file_seconds(LARGE_FILE_BYTES, speed)),
            reason,
        )
        quality, needs = next(
            ((name, needs) for name, needs in QUALITIES if speed >= needs),
            ("Less than HD", QUALITIES[-1][1]),
        )
        add(
            "video",
            "Video without waiting",
            quality,
            f"{'HD needs' if speed < needs else 'Needs'} {needs} Mbps, "
            f"you have {_number(speed)} Mbps",
        )
    if "telegram_download" in found:
        add(
            "viewers",
            "Full HD videos at once",
            _viewers(_file_mbps(found["telegram_download"])),
            "If the server's upload line allows it",
        )
    if {"telegram_first_block", "browser_answer"} <= found.keys():
        first = found["telegram_first_block"]["value"]
        answer = found["browser_answer"]["value"]
        add(
            "start",
            "Start without cache",
            about_time((first + answer) / 1000),
            f"{first:,.0f} ms from Telegram, {answer:,.0f} ms to you",
        )
    return results

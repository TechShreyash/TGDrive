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
# A whole file is slower than the few MiB of the test: checksums, encryption and the
# last step at Telegram take time too. With 11 bots the test reached 637 Mbps, and a
# file of 1 GiB took 22.5 seconds, which is 382 Mbps.
WHOLE_FILE_SHARE = 0.6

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


def large_file_mbps(stage: Mapping[str, Any]) -> float:
    """The speed from the server to Telegram for one large file.

    TGDrive divides such a file between a few accounts and not all of them. They
    reach their own speeds together, but never more than all accounts did.
    """
    return WHOLE_FILE_SHARE * _test_mbps(stage)


def _test_mbps(stage: Mapping[str, Any]) -> float:
    speeds = {speed["accounts"]: speed["value"] for speed in stage.get("speeds") or ()}
    parts = stage["readings"].get("large_file_accounts") or 1
    alone = speeds.pop(1, None)
    if not speeds:
        return stage["value"]
    ((accounts, together),) = speeds.items()
    if alone is None:
        return together * min(1, parts / accounts)
    return max(alone, min(together, parts * alone))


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
    found = {stage["id"]: stage for stage in stages if stage["value"]}
    results: list[Answer] = []

    def add(identity: str, label: str, result: str, reason: str) -> None:
        results.append(
            {"id": identity, "label": label, "result": result, "reason": reason}
        )

    if {"browser_upload", "telegram_upload"} <= found.keys():
        first = file_seconds(LARGE_FILE_BYTES, found["browser_upload"]["value"])
        then = file_seconds(LARGE_FILE_BYTES, large_file_mbps(found["telegram_upload"]))
        add(
            "upload",
            "Upload a 1 GB file",
            about_time(first + then),
            f"{_short(about_time(first))} to the server, "
            f"{_short(about_time(then))} to Telegram",
        )
    if {"browser_download", "telegram_download"} <= found.keys():
        # Both ways work at the same time, so the slower one decides.
        slower = min(
            (found["telegram_download"], found["browser_download"]),
            key=lambda stage: stage["value"],
        )
        speed = slower["value"]
        add(
            "download",
            "Download a 1 GB file",
            about_time(file_seconds(LARGE_FILE_BYTES, speed)),
            f"{slower['label']}: {_number(speed)} Mbps",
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
            _viewers(found["telegram_download"]["value"]),
            "If the server's upload line allows it",
        )
    if {"telegram_first_block", "browser_answer"} <= found.keys():
        telegram = found["telegram_first_block"]["value"]
        browser = found["browser_answer"]["value"]
        add(
            "start",
            "Start without cache",
            about_time((telegram + browser) / 1000),
            f"{telegram:,.0f} ms from Telegram, {browser:,.0f} ms to you",
        )
    return results

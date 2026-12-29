"""Results as JSON files, and the tables that docs/benchmarks/README.md shows."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from statistics import mean
from typing import Any

FORMAT = "tgdrive-benchmark/1"
START = "<!-- results:start -->"
END = "<!-- results:end -->"
EMPTY = "-"

Result = dict[str, Any]

#: Columns of each table: the heading and the field of a result.
TIMINGS = [
    ("Requests", "requests"),
    ("p50 ms", "p50_ms"),
    ("p95 ms", "p95_ms"),
    ("p99 ms", "p99_ms"),
]
SERVER = [
    ("Errors", "errors"),
    ("CPU %", "cpu_percent"),
    ("Memory MiB", "memory_mib"),
    ("Ping p95 ms", "ping_p95_ms"),
    ("Load CPU %", "load_cpu_percent"),
]
FILES = [("Lost", "lost"), ("Twice", "twice"), ("Wrong checksums", "wrong_checksums")]
TELEGRAM = ("Telegram waits", "telegram_waits")
#: What went wrong in any of the repeated runs, never an average.
BROKEN = ("Broken", "broken_downloads")
ADDED = {
    *("errors", "lost", "twice", "wrong_checksums", "broken_downloads"),
    *("telegram_waits", "jobs"),
}
TABLES: dict[str, list[tuple[str, str]]] = {
    "People browsing": [
        *TIMINGS,
        ("Requests/s", "per_second"),
        ("Downloads Mbps", "mbps"),
        *SERVER,
    ],
    "Drive pages": [*TIMINGS, ("Errors", "errors")],
    "Changes": [*TIMINGS, ("Errors", "errors")],
    "Small uploads": [
        ("Accepted s", "accepted_seconds"),
        ("Saved s", "saved_seconds"),
        ("Files/min", "files_per_minute"),
        *FILES,
        *SERVER,
    ],
    "Large upload": [
        ("To the server Mbps", "to_server_mbps"),
        ("Then to Telegram s", "wait_for_telegram_seconds"),
        ("Whole way Mbps", "mbps"),
        *SERVER[1:],
        TELEGRAM,
    ],
    "Large download": [
        ("First byte ms", "first_byte_ms"),
        ("Mbps", "mbps"),
        ("Checksum", "checksum"),
        BROKEN,
        *SERVER[1:],
        TELEGRAM,
    ],
    "Several files, upload": [
        ("On the server s", "accepted_seconds"),
        ("In Telegram s", "saved_seconds"),
        ("Whole way Mbps", "mbps"),
        *SERVER[1:],
        TELEGRAM,
    ],
    "Several files, download": [
        ("Seconds", "seconds"),
        ("Total Mbps", "mbps"),
        ("Checksum", "checksum"),
        BROKEN,
        *SERVER[1:],
        TELEGRAM,
    ],
    "Long upload": [
        ("First 20 s Mbps", "burst_mbps"),
        ("Last third Mbps", "sustained_mbps"),
        *SERVER[1:],
        TELEGRAM,
    ],
    "Long download": [
        ("First 20 s Mbps", "burst_mbps"),
        ("Last third Mbps", "sustained_mbps"),
        BROKEN,
        *SERVER[1:],
        TELEGRAM,
    ],
    "Speed after a pause": [("First 20 s Mbps", "burst_mbps")],
    "Seeking, first byte": [*TIMINGS, ("Errors", "errors")],
    "Viewers": [
        *TIMINGS,
        ("Stalls", "stalls"),
        ("Stalled s", "stalled_seconds"),
        ("Total Mbps", "mbps"),
        *SERVER,
    ],
    "Restart during uploads": [
        ("Ready again s", "ready_seconds"),
        *FILES,
        BROKEN,
        ("Errors", "errors"),
    ],
}


def build(
    about: Result,
    environment: Result,
    results: list[Result],
    options: Result,
    unfinished: dict[str, str],
) -> Result:
    return {
        "format": FORMAT,
        **about,
        "environment": environment,
        "options": options,
        "results": results,
        # Scenarios that ended with an error, so that a table is never quietly short.
        "unfinished": unfinished,
    }


def load(paths: Iterable[Path]) -> list[Result]:
    runs = []
    for path in sorted(paths):
        run = json.loads(path.read_text(encoding="utf-8"))
        if run.get("format") != FORMAT:
            raise SystemExit(f"{path.name} is not a result of this suite.")
        runs.append(run)
    return runs


def _average(values: Iterable[float]) -> float:
    known = list(values)
    if len(set(known)) == 1:
        return known[0]
    whole = all(isinstance(value, int) for value in known)
    return round(mean(known)) if whole else round(mean(known), 1)


def _together(values: list[Any], key: str) -> Any:
    """One value for repeated runs: the average, but every problem counts."""
    known = [value for value in values if value is not None]
    if not known:
        return None
    if isinstance(known[0], dict):
        return dict(sum((Counter(value) for value in known), Counter()))
    if isinstance(known[0], list):
        return [_average(step) for step in zip(*known, strict=False)]
    if isinstance(known[0], str):
        return next((value for value in known if value != "equal"), known[0])
    return sum(known) if key in ADDED else _average(known)


def averages(runs: list[Result]) -> list[Result]:
    """Runs with the same label become one, with the average of each number."""
    groups: dict[str, list[Result]] = {}
    for run in runs:
        groups.setdefault(run["label"], []).append(run)
    found = []
    for same in groups.values():
        rows: dict[tuple[str, str], list[Result]] = {}
        for run in same:
            for result in run["results"]:
                rows.setdefault((result["scenario"], result["load"]), []).append(result)
        results = [
            {
                key: _together([row.get(key) for row in repeated], key)
                for key in repeated[0]
            }
            | {"runs": len(repeated)}
            for repeated in rows.values()
        ]
        surroundings = [run["environment"] for run in same]
        found.append(
            same[0]
            | {
                "runs": max((row["runs"] for row in results), default=0),
                "revision": ", ".join(sorted({run["revision"] for run in same})),
                "date": max(run["date"] for run in same),
                "environment": {
                    key: _together([row.get(key) for row in surroundings], key)
                    for key in surroundings[0]
                },
                "results": results,
                "unfinished": {
                    name: reason
                    for run in same
                    for name, reason in run.get("unfinished", {}).items()
                },
            }
        )
    return found


def _cell(value: Any) -> str:
    if value is None or value == "":
        return EMPTY
    if isinstance(value, dict):
        return ", ".join(f"{count} x {name}" for name, count in value.items()) or "0"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value).replace("|", "/").replace("\n", " ")


def _row(cells: Iterable[Any]) -> str:
    return "| " + " | ".join(_cell(cell) for cell in cells) + " |"


def table(headings: list[str], rows: Iterable[Iterable[Any]]) -> list[str]:
    return [_row(headings), _row("---" for _ in headings), *map(_row, rows)]


def tables(runs: list[Result]) -> str:
    """One table about the runs, then one for each scenario that was measured."""
    if not runs:
        return "**No official run is published yet.**"
    runs = averages(runs)
    lines = table(
        [
            "Run",
            "Repeated",
            "Date",
            "Revision",
            "Hardware",
            "Cores",
            "Memory MiB",
            "Used at the start MiB",
            "Accounts",
            "Uploads at once",
            "Files in the drive",
            "Load from",
        ],
        (
            [
                run["label"],
                run["runs"],
                run["date"],
                run["revision"],
                run["hardware"],
                *(
                    run["environment"].get(key)
                    for key in (
                        "cpu_cores",
                        "memory_mib",
                        "used_mib",
                        "accounts",
                        "uploads_at_once",
                        "files",
                    )
                ),
                run["load_from"],
            ]
            for run in runs
        ),
    )
    for scenario, columns in TABLES.items():
        rows = [
            [
                run["label"],
                result["load"],
                result["runs"],
                *(result.get(key) for _, key in columns),
            ]
            for run in runs
            for result in run["results"]
            if result["scenario"] == scenario
        ]
        if rows:
            headings = ["Run", "Load", "Runs", *(heading for heading, _ in columns)]
            lines += ["", f"### {scenario}", "", *table(headings, rows)]
    for run in runs:
        for name, reason in run.get("unfinished", {}).items():
            lines += ["", f"{run['label']}: “{name}” did not finish ({reason})."]
    return "\n".join(lines)


def write_page(page: Path, runs: list[Result]) -> None:
    """Replace the part between the two markers; the rest of the page stays."""
    text = page.read_text(encoding="utf-8")
    pattern = re.compile(re.escape(START) + ".*?" + re.escape(END), re.DOTALL)
    if len(pattern.findall(text)) != 1:
        raise SystemExit(f"{page} needs the markers {START} and {END} once.")
    block = f"{START}\n\n{tables(runs)}\n\n{END}"
    page.write_text(pattern.sub(lambda _: block, text), encoding="utf-8")

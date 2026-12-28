"""Results as JSON files, and the tables that docs/benchmarks/README.md shows."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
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
]
FILES = [("Lost", "lost"), ("Twice", "twice"), ("Wrong checksums", "wrong_checksums")]
TABLES: dict[str, list[tuple[str, str]]] = {
    "People browsing": [*TIMINGS, ("Requests/s", "per_second"), *SERVER],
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
    ],
    "Large download": [
        ("First byte ms", "first_byte_ms"),
        ("Mbps", "mbps"),
        ("Checksum", "checksum"),
        *SERVER[1:],
    ],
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


def _table(headings: list[str], rows: Iterable[Iterable[Any]]) -> list[str]:
    return [_row(headings), _row("---" for _ in headings), *map(_row, rows)]


def tables(runs: list[Result]) -> str:
    """One table about the runs, then one for each scenario that was measured."""
    if not runs:
        return "**No official run is published yet.**"
    lines = _table(
        [
            "Run",
            "Date",
            "Revision",
            "Hardware",
            "Cores",
            "Memory MiB",
            "Accounts",
            "Files in the drive",
            "Load from",
        ],
        (
            [
                run["label"],
                run["date"],
                run["revision"],
                run["hardware"],
                *(
                    run["environment"].get(key)
                    for key in ("cpu_cores", "memory_mib", "accounts", "files")
                ),
                run["load_from"],
            ]
            for run in runs
        ),
    )
    for scenario, columns in TABLES.items():
        rows = [
            [run["label"], result["load"], *(result.get(key) for _, key in columns)]
            for run in runs
            for result in run["results"]
            if result["scenario"] == scenario
        ]
        if rows:
            headings = ["Run", "Load", *(heading for heading, _ in columns)]
            lines += ["", f"### {scenario}", "", *_table(headings, rows)]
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

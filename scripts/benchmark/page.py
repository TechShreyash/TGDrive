"""The charts and number tables of docs/speed.md, made from the result files."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from fnmatch import fnmatchcase
from html import escape
from pathlib import Path

from scripts.benchmark.charts import THEMES, Panel, described, draw, shown
from scripts.benchmark.report import Result, averages
from scripts.benchmark.report import table as markdown_table

FULL = "4 CPU, 8 GB"
SMALLEST = "1 CPU, 512 MB"
TWO_CORES = "2 CPU, 4 GB"
#: Row name on the page, then the label of the runs.
SERVERS = [
    (name, name)
    for name in (
        SMALLEST,
        "1 CPU, 1 GB",
        TWO_CORES,
        FULL,
        "8 CPU, 12 GB",
        "12 CPU, 16 GB",
    )
]
BOTS = [
    *(
        (f"{n} bot{'s' if n > 1 else ''}", f"{FULL}, {n} bot{'s' if n > 1 else ''}")
        for n in (1, 2, 4, 8)
    ),
    ("11 bots", FULL),
]
DISTANCES = [
    ("Same server", f"{FULL}, MongoDB on the same server"),
    *((f"{ms} ms away", f"{FULL}, MongoDB {ms} ms away") for ms in (10, 40, 100)),
]
DRIVES = [(f"{n:,} items", f"{FULL}, {n:,} items") for n in (1_000, 100_000, 1_000_000)]
TRANSFERS = [
    ("4 (automatic)", FULL),
    *((str(n), f"{FULL}, Concurrent transfers {n}") for n in (8, 16)),
]


Rows = list[tuple[str, str]]


@dataclass(frozen=True)
class Block:
    """One part of the page: a chart, if it has panels, and a table."""

    panels: list[Panel]
    headings: list[str]
    rows: list[list[str | float]]


@dataclass(frozen=True)
class Metric:
    """Where a number is in a result file; ``load`` is a pattern like *.txt."""

    scenario: str
    load: str
    key: str


LARGE = "1024 MiB"
SEVERAL = "8 files of 128 MiB"
UPLOAD_SECONDS = Metric("Large upload", LARGE, "wait_for_telegram_seconds")
DOWNLOAD = Metric("Large download", f"{LARGE}, cold", "mbps")
CACHED_DOWNLOAD = Metric("Large download", f"{LARGE}, warm", "mbps")
SEVERAL_UP = Metric("Several files, upload", SEVERAL, "mbps")
SEVERAL_DOWN = Metric("Several files, download", f"{SEVERAL}, cold", "mbps")
SMALL = Metric("Small uploads", "100 files *", "files_per_minute")
SEEK = Metric("Seeking, first byte", "cold cache", "p50_ms")
CACHED_SEEK = Metric("Seeking, first byte", "warm cache", "p50_ms")
LISTING = Metric("Drive pages", "a folder with * items, first time", "p95_ms")
OPENED = Metric("Drive pages", "a folder with * items, opened before", "p95_ms")
SEARCH = Metric("Drive pages", "search for a common word", "p95_ms")
RARE = Metric("Drive pages", "search for a rare word", "p95_ms")
RENAME = Metric("Changes", "rename a folder", "p95_ms")
TRASH = Metric("Changes", "trash a folder", "p95_ms")


BUSY = Metric("People browsing", "25 people during 4 downloads", "p95_ms")


#: More people than one TGDrive can answer without a queue.
PAGES = Metric("People browsing", "600 people", "per_second")


def people(count: int) -> Metric:
    return Metric("People browsing", f"{count} people", "p95_ms")


class Numbers:
    """The averages of all runs by label."""

    def __init__(self, runs: list[Result]) -> None:
        self._raw = runs
        self._runs = {run["label"]: run for run in averages(runs)}

    def row(self, label: str, metric: Metric) -> Result:
        if label not in self._runs:
            raise SystemExit(f"No result file has the label “{label}”.")
        for result in self._runs[label]["results"]:
            if result["scenario"] == metric.scenario and fnmatchcase(
                result["load"], metric.load
            ):
                return result
        raise SystemExit(f"“{label}” has no “{metric.scenario}: {metric.load}”.")

    def get(self, label: str, metric: Metric) -> float:
        return float(self.row(label, metric)[metric.key])

    def upload(self, label: str) -> float:
        """Speed from the server to Telegram, after the server had the whole file."""
        return 1024 * 1024 * 1024 * 8 / 1e6 / self.get(label, UPLOAD_SECONDS)

    def at_the_start(self, label: str, key: str = "used_mib") -> float:
        return float(self._runs[label]["environment"][key])

    def viewers(self, label: str, cache: str) -> int:
        """The largest group with at most one stop for each 100 people, in every run.

        A smaller group may have one stop too.
        """
        fits: dict[int, bool] = {}
        for run in self._raw:
            for result in run["results"] if run["label"] == label else ():
                if result["scenario"] == "Viewers" and result["load"].endswith(
                    f", {cache}"
                ):
                    count = int(result["load"].split()[0])
                    problems = result["stalls"] + sum(result["errors"].values())
                    fits[count] = fits.get(count, True) and (
                        problems * 100 <= max(count, 100)
                    )
        best = 0
        for count in sorted(fits):
            if not fits[count]:
                break
            best = count
        return best


def _headline(numbers: Numbers) -> Block:
    rows: list[list[str | float]] = [
        [
            "100 people click around in a small drive. 95 % of the answers come within",
            f"{shown(numbers.get(FULL, people(100)))} ms",
        ],
        [
            "People who watch the same popular video at 6 Mbps, almost without a stop",
            shown(numbers.viewers(FULL, "cached")),
        ],
        [
            "From Telegram, one file of 1 GiB",
            f"{shown(numbers.get(FULL, DOWNLOAD))} Mbps",
        ],
        [
            "From the server to Telegram, one file of 1 GiB",
            f"{shown(numbers.upload(FULL))} Mbps",
        ],
        [
            "Jump to a part of a video that is still in Telegram",
            f"{shown(numbers.get(FULL, SEEK))} ms",
        ],
        [
            "Open a folder with 200,000 of the 1,000,000 items in a drive",
            f"{shown(numbers.get(DRIVES[-1][1], LISTING))} ms",
        ],
    ]
    return Block([], ["What", "Measured"], rows)


def _gain(before: float, after: float, unit: str, *, less: bool = False) -> str:
    """How much a change helped. Text that calls a loss a gain is an error."""
    if (after >= before) if less else (after <= before):
        raise SystemExit(f"No gain from {before} to {after}{unit}: change the page.")
    times = max(before, after) / min(before, after)
    return f"{shown(before)} → {shown(after)}{unit} ({shown(times)} times)"


def _gains(numbers: Numbers) -> Block:
    one, four, eight = (BOTS[number][1] for number in (0, 2, 3))
    near, far = DISTANCES[0][1], DISTANCES[2][1]
    slow = f"{FULL}, line of 100 Mbps"
    rows: list[list[str | float]] = [
        [
            "One large file to go up faster",
            "[Four bots](#more-bots) instead of one",
            _gain(numbers.upload(one), numbers.upload(four), " Mbps"),
        ],
        [
            "Files to come down faster the first time",
            "[Four bots](#more-bots) instead of one",
            _gain(numbers.get(one, DOWNLOAD), numbers.get(four, DOWNLOAD), " Mbps"),
        ],
        [
            "Many small files to go up faster",
            "[Eight bots](#more-bots) instead of one",
            _gain(
                numbers.get(one, SMALL), numbers.get(eight, SMALL), " files a minute"
            ),
        ],
        [
            "Clicks that react faster",
            "[MongoDB on the same server](#a-close-database) instead of 40 ms away",
            _gain(
                numbers.get(far, LISTING), numbers.get(near, LISTING), " ms", less=True
            ),
        ],
        [
            "A video that jumps at once",
            "[Preload it](#the-cache) into the cache",
            _gain(
                numbers.get(FULL, SEEK),
                numbers.get(FULL, CACHED_SEEK),
                " ms",
                less=True,
            ),
        ],
        [
            "More viewers of one popular video",
            "[Two CPU cores](#a-better-server) instead of one",
            _gain(
                numbers.viewers(SMALLEST, "cached"),
                numbers.viewers(TWO_CORES, "cached"),
                " viewers",
            ),
        ],
        [
            "More viewers of videos that nobody opened before",
            "[Four bots](#more-bots) instead of one",
            _gain(
                numbers.viewers(one, "not cached"),
                numbers.viewers(four, "not cached"),
                " viewers",
            ),
        ],
        [
            "Quick clicks while others download",
            "[Limit the transfers](#the-servers-connection) to 80 % of the line",
            _gain(
                numbers.get(slow, BUSY),
                numbers.get(f"{slow}, limit of 80 Mbps", BUSY),
                " ms",
                less=True,
            ),
        ],
    ]
    return Block([], ["I want…", "Do this", "Measured"], rows)


def _connection(numbers: Numbers) -> Block:
    lines = [(f"{n} Mbps", f"{FULL}, line of {n} Mbps") for n in (100, 500)]
    viewers = [(name, [numbers.viewers(run, "cached")]) for name, run in lines]
    viewers.append(("No limit", [numbers.viewers(FULL, "cached")]))
    slow = lines[0][1]
    busy = [
        ("No downloads", [numbers.get(slow, people(25))]),
        ("Downloads", [numbers.get(slow, BUSY)]),
        ("Limited to 80 %", [numbers.get(f"{slow}, limit of 80 Mbps", BUSY)]),
    ]
    panels = [
        Panel(
            "Viewers of one cached video",
            "6 Mbps each, at most 1 stop for 100 people, more is better",
            viewers,
        ),
        Panel(
            "25 people browse, line of 100 Mbps",
            "ms until 95 % of the answers are there, less is better",
            busy,
        ),
    ]
    rows = [
        [
            name,
            numbers.viewers(run, "cached"),
            numbers.get(run, people(25)),
            numbers.get(run, BUSY),
            numbers.get(f"{run}, limit of {limit} Mbps", BUSY),
        ]
        for (name, run), limit in zip(lines, (80, 400), strict=True)
    ]
    headings = [
        "Line of the server",
        "Viewers, cached video",
        "25 people browse ms",
        "The same during 4 downloads ms",
        "With a limit of 80 % ms",
    ]
    return Block(panels, headings, rows)


def _many(numbers: Numbers, rows: Rows, *metrics: Metric) -> list[tuple[str, list]]:
    """Rows of a panel: one bar for each metric."""
    return [(name, [numbers.get(run, m) for m in metrics]) for name, run in rows]


def _server(numbers: Numbers) -> Block:
    viewers = [(name, [numbers.viewers(run, "cached")]) for name, run in SERVERS]
    panels = [
        Panel(
            "Viewers of one popular video",
            "6 Mbps each, at most 1 stop for 100 people, more is better",
            viewers,
        ),
        Panel(
            "Downloading a cached file of 1 GiB",
            "Mbps, more is better",
            _many(numbers, SERVERS, CACHED_DOWNLOAD),
        ),
        Panel(
            "Pages for 600 people who browse at once",
            "pages each second, more is better",
            _many(numbers, SERVERS, PAGES),
        ),
    ]
    rows = [
        [
            name,
            numbers.viewers(run, "cached"),
            numbers.get(run, CACHED_DOWNLOAD),
            numbers.get(run, DOWNLOAD),
            numbers.upload(run),
            numbers.get(run, people(100)),
            numbers.get(run, PAGES),
        ]
        for name, run in SERVERS
    ]
    headings = [
        "TGDrive may use",
        "Viewers, cached video",
        "Cached download Mbps",
        "Download from Telegram Mbps",
        "Upload to Telegram Mbps",
        "100 people browse ms",
        "Most pages each second",
    ]
    return Block(panels, headings, rows)


def _bots(numbers: Numbers) -> Block:
    way = ("Upload to Telegram", "Download from Telegram")
    one = [
        (name, [numbers.upload(run), numbers.get(run, DOWNLOAD)]) for name, run in BOTS
    ]
    panels = [
        Panel("One file of 1 GiB", "Mbps, more is better", one, way),
        Panel(
            "8 files of 128 MiB at once",
            "Mbps for all together, more is better",
            _many(numbers, BOTS, SEVERAL_UP, SEVERAL_DOWN),
            way,
        ),
    ]
    rows = [
        [
            name,
            *one[number][1],
            numbers.get(run, SEVERAL_UP),
            numbers.get(run, SEVERAL_DOWN),
            numbers.viewers(run, "not cached"),
            numbers.get(run, SEEK),
            numbers.get(run, SMALL),
        ]
        for number, (name, run) in enumerate(BOTS)
    ]
    headings = [
        "Bots",
        "1 GiB up Mbps",
        "1 GiB down Mbps",
        "8 files up Mbps",
        "8 files down Mbps",
        "Viewers, nothing cached",
        "Jump in a video ms",
        "Small files each minute",
    ]
    return Block(panels, headings, rows)


def _database(numbers: Numbers) -> Block:
    steps = "ms, 95 % are at least this fast, less is better"
    panels = [
        Panel(
            "Open a folder",
            steps,
            _many(numbers, DISTANCES, LISTING, OPENED),
            ("First time", "Opened before"),
        ),
        Panel("Rename a folder", steps, _many(numbers, DISTANCES, RENAME)),
    ]
    metrics = (LISTING, OPENED, SEARCH, RENAME, TRASH, people(100))
    rows = [
        [name, *(numbers.get(run, metric) for metric in metrics)]
        for name, run in DISTANCES
    ]
    headings = [
        "MongoDB",
        "Open a folder, first time ms",
        "Open it again ms",
        "Search ms",
        "Rename ms",
        "To the Trash ms",
        "100 people browse ms",
    ]
    return Block(panels, headings, rows)


def _cache(numbers: Numbers) -> Block:
    kinds = (
        ("From Telegram", DOWNLOAD, SEEK),
        ("From the cache", CACHED_DOWNLOAD, CACHED_SEEK),
    )
    panels = [
        Panel(
            "Download a file of 1 GiB",
            "Mbps, more is better",
            [(name, [numbers.get(FULL, speed)]) for name, speed, _ in kinds],
        ),
        Panel(
            "Jump to another place in a video",
            "ms until the first byte, half are at least this fast",
            [(name, [numbers.get(FULL, seek)]) for name, _, seek in kinds],
        ),
    ]
    rows = [
        [
            name,
            numbers.get(FULL, speed),
            numbers.get(FULL, seek),
            numbers.viewers(FULL, cache),
        ]
        for (name, speed, seek), cache in zip(
            kinds, ("not cached", "cached"), strict=True
        )
    ]
    return Block(
        panels,
        ["The file comes", "Download Mbps", "Jump ms", "Viewers at 6 Mbps"],
        rows,
    )


def _drive(numbers: Numbers) -> Block:
    steps = "ms, 95 % are at least this fast, less is better"
    panels = [
        Panel(
            "Open the largest folder, first time",
            steps,
            _many(numbers, DRIVES, LISTING),
        ),
        Panel("Search for a common word", steps, _many(numbers, DRIVES, SEARCH)),
        Panel("100 people browse at once", steps, _many(numbers, DRIVES, people(100))),
    ]
    metrics = (LISTING, OPENED, SEARCH, RARE, RENAME, people(100))
    rows = [
        [
            name,
            *(numbers.get(run, metric) for metric in metrics),
            numbers.at_the_start(run),
        ]
        for name, run in DRIVES
    ]
    headings = [
        "Drive",
        "Open the largest folder, first time ms",
        "Open it again ms",
        "Search, common word ms",
        "Search, no match ms",
        "Rename ms",
        "100 people browse ms",
        "Memory of TGDrive MiB",
    ]
    return Block(panels, headings, rows)


def _transfers(numbers: Numbers) -> Block:
    panels = [
        Panel(
            "8 files of 128 MiB at once, 11 bots",
            "Mbps to Telegram for all together, more is better",
            _many(numbers, TRANSFERS, SEVERAL_UP),
        )
    ]
    rows = [
        [name, numbers.get(run, SEVERAL_UP), numbers.get(run, SMALL)]
        for name, run in TRANSFERS
    ]
    headings = ["Concurrent transfers", "8 files up Mbps", "Small files each minute"]
    return Block(panels, headings, rows)


BLOCKS: dict[str, Callable[[Numbers], Block]] = {
    "headline": _headline,
    "gains": _gains,
    "server": _server,
    "bots": _bots,
    "transfers": _transfers,
    "database": _database,
    "cache": _cache,
    "connection": _connection,
    "drive": _drive,
}


def _markdown(name: str, block: Block, folder: str) -> str:
    cells = [
        [cell if isinstance(cell, str) else shown(cell) for cell in row]
        for row in block.rows
    ]
    lines = markdown_table(block.headings, cells)
    if block.panels:
        text = described(block.panels).replace('"', "'")
        lines = [
            "<picture>",
            '  <source media="(prefers-color-scheme: dark)" '
            f'srcset="{folder}/{name}-dark.svg">',
            f'  <img src="{folder}/{name}-light.svg" width="600" alt="{escape(text)}">',
            "</picture>",
            "",
            *lines,
        ]
    return "\n".join(lines)


def write(page: Path, charts: Path, runs: list[Result]) -> None:
    """Draw every chart and fill the part of the page between each pair of markers."""
    numbers = Numbers(runs)
    text = page.read_text(encoding="utf-8")
    charts.mkdir(parents=True, exist_ok=True)
    folder = charts.relative_to(page.parent).as_posix()
    for name, make in BLOCKS.items():
        block = make(numbers)
        for theme, colors in THEMES.items() if block.panels else ():
            path = charts / f"{name}-{theme}.svg"
            path.write_text(draw(block.panels, colors), encoding="utf-8")
        start, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
        pattern = re.compile(re.escape(start) + ".*?" + re.escape(end), re.DOTALL)
        if len(pattern.findall(text)) != 1:
            raise SystemExit(f"{page} needs the markers {start} and {end} once.")
        filled = f"{start}\n\n{_markdown(name, block, folder)}\n\n{end}"
        text = pattern.sub(lambda _, filled=filled: filled, text)
    page.write_text(text, encoding="utf-8")

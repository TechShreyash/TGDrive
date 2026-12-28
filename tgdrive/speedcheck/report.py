"""What a speed check measured, and what that means in plain words.

Only the standard library is used here, so the command stays quick to start.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from tgdrive.speedcheck.answers import answers

type Verdict = Literal["good", "slow", "problem", "skipped"]
type Report = dict[str, Any]

FORMAT = "tgdrive-speed-check/1"
DOCS = "https://github.com/TechShreyash/TGDrive/blob/main/docs/"
VERDICT_WORDS: dict[str, str] = {
    "good": "Good",
    "slow": "Slow",
    "problem": "Problem",
    "skipped": "Not measured",
}
# How far a part that did not work at all is from a good value.
FAILED_SEVERITY = 1000.0


@dataclass(frozen=True, slots=True)
class Rule:
    """The limits of one part. Between ``good`` and ``poor`` it counts as slow."""

    label: str
    unit: str
    good: float
    poor: float
    advice: str
    link: str

    @property
    def more_is_better(self) -> bool:
        return self.good > self.poor

    def severity(self, value: float) -> float:
        """How many times worse than the good limit; below 1 is good."""
        if not self.more_is_better:
            return min(FAILED_SEVERITY, value / self.good)
        return min(FAILED_SEVERITY, self.good / value) if value > 0 else FAILED_SEVERITY

    def verdict(self, value: float) -> Verdict:
        if self.more_is_better:
            return (
                "good"
                if value >= self.good
                else "slow"
                if value >= self.poor
                else "problem"
            )
        return (
            "good"
            if value <= self.good
            else "slow"
            if value <= self.poor
            else "problem"
        )

    def target(self) -> str:
        words = "or more" if self.more_is_better else "or less"
        return f"{format_value(self.good, self.unit)} {words}"


_DATABASE = "performance-tuning.md#database-distance"
_DISK = "performance-tuning.md#slow-disk"
_SERVER = "performance-tuning.md#what-a-server-upgrade-changes"
_TELEGRAM = "performance-tuning.md#bots-and-request-concurrency"
_BROWSER = "performance-tuning.md#slow-connection-to-the-server"
_PAGES = "performance-tuning.md#slow-pages"

RULES: dict[str, Rule] = {
    "database_answer": Rule(
        "MongoDB answer",
        "ms",
        5,
        15,
        "Run MongoDB on the same server or in the same region.",
        _DATABASE,
    ),
    "database_change": Rule(
        "Saving a change in MongoDB",
        "ms",
        25,
        100,
        "Check the disk and the load of the MongoDB server.",
        _DATABASE,
    ),
    "processor": Rule(
        "Encryption and checksums, one CPU core",
        "MiB/s",
        150,
        50,
        "A faster CPU helps uploads and downloads.",
        _SERVER,
    ),
    "memory": Rule(
        "Free memory for TGDrive",
        "MiB",
        128,
        48,
        "Stop other programs, or give TGDrive more memory.",
        _SERVER,
    ),
    "disk_write": Rule(
        "Writing to the temporary disk",
        "MiB/s",
        80,
        20,
        "Put CACHE_DIR on a faster disk, or stop other work on this disk.",
        _DISK,
    ),
    "disk_read": Rule(
        "Reading from the temporary disk",
        "MiB/s",
        80,
        20,
        "Put CACHE_DIR on a faster disk, or stop other work on this disk.",
        _DISK,
    ),
    "disk_sync": Rule(
        "Confirming a write on the disk",
        "ms",
        10,
        50,
        "Use an SSD. Network disks and busy hard disks confirm writes slowly.",
        _DISK,
    ),
    "cache_read": Rule(
        "Delivery from the cache",
        "MiB/s",
        100,
        25,
        "Put DATA_DIR on a faster disk, or give TGDrive more memory for its cache.",
        _DISK,
    ),
    "page_folder": Rule(
        "Opening a folder",
        "ms",
        100,
        500,
        "Compare it with the MongoDB answer: several answers make one page.",
        _PAGES,
    ),
    "page_search": Rule(
        "Searching",
        "ms",
        300,
        1500,
        "Search needs memory in MongoDB. Give MongoDB more memory for a large drive.",
        _PAGES,
    ),
    "page_status": Rule(
        "Reading the drive status",
        "ms",
        100,
        500,
        "Compare it with the MongoDB answer: several answers make one page.",
        _PAGES,
    ),
    "reaction": Rule(
        "Reaction time of the server",
        "ms",
        20,
        100,
        "The CPU is busy. Run less at the same time, or use a server with more CPU.",
        _SERVER,
    ),
    "telegram_upload": Rule(
        "Server to Telegram",
        "Mbps",
        40,
        10,
        "Compare one account with all accounts, then check the server's connection.",
        _TELEGRAM,
    ),
    "telegram_download": Rule(
        "Telegram to server",
        "Mbps",
        40,
        10,
        "Compare one account with all accounts, then check the server's connection.",
        _TELEGRAM,
    ),
    "telegram_first_block": Rule(
        "Start of a file from Telegram",
        "ms",
        1000,
        3000,
        "The server is far away from Telegram, or its connection is busy.",
        _TELEGRAM,
    ),
    "browser_answer": Rule(
        "Your browser to the server and back",
        "ms",
        100,
        300,
        "The server is far away or the connection is busy.",
        _BROWSER,
    ),
    "browser_download": Rule(
        "Server to your browser",
        "Mbps",
        25,
        8,
        "Check your own connection, the reverse proxy and the server's upload speed.",
        _BROWSER,
    ),
    "browser_upload": Rule(
        "Your browser to the server",
        "Mbps",
        10,
        3,
        "Check your own connection, the reverse proxy and the server's download speed.",
        _BROWSER,
    ),
}


def rounded(value: float) -> float:
    """Three significant digits are enough to compare two checks."""
    if value == 0 or not math.isfinite(value):
        return 0.0
    return round(value, max(0, 2 - math.floor(math.log10(abs(value)))))


def format_value(value: float, unit: str) -> str:
    if 0 < value < 0.1:
        return f"less than 0.1 {unit}"
    return f"{rounded(value):,g} {unit}" if value < 1e6 else f"{value:,.0f} {unit}"


def measured(
    part: str,
    value: float,
    detail: str = "",
    *,
    advice: str | None = None,
    verdict: Verdict | None = None,
    speeds: list[Report] | None = None,
    accounts: list[Report] | None = None,
    **readings: Any,
) -> Report:
    """One finished part.

    ``speeds`` compares one account with several, ``accounts`` has the speed of each.
    ``readings`` are further numbers for the exported file.
    """
    rule = RULES[part]
    found = verdict or rule.verdict(value)
    return {
        "id": part,
        "label": rule.label,
        "value": rounded(value),
        "unit": rule.unit,
        "result": format_value(value, rule.unit),
        "verdict": found,
        "target": rule.target(),
        "detail": detail,
        "advice": "" if found == "good" else advice or rule.advice,
        "link": DOCS + rule.link,
        "readings": readings,
        **({"speeds": speeds} if speeds else {}),
        **({"accounts": accounts} if accounts else {}),
    }


def unmeasured(part: str, detail: str, *, problem: bool = False) -> Report:
    """A part without a value: it failed (a problem), or there was a reason to skip."""
    rule = RULES[part]
    return {
        "id": part,
        "label": rule.label,
        "value": None,
        "unit": rule.unit,
        "result": "No result" if problem else "Not measured",
        "verdict": "problem" if problem else "skipped",
        "target": rule.target(),
        "detail": detail,
        "advice": rule.advice if problem else "",
        "link": DOCS + rule.link,
        "readings": {},
    }


def severity(stage: Mapping[str, Any]) -> float:
    if stage["verdict"] == "skipped":
        return -1.0
    if stage["value"] is None:
        return FAILED_SEVERITY
    found = RULES[stage["id"]].severity(stage["value"])
    # A part can be a problem for another reason than its speed.
    return max(found, 100.0) if stage["verdict"] == "problem" else found


def summarize(stages: Iterable[Mapping[str, Any]]) -> tuple[str | None, str]:
    """The slowest part and one sentence about it."""
    ranked = sorted(stages, key=severity, reverse=True)
    if not ranked or ranked[0]["verdict"] == "skipped":
        return None, "Nothing was measured."
    worst = ranked[0]
    if worst["verdict"] == "good":
        return worst["id"], (
            "Every measured part is fast enough. The first one to become a limit is "
            f"“{worst['label']}” with {worst['result']}."
        )
    if worst["value"] is None:
        return worst["id"], f"“{worst['label']}” did not work: {worst['detail']}"
    return worst["id"], (
        f"The slowest part is “{worst['label']}” with {worst['result']}. "
        f"Good is {worst['target']}. {worst['advice']}"
    )


def build_report(
    stages: Iterable[Report],
    *,
    version: str,
    finished_at: str,
    seconds: float,
    small: bool,
    busy: bool,
    environment: Mapping[str, Any],
    notes: Iterable[str] = (),
) -> Report:
    ordered = sorted(stages, key=severity, reverse=True)
    slowest, summary = summarize(ordered)
    return {
        "format": FORMAT,
        "tgdrive": version,
        "finished_at": finished_at,
        "seconds": round(seconds, 1),
        "small": small,
        "busy": busy,
        "summary": summary,
        "slowest": slowest,
        "answers": answers(ordered),
        "stages": ordered,
        "environment": dict(environment),
        "notes": list(notes),
    }


# What a visitor of a public demo may know about the server. A new reading stays
# hidden until it is added here. Exact versions would help an attacker.
PUBLIC_ENVIRONMENT = frozenset(
    {
        "CPU cores for TGDrive",
        "Memory for TGDrive (MiB)",
        "Processor type",
        "Files",
        "Folders",
        "Bots",
        "Premium accounts",
    }
)
# The same for one part. What changed since the last check is only for the owner, and
# an account is a number with a speed.
PUBLIC_STAGE = frozenset(
    {
        "id",
        "label",
        "value",
        "unit",
        "result",
        "verdict",
        "target",
        "detail",
        "advice",
        "link",
        "speeds",
        "accounts",
    }
)
PUBLIC_ACCOUNT = frozenset({"label", "value", "result"})
BROWSER_PARTS = ("browser_answer", "browser_download", "browser_upload")
NOT_SAVED = "Your own connection is not saved. Check again to measure it."


def _with_stages(report: Mapping[str, Any], stages: Iterable[Report]) -> Report:
    """The report with other parts, and with everything that follows from them."""
    ordered = sorted(stages, key=severity, reverse=True)
    slowest, summary = summarize(ordered)
    return {
        **report,
        "slowest": slowest,
        "summary": summary,
        "answers": answers(ordered),
        "stages": ordered,
    }


def without_browser(report: Mapping[str, Any]) -> Report:
    """What may be saved: nothing about the connection of a person."""
    left = [stage for stage in report["stages"] if stage["id"] not in BROWSER_PARTS]
    found = _with_stages(report, left)
    if len(left) < len(report["stages"]):
        found["notes"] = [*report["notes"], NOT_SAVED]
    return found


def _public(stage: Mapping[str, Any]) -> Report:
    found = {name: value for name, value in stage.items() if name in PUBLIC_STAGE}
    if "accounts" in found:
        found["accounts"] = [
            {name: value for name, value in row.items() if name in PUBLIC_ACCOUNT}
            for row in found["accounts"]
        ]
    return found | {"readings": {}}


def connection_report(
    browser: Iterable[tuple[str, float]], *, version: str, finished_at: str
) -> Report:
    """A visitor's own connection, when there is no result of the server."""
    report = build_report(
        [measured(part, value) for part, value in browser],
        version=version,
        finished_at=finished_at,
        seconds=0,
        small=True,
        busy=False,
        environment={},
        notes=["Only your own connection was measured."],
    )
    return visitor_report(report, browser)


def visitor_report(
    report: Mapping[str, Any], browser: Iterable[tuple[str, float]] = ()
) -> Report:
    """The shared result with this visitor's own connection, for this visitor only.

    The connection of whoever started the check is left out.
    """
    own = dict(browser)
    # The browser comes first, like in a check of the owner.
    stages = [
        measured(part, own[part])
        if part in own
        else unmeasured(part, "It could not be measured now. Start another check.")
        for part in (BROWSER_PARTS if own else ())
    ]
    stages += [stage for stage in report["stages"] if stage["id"] not in BROWSER_PARTS]
    found = _with_stages(report, stages)
    return {
        **found,
        "stages": [_public(stage) for stage in found["stages"]],
        "notes": [note for note in report["notes"] if note != NOT_SAVED],
        "environment": {
            name: value
            for name, value in report["environment"].items()
            if name in PUBLIC_ENVIRONMENT
        },
    }


def _cell(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _result(stage: Mapping[str, Any]) -> str:
    """The value of a part, with the earlier one if it changed clearly."""
    before = stage.get("previous")
    return stage["result"] + (f" (was {before['result']})" if before else "")


def _details(stage: Mapping[str, Any]) -> list[str]:
    """Everything about a part that is not its value, in short sentences."""
    speeds = [
        f"{speed['label']}: {speed['result']}." for speed in stage.get("speeds") or ()
    ]
    return [*speeds, *filter(None, (stage["detail"],))]


def _account(row: Mapping[str, Any]) -> str:
    problem = row.get("problem")
    return f"{row['label']}: {row['result']}" + (f" ({problem})" if problem else "")


def to_markdown(report: Mapping[str, Any]) -> str:
    """A readable report to save, compare or attach to a bug report."""
    lines = [
        "# TGDrive speed check",
        "",
        f"**{report['summary']}**",
        "",
        f"TGDrive {report['tgdrive']}, {report['finished_at']}, "
        f"{report['seconds']:g} seconds.",
        "",
    ]
    if report["answers"]:
        lines += ["## What this means for you", ""]
        lines += [
            f"- **{found['label']}:** {found['result']}. {found['reason']}."
            for found in report["answers"]
        ]
        lines += ["", "## Results", ""]
    lines += [
        "| Part | Result | Verdict | Good is |",
        "| --- | ---: | --- | --- |",
    ]
    lines += [
        f"| {_cell(stage['label'])} | {_cell(_result(stage))} | "
        f"{VERDICT_WORDS[stage['verdict']]} | {_cell(stage['target'])} |"
        for stage in report["stages"]
    ]
    details = [stage for stage in report["stages"] if _details(stage)]
    if details:
        lines += ["", "## Details", ""]
        for stage in details:
            text = f"- **{stage['label']}:** {' '.join(_details(stage))}"
            if stage["advice"]:
                text += f" {stage['advice']} [How to improve it]({stage['link']})"
            lines.append(text)
            lines += [f"  - {_account(row)}" for row in stage.get("accounts") or ()]
    if report["notes"]:
        lines += ["", "## Notes", "", *(f"- {note}" for note in report["notes"])]
    lines += ["", "## Server", "", "| Reading | Value |", "| --- | --- |"]
    lines += [
        f"| {_cell(name)} | {_cell(value)} |"
        for name, value in report["environment"].items()
        if value is not None
    ]
    return "\n".join(lines) + "\n"


def to_text(report: Mapping[str, Any]) -> str:
    """The same result for a terminal."""
    stages = report["stages"]
    label = max((len(stage["label"]) for stage in stages), default=0)
    result = max((len(_result(stage)) for stage in stages), default=0)
    lines = [str(report["summary"]), ""]
    if report["answers"]:
        lines += ["What this means for you:"]
        lines += [
            f"- {found['label']}: {found['result']}. {found['reason']}."
            for found in report["answers"]
        ]
        lines += [""]
    for stage in stages:
        lines.append(
            f"{stage['label']:<{label}}  {_result(stage):>{result}}  "
            f"{VERDICT_WORDS[stage['verdict']]:<12}  good: {stage['target']}"
        )
        lines += [
            f"{'  ' + speed['label']:<{label}}  {speed['result']:>{result}}"
            for speed in stage.get("speeds") or ()
        ]
    weak = [stage for stage in stages if stage["verdict"] in {"slow", "problem"}]
    if weak:
        lines += ["", "What to do:"]
        lines += [
            f"- {stage['label']}: "
            + " ".join(filter(None, (stage["detail"], stage["advice"])))
            + f"\n  {stage['link']}"
            for stage in weak
        ]
    lines += ["", *report["notes"]] if report["notes"] else []
    return "\n".join(lines) + "\n"

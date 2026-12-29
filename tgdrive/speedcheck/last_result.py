"""Keep the last result of the speed check in a small file.

After a restart the page shows it again, and the next check says what changed. The
file can be lost or damaged without any harm, and no backup contains it.
"""

from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from tgdrive.speedcheck.report import (
    FORMAT,
    RULES,
    VERDICT_WORDS,
    Report,
    format_value,
    to_markdown,
    without_browser,
)

LAST_FILE = "speedcheck-last.json"
MAX_BYTES = 256 * 1024
# What the values of Telegram are. In a file without it they are the speed of all
# accounts together, and comparing the two would show a change that never happened.
TELEGRAM_MEANS = "average of single accounts"
# Two checks of the same server easily differ by less than this.
CLEAR_CHANGE = 1.25
# A few more milliseconds are no change that anybody notices, as long as they are
# less than this share of the good value.
UNNOTICED_SHARE = 0.1

type Kind = Literal["full", "small"]


@dataclass(slots=True)
class LastResult:
    report: Report
    measured_at: float
    # The values of the last full and the last small check. They are never compared
    # with each other, and a check that visitors start is always a small one.
    values: dict[str, dict[str, float]] = field(default_factory=dict)

    @property
    def age_seconds(self) -> int:
        return max(0, round(time.time() - self.measured_at))


def _values(saved: object) -> dict[str, dict[str, float]]:
    if not isinstance(saved, dict):
        return {}
    return {
        kind: {
            part: float(value)
            for part, value in found.items()
            if part in RULES and isinstance(value, int | float) and 0 < value < math.inf
        }
        for kind in ("full", "small")
        if isinstance(found := saved.get(kind), dict)
    }


def _checked(report: Any) -> Report:
    """The report, if this version can show all of it."""
    if report["format"] != FORMAT:
        raise ValueError
    for stage in report["stages"]:
        texts = ("label", "result", "target", "detail", "advice", "link")
        if (
            stage["id"] not in RULES
            or stage["verdict"] not in VERDICT_WORDS
            or not all(isinstance(stage[name], str) for name in texts)
        ):
            raise ValueError
    report = without_browser(report)
    to_markdown(report)
    return report


def load(data_dir: Path) -> LastResult | None:
    """The saved result; nothing when it is missing, damaged or from a newer version."""
    try:
        with (data_dir / LAST_FILE).open("rb") as source:
            content = source.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            return None
        saved = json.loads(content)
        measured_at = float(saved["measured_at"])
        if not math.isfinite(measured_at):
            return None
        report = _checked(saved["report"])
        values = _values(saved.get("values"))
        if saved.get("telegram") != TELEGRAM_MEANS:
            for found in values.values():
                found.pop("telegram_upload", None)
                found.pop("telegram_download", None)
        return LastResult(report, measured_at, values)
    except (
        OSError,
        ValueError,
        LookupError,
        TypeError,
        AttributeError,
        ArithmeticError,
        RecursionError,
    ):
        return None


def save(data_dir: Path, report: Report, before: LastResult | None) -> None:
    """Replace the file in one step. The numbers of a browser are not part of it."""
    report = without_browser(report)
    values = dict(before.values) if before else {}
    if not report["busy"]:  # The speed that was left says little about the server.
        kind = "small" if report["small"] else "full"
        # A part that was left out this time keeps its older value.
        values[kind] = values.get(kind, {}) | {
            stage["id"]: stage["value"] for stage in report["stages"] if stage["value"]
        }
    content = json.dumps(
        {
            "report": report,
            "measured_at": time.time(),
            "values": values,
            "telegram": TELEGRAM_MEANS,
        }
    )
    path = data_dir / LAST_FILE
    temporary = path.with_suffix(".tmp")
    temporary.unlink(missing_ok=True)
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as target:
            target.write(content)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    except OSError:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise


def compare(stages: Iterable[Report], before: Mapping[str, float]) -> None:
    """Add the earlier value to every part that changed clearly."""
    for stage in stages:
        old, new = before.get(stage["id"]), stage["value"]
        if not old or not new:
            continue
        rule = RULES[stage["id"]]
        if max(old, new) < CLEAR_CHANGE * min(old, new) or (
            not rule.more_is_better and abs(new - old) < UNNOTICED_SHARE * rule.good
        ):
            continue
        stage["previous"] = {
            "value": old,
            "result": format_value(old, rule.unit),
            "better": (new > old) == rule.more_is_better,
        }

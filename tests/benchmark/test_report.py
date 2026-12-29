"""The page shows exactly what the result files hold."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.benchmark import __main__ as command
from scripts.benchmark import report

ABOUT = {
    "label": "small server",
    "date": "2026-12-27",
    "revision": "v2.3.0",
    "hardware": "2 vCPU | 4 GB",
    "load_from": "the same server",
}
BROWSING = {
    "scenario": "People browsing",
    "load": "25 people",
    "requests": 400,
    "p50_ms": 12.0,
    "p95_ms": 30.5,
    "errors": {"HTTP 503": 2},
}


def save(folder: Path, name: str = "run.json", **changes) -> Path:
    environment = {"cpu_cores": 2.0, "memory_mib": 4096, "accounts": 2, "files": 7}
    result = report.build(ABOUT, environment, [BROWSING], {}, {"viewers": "Refused"})
    path = folder / name
    path.write_text(json.dumps(result | changes))
    return path


def test_the_command_writes_the_tables_between_the_markers(tmp_path):
    page = tmp_path / "README.md"
    page.write_text(f"Before\n{report.START}\nold\n{report.END}\nAfter\n")
    command.main(["report", str(save(tmp_path)), "--page", str(page)])
    text = page.read_text()
    assert text.startswith("Before\n") and text.endswith("\nAfter\n")
    assert "old" not in text
    assert (
        "| small server | 1 | 2026-12-27 | v2.3.0 | 2 vCPU / 4 GB | 2 | 4096 |" in text
    )
    assert "| small server | 25 people | 1 | 400 | 12 | 30.5 | - |" in text
    assert "2 x HTTP 503" in text
    assert "“viewers” did not finish (Refused)" in text
    # Scenarios without a result get no empty table.
    assert "Large upload" not in text
    before = page.read_text()
    command.main(["report", str(tmp_path / "run.json"), "--page", str(page)])
    assert page.read_text() == before


def test_repeated_runs_show_the_average_and_every_error(tmp_path):
    runs = [
        save(
            tmp_path,
            f"run-{number}.json",
            results=[BROWSING | {"p95_ms": p95, "errors": errors}],
        )
        for number, (p95, errors) in enumerate(
            [(90.0, {"HTTP 503": 1}), (10.0, {}), (20.0, {"HTTP 503": 1})]
        )
    ]
    [row] = [
        line
        for line in report.tables(report.load(runs)).splitlines()
        if line.startswith("| small server | 25 people")
    ]
    assert row.startswith("| small server | 25 people | 3 | 400 | 12 | 40 | - |")
    assert "2 x HTTP 503" in row


def test_a_foreign_file_or_page_is_refused(tmp_path):
    with pytest.raises(SystemExit, match="not a result"):
        report.load([save(tmp_path, format="other")])
    page = tmp_path / "README.md"
    page.write_text("no markers")
    with pytest.raises(SystemExit, match="markers"):
        report.write_page(page, [])


def test_the_published_page_matches_its_result_files(tmp_path):
    copy = tmp_path / "README.md"
    copy.write_text(command.PAGE.read_text())
    report.write_page(copy, report.load(command.RESULTS.glob("*.json")))
    assert copy.read_text() == command.PAGE.read_text()

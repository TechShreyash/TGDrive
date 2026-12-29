"""The saved result: what it holds, what counts as a change, and damaged files."""

from __future__ import annotations

import json
import time

import pytest

from tgdrive.speedcheck import last_result
from tgdrive.speedcheck.last_result import LAST_FILE, compare, load, save
from tgdrive.speedcheck.report import NOT_SAVED, build_report, measured


def report_of(*stages, small=False, busy=False):
    return build_report(
        stages,
        version="2.3.0",
        finished_at="2026-12-28 10:00 UTC",
        seconds=60,
        small=small,
        busy=busy,
        environment={"Files": 4},
    )


def test_a_result_comes_back_without_the_numbers_of_a_browser(tmp_path):
    report = report_of(measured("disk_write", 52), measured("browser_download", 0.123))
    save(tmp_path, report, None)
    path = tmp_path / LAST_FILE
    assert path.stat().st_mode & 0o777 == 0o600
    assert [item.name for item in tmp_path.iterdir()] == [LAST_FILE]
    assert "0.123" not in path.read_text() and "browser_" not in path.read_text()
    found = load(tmp_path)
    assert found is not None
    assert [stage["id"] for stage in found.report["stages"]] == ["disk_write"]
    assert found.report["slowest"] == "disk_write"
    assert found.report["notes"] == [NOT_SAVED]
    assert found.values == {"full": {"disk_write": 52}}
    assert found.age_seconds <= 5
    # The result on the page keeps them.
    assert len(report["stages"]) == 2


def test_small_checks_do_not_replace_the_values_of_a_full_one(tmp_path):
    save(tmp_path, report_of(measured("disk_write", 200)), None)
    save(tmp_path, report_of(measured("disk_write", 90), small=True), load(tmp_path))
    found = load(tmp_path)
    assert found is not None
    assert found.report["small"]
    assert found.values == {"full": {"disk_write": 200}, "small": {"disk_write": 90}}


def test_telegram_speeds_of_the_older_short_test_are_not_compared(tmp_path):
    save(
        tmp_path,
        report_of(measured("disk_write", 9), measured("telegram_upload", 9)),
        None,
    )
    path = tmp_path / LAST_FILE
    older = json.loads(path.read_text())
    del older["telegram"]
    path.write_text(json.dumps(older))
    found = load(tmp_path)
    assert found is not None and len(found.report["stages"]) == 2
    assert found.values == {"full": {"disk_write": 9}}


def test_a_part_that_was_left_out_and_a_busy_check_keep_the_older_values(tmp_path):
    both = report_of(measured("disk_write", 200), measured("telegram_upload", 90))
    save(tmp_path, both, None)
    save(tmp_path, report_of(measured("disk_write", 100)), load(tmp_path))
    save(tmp_path, report_of(measured("disk_write", 9), busy=True), load(tmp_path))
    found = load(tmp_path)
    assert found is not None
    assert found.values == {"full": {"disk_write": 100, "telegram_upload": 90}}


@pytest.mark.parametrize(
    ("part", "old", "new", "before", "better"),
    [
        ("disk_write", 39, 52, "39 MiB/s", True),
        ("disk_write", 52, 39, "52 MiB/s", False),
        ("disk_write", 39, 48, None, None),
        ("database_answer", 60, 4, "60 ms", True),
        ("database_answer", 4, 60, "4 ms", False),
        # Half a millisecond more is nothing that anybody notices.
        ("database_answer", 0.4, 0.8, None, None),
        ("page_folder", 3, 12, None, None),
    ],
)
def test_only_a_clear_change_is_named(part, old, new, before, better):
    stage = measured(part, new)
    compare([stage], {part: old})
    if before is None:
        assert "previous" not in stage
    else:
        assert stage["previous"] == {"value": old, "result": before, "better": better}


def test_parts_without_two_values_are_not_compared():
    stages = [measured("processor", 400), measured("disk_write", 0)]
    compare(stages, {"disk_write": 5, "memory": 5})
    assert not any("previous" in stage for stage in stages)


def saved(**changes):
    return {
        "report": report_of(measured("disk_write", 52)),
        "measured_at": time.time(),
        "values": {},
    } | changes


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        "null",
        "[" * 100_000,
        " " * (last_result.MAX_BYTES + 1),
        json.dumps({"report": None, "measured_at": 1}),
        json.dumps(saved(measured_at=float("nan"))),
        json.dumps(saved(report=report_of() | {"format": "tgdrive-speed-check/2"})),
        json.dumps(saved(report=report_of() | {"stages": [{"id": "disk_write"}]})),
        json.dumps(
            saved(
                report=report_of() | {"stages": [measured("memory", 1) | {"id": "x"}]}
            )
        ),
    ],
)
def test_a_damaged_or_newer_file_counts_as_no_result(tmp_path, content):
    assert load(tmp_path) is None
    (tmp_path / LAST_FILE).write_text(content)
    assert load(tmp_path) is None
    # The next check replaces it.
    save(tmp_path, report_of(measured("disk_write", 52)), None)
    assert load(tmp_path) is not None


def test_more_than_this_version_knows_does_no_harm(tmp_path):
    content = saved(
        report=report_of(measured("disk_write", 52) | {"new": [1]}) | {"later": 1},
        values={"full": {"disk_write": 5, "later": 7, "memory": "x"}, "small": 3},
        new={},
    )
    (tmp_path / LAST_FILE).write_text(json.dumps(content))
    found = load(tmp_path)
    assert found is not None and found.values == {"full": {"disk_write": 5}}


def test_a_clock_that_was_set_back_gives_no_negative_age(tmp_path):
    content = json.dumps(saved(measured_at=time.time() + 1000))
    (tmp_path / LAST_FILE).write_text(content)
    found = load(tmp_path)
    assert found is not None and found.age_seconds == 0

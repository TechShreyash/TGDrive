"""Verdicts, the summary sentence, and the exported forms of a result."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tgdrive.speedcheck.report import (
    DOCS,
    RULES,
    build_report,
    format_value,
    measured,
    summarize,
    to_markdown,
    to_text,
    unmeasured,
)

DOCUMENTS = Path(__file__).resolve().parents[2] / "docs"


def report_of(*stages, **values):
    return build_report(
        stages,
        version="2.3.0",
        finished_at="2026-12-27 10:00 UTC",
        seconds=61.23,
        small=False,
        busy=False,
        environment={"CPU cores for TGDrive": 2.0, "MongoDB": None},
        **values,
    )


@pytest.mark.parametrize(
    ("part", "value", "verdict"),
    [
        ("database_answer", 1, "good"),
        ("database_answer", 5, "good"),
        ("database_answer", 15, "slow"),
        ("database_answer", 60, "problem"),
        ("telegram_download", 40, "good"),
        ("telegram_download", 10, "slow"),
        ("telegram_download", 9.9, "problem"),
        ("telegram_download", 0, "problem"),
    ],
)
def test_verdict_uses_the_documented_limits(part, value, verdict):
    assert measured(part, value)["verdict"] == verdict


def test_the_slowest_part_comes_first_with_its_advice():
    report = report_of(
        measured("processor", 400),
        measured("telegram_upload", 20),
        measured("database_answer", 64),
        unmeasured("cache_read", "No space."),
    )
    assert [stage["id"] for stage in report["stages"]] == [
        "database_answer",
        "telegram_upload",
        "processor",
        "cache_read",
    ]
    assert report["slowest"] == "database_answer"
    assert report["summary"] == (
        "The slowest part is “MongoDB answer” with 64 ms. Good is 5 ms or less. "
        "Run MongoDB on the same server or in the same region."
    )


def test_a_part_that_failed_ranks_before_slow_parts():
    slowest, summary = summarize(
        [
            measured("database_answer", 64),
            unmeasured("telegram_upload", "No account is connected.", problem=True),
        ]
    )
    assert slowest == "telegram_upload"
    assert summary == "“Server to Telegram” did not work: No account is connected."


def test_a_fast_server_is_told_its_first_limit():
    slowest, summary = summarize(
        [measured("processor", 151), measured("database_answer", 0.4)]
    )
    assert slowest == "processor"
    assert summary.startswith("Every measured part is fast enough.")
    assert summarize([unmeasured("memory", "")]) == (None, "Nothing was measured.")


def test_markdown_lists_results_advice_and_known_server_facts():
    text = to_markdown(
        report_of(
            measured("disk_sync", 80, "Two | bars", slowest_ms=200),
            measured("processor", 400),
            notes=["A small check ran."],
        )
    )
    assert (
        "| Confirming a write on the disk | 80 ms | Problem | 10 ms or less |" in text
    )
    assert f"[How to improve it]({DOCS}performance-tuning.md#slow-disk)" in text
    assert "- A small check ran." in text
    assert "| CPU cores for TGDrive | 2.0 |" in text
    assert "None" not in text


def test_terminal_text_names_only_weak_parts_under_what_to_do():
    text = to_text(report_of(measured("disk_sync", 80), measured("processor", 400)))
    advice = text.split("What to do:")[1]
    assert "Confirming a write on the disk" in advice
    assert "one CPU core" not in advice


def telegram_stage():
    return measured(
        "telegram_upload",
        312,
        "1 of 12 accounts must wait up to 60 s, because Telegram asked for it.",
        speeds=[
            {
                "label": "One account",
                "accounts": 1,
                "value": 43.8,
                "result": "43.8 Mbps",
            },
            {
                "label": "11 of 12 accounts",
                "accounts": 11,
                "value": 312,
                "result": "312 Mbps",
            },
        ],
        accounts=[
            {"label": "Account 1 (bot)", "result": "41 Mbps", "problem": ""},
            {"label": "Account 2 (bot)", "result": "No result", "problem": "failed"},
        ],
        large_file_accounts=4,
    ) | {"previous": {"value": 200, "result": "200 Mbps", "better": True}}


def test_every_form_shows_both_speeds_the_change_and_the_answers():
    report = report_of(telegram_stage(), measured("browser_upload", 50))
    [answer] = report["answers"]
    markdown, text = to_markdown(report), to_text(report)
    for form in (markdown, text):
        assert "312 Mbps (was 200 Mbps)" in form
        assert f"{answer['result']}. {answer['reason']}." in form
        assert "One account" in form and "43.8 Mbps" in form
        assert "11 of 12 accounts" in form
    assert "One account: 43.8 Mbps. 11 of 12 accounts: 312 Mbps. 1 of 12" in markdown
    assert "  - Account 1 (bot): 41 Mbps\n" in markdown
    assert "  - Account 2 (bot): No result (failed)" in markdown
    # Without readings, no form has an empty list.
    empty = report_of(measured("processor", 400))
    assert "What this means" not in to_markdown(empty) + to_text(empty)


def test_the_exported_result_is_plain_json():
    report = report_of(measured("processor", 123.456, slowest_ms=1.5))
    assert json.loads(json.dumps(report)) == report
    assert report["stages"][0]["value"] == 123.0


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.1234, "0.123 ms"),
        (12.345, "12.3 ms"),
        (12345, "12,345 ms"),
        (0, "0 ms"),
        (0.00187, "less than 0.1 ms"),
    ],
)
def test_values_keep_three_digits(value, text):
    assert format_value(value, "ms") == text


def _anchors(document: str) -> set[str]:
    text = (DOCUMENTS / document).read_text(encoding="utf-8")
    headings = re.findall(r"^#+ (.+)$", text, re.MULTILINE)
    return {
        re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-")
        for heading in headings
    }


def test_every_part_links_to_an_existing_section():
    for part, rule in RULES.items():
        document, _, anchor = rule.link.partition("#")
        assert anchor in _anchors(document), part


def test_the_guide_lists_every_part_with_its_limits():
    """The table of limits is copied into the guide by hand."""
    guide = (DOCUMENTS / "performance-tuning.md").read_text(encoding="utf-8")
    for rule in RULES.values():
        better, worse = (
            ("or more", "less than")
            if rule.more_is_better
            else (
                "or less",
                "more than",
            )
        )
        assert (
            f"| {rule.label} | {rule.good:g} {rule.unit} {better} | "
            f"{worse} {rule.poor:g} {rule.unit} |"
        ) in guide

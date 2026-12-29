"""docs/speed.md and its charts show exactly what the result files hold."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ElementTree

import pytest

from scripts.benchmark import __main__ as command
from scripts.benchmark import charts, page, report


def test_the_published_page_and_charts_match_the_result_files(tmp_path):
    copy = tmp_path / "speed.md"
    copy.write_text(command.SPEED.read_text())
    folder = tmp_path / command.CHARTS.relative_to(command.SPEED.parent)
    page.write(copy, folder, report.load(command.RESULTS.glob("*.json")))
    assert copy.read_text() == command.SPEED.read_text()
    published = {path.name: path.read_text() for path in command.CHARTS.iterdir()}
    assert {path.name: path.read_text() for path in folder.iterdir()} == published


def bars(svg: str) -> list[float]:
    """The length of each bar, from its path."""
    lengths = []
    for path in re.findall(r'<path fill="[^"]+" d="([^"]+)"', svg):
        straight = re.search(r"h([\d.]+)a([\d.]+)", path)
        assert straight
        lengths.append(float(straight[1]) + float(straight[2]))
    return lengths


@pytest.mark.parametrize("theme", charts.THEMES)
def test_bars_start_at_zero_and_are_as_long_as_their_values(theme):
    panel = charts.Panel(
        "Speed <1>",
        "Mbps",
        [("One bot", [100, 50]), ("Two bots", [400, 0])],
        ("Up", "Down"),
    )
    svg = charts.draw([panel], charts.THEMES[theme])
    ElementTree.fromstring(svg)  # noqa: S314 - our own text; it must be valid XML.
    # An empty bar is not drawn, but its value is still written.
    full = bars(svg)
    assert full[1:] == pytest.approx([full[0] / 2, full[0] * 4], abs=0.2)
    assert ">0</text>" in svg and "One bot: Up 100, Down 50" in svg


def test_values_and_steps_of_the_axis_are_easy_to_read():
    values = (1240.4, 86.04, 19.96, 7.32, 3.0, 0)
    assert [charts.shown(value) for value in values] == [
        *("1,240", "86", "20", "7.3", "3", "0")
    ]
    assert charts.ticks(934) == [0, 500, 1000]
    assert charts.ticks(0) == [0, 1]


def run(label: str, stalls: dict[int, int]) -> report.Result:
    results = [
        {
            "scenario": "Viewers",
            "load": f"{count} at 6 Mbps, cached",
            "stalls": stalled,
            "errors": {},
        }
        for count, stalled in stalls.items()
    ]
    return report.build(
        {"label": label, "date": "", "revision": "abc"}, {}, results, {}, {}
    )


def test_viewers_count_only_if_almost_nobody_had_to_wait_in_any_run():
    numbers = page.Numbers(
        [run("a", {40: 1, 200: 2, 400: 4}), run("a", {40: 0, 200: 3, 400: 0})]
    )
    assert numbers.viewers("a", "cached") == 40
    assert page.Numbers([run("a", {5: 0, 40: 2})]).viewers("a", "cached") == 5
    assert page.Numbers([run("a", {200: 2, 400: 4})]).viewers("a", "cached") == 400


def test_a_missing_run_or_number_is_an_error_and_never_an_empty_cell():
    numbers = page.Numbers([run("a", {10: 0})])
    with pytest.raises(SystemExit, match="has the label"):
        numbers.get("b", page.SEEK)
    with pytest.raises(SystemExit, match="has no"):
        numbers.get("a", page.SEEK)


def test_a_loss_is_never_called_a_gain():
    assert page._gain(100, 350, " Mbps") == "100 → 350 Mbps (3.5 times)"
    assert page._gain(40, 2, " ms", less=True) == "40 → 2 ms (20 times)"
    for before, after, less in ((100, 100, False), (100, 90, False), (2, 40, True)):
        with pytest.raises(SystemExit, match="No gain"):
            page._gain(before, after, "", less=less)

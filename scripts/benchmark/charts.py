"""Bar charts as SVG files, in a light and a dark version. No other package needed."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape

WIDTH = 520
MARGIN = 16
TEXT = 15
SMALL = 13
BAR = 18
#: Space between two groups of bars, and the thin gap inside one group.
SPACE = 12
GAP = 2
FONT = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif"


@dataclass(frozen=True)
class Theme:
    """Colors of the TGDrive website; the bars were checked for color blindness."""

    surface: str
    border: str
    grid: str
    ink: str
    muted: str
    bars: tuple[str, str]


THEMES = {
    "light": Theme(
        "#ffffff", "#d5dfea", "#e3eaf3", "#1b2636", "#536176", ("#1763c6", "#c2571a")
    ),
    "dark": Theme(
        "#11161e", "#354151", "#2c3543", "#edf2fa", "#acb8c9", ("#5b9bff", "#c96f35")
    ),
}


@dataclass(frozen=True)
class Panel:
    """One scale that starts at 0. Each row has one value for each series."""

    title: str
    #: What the numbers are, and if more or less is better.
    note: str
    rows: Sequence[tuple[str, Sequence[float]]]
    series: tuple[str, ...] = ()


def shown(value: float) -> str:
    """1240 becomes 1,240, 86.04 becomes 86, and 7.32 becomes 7.3."""
    if value >= 20:
        return f"{value:,.0f}"
    return f"{value:.1f}".removesuffix(".0")


def ticks(highest: float) -> list[float]:
    """Round steps from 0 to a little more than the highest value."""
    if highest <= 0:
        return [0, 1]
    rough = highest / 3
    power = 10 ** math.floor(math.log10(rough))
    step = next(size * power for size in (1, 2, 2.5, 5, 10) if size * power >= rough)
    return [step * number for number in range(math.ceil(highest / step - 1e-9) + 1)]


def _wide(text: str, size: float) -> float:
    return len(text) * size * 0.58


def _bar(x: float, y: float, length: float, color: str) -> str:
    """Square at the start, round at the end."""
    if length <= 0:
        return ""
    r = min(4.0, length)
    return (
        f'<path fill="{color}" d="M{x:g} {y:g}h{length - r:.1f}'
        f"a{r:g} {r:g} 0 0 1 {r:g} {r:g}v{BAR - 2 * r:g}"
        f'a{r:g} {r:g} 0 0 1 -{r:g} {r:g}h-{length - r:.1f}z"/>'
    )


def _text(
    x: float, y: float, text: str, color: str, size: float = TEXT, extra: str = ""
) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" fill="{color}" font-size="{size:g}"{extra}>'
        f"{escape(text)}</text>"
    )


def _panel(panel: Panel, top: float, theme: Theme) -> tuple[list[str], float]:
    parts = [
        _text(MARGIN, top + TEXT, panel.title, theme.ink, extra=' font-weight="600"'),
        _text(MARGIN, top + TEXT + 19, panel.note, theme.muted, SMALL),
    ]
    y = top + TEXT + 32
    if panel.series:
        x: float = MARGIN
        for name, color in zip(panel.series, theme.bars, strict=False):
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="12" height="12" rx="3" '
                f'fill="{color}"/>'
            )
            parts.append(_text(x + 18, y + 11, name, theme.ink, SMALL))
            x += 18 + _wide(name, SMALL) + 18
        y += 26
    left = MARGIN + max(_wide(name, TEXT) for name, _ in panel.rows) + 10
    highest = max(value for _, values in panel.rows for value in values)
    steps = ticks(highest)
    # The longest value stands behind the longest bar.
    room = WIDTH - MARGIN - left - _wide(shown(highest), TEXT) - 10
    scale = max(room / highest if highest else 0, 0)
    steps = [
        step
        for step in steps
        if left + step * scale + _wide(shown(step), SMALL) / 2 < WIDTH - 8
    ]
    group = max(len(values) for _, values in panel.rows)
    height = group * BAR + (group - 1) * GAP
    bottom = y + len(panel.rows) * (height + SPACE)
    for step in steps:
        x = left + step * scale
        parts.append(f'<path d="M{x:.1f} {y:.1f}V{bottom:.1f}" stroke="{theme.grid}"/>')
        parts.append(
            _text(
                x,
                bottom + SMALL + 4,
                shown(step),
                theme.muted,
                SMALL,
                ' text-anchor="middle"',
            )
        )
    for name, values in panel.rows:
        start = y + SPACE / 2
        parts.append(_text(MARGIN, start + height / 2 + 5, name, theme.ink))
        for number, value in enumerate(values):
            line = start + number * (BAR + GAP)
            length = value * scale
            parts.append(_bar(left, line, length, theme.bars[number]))
            parts.append(
                _text(
                    left + length + 6,
                    line + 14,
                    shown(value),
                    theme.ink,
                    extra=' font-weight="600"',
                )
            )
        y += height + SPACE
    return parts, bottom + SMALL + 12


def described(panels: list[Panel]) -> str:
    """Every value of the chart as a sentence, for people who can't see it."""
    sentences = []
    for panel in panels:
        rows = []
        for name, values in panel.rows:
            named = [
                f"{series} {shown(value)}".strip()
                for series, value in zip(
                    panel.series or ("",) * len(values), values, strict=True
                )
            ]
            rows.append(f"{name}: {', '.join(named)}")
        sentences.append(f"{panel.title} ({panel.note}). {'; '.join(rows)}.")
    return " ".join(sentences)


def draw(panels: list[Panel], theme: Theme) -> str:
    parts: list[str] = []
    y: float = MARGIN
    for number, panel in enumerate(panels):
        if number:
            y += 14
        found, y = _panel(panel, y, theme)
        parts += found
    height = round(y + 8)
    body = "\n".join(part for part in parts if part)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" '
        f'width="{WIDTH}" height="{height}" role="img" font-family="{FONT}">\n'
        f"<title>{escape(' and '.join(panel.title for panel in panels))}</title>\n"
        f"<desc>{escape(described(panels))}</desc>\n"
        f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" rx="10" '
        f'fill="{theme.surface}" stroke="{theme.border}"/>\n'
        f"{body}\n</svg>\n"
    )

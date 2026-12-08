from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_GUIDES = sorted(
    (
        *_ROOT.glob("*.md"),
        *(_ROOT / "docs").rglob("*.md"),
        _ROOT / "website/vendor/README.md",
    )
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LINK = re.compile(r"\]\(\s*<?([^\s)>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_ANCHOR = re.compile(r'<a\s+(?:id|name)="([^"]+)"')


def _guide_lines(path: Path) -> Iterator[str]:
    fence = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        marker = _FENCE.match(line)
        if marker:
            current = marker[1]
            if not fence:
                fence = current
            elif fence[0] == current[0] and len(current) >= len(fence):
                fence = ""
        elif not fence:
            yield line


@cache
def _anchors(path: Path) -> set[str]:
    slugs = Counter()
    anchors = set()
    for line in _guide_lines(path):
        anchors.update(_ANCHOR.findall(line))
        if heading := _HEADING.match(line):
            slug = re.sub(r"[^\w -]", "", heading[1].lower()).replace(" ", "-")
            suffix = f"-{slugs[slug]}" if slugs[slug] else ""
            anchors.add(slug + suffix)
            slugs[slug] += 1
    return anchors


@pytest.mark.parametrize(
    "guide", _GUIDES, ids=lambda path: str(path.relative_to(_ROOT))
)
def test_shipped_guide_links_resolve(guide: Path) -> None:
    broken = []
    for line in _guide_lines(guide):
        for link in _LINK.findall(line):
            url = urlsplit(link)
            if url.scheme or url.netloc:
                continue
            target = (guide.parent / unquote(url.path)).resolve() if url.path else guide
            if (
                not target.is_relative_to(_ROOT)
                or not target.exists()
                or (
                    url.fragment
                    and target.suffix == ".md"
                    and unquote(url.fragment) not in _anchors(target)
                )
            ):
                broken.append(link)
    assert not broken, f"Broken links in {guide.relative_to(_ROOT)}: {broken}"

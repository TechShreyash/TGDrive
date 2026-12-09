from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Iterator
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_GUIDES = sorted(
    path
    for path in (
        *_ROOT.glob("*.md"),
        *(_ROOT / "docs").rglob("*.md"),
        _ROOT / "website/vendor/README.md",
    )
    if not any(part.startswith(".") for part in path.relative_to(_ROOT).parts)
)
# The app, issue templates, and published guides link to these destinations.
_RETAINED_LINKS = (
    "README.md#see-it-in-action",
    "README.md#features",
    "README.md#try-the-public-demo",
    "README.md#make-it-yours",
    "README.md#find-your-guide",
    "README.md#updates-and-support",
    "README.md#contribute",
    "docs/README.md",
    "docs/backup-recovery.md",
    "docs/configuration.md",
    "docs/roadmap.md",
    "docs/setup.md#get-the-source",
    "docs/setup.md#save-your-encryption-key",
    "docs/setup.md#find-your-telegram-user-id",
    "docs/usage.md#preload-a-file-for-smoother-playback-and-downloads",
    "docs/usage.md#read-transfer-logs",
    "docs/usage.md#create-and-extract-zip-archives",
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LINK = re.compile(r"\]\(\s*<?([^\s)>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?")
_HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$")


class _GuideHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.anchors: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "a":
            if href := attributes.get("href"):
                self.links.append(href)
            for name in ("id", "name"):
                if anchor := attributes.get(name):
                    self.anchors.add(anchor)
        if tag in ("img", "source"):
            if src := attributes.get("src"):
                self.links.append(src)
            if srcset := attributes.get("srcset"):
                for candidate in srcset.split(","):
                    if fields := candidate.split():
                        self.links.append(fields[0])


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
def _retrieve_html(path: Path) -> _GuideHTML:
    parser = _GuideHTML()
    parser.feed("\n".join(_guide_lines(path)))
    parser.close()
    return parser


@cache
def _anchors(path: Path) -> set[str]:
    slugs = Counter()
    anchors = _retrieve_html(path).anchors.copy()
    for line in _guide_lines(path):
        if heading := _HEADING.match(line):
            slug = re.sub(r"[^\w -]", "", heading[1].lower()).replace(" ", "-")
            suffix = f"-{slugs[slug]}" if slugs[slug] else ""
            anchors.add(slug + suffix)
            slugs[slug] += 1
    return anchors


def _links(guide: Path) -> Iterator[str]:
    yield from _retrieve_html(guide).links
    for line in _guide_lines(guide):
        yield from _LINK.findall(line)
        if reference := _REFERENCE.match(line):
            yield reference[1]


def _broken_links(guide: Path, links: Iterable[str]) -> list[str]:
    broken = []
    for link in links:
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
    return broken


@pytest.mark.parametrize(
    "guide", _GUIDES, ids=lambda path: str(path.relative_to(_ROOT))
)
def test_shipped_guide_links_resolve(guide: Path) -> None:
    broken = _broken_links(guide, _links(guide))
    assert not broken, f"Broken links in {guide.relative_to(_ROOT)}: {broken}"


@pytest.mark.parametrize("link", _RETAINED_LINKS)
def test_retained_guide_links_resolve(link: str) -> None:
    assert not _broken_links(_ROOT / "README.md", (link,)), link

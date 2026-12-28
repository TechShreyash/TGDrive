from __future__ import annotations

import re
import subprocess
from collections import Counter
from collections.abc import Iterable, Iterator
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

from tgdrive.speedcheck.report import DOCS, RULES

_ROOT = Path(__file__).resolve().parents[2]


def _tracked_files() -> frozenset[Path] | None:
    """Files that a release contains, or None in an extracted source archive."""
    if not (_ROOT / ".git").exists():
        return None
    listed = subprocess.run(
        ["git", "ls-files", "-z"],  # noqa: S607 - Git of the developer or CI.
        cwd=_ROOT,
        check=True,
        capture_output=True,
    )
    return frozenset(
        _ROOT / name for name in listed.stdout.decode().split("\0") if name
    )


_TRACKED = _tracked_files()
# Folders are not listed by Git, so a link to one needs its files.
_TRACKED_FOLDERS = frozenset(
    folder for path in _TRACKED or () for folder in path.parents
)


def _is_shipped(path: Path) -> bool:
    return _TRACKED is None or path in _TRACKED or path in _TRACKED_FOLDERS


# Local review notes are not tracked, so the check leaves them out.
_GUIDES = sorted(
    path
    for path in (
        *_ROOT.glob("*.md"),
        *(_ROOT / "docs").rglob("*.md"),
        _ROOT / "website/vendor/README.md",
    )
    if _is_shipped(path)
    and not any(part.startswith(".") for part in path.relative_to(_ROOT).parts)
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
    # Recovery and settings guides of 2.2, which people open when a drive is lost.
    "docs/backup-recovery.md#save-your-recovery-file-and-key",
    "docs/backup-recovery.md#choose-a-recovery-route",
    "docs/backup-recovery.md#restore-a-lost-database-from-telegram",
    "docs/backup-recovery.md#recover-a-lost-main-channel-from-a-surviving-channel",
    "docs/backup-recovery.md#set-up-an-independent-backup-channel",
    "docs/configuration.md#upload-splitting",
    "docs/operations.md#emergency-database-restore",
    "docs/performance.md#read-the-performance-page",
    "docs/reference.md#listing-and-metadata",
    "docs/release.md#upgrading-from-v23",
)
# Addresses of this repository's files on GitHub, in the app and in the guides.
_PUBLISHED = re.compile(
    r"https://github\.com/TechShreyash/TGDrive/blob/(?:main|dev)/"
    r"([A-Za-z0-9_./#%-]*[A-Za-z0-9_/#-])"
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LINK = re.compile(r"\]\(\s*<?([^\s)>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REFERENCE = re.compile(r"^ {0,3}\[[^\]]+\]:\s*<?([^\s>]+)>?")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_INDEX = "**On this page"
_INDEX_LINK = re.compile(r"\[([^\]]+)\]\(#([^)]+)\)")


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
def _headings(path: Path) -> list[tuple[int, str, str]]:
    """Level, text and GitHub anchor of each heading."""
    slugs = Counter()
    headings = []
    for line in _guide_lines(path):
        if heading := _HEADING.match(line):
            slug = re.sub(r"[^\w -]", "", heading[2].lower()).replace(" ", "-")
            suffix = f"-{slugs[slug]}" if slugs[slug] else ""
            headings.append((len(heading[1]), heading[2], slug + suffix))
            slugs[slug] += 1
    return headings


@cache
def _anchors(path: Path) -> set[str]:
    return _retrieve_html(path).anchors | {anchor for _, _, anchor in _headings(path)}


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
            or not _is_shipped(target)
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


_PAGES = [
    path
    for path in _GUIDES
    if path == _ROOT / "docs/benchmarks/README.md"
    or path.parent in (_ROOT / "docs", _ROOT / "docs/guides")
    or path == _ROOT / "README.md"
]


def _index_problems(page: Path) -> list[str]:
    """What is wrong with the list of sections at the top of a page."""
    headings = _headings(page)
    sections = [heading for heading in headings if heading[0] == 2]
    lines = page.read_text(encoding="utf-8").splitlines()
    if len(sections) <= 3 and (len(lines) <= 80 or not sections):
        return []
    top = "\n".join(lines).split("\n## ", 1)[0]
    _, found, rest = top.partition("\n" + _INDEX)
    if not found:
        return ["it has no index"]
    # The index ends at the first paragraph after its links.
    links: list[tuple[str, str]] = []
    for block in rest.split("\n\n"):
        if links or (block.strip(":* \n") and not _INDEX_LINK.search(block)):
            break
        links = _INDEX_LINK.findall(block)
    known = [(text, anchor) for _, text, anchor in headings]
    problems = [f"no section is called {link}" for link in links if link not in known]
    problems += [
        f"{text!r} is missing"
        for _, text, anchor in sections
        if (text, anchor) not in links
    ]
    if not problems and links != [heading for heading in known if heading in links]:
        problems.append("its order differs from the page")
    return problems


@pytest.mark.parametrize("page", _PAGES, ids=lambda path: str(path.relative_to(_ROOT)))
def test_long_page_lists_its_sections_at_the_top(page: Path) -> None:
    problems = _index_problems(page)
    assert not problems, f"Index of {page.relative_to(_ROOT)}: {problems}"


def test_index_check_finds_missing_and_renamed_sections(tmp_path: Path) -> None:
    body = "".join(f"\n## Part {number}\n\nText\n" for number in range(1, 5))
    links = [f"[Part {number}](#part-{number})" for number in range(1, 5)]

    def problems(name: str, index: str) -> list[str]:
        page = tmp_path / f"{name}.md"
        page.write_text(f"# Title\n\nText\n\n{index}{body}", encoding="utf-8")
        return _index_problems(page)

    assert problems("none", "") == ["it has no index"]
    assert problems("line", f"**On this page:** {' · '.join(links)}\n") == []
    assert problems("list", "**On this page**\n\n- " + "\n- ".join(links) + "\n") == []
    assert problems("short", f"**On this page:** {' · '.join(links[:3])}\n") == [
        "'Part 4' is missing"
    ]
    renamed = [*links[:3], "[Old name](#part-4)"]
    assert len(problems("renamed", f"**On this page:** {' · '.join(renamed)}\n")) == 2
    assert problems("order", f"**On this page:** {' · '.join(links[::-1])}\n") == [
        "its order differs from the page"
    ]


def _published_links() -> set[str]:
    sources = [
        *_GUIDES,
        *(_ROOT / ".github").rglob("*.yml"),
        *(_ROOT / "tgdrive").rglob("*.py"),
        *(_ROOT / "website/src").rglob("*.ts*"),
    ]
    links = {
        link
        for source in sources
        for link in _PUBLISHED.findall(source.read_text(encoding="utf-8"))
    }
    # The speed check puts its addresses together from two parts.
    base = "".join(_PUBLISHED.findall(DOCS))
    return links | {base + rule.link for rule in RULES.values()}


def test_links_to_published_guides_resolve() -> None:
    links = _published_links()
    assert "docs/performance-tuning.md#slow-disk" in links
    assert "docs/backup-recovery.md" in links
    assert _broken_links(_ROOT / "README.md", sorted(links)) == []


def test_check_finds_missing_files_images_anchors_and_untracked_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    readme = _ROOT / "README.md"
    links = (
        "docs/missing.md",
        "docs/assets/missing.jpg",
        "docs/setup.md#missing-anchor",
        "docs/setup.md",
        "docs/assets/",
    )
    assert _broken_links(readme, links) == list(links[:3])
    monkeypatch.setitem(globals(), "_TRACKED", frozenset({readme}))
    monkeypatch.setitem(globals(), "_TRACKED_FOLDERS", frozenset({_ROOT}))
    assert _broken_links(readme, ("README.md", "docs/setup.md")) == ["docs/setup.md"]

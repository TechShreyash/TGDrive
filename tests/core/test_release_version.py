from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

from scripts.check_release_version import check_version


def _version_metadata(root: Path) -> None:
    (root / "tgdrive").mkdir()
    (root / "website").mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "tgdrive"\nversion = "2.0.0"\n', encoding="utf-8"
    )
    (root / "tgdrive/__init__.py").write_text('__version__ = "2.0.0"\n')
    (root / "website/package.json").write_text('{"version": "2.0.0"}\n')
    (root / "website/package-lock.json").write_text(
        '{"version": "2.0.0", "packages": {"": {"version": "2.0.0"}}}\n'
    )
    (root / "Dockerfile").write_text('LABEL org.opencontainers.image.version="2.0.0"\n')
    (root / "uv.lock").write_text(
        '[[package]]\nname = "tgdrive"\nversion = "2.0.0"\nsource = {virtual = "."}\n'
    )


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("tgdrive/__init__.py", '__version__ = "2.0.1"\n'),
        ("tgdrive/__init__.py", "# Missing version\n"),
        ("website/package.json", '{"version": "2.0.1"}'),
        (
            "website/package-lock.json",
            '{"version": "2.0.1", "packages": {"": {"version": "2.0.0"}}}',
        ),
        (
            "website/package-lock.json",
            '{"version": "2.0.0", "packages": {"": {"version": "2.0.1"}}}',
        ),
        ("Dockerfile", 'LABEL org.opencontainers.image.version="2.0.1"\n'),
        ("Dockerfile", "FROM python\n"),
        (
            "uv.lock",
            '[[package]]\nname = "tgdrive"\nversion = "2.0.1"\n'
            'source = {virtual = "."}\n',
        ),
        ("uv.lock", "version = 1\n"),
    ],
)
def test_release_version_rejects_metadata_drift(
    tmp_path: Path, name: str, content: str
) -> None:
    _version_metadata(tmp_path)
    (tmp_path / name).write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="Release version mismatch"):
        check_version(tmp_path)


@pytest.mark.parametrize("version", ["2.0", "v2.0.0", "02.0.0", "2.0.0-rc.1"])
def test_release_version_rejects_invalid_format(tmp_path: Path, version: str) -> None:
    _version_metadata(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        f'[project]\nname = "tgdrive"\nversion = "{version}"\n', encoding="utf-8"
    )

    with pytest.raises(ValueError, match=r"major\.minor\.patch"):
        check_version(tmp_path)


def test_release_tag_must_match_version(tmp_path: Path) -> None:
    _version_metadata(tmp_path)
    assert check_version(tmp_path, "v2.0.0") == "2.0.0"

    for tag in ("v2.0.1", "2.0.0"):
        with pytest.raises(ValueError, match=r"Release tag must be v2\.0\.0"):
            check_version(tmp_path, tag)


def test_runtime_versions_agree_across_the_project() -> None:
    root = Path(__file__).resolve().parents[2]
    python = (root / ".python-version").read_text().strip()
    node = (root / ".nvmrc").read_text().strip()
    dockerfile = (root / "Dockerfile").read_text()
    guide = (root / "docs/development.md").read_text()
    workflows = "".join(
        path.read_text() for path in (root / ".github/workflows").glob("*.yml")
    )

    # The image follows new patch releases of the version line used here.
    python_line = python.rpartition(".")[0]
    assert re.findall(r"^FROM python:([\d.]+)-", dockerfile, re.M) == [python_line]
    assert f"/usr/local/lib/python{python_line}\n" in dockerfile
    assert re.findall(r"node:([\d.]+)-", dockerfile) == [node.partition(".")[0]]
    assert set(re.findall(r'node-version: "([\d.]+)"', workflows)) == {node}
    assert not re.search(r"--python \d", workflows), "Jobs read .python-version"
    assert f'versions: ["> {python}"]' in (root / ".github/dependabot.yml").read_text()
    assert f"| App Python | {python} |" in guide
    assert f"| Frontend Node | {node} LTS |" in guide

    # Dependabot cannot resolve updates against one exact Python version.
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    supported = SpecifierSet(project["requires-python"])
    major, minor, patch = map(int, python.split("."))
    assert supported.contains(python)
    assert supported.contains(f"{major}.{minor}.{patch + 1}")
    assert not supported.contains(f"{major}.{minor + 1}.0")

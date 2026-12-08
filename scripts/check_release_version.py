"""Verify that release metadata matches across the project."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path


def check_version(root: Path, tag: str | None = None) -> str:
    """Reject release metadata drift and mismatched tags."""
    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    version = metadata["project"]["version"]
    if not isinstance(version, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version
    ):
        raise ValueError("Release version must use major.minor.patch format")
    package = json.loads((root / "website/package.json").read_text(encoding="utf-8"))
    lock = json.loads((root / "website/package-lock.json").read_text(encoding="utf-8"))
    lock_root = lock.get("packages", {}).get("", {})
    uv_lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    versions = {
        "website/package.json": package.get("version"),
        "website/package-lock.json version": lock.get("version"),
        "website/package-lock.json root package": lock_root.get("version"),
        "uv.lock local project": next(
            (
                package.get("version")
                for package in uv_lock.get("package", [])
                if package.get("name") == metadata["project"]["name"]
                and package.get("source") == {"virtual": "."}
            ),
            None,
        ),
    }
    for name, pattern in (
        ("tgdrive/__init__.py", r'^__version__\s*=\s*"([^"]+)"\s*$'),
        ("Dockerfile", r'org\.opencontainers\.image\.version="([^"]+)"'),
    ):
        match = re.search(pattern, (root / name).read_text(encoding="utf-8"), re.M)
        versions[name] = match.group(1) if match else None
    for name, actual in versions.items():
        if actual != version:
            raise ValueError(
                f"Release version mismatch: {name} is {actual!r}, expected {version!r}"
            )
    if tag is not None and tag != f"v{version}":
        raise ValueError(f"Release tag must be v{version}, got {tag!r}")
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="Require the release tag to match v<version>")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    print(f"Release version: {check_version(root, args.tag)}")


if __name__ == "__main__":
    main()

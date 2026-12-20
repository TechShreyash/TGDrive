"""Guard browser tests against missing or stale frontend production builds."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

_TRACKED_ROOT_FILES = ("index.html", "package.json", "vite.config.ts")


def _latest_source_mtime(website_dir: Path) -> tuple[float, Path | None]:
    newest_mtime = 0.0
    newest_path: Path | None = None
    candidates: list[Path] = []
    src_dir = website_dir / "src"
    if src_dir.is_dir():
        candidates.extend(path for path in src_dir.rglob("*") if path.is_file())
    for rel in _TRACKED_ROOT_FILES:
        path = website_dir / rel
        if path.is_file():
            candidates.append(path)
    for path in candidates:
        mtime = path.stat().st_mtime
        if mtime > newest_mtime:
            newest_mtime = mtime
            newest_path = path
    return newest_mtime, newest_path


def check_frontend_dist_fresh(
    root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Return an error when website/dist is missing or older than website/src."""
    effective_env = os.environ if env is None else env
    if effective_env.get("TGDRIVE_ALLOW_STALE_DIST") == "1":
        return None
    website_dir = root / "website"
    dist_index = website_dir / "dist" / "index.html"
    if not dist_index.is_file():
        return (
            "website/dist/index.html is missing. "
            "Run 'npm run build --prefix website' before Chromium tests "
            "(or set TGDRIVE_ALLOW_STALE_DIST=1 to bypass)."
        )
    dist_mtime = dist_index.stat().st_mtime
    src_mtime, src_path = _latest_source_mtime(website_dir)
    if src_path is not None and src_mtime > dist_mtime:
        rel = src_path.relative_to(root)
        return (
            f"website/dist is stale ({rel} is newer than website/dist/index.html). "
            "Run 'npm run build --prefix website' before Chromium tests "
            "(or set TGDRIVE_ALLOW_STALE_DIST=1 to bypass)."
        )
    return None

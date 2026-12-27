"""Tell whether a directory disappears when its container is replaced."""

from __future__ import annotations

from pathlib import Path

_IN_MEMORY = {"tmpfs", "ramfs"}


def temporary_storage(path: Path, *, root: Path = Path("/")) -> bool:
    """True when ``path`` is inside a container and not on a mounted volume.

    An update replaces the container and deletes such a directory. ``root`` is
    the filesystem to inspect; tests pass a prepared one.
    """
    try:
        lines = (root / "proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return False  # Not Linux.
    target = Path(path).expanduser().resolve()
    nearest, kind, root_kind = Path("/"), "", ""
    for line in lines:
        fields, _, filesystem = line.partition(" - ")
        parts = fields.split()
        if len(parts) < 5 or not filesystem:
            continue
        # Spaces in a mount point are written as octal escapes.
        point = Path(parts[4].encode().decode("unicode_escape"))
        name = filesystem.split()[0]
        if point == Path("/"):
            root_kind = name
        # The longest match wins, and of equal ones the last, which covers others.
        if target.is_relative_to(point) and len(point.parts) >= len(nearest.parts):
            nearest, kind = point, name
    in_container = root_kind == "overlay" or any(
        (root / marker).exists() for marker in (".dockerenv", "run/.containerenv")
    )
    return in_container and (nearest == Path("/") or kind in _IN_MEMORY)

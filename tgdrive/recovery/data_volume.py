"""Warn when DATA_DIR disappears together with its container."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

WARNING = (
    "DATA_DIR is not on a persistent volume. A redeploy or a new container deletes "
    "it, including a prepared restore, saved sessions and unfinished uploads. Your "
    "files and catalog stay safe in Telegram and MongoDB. Mount a volume at {path}, "
    "then redeploy."
)
_MEMORY = frozenset({"tmpfs", "ramfs"})
_CONTAINER_ROOTS = frozenset({"overlay", "aufs", "fuse.fuse-overlayfs"})


def _mounts(source):
    """Return {mount point: filesystem} from Linux mountinfo text."""
    result = {}
    for line in source.splitlines():
        before, separator, after = line.partition(" - ")
        fields = before.split()
        if separator and len(fields) >= 5:
            # The kernel writes spaces in a path as octal escapes.
            path = fields[4].encode().decode("unicode_escape")
            result[Path(path)] = after.split()[0]
    return result


def _in_container(mounts) -> bool:
    return (
        mounts.get(Path("/")) in _CONTAINER_ROOTS
        or Path("/.dockerenv").exists()
        or Path("/run/.containerenv").exists()
        or "KUBERNETES_SERVICE_HOST" in os.environ
    )


@lru_cache(maxsize=4)
def data_directory_warning(
    directory: Path, mountinfo: Path = Path("/proc/self/mountinfo")
) -> str | None:
    """Return an owner-facing warning, or ``None`` when the directory persists.

    Outside a container the directory is an ordinary one on the server's disk.
    An unreadable mount table is not proof of a problem, so it gives no warning.
    """
    try:
        mounts = _mounts(mountinfo.read_text())
    except OSError, ValueError, IndexError:
        return None
    if not _in_container(mounts):
        return None
    path = directory.resolve()
    mount = next((row for row in (path, *path.parents) if row in mounts), Path("/"))
    if mount == Path("/") or mounts[mount] in _MEMORY:
        return WARNING.format(path=path)
    return None

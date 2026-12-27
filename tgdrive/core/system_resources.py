"""Kernel-visible resources shared by admission, tuning and observability."""

from __future__ import annotations

import os
from pathlib import Path


def _text(path: Path) -> str:
    try:
        with path.open() as source:
            return source.read(65536)
    except OSError:
        return ""


def _integer(value: str) -> int | None:
    try:
        result = int(value)
        return result if result >= 0 else None
    except ValueError:
        return None


def _ancestors(root: Path, membership: str) -> list[Path]:
    relative = Path(membership.lstrip("/"))
    if ".." in relative.parts:
        return []
    leaf = root / relative if (root / relative).is_dir() else root
    directories = [leaf]
    while leaf != root and len(directories) < 64:
        leaf = leaf.parent
        directories.append(leaf)
    return directories


def cgroup_directories(cgroup: Path, proc: Path) -> list[Path]:
    """Include visible v2 ancestors; a namespace may hide outer limits."""
    for row in _text(proc / "self/cgroup").splitlines():
        if row.startswith("0::"):
            return _ancestors(cgroup, row[3:]) or [cgroup]
    return [cgroup]


def cgroup_v1_directories(
    cgroup: Path, proc: Path, controller: str
) -> list[Path] | None:
    """None means absent; empty means detected but not measurable here."""
    filename = {
        "memory": "memory.limit_in_bytes",
        "cpu": "cpu.cfs_quota_us",
        "cpuacct": "cpuacct.usage",
    }[controller]
    for row in _text(proc / "self/cgroup").splitlines():
        fields = row.split(":", 2)
        if len(fields) != 3 or controller not in fields[1].split(","):
            continue
        controllers = fields[1].split(",")
        for root in (
            cgroup / controller,
            cgroup / fields[1],
            cgroup / ",".join(sorted(controllers)),
            cgroup,
        ):
            if (root / filename).is_file():
                relative = Path(fields[2].lstrip("/"))
                if ".." in relative.parts or not (root / relative).is_dir():
                    return []  # Root measurements do not establish hidden child limits.
                return _ancestors(root, fields[2])
        # Nonstandard mounts are unknown; do not infer host-wide headroom.
        return []
    return None


def _file_cache_credits(directory: Path) -> tuple[int, int]:
    """Clean, unmapped file pages in the local v2 group, which the kernel can drop.

    Returns half of the inactive ones, a careful estimate for memory that TGDrive
    keeps, and all of them for a program that the kernel makes room for.
    """
    counters = {}
    for row in _text(directory / "memory.stat").splitlines():
        fields = row.split()
        if len(fields) == 2:
            counters[fields[0]] = _integer(fields[1])
    keys = (
        "inactive_file",
        "file",
        "shmem",
        "file_dirty",
        "file_writeback",
        "file_mapped",
    )
    if any(counters.get(key) is None for key in keys):
        return 0, 0
    disk = counters["file"] - counters["shmem"]
    busy = counters["file_dirty"] + counters["file_writeback"] + counters["file_mapped"]
    inactive = min(counters["inactive_file"], disk)
    return max(0, inactive - busy) // 2, max(0, disk - busy)


def memory_snapshot(
    *,
    cgroup=Path("/sys/fs/cgroup"),
    proc=Path("/proc"),
    meminfo=None,
    stream_headroom=False,
) -> dict:
    host = {}
    for row in _text(
        Path(meminfo) if meminfo is not None else proc / "meminfo"
    ).splitlines():
        name, _, value = row.partition(":")
        fields = value.split()
        if name in {"MemTotal", "MemAvailable"} and len(fields) == 2:
            parsed = _integer(fields[0])
            if parsed is not None and fields[1] == "kB":
                host[name] = parsed * 1024
    total, available = host.get("MemTotal"), host.get("MemAvailable")
    if total is not None and available is not None:
        available = min(total, available)
    host_available = available
    cgroup, proc = Path(cgroup), Path(proc)
    legacy = cgroup_v1_directories(cgroup, proc, "memory")
    directories = legacy if legacy is not None else cgroup_directories(cgroup, proc)
    source = "cgroup_v1" if legacy is not None else "cgroup_v2"
    limits = []
    high_headrooms = []
    leaf_current = None
    observed = legacy is not None
    unknown = legacy == []
    for directory in directories:
        raw_limit = _text(
            directory
            / ("memory.limit_in_bytes" if legacy is not None else "memory.max")
        ).strip()
        raw_current = _text(
            directory
            / ("memory.usage_in_bytes" if legacy is not None else "memory.current")
        ).strip()
        observed = observed or bool(raw_limit or raw_current)
        limit, current = _integer(raw_limit), _integer(raw_current)
        # V1's page-aligned LONG_MAX sentinel is not a finite memory allowance.
        unlimited = raw_limit == "max" or (
            legacy is not None and limit is not None and limit >= 2**60
        )
        if unlimited:
            limit = None
        elif limit is None and (legacy is not None or directory != cgroup or raw_limit):
            unknown = True
        if directory == directories[0]:
            leaf_current = current
        if limit is not None:
            limits.append((limit, current))
        if stream_headroom and legacy is None:
            high = _integer(_text(directory / "memory.high").strip())
            if high is not None:
                high_headrooms.append(
                    max(0, high - current) if current is not None else 0
                )
    group_limit = None
    used = leaf_current
    if limits:
        group_limit, used = min(limits, key=lambda pair: pair[0])
        headrooms = [max(0, cap - use) for cap, use in limits if use is not None]
        if unknown or any(use is None for _, use in limits):
            available = None
        else:
            available = min(headrooms + ([available] if available is not None else []))
    elif observed and (unknown or leaf_current is None):
        available = None
    limit = group_limit
    limit_source = source if limit is not None else "unavailable"
    if (
        total is not None
        and (not observed or not unknown)
        and (limit is None or total < limit)
    ):
        limit, limit_source = total, "proc_meminfo"
    scope = "cgroup" if observed else "host" if total is not None else "unavailable"
    if not observed:
        source = "proc_meminfo" if total is not None else "unavailable"
        if total is not None and available is not None:
            used = total - available
    result = {
        "scope": scope,
        "source": source,
        "limit_bytes": limit,
        "used_bytes": used,
        "available_bytes": available,
        "cgroup_limit_bytes": group_limit,
        "environment_total_bytes": total,
        "limit_source": limit_source,
    }
    if stream_headroom:
        stream_available = helper_available = available
        if (
            available is not None
            and host_available is not None
            and limits
            and legacy is None
        ):
            # Credit only pages in this process's group. A sibling's cache is
            # never needed to satisfy our budget. Every ancestor and host still
            # bounds the estimate, including any lower memory.high throttle.
            credit, droppable = _file_cache_credits(directories[0])
            stream_available = min(
                host_available,
                *(max(0, cap - use + min(credit, use)) for cap, use in limits),
            )
            helper_available = min(
                host_available,
                *(max(0, cap - use + min(droppable, use)) for cap, use in limits),
            )
        elif legacy is not None and limits:
            # A v1 group counts all its file pages as used, so this is unknown.
            helper_available = None
        if stream_available is not None and high_headrooms:
            stream_available = min(stream_available, *high_headrooms)
        result["helper_available_bytes"] = helper_available
        result["stream_available_bytes"] = stream_available
    return result


def cpu_snapshot(*, cgroup=Path("/sys/fs/cgroup"), proc=Path("/proc")) -> dict:
    count = os.cpu_count()
    capacity = float(count) if count and count > 0 else None
    scope, source = ("host", "os_cpu_count") if capacity else ("unavailable",) * 2
    try:
        affinity = len(os.sched_getaffinity(0))
        if affinity > 0 and (capacity is None or affinity < capacity):
            capacity, scope, source = float(affinity), "affinity", "affinity"
    except AttributeError, OSError:
        pass
    cgroup, proc = Path(cgroup), Path(proc)
    legacy = cgroup_v1_directories(cgroup, proc, "cpu")
    if legacy == []:
        return {"scope": "unavailable", "source": "unavailable", "capacity_cores": None}
    directories = legacy if legacy is not None else cgroup_directories(cgroup, proc)
    for directory in directories:
        if legacy is not None:
            raw_quota = _text(directory / "cpu.cfs_quota_us").strip()
            raw_period = _text(directory / "cpu.cfs_period_us").strip()
            if raw_quota == "-1" and _integer(raw_period):
                continue
            fields = [raw_quota, raw_period]
        else:
            fields = _text(directory / "cpu.max").split()
        if len(fields) != 2:
            continue
        quota, period = (_integer(value) for value in fields)
        if legacy is not None and not (quota and period):
            return {
                "scope": "unavailable",
                "source": "unavailable",
                "capacity_cores": None,
            }
        if quota and period and (capacity is None or quota / period <= capacity):
            capacity, scope, source = (
                quota / period,
                "cgroup",
                ("cgroup_v1" if legacy is not None else "cgroup_v2"),
            )
    return {"scope": scope, "source": source, "capacity_cores": capacity}

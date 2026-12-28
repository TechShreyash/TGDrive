"""Tune performance values from measured server resources while running."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from tgdrive.core import sizing
from tgdrive.core.heap import HeapTrimmer
from tgdrive.core.helper_memory import helpers, torrents
from tgdrive.core.system_resources import cpu_snapshot, memory_snapshot
from tgdrive.storage.capacity import measure_capacity
from tgdrive.storage.mongo import DatabaseUnavailable

logger = logging.getLogger(__name__)

GIB = 1024**3
INTERVAL_SECONDS = 5
AUTO_FREE_SPACE_RESERVE = {"minimum_bytes": GIB, "fraction": 0.05}
RESOURCE_LIMITS = {
    "cache_disk_bytes": "cache_disk_limit_bytes",
    "cache_memory_bytes": "cache_memory_limit_bytes",
    "staging_budget_bytes": "staging_limit_bytes",
}
CONCURRENCY = (
    "telegram_uploads_per_bot",
    "telegram_upload_pipeline",
    "telegram_request_limit",
    "telegram_media_per_bot",
    "remote_download_concurrency",
    "preload_max_jobs",
)
BYTES = (
    "cache_memory_bytes",
    "cache_disk_bytes",
    "cache_min_free_bytes",
    "min_free_bytes",
    "staging_budget_bytes",
    "max_file_size",
)
# Values the owner no longer edits; saves that include them are refused. Queue
# size and request pacing keep their tested defaults.
MANAGED = frozenset(
    CONCURRENCY + BYTES + ("telegram_parts_per_second", "telegram_max_queue")
)


def memory(
    cgroup: str = "/sys/fs/cgroup", meminfo: str = "/proc/meminfo"
) -> tuple[int | None, int | None]:
    """Return effective (limit, available) bytes within this kernel namespace."""
    value = memory_snapshot(
        cgroup=Path(cgroup), proc=Path(meminfo).parent, meminfo=meminfo
    )
    return value["limit_bytes"], value["available_bytes"]


def cpus(path: str = "/sys/fs/cgroup/cpu.max") -> float | None:
    return cpu_snapshot(cgroup=Path(path).parent)["capacity_cores"]


def measure(
    directory,
    media_directory,
    *,
    cache_probe_directory=None,
    data_probe_directory=None,
) -> dict:
    mem = memory_snapshot(stream_headroom=True)
    disk = measure_capacity(directory, probe_directory=cache_probe_directory)
    media_directory = Path(media_directory)
    # The disposable media cache need not exist before the first read.
    while not media_directory.exists():
        media_directory = media_directory.parent
    media_disk = measure_capacity(media_directory, probe_directory=data_probe_directory)
    return dict(
        memory_limit=mem["limit_bytes"],
        memory_available=mem["available_bytes"],
        stream_memory_available=mem["stream_available_bytes"],
        cpus=cpus(),
        disk_total=disk.effective_total_bytes or 0,
        disk_free=disk.filesystem.free if disk.filesystem else None,
        disk_effective_free=disk.effective_free_bytes,
        disk_capacity=disk.as_dict(),
        cache_disk_total=media_disk.effective_total_bytes or 0,
        cache_disk_free=media_disk.filesystem.free if media_disk.filesystem else None,
        cache_disk_effective_free=media_disk.effective_free_bytes,
        cache_disk_capacity=media_disk.as_dict(),
    )


def _gib(value: int) -> str:
    return f"{value / GIB:.2f} GiB"


def automatic_limits(measurements: dict) -> dict[str, int]:
    """Ceilings for this server's memory and disks, used without an owner limit."""
    disk = measurements.get("disk_total") or 0
    return {
        "cache_disk_limit_bytes": sizing.disk_cache_bytes(
            measurements.get("cache_disk_total") or disk
        ),
        "cache_memory_limit_bytes": sizing.current().cache_bytes,
        "staging_limit_bytes": sizing.staging_bytes(disk),
    }


def memory_is_low(measurements: dict) -> bool:
    """True when caches must give memory back before anything else starts."""
    available = measurements.get(
        "stream_memory_available", measurements.get("memory_available")
    )
    if measurements.get("helpers_need_memory"):
        return True
    limit = measurements.get("memory_limit") or 0
    return available is not None and available < min(limit // 10, 2 * GIB)


def constrain(
    values: dict, policy: dict, automatic: dict, measurements: dict | None = None
) -> dict:
    """Apply owner ceilings independently of pressure estimates and hysteresis."""
    values = dict(values)
    for key, limit_key in RESOURCE_LIMITS.items():
        ceiling = policy.get(limit_key)
        if ceiling is None:
            ceiling = automatic[limit_key]
        values[key] = min(values.get(key, ceiling), ceiling)
    values["max_file_size"] = min(
        values.get("max_file_size", values["staging_budget_bytes"]),
        values["staging_budget_bytes"],
    )
    reserve = policy.get("protected_free_bytes")
    if reserve is not None:
        values["min_free_bytes"] = values["cache_min_free_bytes"] = reserve
    elif measurements is not None:
        values["min_free_bytes"] = max(GIB, measurements["disk_total"] // 20)
        values["cache_min_free_bytes"] = max(
            GIB, measurements.get("cache_disk_total", measurements["disk_total"]) // 20
        )
    return values


def decide(measurements: dict, previous: dict, policy: dict | None = None):
    """Reduce budgets under pressure, never exceeding saved owner ceilings."""
    policy = policy or {}
    values, reasons = dict(previous["values"]), dict(previous.get("reasons", {}))
    ceilings = previous.get("ceilings") or {key: values[key] for key in CONCURRENCY}
    m = measurements
    reserve = policy.get("protected_free_bytes")
    if reserve is None:
        reserve = max(GIB, m["disk_total"] // 20)
    free = m.get("disk_effective_free", m["disk_free"])
    room = max(0, free - reserve) if free is not None else 0
    staging_room = room + m.get("staging_allocated_bytes", 0) if free is not None else 0
    cache_reserve = policy.get("protected_free_bytes")
    if cache_reserve is None:
        cache_reserve = max(GIB, m.get("cache_disk_total", m["disk_total"]) // 20)
    cache_free = m.get(
        "cache_disk_effective_free", m.get("cache_disk_free", m["disk_free"])
    )
    cache_room = max(0, cache_free - cache_reserve) if cache_free is not None else 0
    targets = {
        "cache_disk_bytes": (
            cache_room // 2,
            "50% of free media-cache disk after reserve",
        ),
        "staging_budget_bytes": (
            max(1, staging_room),
            "free disk after reserve plus allocated staging",
        ),
        "max_file_size": (max(1, staging_room), "fits in the staging budget"),
    }
    # File pages that the kernel can drop are free memory for the cache too.
    available = m.get("stream_memory_available", m["memory_available"])
    if m.get("helpers_need_memory"):
        targets["cache_memory_bytes"] = (0, "given to a waiting helper program")
    elif available is not None:
        targets["cache_memory_bytes"] = (available // 4, "25% of available memory")
    for key, (target, why) in targets.items():
        old = values.get(key) or 0
        # Shrinking is immediate; hysteresis only suppresses small growth.
        if old == 0 or target < old or target - old > old / 10:
            values[key], reasons[key] = target, f"{why} ({_gib(target)})"
    uncapped = dict(values)
    values = constrain(values, policy, automatic_limits(m), m)
    for key in RESOURCE_LIMITS:
        if values[key] < uncapped.get(key, values[key]):
            why = (
                "automatic ceiling"
                if policy.get(RESOURCE_LIMITS[key]) is None
                else "owner ceiling"
            )
            reasons[key] = f"{why} ({_gib(values[key])})"
    if values["max_file_size"] < uncapped.get("max_file_size", values["max_file_size"]):
        reasons["max_file_size"] = (
            f"fits in capped staging budget ({_gib(values['max_file_size'])})"
        )
    for key in ("min_free_bytes", "cache_min_free_bytes"):
        why = (
            "owner free-space reserve"
            if policy.get("protected_free_bytes") is not None
            else "larger of 1 GiB and 5% of the filesystem"
        )
        reasons[key] = f"{why} ({_gib(values[key])})"
    for key, ceiling in ceilings.items():
        values[key] = ceiling
        reasons[key] = f"startup ceiling ({ceiling})"
    if m["cpus"] and (jobs := max(1, int(m["cpus"] * 4))) < values["preload_max_jobs"]:
        values["preload_max_jobs"] = jobs
        reasons["preload_max_jobs"] = f"capped at 4 per CPU ({jobs})"
    return dict(values=values, reasons=reasons, ceilings=ceilings)


class Governor:
    def __init__(self, settings, runtime):
        self.settings, self.runtime = settings, runtime
        self.state: dict | None = None
        self.measurements: dict = {}
        self._task: asyncio.Task | None = None
        self._trimmer = HeapTrimmer()
        self._logged: dict[str, int] = {}

    def _notable(self, values: dict[str, int]) -> list[str]:
        """The values to write to the log. Free disk space changes all the time, so
        a budget is written only after it moved by a tenth."""
        notable = []
        for key, value in sorted(values.items()):
            last = self._logged.get(key)
            if last is not None and key in BYTES:
                changed = abs(value - last) * 10 >= max(last, 1)
            else:
                changed = value != last
            if changed:
                self._logged[key] = value
                notable.append(key)
        return notable

    def _service(self):
        from tgdrive.settings.performance_preferences import get_performance_settings

        return get_performance_settings(self.settings, self.runtime)

    async def tick(self) -> None:
        service = self._service()
        manager = getattr(self.runtime, "transfers", None)
        reclaim_uploads = getattr(manager, "reclaim_interrupted_upload_staging", None)
        if reclaim_uploads is not None:
            try:
                await reclaim_uploads()
            except DatabaseUnavailable:
                logger.warning("Could not save interrupted upload cleanup progress")
        reclaim_bot = getattr(manager, "reclaim_interrupted_bot_staging", None)
        if reclaim_bot is not None:
            try:
                await reclaim_bot()
            except DatabaseUnavailable:
                logger.warning("Could not save interrupted bot staging cleanup")
        reclaim = getattr(manager, "reclaim_interrupted_workspace_staging", None)
        if reclaim is not None:
            try:
                await reclaim()
            except DatabaseUnavailable:
                logger.warning("Could not save interrupted transfer cleanup progress")
        directory = self.settings.resolved_cache_dir
        pool = getattr(self.runtime, "pool", None)
        media_directory = getattr(pool, "media_cache_dir", None) or (
            Path(self.settings.resolved_data_dir) / "media-cache"
        )
        probes = {
            name: value
            for name, value in {
                "cache_probe_directory": getattr(
                    self.settings, "cache_backing_capacity_dir", None
                ),
                "data_probe_directory": getattr(
                    self.settings, "data_backing_capacity_dir", None
                ),
            }.items()
            if value is not None
        }
        measurements = await asyncio.to_thread(
            measure, directory, media_directory, **probes
        )
        measurements["sampled_at"] = time.time()
        if await asyncio.to_thread(sizing.refresh):
            logger.info("The server's size changed. %s", sizing.describe())
        measurements["helpers_need_memory"] = helpers.needs_memory or (
            torrents.needs_memory
        )
        if manager is not None:
            from tgdrive.transfers.staging import staging_usage

            reserved, remaining = staging_usage(manager)
            measurements["staging_allocated_bytes"] = reserved - remaining
            measurements["staging_remaining_bytes"] = remaining
        async with service._lock:
            previous = self.state or {
                "values": {
                    k: getattr(service.value, k, None) or getattr(self.settings, k)
                    for k in CONCURRENCY + BYTES
                },
            }
            if not self._logged:
                self._logged = dict(previous["values"])
            policy = {
                key: getattr(service.value, key, None)
                for key in (*RESOURCE_LIMITS.values(), "protected_free_bytes")
            }
            service.automatic_limits = automatic_limits(measurements)
            report = decide(measurements, previous, policy)
            values = dict(report["values"])
            notable = self._notable(values)
            uploads = values.pop("telegram_uploads_per_bot")
            if getattr(service, "outgrown", False) or any(
                getattr(self.settings, k, None) != v
                or getattr(service.value, k, None) != v
                for k, v in values.items()
            ):
                await service._apply(service.value.model_copy(update=values))
            if (
                pool is not None
                and uploads != self.settings.telegram_uploads_per_bot
                and hasattr(pool, "set_uploads_per_bot")
            ):
                await pool.set_uploads_per_bot(uploads)
                self.settings.telegram_uploads_per_bot = uploads
            cache = getattr(self.runtime, "media_cache", None)
            if cache is None:
                from tgdrive.media.media_reader import peek_media_cache

                cache = peek_media_cache(pool)
            update = getattr(cache, "update_stream_capacity", None)
            if callable(update):
                update(measurements)
            self.state, self.measurements = report, measurements
            if notable:
                # Summarize disk/memory budgets and concurrency changes.
                parts = []
                for k in notable:
                    reason = str(report["reasons"].get(k, ""))
                    if k in BYTES and "(" in reason:
                        # Keep the measured amount, without the tooltip formula.
                        val_str = reason.rsplit("(", 1)[-1].rstrip(")")
                        parts.append(f"{k}: {val_str}")
                    else:
                        parts.append(f"{k}: {reason}")
                logger.log(
                    logging.INFO,
                    "Automatic tuning: %s",
                    "; ".join(parts),
                )

        await asyncio.to_thread(
            self._trimmer.trim_if_grown,
            pressure=memory_is_low(measurements),
            busy=getattr(getattr(self.runtime, "traffic", None), "active", 0) > 0,
        )
        background = getattr(self.runtime, "background", None)
        if background is not None:
            from tgdrive.transfers.bandwidth import FileBandwidth

            traffic = getattr(self.runtime, "traffic", None)
            bandwidth: FileBandwidth = self.runtime.bandwidth
            cpu = traffic.resources.value.get("cpu", {}) if traffic else {}
            preview_waiting = getattr(pool, "preview_waiting", False) or any(
                budget.preview_waiting
                for budget in (bandwidth.upload, bandwidth.download)
            )
            capacity: Callable[[], Awaitable[int]] | None = getattr(
                pool, "download_capacity", None
            )
            background.sample(
                measurements,
                lanes=await capacity() if capacity is not None else 1,
                cpu_percent=cpu.get("percent"),
                preview_waiting=preview_waiting,
                disk_reserve=report["values"]["min_free_bytes"],
            )

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                logger.exception("Automatic performance tuning failed")
            await asyncio.sleep(INTERVAL_SECONDS)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="resource-governor")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    def limited_by(self) -> list[str]:
        """What holds back the work that is waiting or running right now."""
        found = []
        traffic = getattr(self.runtime, "traffic", None)
        if traffic is not None:
            if (traffic.resources.value.get("cpu", {}).get("percent") or 0) >= 85:
                found.append("cpu")
            waits = {row["code"] for row in traffic.diagnosis.snapshot()["constraints"]}
            if waits & {"telegram_queue", "telegram_cooldown"}:
                found.append("telegram")
            if "scratch_wait" in waits:
                found.append("stream_memory")
        if helpers.needs_memory or torrents.needs_memory:
            found.append("memory")
        elif helpers.waiting or torrents.waiting:
            found.append("helpers")
        bandwidth = getattr(self.runtime, "bandwidth", None)
        if bandwidth is not None and any(
            bandwidth.snapshot()[name]["waiting"] for name in ("upload", "download")
        ):
            found.append("speed_limit")
        manager = getattr(self.runtime, "transfers", None)
        uploads = getattr(manager, "uploads", None)
        slots = [getattr(manager, "_semaphore", None), getattr(uploads, "slots", None)]
        if any(getattr(item, "waiting", 0) for item in slots):
            found.append("transfers")
        return found

    def snapshot(self) -> dict:
        state = self.state or {}
        background = getattr(self.runtime, "background", None)
        return dict(
            running=self._task is not None,
            interval_seconds=INTERVAL_SECONDS,
            values=state.get("values", {}),
            reasons=state.get("reasons", {}),
            measurements=self.measurements,
            **sizing.snapshot(),
            helpers=helpers.snapshot(),
            torrents=torrents.snapshot(),
            limited_by=self.limited_by(),
            **({"background": background.snapshot()} if background is not None else {}),
        )

"""Percentiles, errors and the state of the server while a scenario runs."""

from __future__ import annotations

import asyncio
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from scripts.benchmark.client import FAILED, Answer, Target

MIB = 1024 * 1024
PING_PAUSE = 0.1
SAMPLE_PAUSE = 3.0
Result = dict[str, Any]


def percentile(values: list[float], share: float) -> float | None:
    """The nearest-rank percentile: a value that was really measured."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def milliseconds(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds * 1000, 1)


def mbps(size: float, seconds: float) -> float:
    return round(size * 8 / 1e6 / max(seconds, 1e-6), 1)


@dataclass
class Tally:
    """The answers of one scenario."""

    seconds: list[float] = field(default_factory=list)
    errors: Counter[str] = field(default_factory=Counter)
    size: int = 0

    def answer(self, answer: Answer, *, first_byte: bool = False) -> bool:
        self.size += answer.size
        if answer.status >= 400:
            self.errors[f"HTTP {answer.status}"] += 1
            return False
        self.seconds.append(answer.first_byte if first_byte else answer.seconds)
        return True

    def failure(self, error: BaseException) -> None:
        # Only the kind of an error: its text can name a host.
        self.errors[type(error).__name__] += 1

    def timings(self) -> Result:
        return {
            "requests": len(self.seconds) + self.errors.total(),
            "p50_ms": milliseconds(percentile(self.seconds, 0.5)),
            "p95_ms": milliseconds(percentile(self.seconds, 0.95)),
            "p99_ms": milliseconds(percentile(self.seconds, 0.99)),
            "errors": dict(self.errors),
        }


class Watch:
    """Samples the CPU and memory of the server, and how fast it answers a ping."""

    def __init__(self, target: Target) -> None:
        self._target = target
        self._tasks: list[asyncio.Task[None]] = []
        self.pings = Tally()
        self.cpu: list[float] = []
        self.memory: list[int] = []
        self.elapsed = 0.0
        #: CPU seconds of this suite. Near 100 % of a core, the suite is the limit.
        self._work = 0.0
        #: How often Telegram asked the accounts to wait since the start of the app.
        self.waits: list[int] = []

    async def __aenter__(self) -> Watch:
        await self._read()  # Before the work, so that its first waits count.
        self._started = time.perf_counter()
        self._work = time.process_time()
        self._tasks = [
            asyncio.create_task(self._ping()),
            asyncio.create_task(self._sample()),
        ]
        return self

    async def __aexit__(self, *_error: object) -> None:
        self.elapsed = time.perf_counter() - self._started
        self._work = time.process_time() - self._work
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._read()

    async def _ping(self) -> None:
        connection = self._target.connect()
        try:
            while True:
                try:
                    self.pings.answer(await connection.request("GET", "/health/live"))
                except FAILED as error:
                    self.pings.failure(error)
                await asyncio.sleep(PING_PAUSE)
        finally:
            connection.close()

    async def _sample(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_PAUSE)
            await self._read()

    async def _read(self) -> None:
        connection = self._target.connect()
        try:
            answer = await connection.request(
                "GET", "/api/v1/performance?include=server,telegram"
            )
            self._keep(answer.json() if answer.status == 200 else {})
        except FAILED:
            pass  # The pings already count a server that does not answer.
        finally:
            connection.close()

    def _keep(self, reading: Result) -> None:
        percent = (reading.get("server", {}).get("cpu") or {}).get("percent")
        used = (reading.get("resource_summary", {}).get("memory") or {}).get(
            "used_bytes"
        )
        accounts = (reading.get("telegram") or {}).get("accounts") or []
        self.waits.append(
            sum(
                (account.get("requests") or {}).get("floods", 0) for account in accounts
            )
        )
        if percent is not None:
            self.cpu.append(percent)
        if used is not None:
            self.memory.append(used)

    def readings(self) -> Result:
        return {
            "ping_p95_ms": milliseconds(percentile(self.pings.seconds, 0.95)),
            "ping_max_ms": milliseconds(max(self.pings.seconds, default=None)),
            "cpu_percent": round(max(self.cpu), 1) if self.cpu else None,
            "memory_mib": round(max(self.memory) / MIB) if self.memory else None,
            "load_cpu_percent": round(100 * self._work / max(self.elapsed, 1e-6)),
            "telegram_waits": self.waits[-1] - self.waits[0] if self.waits else None,
        }


async def environment(target: Target) -> Result:
    """What the server says about itself, without names, addresses or IDs."""
    connection = target.connect()
    try:
        answer = await connection.request(
            "GET", "/api/v1/performance?include=server,telegram,drive"
        )
        settings = await connection.request("GET", "/api/v1/settings/performance")
    finally:
        connection.close()
    if answer.status != 200:
        raise SystemExit(f"The Performance page answered HTTP {answer.status}.")
    reading = answer.json()
    summary = reading.get("resource_summary") or {}
    memory = summary.get("memory") or {}
    limit = memory.get("limit_bytes") or memory.get("environment_total_bytes")
    drive = reading.get("drive") or {}
    used = memory.get("used_bytes")
    accounts = (reading.get("telegram") or {}).get("accounts") or []
    saved = settings.json() if settings.status == 200 else {}
    uploads = (saved.get("values") or saved).get("max_concurrent_transfers")
    return {
        "cpu_cores": (summary.get("cpu") or {}).get("capacity_cores"),
        "memory_mib": round(limit / MIB) if limit else None,
        # Before the first scenario, so nothing is running yet.
        "used_mib": round(used / MIB) if used else None,
        "accounts": sum(account.get("connected", True) for account in accounts),
        "uploads_at_once": uploads
        or (saved.get("auto_resource_limits") or {}).get("max_concurrent_transfers"),
        "files": drive.get("files"),
        "folders": drive.get("folders"),
    }

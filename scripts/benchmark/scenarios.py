"""The scenarios: what happens, and which numbers of it are kept."""

from __future__ import annotations

import asyncio
import random
import shlex
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from scripts.benchmark.client import FAILED, Connection, Target
from scripts.benchmark.measure import (
    MIB,
    Result,
    Tally,
    Watch,
    mbps,
    milliseconds,
    percentile,
)
from scripts.benchmark.transfers import (
    Upload,
    Workspace,
    children,
    download,
    upload,
    wait_for_jobs,
)

VIEWER_MBPS = 6
VIEWER_BLOCK = 4 * MIB
#: A player keeps this many seconds ready, so a shorter wait is no stall.
VIEWER_BUFFER = 3.0
LARGE_NAME = "large.bin"
SEEK_BYTES = MIB


@dataclass
class Options:
    seconds: float = 15
    people: list[int] = field(default_factory=lambda: [25, 100, 300])
    viewers: list[int] = field(default_factory=lambda: [10, 40, 120, 200])
    small_files: int = 100
    small_bytes: int = 100 * 1024
    parallel_uploads: int = 8
    large_mib: int = 1024
    seeks: int = 20
    repeats: int = 20
    wait_seconds: float = 900
    restart_command: str = ""


@dataclass
class Run:
    """What the scenarios share during one run."""

    target: Target
    options: Options
    space: Workspace
    results: list[Result] = field(default_factory=list)
    #: The large file, which viewers and seeks read again.
    large: tuple[str, int] | None = None

    def add(self, scenario: str, load: str, *parts: Result, **values: object) -> None:
        result: Result = {"scenario": scenario, "load": load}
        for part in parts:
            result |= part
        result |= values
        self.results.append(result)
        shown = ", ".join(
            f"{name} {value}"
            for name, value in result.items()
            if name not in {"scenario", "load"} and value not in (None, {}, "")
        )
        print(f"{scenario} | {load} | {shown}", flush=True)


async def _crowd(
    target: Target,
    count: int,
    seconds: float,
    act: Callable[[Connection], Awaitable[None]],
) -> None:
    """Let ``count`` people act on their own connection until the time is over."""
    end = time.perf_counter() + seconds

    async def person() -> None:
        connection = target.connect()
        try:
            await asyncio.sleep(random.random())  # noqa: S311 - spreads the start
            while time.perf_counter() < end:
                await act(connection)
        finally:
            connection.close()

    async with asyncio.TaskGroup() as group:
        for _ in range(count):
            group.create_task(person())


async def _folders(target: Target) -> list[str]:
    connection = target.connect()
    try:
        answer = await connection.request("GET", "/api/v1/nodes?limit=100")
        items = answer.json()["items"] if answer.status == 200 else []
    finally:
        connection.close()
    return ["/" + item["id"] for item in items if item["type"] == "folder"] or ["/"]


async def people(run: Run) -> None:
    """People who open folders, search and look at their transfers."""
    folders = await _folders(run.target)
    for count in run.options.people:
        tally = Tally()

        async def click(connection: Connection, tally: Tally = tally) -> None:
            folder = random.choice(folders)  # noqa: S311 - no secret
            letter = random.choice("aeiostn")  # noqa: S311 - no secret
            [path] = random.choices(  # noqa: S311 - no secret
                [
                    f"/api/v1/nodes?limit=100&parent_id={folder}",
                    "/api/v1/nodes?limit=100",
                    "/api/v1/status",
                    "/api/v1/recent",
                    f"/api/v1/search?q={letter}",
                    "/api/v1/jobs",
                    "/",
                ],
                [45, 15, 15, 8, 7, 5, 5],
            )
            try:
                tally.answer(await connection.request("GET", path))
            except FAILED as error:
                tally.failure(error)
            await asyncio.sleep(random.uniform(0.2, 1.0))  # noqa: S311 - no secret

        async with Watch(run.target) as watch:
            await _crowd(run.target, count, run.options.seconds, click)
        timings = tally.timings()
        rate = round(timings["requests"] / watch.elapsed, 1)
        run.add(
            "People browsing",
            f"{count} people",
            timings,
            watch.readings(),
            per_second=rate,
        )


async def viewers(run: Run) -> None:
    """Videos at a fixed rate. A stall is a wait that empties the buffer."""
    path, size = await large_file(run)
    for count in run.options.viewers:
        tally = Tally()
        stalls: list[float] = []

        async def watch_video(tally=tally, stalls=stalls) -> None:
            connection = run.target.connect()
            position = random.randrange(max(1, size))  # noqa: S311 - no secret
            started = time.perf_counter()
            end = started + run.options.seconds
            ready = 0.0  # Seconds of video received since ``started``.
            try:
                await asyncio.sleep(random.random())  # noqa: S311 - spreads the start
                started = time.perf_counter()
                while (now := time.perf_counter()) < end:
                    last = min(size, position + VIEWER_BLOCK) - 1
                    try:
                        answer = await connection.request(
                            "GET",
                            "/file?path=" + path,
                            headers={"Range": f"bytes={position}-{last}"},
                            seconds=60,
                        )
                    except FAILED as error:
                        tally.failure(error)
                        await asyncio.sleep(1)
                        continue
                    if not tally.answer(answer, first_byte=True):
                        await asyncio.sleep(1)
                        continue
                    position = last + 1 if last + 1 < size else 0
                    late = time.perf_counter() - started - ready
                    if ready and late > 0:
                        stalls.append(late)
                        started += late
                    ready += answer.size * 8 / 1e6 / VIEWER_MBPS
                    ahead = started + ready - time.perf_counter() - VIEWER_BUFFER
                    await asyncio.sleep(max(0.0, min(ahead, end - now)))
            finally:
                connection.close()

        async with Watch(run.target) as watch, asyncio.TaskGroup() as group:
            for _ in range(count):
                group.create_task(watch_video())
        run.add(
            "Viewers",
            f"{count} at {VIEWER_MBPS} Mbps",
            tally.timings(),
            watch.readings(),
            mbps=mbps(tally.size, watch.elapsed),
            stalls=len(stalls),
            stalled_seconds=round(sum(stalls), 1),
        )


async def _send_many(run: Run, folder: str) -> tuple[list[Upload], Tally, Counter[str]]:
    options = run.options
    numbers = iter(range(options.small_files))
    sent: list[Upload] = []
    tally = Tally()
    waits: Counter[str] = Counter()

    async def sender() -> None:
        connection = run.target.connect()
        try:
            for number in numbers:
                try:
                    receipt = await upload(
                        connection,
                        folder,
                        f"small-{number:05}.bin",
                        options.small_bytes,
                        waits,
                    )
                except FAILED as error:
                    tally.failure(error)
                    continue
                sent.append(receipt)
                tally.seconds.append(receipt.seconds)
        finally:
            connection.close()

    async with asyncio.TaskGroup() as group:
        for _ in range(options.parallel_uploads):
            group.create_task(sender())
    return sent, tally, waits


async def _missing(run: Run, folder: str, sent: list[Upload]) -> Result:
    """Every accepted file must exist exactly once, with the bytes that were sent."""
    connection = run.target.connect()
    try:
        items = await children(connection, folder)
        names = Counter(item["name"] for item in items)
        wrong = 0
        sums = {receipt.name: receipt.sha256 for receipt in sent}
        known = [item for item in items if item["name"] in sums]
        for item in random.sample(known, min(25, len(known))):
            _, found = await download(connection, f"{folder}/{item['id']}")
            wrong += found != sums[item["name"]]
    finally:
        connection.close()
    return {
        "lost": sum(not names[receipt.name] for receipt in sent),
        "twice": sum(count > 1 for count in names.values()),
        "wrong_checksums": wrong,
    }


async def small_uploads(run: Run) -> None:
    """Many small files at once, until each one is saved in Telegram."""
    options = run.options
    folder = await run.space.folder(run.space.path, "small files")
    connection = run.target.connect()
    async with Watch(run.target) as watch:
        started = time.perf_counter()
        sent, tally, waits = await _send_many(run, folder)
        accepted = time.perf_counter() - started
        states = await wait_for_jobs(
            connection, [receipt.job for receipt in sent], options.wait_seconds
        )
        saved = time.perf_counter() - started
    connection.close()
    run.add(
        "Small uploads",
        f"{options.small_files} files of {options.small_bytes // 1024} KiB",
        tally.timings(),
        watch.readings(),
        await _missing(run, folder, sent),
        accepted_seconds=round(accepted, 1),
        saved_seconds=round(saved, 1),
        files_per_minute=round(len(sent) / saved * 60),
        busy_answers=dict(waits),
        jobs=dict(states),
    )


async def large_file(run: Run) -> tuple[str, int]:
    """Upload the large file once and measure both parts of its way."""
    if run.large:
        return run.large
    size = run.options.large_mib * MIB
    connection = run.target.connect()
    try:
        async with Watch(run.target) as watch:
            receipt = await upload(
                connection, run.space.path, LARGE_NAME, size, Counter()
            )
            before = time.perf_counter()
            states = await wait_for_jobs(
                connection, [receipt.job], run.options.wait_seconds
            )
            waited = time.perf_counter() - before
        run.add(
            "Large upload",
            f"{run.options.large_mib} MiB",
            watch.readings(),
            to_server_mbps=mbps(size, receipt.seconds),
            wait_for_telegram_seconds=round(waited, 1),
            mbps=mbps(size, receipt.seconds + waited),
            jobs=dict(states),
        )
        items = await children(connection, run.space.path)
        identity = next(item["id"] for item in items if item["name"] == LARGE_NAME)
        path = f"{run.space.path}/{identity}"
        for cache in ("cold", "warm"):
            if cache == "cold":
                await _forget(connection, LARGE_NAME, size)
            async with Watch(run.target) as watch:
                answer, found = await download(connection, path)
            run.add(
                "Large download",
                f"{run.options.large_mib} MiB, {cache}",
                watch.readings(),
                first_byte_ms=milliseconds(answer.first_byte),
                mbps=mbps(size, answer.seconds - answer.first_byte),
                checksum="equal" if found == receipt.sha256 else "DIFFERENT",
            )
    finally:
        connection.close()
    run.large = path, size
    return run.large


async def _cached(connection: Connection, name: str, size: int) -> list[str]:
    """The cached copies of a file. They have IDs of their own, not the drive's."""
    answer = await connection.request("GET", "/api/v1/preloads")
    if answer.status != 200:
        raise SystemExit(f"Reading the cache answered HTTP {answer.status}.")
    return [
        row["id"]
        for row in answer.json()["cache"]["files"]
        if row["name"] == name and row["size"] == size and row["ready_bytes"]
    ]


async def _forget(connection: Connection, name: str, size: int) -> None:
    """Remove only this file from the cache, so the next read needs Telegram."""
    for _ in range(3):
        cached = await _cached(connection, name, size)
        if not cached:
            return
        for identity in cached:
            answer = await connection.request(
                "POST", "/api/v1/preloads/clear", {"file_id": identity}
            )
            if answer.status != 200:
                raise SystemExit(f"Clearing the cache answered HTTP {answer.status}.")
    raise SystemExit("The file stays in the cache, so nothing cold can be measured.")


async def seeks(run: Run) -> None:
    """Jumps to random places: how long until the first byte arrives."""
    path, size = await large_file(run)
    connection = run.target.connect()
    places = [
        random.randrange(max(1, size - SEEK_BYTES))  # noqa: S311 - no secret
        for _ in range(run.options.seeks)
    ]
    try:
        await _forget(connection, LARGE_NAME, size)
        for cache in ("cold", "warm"):
            tally = Tally()
            async with Watch(run.target) as watch:
                for place in places:
                    fields = {"Range": f"bytes={place}-{place + SEEK_BYTES - 1}"}
                    try:
                        answer = await connection.request(
                            "GET", "/file?path=" + path, headers=fields, seconds=60
                        )
                        tally.answer(answer, first_byte=True)
                    except FAILED as error:
                        tally.failure(error)
            run.add(
                "Seeking, first byte",
                f"{cache} cache",
                tally.timings(),
                watch.readings(),
            )
    finally:
        connection.close()


async def catalog(run: Run) -> None:
    """Listings and searches, one after the other, in a drive of any size."""
    connection = run.target.connect()
    folders = await _folders(run.target)
    try:
        largest, total = "/", -1
        for folder in folders:
            page = await connection.request(
                "GET", f"/api/v1/nodes?limit=1&parent_id={folder}"
            )
            found = page.json().get("total") if page.status == 200 else None
            if (found or 0) > total:
                largest, total = folder, found or 0
        listing = f"/api/v1/nodes?limit=100&parent_id={largest}"
        requests = {
            "first page of the top folder": "/api/v1/nodes?limit=100",
            f"first page of a folder with {total} items": listing,
            "same folder by size": listing + "&sort=size",
            "search for a common word": "/api/v1/search?q=report&limit=100",
            "search for a rare word": "/api/v1/search?q=zzqxv&limit=100",
            "recent files": "/api/v1/recent",
            "status": "/api/v1/status",
        }
        for load, path in requests.items():
            tally = Tally()
            for _ in range(run.options.repeats):
                try:
                    tally.answer(await connection.request("GET", path, seconds=60))
                except FAILED as error:
                    tally.failure(error)
            run.add("Drive pages", load, tally.timings())
    finally:
        connection.close()


async def changes(run: Run) -> None:
    """Changes that MongoDB must confirm, one after the other."""
    connection = run.target.connect()
    tallies = {name: Tally() for name in ("create", "rename", "trash", "restore")}
    try:
        for number in range(run.options.repeats):
            started = time.perf_counter()
            path = await run.space.folder(run.space.path, f"folder {number}")
            tallies["create"].seconds.append(time.perf_counter() - started)
            steps = {
                "rename": ("rename", {"path": path, "name": f"renamed {number}"}),
                "trash": ("bulk", {"paths": [path], "action": "trash"}),
                "restore": ("bulk", {"paths": [path], "action": "restore"}),
            }
            for name, (route, body) in steps.items():
                try:
                    answer = await connection.request(
                        "POST", "/api/v1/nodes/" + route, body
                    )
                    tallies[name].answer(answer)
                except FAILED as error:
                    tallies[name].failure(error)
    finally:
        connection.close()
    for name, tally in tallies.items():
        run.add("Changes", f"{name} a folder", tally.timings())


async def restart(run: Run) -> None:
    """Restart the server while files are on their way; none may be lost."""
    folder = await run.space.folder(run.space.path, "restart")
    connection = run.target.connect()
    sent, tally, _ = await _send_many(run, folder)
    before = len(await children(connection, folder))
    started = time.perf_counter()
    process = await asyncio.create_subprocess_exec(
        *shlex.split(run.options.restart_command),
        stdout=asyncio.subprocess.DEVNULL,
    )
    if await process.wait():
        raise SystemExit("The restart command failed.")
    while time.perf_counter() - started < run.options.wait_seconds:
        try:
            if (
                await connection.request("GET", "/health/ready", seconds=5)
            ).status < 400:
                break
        except FAILED:
            pass  # Still starting.
        await asyncio.sleep(0.5)
    ready = time.perf_counter() - started
    states = await wait_for_jobs(
        connection, [receipt.job for receipt in sent], run.options.wait_seconds
    )
    connection.close()
    run.add(
        "Restart during uploads",
        f"{len(sent)} accepted files, {before} saved before",
        await _missing(run, folder, sent),
        ready_seconds=round(ready, 1),
        errors=dict(tally.errors),
        jobs=dict(states),
    )


SCENARIOS: dict[str, Callable[[Run], Awaitable[None]]] = {
    "people": people,
    "catalog": catalog,
    "changes": changes,
    "small": small_uploads,
    "large": lambda run: _only(large_file(run)),
    "seeks": seeks,
    "viewers": viewers,
    "restart": restart,
}


async def _only(work: Awaitable[object]) -> None:
    await work


__all__ = ["SCENARIOS", "Options", "Run", "percentile"]

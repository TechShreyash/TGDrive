"""The scenarios: what happens, and which numbers of it are kept."""

from __future__ import annotations

import asyncio
import random
import secrets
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
    Download,
    Refused,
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
SAMPLE_NAME = "reports"
SAMPLE_ITEMS = 100
SEEK_BYTES = MIB
#: Seconds between two readings of the speed, and what counts as the start.
STEP = 5.0
BURST = 20.0


@dataclass
class Options:
    seconds: float = 15
    people: list[int] = field(default_factory=lambda: [25, 100, 300])
    viewers: list[int] = field(default_factory=lambda: [40, 80, 120, 160, 200])
    cold_viewers: list[int] = field(default_factory=lambda: [10, 20, 40, 80])
    small_files: int = 100
    small_bytes: int = 100 * 1024
    parallel_uploads: int = 8
    large_mib: int = 1024
    busy_people: int = 25
    several_files: int = 8
    several_mib: int = 128
    seeks: int = 20
    repeats: int = 20
    wait_seconds: float = 900
    #: Pause before each heavy use of Telegram, so that no part follows another.
    rest_seconds: float = 0
    #: How long ``sustained`` moves data in each direction.
    sustained_seconds: float = 240
    #: Pauses that ``recovery`` compares.
    recovery_seconds: list[int] = field(default_factory=lambda: [60, 300, 600])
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
    #: A folder with items, for drives that have no large one.
    sample: str = ""

    async def rest(self) -> None:
        """Wait, so that each part starts after the same pause."""
        await asyncio.sleep(self.options.rest_seconds)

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


async def _folders(run: Run) -> list[str]:
    """The folders of the drive, and one with items that the suite makes."""
    connection = run.target.connect()
    try:
        if not run.sample:
            body = {
                "destination": run.space.path or "/",
                "root_name": SAMPLE_NAME,
                "folders": [[f"report {number}"] for number in range(SAMPLE_ITEMS)],
                "client_request_id": secrets.token_hex(16),
            }
            answer = await connection.request("POST", "/api/v1/folders/tree", body)
            if answer.status >= 400:
                raise Refused(f"HTTP {answer.status}")
            run.sample = next(
                f"{run.space.path}/{item['id']}"
                for item in await children(connection, run.space.path or "/")
                if item["name"] == SAMPLE_NAME
            )
        answer = await connection.request("GET", "/api/v1/nodes?limit=100")
        items = answer.json()["items"] if answer.status == 200 else []
    finally:
        connection.close()
    found = ["/" + item["id"] for item in items if item["type"] == "folder"]
    return [run.sample, *(path for path in found if path != run.space.path)]


async def _browse(run: Run, folders: list[str], count: int, load: str) -> None:
    tally = Tally()

    async def click(connection: Connection) -> None:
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
    run.add("People browsing", load, timings, watch.readings(), per_second=rate)


async def people(run: Run) -> None:
    """People who open folders, search and look at their transfers."""
    folders = await _folders(run)
    for count in run.options.people:
        await _browse(run, folders, count, f"{count} people")


async def busy(run: Run) -> None:
    """The same while four people download a cached file without a pause."""
    path, _ = await _cached_file(run)
    folders = await _folders(run)
    received = 0
    started = time.perf_counter()

    def count(block: bytes) -> None:
        nonlocal received
        received += len(block)

    async def fetch() -> None:
        connection = run.target.connect()
        try:
            while True:
                await connection.request(
                    "GET", "/file?path=" + path, seconds=3600, sink=count
                )
        finally:
            connection.close()

    downloads = [asyncio.create_task(fetch()) for _ in range(4)]
    try:
        load = f"{run.options.busy_people} people during 4 downloads"
        await _browse(run, folders, run.options.busy_people, load)
        run.results[-1]["mbps"] = mbps(received, time.perf_counter() - started)
    finally:
        for task in downloads:
            task.cancel()
        await asyncio.gather(*downloads, return_exceptions=True)


async def _cached_file(run: Run) -> tuple[str, int]:
    """The large file, completely in the server's cache."""
    path, size = await large_file(run)
    connection = run.target.connect()
    try:
        if size not in (await _cached(connection, LARGE_NAME, size)).values():
            await download(connection, path)
    finally:
        connection.close()
    return path, size


async def viewers(run: Run) -> None:
    """A file that the server's cache holds completely, so only the server counts."""
    await _cached_file(run)
    await _watch(run, run.options.viewers, "cached")


async def cold_viewers(run: Run) -> None:
    """The same, but every block must come from Telegram first."""
    await _watch(run, run.options.cold_viewers, "not cached")


async def _watch(run: Run, counts: list[int], cache: str) -> None:
    """Videos at a fixed rate. A stall is a wait that empties the buffer."""
    path, size = await large_file(run)
    for count in counts:
        if cache != "cached":
            connection = run.target.connect()
            try:
                await _forget(connection, LARGE_NAME, size)
            finally:
                connection.close()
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
            f"{count} at {VIEWER_MBPS} Mbps, {cache}",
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
        wrong = broken = 0
        sums = {receipt.name: receipt.sha256 for receipt in sent}
        known = [item for item in items if item["name"] in sums]
        for item in random.sample(known, min(25, len(known))):
            answer = await download(connection, f"{folder}/{item['id']}")
            wrong += answer.sha256 != sums[item["name"]]
            broken += answer.broken
    finally:
        connection.close()
    return {
        "lost": sum(not names[receipt.name] for receipt in sent),
        "twice": sum(count > 1 for count in names.values()),
        "wrong_checksums": wrong,
        "broken_downloads": broken,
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
        await run.rest()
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
                await run.rest()
            async with Watch(run.target) as watch:
                answer = await download(connection, path)
            run.add(
                "Large download",
                f"{run.options.large_mib} MiB, {cache}",
                watch.readings(),
                first_byte_ms=milliseconds(answer.first_byte),
                mbps=mbps(size, answer.seconds - answer.first_byte),
                checksum="equal" if answer.sha256 == receipt.sha256 else "DIFFERENT",
                broken_downloads=answer.broken,
            )
    finally:
        connection.close()
    run.large = path, size
    return run.large


async def _cached(connection: Connection, name: str, size: int) -> dict[str, int]:
    """The cached copies of a file and their size. Their IDs are not the drive's."""
    answer = await connection.request("GET", "/api/v1/preloads")
    if answer.status != 200:
        raise SystemExit(f"Reading the cache answered HTTP {answer.status}.")
    return {
        row["id"]: row["ready_bytes"]
        for row in answer.json()["cache"]["files"]
        if row["name"] == name and row["size"] == size and row["ready_bytes"]
    }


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


async def _several_files(run: Run) -> tuple[str, list[Upload], float, Counter[str]]:
    """Send several large files at once; the folder, the files and the seconds."""
    options = run.options
    folder = await run.space.folder(
        run.space.path, f"several files {secrets.token_hex(4)}"
    )
    connections = [run.target.connect() for _ in range(options.several_files)]
    size = options.several_mib * MIB
    try:
        async with asyncio.TaskGroup() as group:
            uploads = [
                group.create_task(
                    upload(connection, folder, f"{number}.bin", size, Counter())
                )
                for number, connection in enumerate(connections)
            ]
        sent = [task.result() for task in uploads]
        accepted = time.perf_counter()
        jobs = [receipt.job for receipt in sent]
        states = await wait_for_jobs(connections[0], jobs, options.wait_seconds)
    finally:
        for connection in connections:
            connection.close()
    return folder, sent, accepted, states


async def several(run: Run) -> None:
    """Several large files at once: up until Telegram has them, then down again."""
    options = run.options
    size = options.several_mib * MIB
    load = f"{options.several_files} files of {options.several_mib} MiB"
    await run.rest()
    async with Watch(run.target) as watch:
        started = time.perf_counter()
        folder, sent, accepted, states = await _several_files(run)
        saved = time.perf_counter() - started
    total = size * options.several_files
    run.add(
        "Several files, upload",
        load,
        watch.readings(),
        accepted_seconds=round(accepted - started, 1),
        saved_seconds=round(saved, 1),
        mbps=mbps(total, saved),
        jobs=dict(states),
    )
    paths = await _paths(run, folder, sent)
    await run.rest()
    async with Watch(run.target) as watch, asyncio.TaskGroup() as group:
        downloads = [group.create_task(_fetch(run, path)) for path in paths]
    equal = all(
        task.result().sha256 == receipt.sha256
        for task, receipt in zip(downloads, sent, strict=True)
    )
    run.add(
        "Several files, download",
        f"{load}, cold",
        watch.readings(),
        seconds=round(watch.elapsed, 1),
        mbps=mbps(total, watch.elapsed),
        checksum="equal" if equal else "DIFFERENT",
        broken_downloads=sum(task.result().broken for task in downloads),
    )


async def _fetch(run: Run, path: str) -> Download:
    connection = run.target.connect()
    try:
        return await download(connection, path)
    finally:
        connection.close()


async def _paths(run: Run, folder: str, sent: list[Upload]) -> list[str]:
    """Where the sent files are; nothing of them stays in the cache."""
    connection = run.target.connect()
    try:
        items = {row["name"]: row["id"] for row in await children(connection, folder)}
        for receipt in sent:
            await _forget(connection, receipt.name, receipt.size)
    finally:
        connection.close()
    return [f"{folder}/{items[receipt.name]}" for receipt in sent]


async def _moved(connection: Connection, direction: str) -> int:
    """Bytes that all accounts exchanged with Telegram since the app started."""
    answer = await connection.request("GET", "/api/v1/performance?include=telegram")
    accounts = answer.json()["telegram"]["accounts"] if answer.status == 200 else []
    return sum(
        (account.get("requests") or {}).get(f"{direction}_bytes", 0)
        for account in accounts
    )


async def _over_time(run: Run, direction: str, seconds: float) -> list[float]:
    """Mbps to or from Telegram in each step of ``STEP`` seconds."""
    connection = run.target.connect()
    speeds: list[float] = []
    try:
        before, at = await _moved(connection, direction), time.perf_counter()
        end = at + seconds
        while at < end:
            await asyncio.sleep(min(STEP, end - at))
            now, moment = await _moved(connection, direction), time.perf_counter()
            speeds.append(mbps(now - before, moment - at))
            before, at = now, moment
    finally:
        connection.close()
    return speeds


async def _reading(run: Run, folder: str, sent: list[Upload], seconds: float):
    """Download all files at once, again and again, always from Telegram."""
    paths = await _paths(run, folder, sent)
    broken = 0

    async def again(path: str, receipt: Upload) -> None:
        nonlocal broken
        connection = run.target.connect()
        try:
            while True:
                broken += (await _fetch(run, path)).broken
                await _forget(connection, receipt.name, receipt.size)
        finally:
            connection.close()

    tasks = [
        asyncio.create_task(again(path, receipt))
        for path, receipt in zip(paths, sent, strict=True)
    ]
    try:
        return await _over_time(run, "download", seconds), broken
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _steady(speeds: list[float]) -> Result:
    """The first seconds and the last third, which can differ."""
    first = speeds[: max(1, round(BURST / STEP))]
    last = speeds[-max(1, len(speeds) // 3) :]
    return {
        "burst_mbps": round(sum(first) / len(first), 1),
        "sustained_mbps": round(sum(last) / len(last), 1),
        "steps_mbps": speeds,
    }


async def sustained(run: Run) -> None:
    """Several files without a pause, first up and then down, for minutes."""
    options = run.options
    seconds = options.sustained_seconds
    load = f"for {round(seconds)} s"

    async def sending() -> None:
        while True:
            await _several_files(run)

    async def both() -> None:
        # Two groups, so that Telegram never waits for files from this suite.
        await asyncio.gather(sending(), sending())

    await run.rest()
    async with Watch(run.target) as watch:
        task = asyncio.create_task(both())
        try:
            speeds = await _over_time(run, "upload", seconds)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    run.add("Long upload", load, watch.readings(), **_steady(speeds))
    folder, sent, _, _ = await _several_files(run)
    await run.rest()
    async with Watch(run.target) as watch:
        speeds, broken = await _reading(run, folder, sent, seconds)
    run.add(
        "Long download",
        load,
        watch.readings(),
        **_steady(speeds),
        broken_downloads=broken,
    )


async def recovery(run: Run) -> None:
    """The speed at the start again, after a long load and a pause."""
    folder, sent, _, _ = await _several_files(run)
    seconds = run.options.sustained_seconds
    for pause in run.options.recovery_seconds:
        await _reading(run, folder, sent, seconds)
        await asyncio.sleep(pause)
        speeds, _ = await _reading(run, folder, sent, BURST)
        run.add(
            "Speed after a pause",
            f"{pause} s",
            burst_mbps=round(sum(speeds) / len(speeds), 1),
        )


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
        await run.rest()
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
    folders = await _folders(run)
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
        folder = f"a folder with {total} items"
        # TGDrive remembers a page that somebody opened until the drive changes.
        await _repeat(run, connection, f"{folder}, first time", listing, change=True)
        by_size = listing + "&sort=size"
        await _repeat(run, connection, f"{folder}, by size", by_size, change=True)
        await connection.request("GET", listing, seconds=60)
        await _repeat(run, connection, f"{folder}, opened before", listing)
        for load, path in {
            "search for a common word": "/api/v1/search?q=report&limit=100",
            "search for a rare word": "/api/v1/search?q=zzqxv&limit=100",
            "recent files": "/api/v1/recent",
            "status": "/api/v1/status",
        }.items():
            await _repeat(run, connection, load, path)
    finally:
        connection.close()


async def _repeat(
    run: Run, connection: Connection, load: str, path: str, *, change: bool = False
) -> None:
    """The same request again and again; ``change`` alters the drive before each."""
    tally = Tally()
    for number in range(run.options.repeats):
        if change:
            await run.space.folder(run.space.path, f"{load} {number}")
        try:
            tally.answer(await connection.request("GET", path, seconds=60))
        except FAILED as error:
            tally.failure(error)
    run.add("Drive pages", load, tally.timings())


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
    "viewers": viewers,
    "busy": busy,
    "seeks": seeks,
    "cold_viewers": cold_viewers,
    "several": several,
    "sustained": sustained,
    "recovery": recovery,
    "restart": restart,
}


async def _only(work: Awaitable[object]) -> None:
    await work


__all__ = ["SCENARIOS", "Options", "Run", "percentile"]

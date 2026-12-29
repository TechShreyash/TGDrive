"""Uploads and downloads the way the website does them, with checksums."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any

from scripts.benchmark.client import FAILED, LOST, Answer, Connection, Target

#: Answers that ask for patience instead of reporting a failure.
WAIT = {429, 503}
WAIT_PAUSE = 1.0
WAITS = 120
#: After so many breaks a download has failed.
BREAKS = 10
JOB_PAUSE = 0.25
PAGE = 200


class Refused(ValueError):
    """The server refused one step of a transfer."""


@dataclass(frozen=True)
class Upload:
    name: str
    sha256: str
    size: int
    job: str
    #: From the first request until the server had all bytes.
    seconds: float


def _checked(answer: Answer, *expected: int) -> Answer:
    if answer.status not in expected:
        raise Refused(f"HTTP {answer.status}")
    return answer


async def patient(connection: Connection, waits: Counter[str], *arguments, **options):
    """Repeat a request while the server says that it is busy."""
    for _ in range(WAITS):
        answer = await connection.request(*arguments, **options)
        if answer.status not in WAIT:
            return answer
        waits[f"HTTP {answer.status}"] += 1
        await asyncio.sleep(WAIT_PAUSE)
    raise Refused("still busy")


async def upload(
    connection: Connection, parent: str, name: str, size: int, waits: Counter[str]
) -> Upload:
    """Send random bytes; only the time of the requests counts."""
    digest = hashlib.sha256()
    started = time.perf_counter()
    created = await patient(
        connection,
        waits,
        "POST",
        "/api/v1/uploads",
        {"name": name, "parent_id": parent, "total_size": size},
        seconds=60,
    )
    receipt = _checked(created, 201).json()
    path = "/api/v1/uploads/" + receipt["id"]
    offset = 0
    preparing = 0.0
    while offset < size:
        before = time.perf_counter()
        block = os.urandom(min(receipt["chunk_size"], size - offset))
        digest.update(block)
        preparing += time.perf_counter() - before
        answer = await patient(
            connection,
            waits,
            "PATCH",
            path,
            block,
            headers={
                "Upload-Offset": str(offset),
                "Content-Type": "application/octet-stream",
            },
            seconds=120,
        )
        _checked(answer, 204)
        offset += len(block)
    completed = await patient(
        connection, waits, "POST", path + "/complete", seconds=120
    )
    return Upload(
        name,
        digest.hexdigest(),
        size,
        _checked(completed, 202).json()["id"],
        time.perf_counter() - started - preparing,
    )


async def wait_for_jobs(
    connection: Connection, jobs: list[str], seconds: float
) -> Counter[str]:
    """The last state of each job. A job that left the live list is finished."""
    states: Counter[str] = Counter()
    deadline = time.perf_counter() + seconds
    for job in jobs:
        while True:
            state = "unknown"
            try:
                answer = await connection.request("GET", "/api/v1/jobs/" + job)
                if answer.status == 404:
                    state = "left the list"
                elif answer.status == 200:
                    state = answer.json().get("status", state)
            except FAILED:
                pass  # The server restarts; ask again until the deadline.
            if state in {"completed", "error", "cancelled", "left the list"}:
                break
            if time.perf_counter() > deadline:
                state = "not finished"
                break
            await asyncio.sleep(JOB_PAUSE)
        states[state] += 1
    return states


async def children(connection: Connection, parent: str) -> list[dict[str, Any]]:
    """Every item of one folder that the suite made."""
    items: list[dict[str, Any]] = []
    cursor = ""
    while True:
        path = f"/api/v1/nodes?limit={PAGE}&parent_id={parent}{cursor}"
        page = _checked(await connection.request("GET", path), 200).json()
        items += page["items"]
        if not page.get("next_cursor"):
            return items
        cursor = "&cursor=" + page["next_cursor"]


@dataclass(frozen=True)
class Download:
    sha256: str
    #: Until the first byte, and until the last one.
    first_byte: float
    seconds: float
    #: How often the server gave up in the middle and was asked for the rest.
    broken: int


async def download(connection: Connection, path: str) -> Download:
    """Read a whole file. After a break, go on like a download manager does."""
    digest = hashlib.sha256()
    received = broken = 0
    first_byte: float | None = None
    started = time.perf_counter()

    def keep(block: bytes) -> None:
        nonlocal received, first_byte
        if first_byte is None:
            first_byte = time.perf_counter() - started
        received += len(block)
        digest.update(block)

    while True:
        headers = {"Range": f"bytes={received}-"} if received else {}
        expected = 206 if received else 200
        try:
            answer = await connection.request(
                "GET", "/file?path=" + path, headers=headers, seconds=3600, sink=keep
            )
            if answer.status < 500:
                _checked(answer, expected)
                break
            failure: Exception = Refused(f"HTTP {answer.status}")
        except LOST as error:
            failure = error
        broken += 1
        if broken == BREAKS:
            raise failure
    seconds = time.perf_counter() - started
    return Download(digest.hexdigest(), first_byte or seconds, seconds, broken)


class Workspace:
    """One folder with everything that the suite creates, removed at the end."""

    def __init__(self, target: Target) -> None:
        self.target = target
        self.name = f"benchmark-{int(time.time())}"
        self.path = ""

    async def __aenter__(self) -> Workspace:
        self.path = await self.folder("", self.name)
        return self

    async def folder(self, parent: str, name: str) -> str:
        connection = self.target.connect()
        try:
            answer = await connection.request(
                "POST", "/api/v1/folders", {"path": parent or "/", "name": name}
            )
            _checked(answer, 200)
            identity = answer.json().get("id") or next(
                item["id"]
                for item in await children(connection, parent or "/")
                if item["name"] == name
            )
        finally:
            connection.close()
        return f"{parent}/{identity}"

    async def __aexit__(self, *_error: object) -> None:
        connection = self.target.connect()
        try:
            for action in ("trash", "delete"):
                answer = await connection.request(
                    "POST",
                    "/api/v1/nodes/bulk",
                    {"paths": [self.path], "action": action},
                    seconds=60,
                )
                _checked(answer, 200, 202)
            jobs = [row["id"] for row in answer.json()["results"] if row.get("id")]
            await wait_for_jobs(connection, jobs, 300)
        except FAILED as error:
            print(
                f"Could not remove the folder {self.name}: {error}. Move it to the "
                "Trash and delete it there."
            )
        finally:
            connection.close()

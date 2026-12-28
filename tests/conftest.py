"""Test-only coverage for isolated Python workers with file-size limits."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from coverage import Coverage

from tests.support import loop_guard
from tgdrive.core import encryption, helper_memory, sizing

# Every test runs on the same imaginary server: 2 cores and 4 GB, shared with
# MongoDB. Thread pools take their size at import, so choose it before that.
REFERENCE_SERVER = sizing.Server(cores=2, memory_bytes=4 * 1024**3, memory_shared=True)
detect_server = sizing.detect
sizing.detect = lambda: REFERENCE_SERVER

pytest.register_assert_rewrite("tests.support.browser_fixtures")

_WORKERS = frozenset(
    {
        "tgdrive.media.archive_preview_worker",
        "tgdrive.media.thumbnail_worker",
        "tgdrive.transfers.archive_worker",
        "tgdrive.transfers.torrent_worker",
    }
)
_LAUNCHER = Path(__file__).parent / "support" / "native_worker_coverage.py"


@pytest.fixture(autouse=True)
def database_off_the_event_loop():
    """Fail a test whose product code asks the database on the event loop."""
    loop_guard.take()
    yield
    calls = loop_guard.take()
    if calls:
        pytest.fail("Database calls on the event loop:\n" + "\n".join(calls))


@pytest.fixture(autouse=True)
def encryption_key(monkeypatch):
    """Give every test the key that Runtime sets at startup, and restore it."""
    monkeypatch.setattr(encryption, "_key", bytes.fromhex("e" * 64))


@pytest.fixture(autouse=True)
def reference_server(monkeypatch):
    """Forget sizes from the last test and ignore this computer's free memory."""
    monkeypatch.setattr(sizing, "_server", REFERENCE_SERVER)
    monkeypatch.setattr(sizing, "_sizes", sizing.choose(REFERENCE_SERVER))
    for memory in (helper_memory.helpers, helper_memory.torrents):
        monkeypatch.setattr(memory, "free_memory", lambda: None)


@pytest.fixture(autouse=True)
def native_worker_traces(monkeypatch):
    trace = Coverage.current()
    if trace is None or os.name != "posix":
        yield
        return

    original = asyncio.create_subprocess_exec
    readers = []
    traces = []
    mode = "branch" if trace.get_data().has_arcs() else "line"

    def collect(descriptor):
        with os.fdopen(descriptor, "rb") as stream:
            traces.append(stream.read())

    async def spawn(*command: Any, **kwargs: Any):
        if (
            len(command) < 3
            or command[:2] != (sys.executable, "-m")
            or command[2] not in _WORKERS
        ):
            return await original(*command, **kwargs)
        read_end, write_end = os.pipe()
        reader = threading.Thread(target=collect, args=(read_end,), daemon=True)
        reader.start()
        readers.append(reader)
        kwargs["pass_fds"] = (*kwargs.get("pass_fds", ()), write_end)
        try:
            return await original(
                sys.executable,
                str(_LAUNCHER),
                str(write_end),
                mode,
                *command[2:],
                **kwargs,
            )
        finally:
            os.close(write_end)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    yield
    for reader in readers:
        reader.join(timeout=5)
        assert not reader.is_alive(), "Native worker coverage pipe stayed open"
    for raw in traces:
        if raw:  # A killed process cannot flush a trace.
            data = json.loads(raw)
            if mode == "branch":
                trace.get_data().add_arcs(
                    {
                        filename: [tuple(arc) for arc in arcs]
                        for filename, arcs in data.items()
                    }
                )
            else:
                trace.get_data().add_lines(data)

"""Freed memory goes back to the server, but not too often."""

import ctypes
import subprocess
import sys

import pytest

from tgdrive.core import heap

glibc = pytest.mark.skipif(
    not hasattr(ctypes.CDLL(None), "malloc_trim"), reason="needs glibc"
)
MIB = 1024**2


def test_trimming_needs_growth_and_time(monkeypatch):
    now, size, trims = [1000.0], [100 * MIB], []
    monkeypatch.setattr(heap.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(heap, "private_bytes", lambda: size[0])
    trimmer = heap.HeapTrimmer()
    monkeypatch.setattr(trimmer, "_trim", trims.append)

    assert trimmer.trim_if_grown(pressure=False)
    now[0] += 3600
    assert not trimmer.trim_if_grown(pressure=True)  # Nothing grew.
    size[0] += 32 * MIB
    assert trimmer.trim_if_grown(pressure=False)
    size[0] += 100 * MIB
    now[0] += 20
    assert not trimmer.trim_if_grown(pressure=False)
    assert trimmer.trim_if_grown(pressure=True)
    assert len(trims) == 3


def test_trimming_waits_while_somebody_uses_a_file(monkeypatch):
    now, size, trims = [1000.0], [100 * MIB], []
    monkeypatch.setattr(heap.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(heap, "private_bytes", lambda: size[0])
    trimmer = heap.HeapTrimmer()
    monkeypatch.setattr(trimmer, "_trim", trims.append)
    assert trimmer.trim_if_grown(pressure=False)

    size[0] += 1500 * MIB
    now[0] += 600
    assert not trimmer.trim_if_grown(pressure=False, busy=True)
    assert trimmer.trim_if_grown(pressure=True, busy=True)  # Low memory comes first.
    size[0] += 1500 * MIB
    now[0] += 60
    assert trimmer.trim_if_grown(pressure=False)
    size[0] += 1500 * MIB
    now[0] += 1800
    assert trimmer.trim_if_grown(pressure=False, busy=True)  # Not forever.
    assert len(trims) == 4


def test_a_system_without_glibc_is_left_alone(monkeypatch):
    trimmer = heap.HeapTrimmer()
    monkeypatch.setattr(trimmer, "_trim", None)
    assert not trimmer.trim_if_grown(pressure=True)


@pytest.mark.parametrize("name", ["MALLOC_ARENA_MAX", "GLIBC_TUNABLES"])
def test_a_deployment_setting_wins(monkeypatch, name):
    monkeypatch.setenv(name, "4")
    assert not heap.limit_arenas(2)


@glibc
def test_freed_memory_is_returned():
    script = """
from tgdrive.core import heap
assert heap.limit_arenas(2)
trimmer = heap.HeapTrimmer()
trimmer.trim_if_grown(pressure=False)
blocks = [bytes(100_000) + b"x" for _ in range(2000)]
keep = blocks[::200]
del blocks
before = heap.private_bytes()
trimmer._trimmed_at = float("-inf")
assert trimmer.trim_if_grown(pressure=False)
print(before - heap.private_bytes())
"""
    result = subprocess.run(  # noqa: S603 - this interpreter and a fixed script
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert int(result.stdout) > 32 * MIB


def test_the_started_program_is_left_out_of_later_cleanups():
    program = """
import gc
from tgdrive.core import heap

class Node: pass

heap.settle()
kept = gc.get_freeze_count()
assert kept > 5_000 and len(gc.get_objects()) < kept / 10
# Later rubbish is still found.
node = Node()
node.itself = node
del node
assert gc.collect() >= 1 and gc.get_freeze_count() == kept
"""
    subprocess.run([sys.executable, "-c", program], check=True)  # noqa: S603

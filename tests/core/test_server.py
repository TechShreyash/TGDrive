"""Checks of the container launcher that need a separate process."""

import os
import resource
import subprocess
import sys

import pytest

from tgdrive import server

PROGRAM = """
import os, subprocess, sys
from pathlib import Path
from tgdrive.server import hide_process_secrets

def child(path):
    command = [sys.executable, "-c", f"print(len(open({path!r}, 'rb').read()) > 0)"]
    return subprocess.run(command, capture_output=True, text=True).stdout.strip()

environment = f"/proc/{os.getpid()}/environ"
print("before", child(environment))
hide_process_secrets()
print("after", child(environment))
# TGDrive still reads its own counters, and children manage their own process.
print("own status", "VmRSS" in Path("/proc/self/status").read_text())
print("child itself", child("/proc/self/environ"))
"""


@pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() == 0,
    reason="uses a Linux process setting that does not restrict root",
)
def test_child_programs_cannot_read_the_server_environment():
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", PROGRAM],
        capture_output=True,
        text=True,
        check=True,
        env={"PATH": "/usr/bin:/bin", "SECRET": "example"},
    )
    lines = result.stdout.splitlines()
    if lines[0] != "before True":
        pytest.skip("this system already hides process environments")
    assert lines[1:] == ["after ", "own status True", "child itself True"]


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        ((1024, 524288), (server.MAX_OPEN_FILES, 524288)),
        ((1024, 4096), (4096, 4096)),
        ((1024, resource.RLIM_INFINITY), (65536, resource.RLIM_INFINITY)),
        ((1048576, 1048576), None),
        ((resource.RLIM_INFINITY, resource.RLIM_INFINITY), None),
    ],
)
def test_the_server_uses_its_full_allowance_of_open_files(
    monkeypatch, limits, expected
):
    changes = []
    monkeypatch.setattr(server.resource, "getrlimit", lambda _: limits)
    monkeypatch.setattr(
        server.resource, "setrlimit", lambda _, value: changes.append(value)
    )
    server.allow_many_open_files()
    assert changes == ([expected] if expected else [])

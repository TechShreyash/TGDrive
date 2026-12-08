"""Exercise the disposable MongoDB command without a Docker daemon."""

import os
import shutil
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import pytest

BASH = shutil.which("bash")
HARNESS = Path(__file__).resolve().parents[2] / "scripts" / "with-test-mongo.sh"

pytestmark = pytest.mark.skipif(
    os.name != "posix" or BASH is None, reason="The harness requires Bash"
)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/bash
set -eu
printf '%s\\n' "$*" >> "$DOCKER_CALLS"
case "$1" in
    network) if [[ $2 == create ]]; then echo test-network; fi ;;
    create) echo test-container ;;
    start | rm) ;;
    exec)
        if [[ "$MONGO_STATE" == missing-primary && "$*" == *isWritablePrimary* ]]; then
            exit 1
        fi
        ;;
    inspect)
        if [[ "$*" == *State.Running* ]]; then
            echo false
        else
            echo '{"Status":"exited"}'
        fi
        ;;
    logs) echo 'mongod startup diagnostic' ;;
    port) echo '127.0.0.1:40297' ;;
    *) exit 99 ;;
esac
"""
    )
    docker.chmod(0o755)
    assert BASH is not None
    if sleep := shutil.which("sleep"):
        (tmp_path / "sleep").symlink_to(sleep)
    calls = tmp_path / "docker-calls"
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("DOCKER_CALLS", str(calls))
    monkeypatch.setenv("MONGO_STATE", "ready")
    return [BASH, str(HARNESS)], calls


def assert_cleanup(calls: Path) -> None:
    assert calls.read_text().splitlines()[-2:] == [
        "rm --force --volumes test-container",
        "network rm test-network",
    ]


def test_mongo_harness_limits_readiness_and_propagates_child_exit(harness):
    command, calls = harness
    result = subprocess.run(  # noqa: S603 - fixed harness with a stub Docker client
        [
            *command,
            command[0],
            "-c",
            'printf "%s\\n" "$TGDRIVE_MONGO_TESTS" "$TGDRIVE_TEST_MONGODB_URI"; '
            "exit 17",
        ],
        capture_output=True,
        text=True,
        timeout=8,
    )
    assert result.returncode == 17, result.stderr
    assert result.stdout.splitlines() == [
        "1",
        "mongodb://127.0.0.1:40297/?replicaSet=tgdrive-test&directConnection=true",
    ]
    commands = calls.read_text()
    assert "--publish 127.0.0.1::27017 --ulimit nofile=64000:64000" in commands
    assert "timeout 5s mongosh" in commands
    assert "db.hello().isWritablePrimary" in commands
    assert_cleanup(calls)


def test_mongo_harness_logs_failed_primary_before_cleanup(harness, monkeypatch):
    command, calls = harness
    monkeypatch.setenv("MONGO_STATE", "missing-primary")
    result = subprocess.run(  # noqa: S603 - fixed harness with a stub Docker client
        [*command, command[0], "-c", "echo unexpectedly-ran"],
        capture_output=True,
        text=True,
        timeout=8,
    )
    assert result.returncode == 1
    assert not result.stdout
    assert "writable primary" in result.stderr
    assert '{"Status":"exited"}' in result.stderr
    assert "mongod startup diagnostic" in result.stderr
    assert_cleanup(calls)


def test_mongo_harness_stops_command_and_cleans_up_after_term(harness, tmp_path):
    command, calls = harness
    started, stopped = tmp_path / "started", tmp_path / "stopped"
    child = """
trap 'printf stopped > "$2"; exit 0' TERM
printf '%s' "$$" > "$1"
while :; do sleep 1; done
"""
    process = subprocess.Popen(  # noqa: S603 - fixed harness with a stub Docker client
        [*command, command[0], "-c", child, "test-child", str(started), str(stopped)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 4
        while not started.exists() and process.poll() is None:
            assert time.monotonic() < deadline, "Wrapped command did not start"
            time.sleep(0.01)
        assert started.exists(), process.communicate()
        process.terminate()
        _, stderr = process.communicate(timeout=8)
        assert process.returncode == 143, stderr
        assert stopped.exists()
        assert_cleanup(calls)
    finally:
        if started.exists() and not stopped.exists():
            with suppress(ProcessLookupError):
                os.kill(int(started.read_text()), signal.SIGTERM)
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=4)

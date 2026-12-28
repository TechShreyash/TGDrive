"""The suite runs against a small drive over real HTTP, with small numbers."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from scripts.benchmark import __main__ as command
from scripts.benchmark import measure, scenarios, transfers
from scripts.benchmark.client import Target
from tests.support.benchmark_fakes import PASSWORD, FakeDrive


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv(command.PASSWORD, PASSWORD)
    monkeypatch.setattr(transfers, "WAIT_PAUSE", 0.001)
    monkeypatch.setattr(transfers, "JOB_PAUSE", 0.001)
    monkeypatch.setattr(measure, "PING_PAUSE", 0.01)
    monkeypatch.setattr(scenarios, "MIB", 256 * 1024)
    monkeypatch.setattr(scenarios, "VIEWER_BLOCK", 64 * 1024)
    monkeypatch.setattr(scenarios.random, "random", lambda: 0.0)


@pytest.fixture
async def drive():
    async with FakeDrive() as drive:
        yield drive


async def run(drive, tmp_path, *arguments: str):
    options = command.parser().parse_args(
        [
            *("run", "--private-instance", "--url", drive.url),
            *("--label", "test", "--revision", "abc", "--hardware", "synthetic"),
            *("--output", str(tmp_path / "out" / "run.json"), "--seconds", "0.05"),
            *("--people", "2", "--viewers", "2", "--small-files", "6"),
            *("--large-mib", "1", *arguments),
        ]
    )
    result = await command.measure(options)
    assert json.loads(options.output.read_text()) == result
    return {(row["scenario"], row["load"]): row for row in result["results"]}, result


async def test_a_full_run_measures_everything_and_removes_its_files(drive, tmp_path):
    folder = drive.add("films", "/", "folder")
    drive.add("one.mp4", "/" + folder, "file", b"x")
    before = set(drive.items)
    rows, result = await run(drive, tmp_path)
    assert {scenario for scenario, _ in rows} == {
        "People browsing",
        "Drive pages",
        "Changes",
        "Small uploads",
        "Large upload",
        "Large download",
        "Seeking, first byte",
        "Viewers",
    }
    assert not result["unfinished"]
    assert set(drive.items) == before
    small = rows["Small uploads", "6 files of 100 KiB"]
    assert small["requests"] == 6 and small["errors"] == {}
    assert (small["lost"], small["twice"], small["wrong_checksums"]) == (0, 0, 0)
    assert small["jobs"] == {"completed": 6}
    assert small["cpu_percent"] == 41.5 and small["memory_mib"] == 300
    for cache in ("cold", "warm"):
        assert rows["Large download", f"1 MiB, {cache}"]["checksum"] == "equal"
        assert rows["Seeking, first byte", f"{cache} cache"]["requests"] == 20
    viewers = rows["Viewers", "2 at 6 Mbps"]
    assert viewers["requests"] >= 2 and viewers["errors"] == {}
    # Only the cached copy of the suite's file is cleared, before the cold jumps.
    (cleared,) = drive.cleared
    assert cleared.startswith("copy-") and cleared[5:] not in before
    assert result["environment"] == {
        "cpu_cores": 2.0,
        "memory_mib": 4096,
        "accounts": 1,
        "files": 7,
        "folders": 3,
    }


async def test_a_result_names_no_account_address_or_password(drive, tmp_path):
    _, result = await run(
        drive, tmp_path, "--scenarios", "restart", "--restart-command", "true"
    )
    text = json.dumps(result)
    for private in ("secret-bot", "127.0.0.1", PASSWORD, "session=", "true"):
        assert private not in text


async def test_lost_doubled_and_damaged_files_are_counted(drive, tmp_path):
    drive.lose = {"small-00000.bin"}
    drive.double = {"small-00001.bin"}
    drive.damage = {"small-00002.bin", "large.bin"}
    rows, _ = await run(drive, tmp_path, "--scenarios", "small,large")
    small = rows["Small uploads", "6 files of 100 KiB"]
    assert (small["lost"], small["twice"], small["wrong_checksums"]) == (1, 1, 1)
    assert rows["Large download", "1 MiB, cold"]["checksum"] == "DIFFERENT"


async def test_nothing_is_called_cold_while_the_file_is_still_cached(drive, tmp_path):
    drive.sticky = True
    with pytest.raises(SystemExit, match="stays in the cache"):
        await run(drive, tmp_path, "--scenarios", "large,seeks")


async def test_a_busy_server_is_asked_again_and_counted(drive, tmp_path):
    drive.refuse = [("/api/v1/uploads", 429), ("/api/v1/uploads", 503)]
    rows, _ = await run(drive, tmp_path, "--scenarios", "small")
    small = rows["Small uploads", "6 files of 100 KiB"]
    assert small["busy_answers"] == {"HTTP 429": 1, "HTTP 503": 1}
    assert small["errors"] == {} and small["lost"] == 0


async def test_failed_requests_are_counted_by_kind(drive, tmp_path):
    drive.refuse = [("/api/v1/recent", 500)]
    rows, _ = await run(drive, tmp_path, "--scenarios", "catalog")
    recent = rows["Drive pages", "recent files"]
    assert recent["errors"] == {"HTTP 500": 1}
    assert recent["requests"] == 20


async def test_a_restart_checks_that_every_accepted_file_is_there(drive, tmp_path):
    marker = tmp_path / "restarted"
    program = f"from pathlib import Path; Path({str(marker)!r}).touch()"
    drive.refuse = [("/health/ready", 503)]
    rows, _ = await run(
        drive,
        tmp_path,
        *("--scenarios", "restart"),
        *("--restart-command", f'{sys.executable} -c "{program}"'),
    )
    [row] = rows.values()
    assert marker.exists()
    assert (row["lost"], row["twice"], row["wrong_checksums"]) == (0, 0, 0)
    assert row["ready_seconds"] >= 0.5


async def test_a_failed_scenario_keeps_the_other_results(drive, tmp_path):
    drive.refuse = [("/api/v1/uploads", 413)]
    rows, result = await run(drive, tmp_path, "--scenarios", "large,catalog")
    assert result["unfinished"] == {"large": "Refused"}
    assert ("Drive pages", "status") in rows
    assert not drive.items


async def test_closed_connections_are_opened_again(drive, tmp_path):
    drive.keep_open = False
    rows, _ = await run(drive, tmp_path, "--scenarios", "small")
    assert rows["Small uploads", "6 files of 100 KiB"]["errors"] == {}


async def test_a_wrong_password_or_scenario_ends_the_run(drive, tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="Unknown scenarios: nothing"):
        await run(drive, tmp_path, "--scenarios", "nothing")
    with pytest.raises(SystemExit, match="--restart-command"):
        await run(drive, tmp_path, "--scenarios", "restart")
    monkeypatch.setenv(command.PASSWORD, "wrong")
    with pytest.raises(SystemExit, match="password"):
        await run(drive, tmp_path)


def test_the_private_instance_must_be_confirmed(capsys):
    with pytest.raises(SystemExit):
        command.parser().parse_args(
            [
                "run",
                "--label",
                "a",
                "--revision",
                "b",
                "--hardware",
                "c",
                "--output",
                "d",
            ]
        )
    assert "--private-instance" in capsys.readouterr().err


@pytest.mark.parametrize("url", ["127.0.0.1:8000", "ftp://a", "http://a/drive"])
def test_only_a_plain_address_is_accepted(url):
    with pytest.raises(ValueError):
        Target(url)


def test_percentiles_are_measured_values():
    values = [float(value) for value in range(1, 101)]
    assert measure.percentile(values, 0.5) == 50
    assert measure.percentile(values, 0.95) == 95
    assert measure.percentile(values, 0.99) == 99
    assert measure.percentile([3.0], 0.99) == 3
    assert measure.percentile([], 0.5) is None


async def test_a_viewer_with_a_slow_server_has_stalls(drive, tmp_path, monkeypatch):
    # At this rate each block holds 5 ms of video, so every pause is a stall.
    monkeypatch.setattr(scenarios, "VIEWER_MBPS", 100_000)
    monkeypatch.setattr(scenarios, "VIEWER_BUFFER", 0.0)
    rows, _ = await run(drive, tmp_path, "--scenarios", "viewers")
    assert rows["Viewers", "2 at 100000 Mbps"]["stalls"] > 0


async def test_the_first_byte_is_one_of_the_file_and_not_of_the_headers():
    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 206 Partial Content\r\nContent-Length: 4\r\n\r\n")
        await writer.drain()
        await asyncio.sleep(0.1)
        writer.write(b"file")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        connection = Target(f"http://127.0.0.1:{port}").connect()
        found = await connection.request("GET", "/file")
        connection.close()
    assert found.body == b"file"
    assert found.first_byte >= 0.09

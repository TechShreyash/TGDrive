"""python -m scripts.benchmark run | grow | shrink | report | charts"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from typing import Any

from scripts.benchmark import page as speed_page
from scripts.benchmark import report
from scripts.benchmark.client import FAILED, Target
from scripts.benchmark.measure import environment
from scripts.benchmark.scenarios import SCENARIOS, Options, Run
from scripts.benchmark.transfers import Workspace

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "benchmarks" / "README.md"
SPEED = ROOT / "docs" / "speed.md"
CHARTS = ROOT / "docs" / "benchmarks" / "charts"
RESULTS = ROOT / "docs" / "benchmarks" / "results"
#: Scenarios that only run when they are named, because they take long or stop the app.
SPECIAL = {"busy", "sustained", "recovery", "restart"}
PASSWORD = "TGDRIVE_BENCHMARK_PASSWORD"  # noqa: S105 - the name of a variable


def numbers(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part]


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(
        prog="python -m scripts.benchmark",
        description="Measure a private TGDrive test instance.",
    )
    commands = main.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run scenarios and save a JSON file.")
    run.add_argument("--url", default="http://127.0.0.1:8000")
    run.add_argument(
        "--private-instance",
        action="store_true",
        required=True,
        help="Confirms that this is your own test drive, not one that people use.",
    )
    run.add_argument("--label", required=True, help="Short name of this run.")
    run.add_argument("--revision", required=True, help="Version or commit under test.")
    run.add_argument(
        "--hardware", required=True, help='For example "2 vCPU, 4 GB, MongoDB local".'
    )
    run.add_argument(
        "--load-from", default="the same server", help="Where the suite runs."
    )
    run.add_argument("--output", type=Path, required=True, help="The JSON file.")
    run.add_argument(
        "--scenarios",
        default=",".join(name for name in SCENARIOS if name not in SPECIAL),
        help="Comma-separated: " + ", ".join(SCENARIOS) + ".",
    )
    defaults = Options()
    run.add_argument("--seconds", type=float, default=defaults.seconds)
    run.add_argument("--people", type=numbers, default=defaults.people)
    run.add_argument("--viewers", type=numbers, default=defaults.viewers)
    run.add_argument("--cold-viewers", type=numbers, default=defaults.cold_viewers)
    run.add_argument("--small-files", type=int, default=defaults.small_files)
    run.add_argument("--large-mib", type=int, default=defaults.large_mib)
    run.add_argument("--several-files", type=int, default=defaults.several_files)
    run.add_argument("--several-mib", type=int, default=defaults.several_mib)
    run.add_argument("--rest-seconds", type=float, default=defaults.rest_seconds)
    run.add_argument(
        "--sustained-seconds", type=float, default=defaults.sustained_seconds
    )
    run.add_argument(
        "--recovery-seconds", type=numbers, default=defaults.recovery_seconds
    )
    run.add_argument(
        "--restart-command",
        default="",
        help='Needed for "restart", for example "docker compose restart app".',
    )
    grow = commands.add_parser("grow", help="Fill a test database with rows.")
    grow.add_argument("items", type=int)
    commands.add_parser("shrink", help="Remove those rows again.")
    page = commands.add_parser("report", help="Write the tables of the page.")
    page.add_argument("files", type=Path, nargs="*")
    page.add_argument("--page", type=Path, default=PAGE)
    commands.add_parser("charts", help="Draw the charts and tables of docs/speed.md.")
    return main


async def measure(options: argparse.Namespace) -> dict[str, Any]:
    names = options.scenarios.split(",")
    if unknown := set(names) - SCENARIOS.keys():
        raise SystemExit(f"Unknown scenarios: {', '.join(sorted(unknown))}")
    if "restart" in names and not options.restart_command:
        raise SystemExit("The restart scenario needs --restart-command.")
    target = Target(options.url)
    await target.login(os.environ.get(PASSWORD) or getpass("Password of the drive: "))
    chosen = Options(
        seconds=options.seconds,
        people=options.people,
        viewers=options.viewers,
        cold_viewers=options.cold_viewers,
        small_files=options.small_files,
        large_mib=options.large_mib,
        several_files=options.several_files,
        several_mib=options.several_mib,
        rest_seconds=options.rest_seconds,
        sustained_seconds=options.sustained_seconds,
        recovery_seconds=options.recovery_seconds,
        restart_command=options.restart_command,
    )
    started = datetime.now(UTC)
    about = {
        "label": options.label,
        "date": f"{started:%Y-%m-%d}",
        "revision": options.revision,
        "hardware": options.hardware,
        "load_from": options.load_from,
    }
    found = await environment(target)
    results: list[dict[str, Any]] = []
    unfinished: dict[str, str] = {}
    # The command can name a host or a container, so the file never keeps it.
    kept = {k: v for k, v in asdict(chosen).items() if k != "restart_command"}
    try:
        async with Workspace(target) as space:
            run = Run(target, chosen, space, results)
            for name in names:
                try:
                    await SCENARIOS[name](run)
                except FAILED as error:
                    unfinished[name] = type(error).__name__
                    print(f"{name} did not finish: {error}")
    finally:
        # An interrupted run keeps what it measured so far.
        result = report.build(about, found, results, kept, unfinished)
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(json.dumps(result, indent=2) + "\n", "utf-8")
        print(f"Saved {options.output}")
    return result


def main(arguments: list[str] | None = None) -> None:
    options = parser().parse_args(arguments)
    if options.command == "run":
        if asyncio.run(measure(options))["unfinished"]:
            raise SystemExit(1)
        return
    if options.command == "report":
        files = options.files or RESULTS.glob("*.json")
        report.write_page(options.page, report.load(files))
        print(f"Updated {options.page}")
        return
    if options.command == "charts":
        speed_page.write(SPEED, CHARTS, report.load(RESULTS.glob("*.json")))
        print(f"Updated {SPEED} and {CHARTS}")
        return
    from scripts.benchmark import synthetic

    client, database = synthetic.open_test_database(*synthetic.connection_settings())
    try:
        if options.command == "grow":
            print(f"Added {synthetic.grow(database, options.items)} rows.")
        else:
            print(f"Removed {synthetic.shrink(database)} rows.")
    finally:
        client.close()


if __name__ == "__main__":
    main()

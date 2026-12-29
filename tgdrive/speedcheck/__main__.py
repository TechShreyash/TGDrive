"""``python -m tgdrive.speedcheck``: measure the running TGDrive from its server.

The command only asks the app on this machine and prints the answer. It opens no
Telegram session and no database connection of its own.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from tgdrive.speedcheck.local_access import local_token
from tgdrive.speedcheck.report import to_markdown, to_text

LOCAL_PATH = "/api/v1/speedcheck/local"
POLL_SECONDS = 1.0
# The app ends a check much earlier, also with many accounts; this ends a dead wait.
LONGEST_SECONDS = 1800.0
NOTICE = (
    "This takes {takes}. It tests the connection of each Telegram account alone, for "
    "about {seconds:g} seconds, with random data that it removes again. In total it "
    "moves at most {most} each way. TGDrive stays usable, but transfers can be slower "
    "during the check."
)


class CheckFailed(Exception):
    """A reason that the person at the terminal can act on."""


class LocalApp:
    """The TGDrive app that runs on this machine."""

    def __init__(self, port: int, token: str) -> None:
        self._port, self._token = port, token

    def ask(self, method: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=60)
        headers = {"Authorization": f"Bearer {self._token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(
                method, LOCAL_PATH, None if body is None else json.dumps(body), headers
            )
            response = connection.getresponse()
            content = response.read()
        except OSError, http.client.HTTPException:
            raise CheckFailed(
                f"TGDrive does not answer on port {self._port} of this machine. Run "
                "this command where TGDrive runs, for example with "
                "“docker compose exec app python -m tgdrive.speedcheck”."
            ) from None
        finally:
            connection.close()
        try:
            answer = json.loads(content)
        except ValueError:
            answer = {}
        if response.status >= 400:
            raise CheckFailed(
                str(answer.get("detail") or f"TGDrive answered {response.status}.")
            )
        return answer


def follow(app: LocalApp, *, telegram: bool, small: bool) -> dict[str, Any]:
    """Start a check, name each step, and return the finished report."""
    if telegram:
        limits = app.ask("GET")["limits"]["small" if small else "normal"]
        print(NOTICE.format(**limits), file=sys.stderr)
    state = app.ask("POST", {"action": "start", "telegram": telegram, "small": small})
    shown, ends = "", time.monotonic() + LONGEST_SECONDS
    try:
        while state["phase"] == "running":
            if state["step"] != shown:
                shown = state["step"]
                print(
                    f"[{state['steps_done'] + 1}/{max(1, state['steps'])}] {shown}",
                    file=sys.stderr,
                )
            if time.monotonic() > ends:
                raise CheckFailed("The check did not end. See the server log.")
            time.sleep(POLL_SECONDS)
            state = app.ask("GET")
    except KeyboardInterrupt:
        print("Stopping and removing the test files…", file=sys.stderr)
        app.ask("POST", {"action": "cancel"})
        raise CheckFailed("The check was stopped.") from None
    if state["phase"] != "finished" or state["report"] is None:
        raise CheckFailed(state["detail"] or "The check did not finish.")
    return state["report"]


def parse(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m tgdrive.speedcheck",
        description="Find the slowest part of this TGDrive server.",
    )
    parser.add_argument(
        "--no-telegram",
        action="store_true",
        help="leave out the test uploads and downloads",
    )
    parser.add_argument(
        "--small", action="store_true", help="measure for a shorter time (less exact)"
    )
    parser.add_argument(
        "--format",
        choices=("text", "markdown", "json"),
        default="text",
        help="how to print the result (default: text)",
    )
    parser.add_argument(
        "--port", type=int, default=8000, help="port of the app (default: 8000)"
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("DATA_DIR") or "data"),
        help="TGDrive's data directory (default: DATA_DIR)",
    )
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    options = parse(arguments)
    try:
        with local_token(options.data_dir) as token:
            report = follow(
                LocalApp(options.port, token),
                telegram=not options.no_telegram,
                small=options.small,
            )
    except CheckFailed as error:
        print(error, file=sys.stderr)
        return 1
    except OSError:
        print(
            f"Cannot write in {options.data_dir}. Run this command as the user of "
            "TGDrive and pass its data directory with --data-dir.",
            file=sys.stderr,
        )
        return 1
    if options.format == "json":
        print(json.dumps(report, indent=2))
    elif options.format == "markdown":
        print(to_markdown(report), end="")
    else:
        print(to_text(report), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())

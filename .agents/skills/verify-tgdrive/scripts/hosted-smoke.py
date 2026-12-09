#!/usr/bin/env python3
"""Verify TGDrive readiness and owner navigation on an approved hosted instance."""

import argparse
import os
import re
import sys
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import urlsplit

from playwright.sync_api import Error, expect, sync_playwright


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=("doctor", "logs"))
    parser.add_argument("--url", required=True, help="Approved HTTPS origin")
    parser.add_argument(
        "--revision", required=True, help="Verified deployed Git commit"
    )
    args = parser.parse_args()

    target = urlsplit(args.url)
    if (
        target.scheme != "https"
        or not target.hostname
        or target.username is not None
        or target.path not in ("", "/")
        or target.query
        or target.fragment
    ):
        parser.error("--url must be an HTTPS origin without credentials")
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        parser.error("--revision must be the full verified commit SHA")
    origin = f"https://{target.netloc}"
    stage = "readiness"
    with sync_playwright() as engine:
        try:
            request = engine.request.new_context(base_url=origin)
            try:
                ready = request.get("/health/ready", max_redirects=0, timeout=15_000)
                if ready.status != 200 or ready.json().get("status") != "ok":
                    raise SystemExit(f"TGDrive is not ready (HTTP {ready.status}).")
            finally:
                request.dispose()
            password = os.environ.get("TGDRIVE_VERIFY_PASSWORD")
            if password is None:
                password = (
                    getpass("TGDrive owner password: ")
                    if sys.stdin.isatty()
                    else sys.stdin.readline().rstrip("\r\n")
                )
            if not password:
                raise SystemExit("Provide the approved owner password privately.")

            stage = "owner sign-in"
            browser = engine.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 960})
                page.goto(origin + "/", timeout=20_000, wait_until="domcontentloaded")
                if not page.url.startswith(origin + "/"):
                    raise SystemExit(
                        "The sign-in page redirected away from the approved origin."
                    )
                sign_in = page.locator("#login-dialog")
                expect(sign_in).to_be_visible()
                page.get_by_label("Password", exact=True).fill(password)
                sign_in.get_by_role("button", name="Log in", exact=True).click()
                expect(sign_in).not_to_be_visible()
                logs = page.get_by_role("link", name="Logs", exact=True)
                expect(logs).to_be_visible()
                print(f"TGDrive is ready and owner sign-in passed for {args.revision}.")

                if args.check == "logs":
                    stage = "owner Logs"
                    root = Path("cache/browser-e2e")
                    root.mkdir(parents=True, exist_ok=True)
                    proof = Path(mkdtemp(prefix="hosted-logs-", dir=root))
                    print(f"Evidence directory: {proof}")
                    logs.screenshot(path=proof / "before.png")
                    steps = proof / "steps.txt"
                    steps.write_text(
                        f"UTC: {datetime.now(UTC).isoformat()}\n"
                        f"Deployment revision: {args.revision}\n"
                        "Ready, signed in, and owner navigation visible.\n"
                        "Action: open Logs from owner navigation.\n",
                        encoding="utf-8",
                    )
                    logs_url = origin + "/api/v1/logs"
                    with page.expect_response(
                        lambda response: (
                            response.request.method == "GET"
                            and response.url.split("?", 1)[0] == logs_url
                        ),
                        timeout=15_000,
                    ) as read:
                        logs.click()
                    heading = page.get_by_role("heading", name="Logs", exact=True)
                    expect(heading).to_be_visible()
                    expect(
                        page.get_by_role("searchbox", name="Search logs")
                    ).to_be_visible()
                    if read.value.status != 200:
                        raise SystemExit(
                            f"Logs read returned HTTP {read.value.status}."
                        )
                    heading.screenshot(path=proof / "after.png")
                    with steps.open("a", encoding="utf-8") as record:
                        record.write(
                            "Passed: Logs heading and Search logs visible.\n"
                            "GET /api/v1/logs returned HTTP 200.\n"
                        )
                    print("Owner Logs navigation passed.")
            finally:
                browser.close()
        except AssertionError, Error, ValueError:
            raise SystemExit(f"TGDrive check stopped during {stage}.") from None


if __name__ == "__main__":
    main()

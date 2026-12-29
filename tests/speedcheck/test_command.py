"""The command asks the running app, shows progress, and never prints its token."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tgdrive.speedcheck import __main__ as command
from tgdrive.speedcheck.local_access import TOKEN_FILE, token_matches
from tgdrive.speedcheck.report import build_report, measured
from tgdrive.speedcheck.sizes import limits

REPORT = build_report(
    [measured("database_answer", 64)],
    version="2.3.0",
    finished_at="2026-12-27 10:00 UTC",
    seconds=60,
    small=False,
    busy=False,
    environment={"MongoDB": "8.0.4"},
)


# What the command asks for before it starts a check with Telegram.
BEFORE = (200, {"limits": limits(30)})


def state(phase, step="", report=None, detail=""):
    return {
        "phase": phase,
        "step": step,
        "steps_done": 0,
        "steps": 3,
        "detail": detail,
        "report": report,
    }


@pytest.fixture
def app(tmp_path, monkeypatch):
    """A tiny HTTP server that plays the app; tests set its answers."""
    monkeypatch.setattr(command, "POLL_SECONDS", 0.001)

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            size = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(size)) if size else None
            token = self.headers["Authorization"].removeprefix("Bearer ")
            server.tokens.add(token)
            server.asked.append((self.command, body, token_matches(tmp_path, token)))
            status, value = server.answers.pop(0)
            content = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        do_GET = do_POST = answer

        def log_message(self, format, *args):
            pass

    class Server(HTTPServer):
        def __init__(self):
            super().__init__(("127.0.0.1", 0), Handler)
            self.answers: list[tuple[int, dict]] = []
            self.asked: list[tuple[str, dict | None, bool]] = []
            self.tokens: set[str] = set()

        def run(self, *arguments):
            port = str(self.server_address[1])
            return command.main(
                ["--port", port, "--data-dir", str(tmp_path), *arguments]
            )

    server = Server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_a_finished_check_prints_the_result(app, tmp_path, capsys):
    app.answers = [
        BEFORE,
        (202, state("running", "Asking MongoDB")),
        (200, state("running", "Sending to Telegram")),
        (200, state("finished", report=REPORT)),
    ]
    assert app.run() == 0
    output = capsys.readouterr()
    assert "MongoDB answer" in output.out and "Run MongoDB on the same" in output.out
    assert "[1/3] Asking MongoDB" in output.err
    assert "This takes about 5 minutes." in output.err
    assert "at most 3.5 GB each way" in output.err
    assert app.asked[1] == (
        "POST",
        {"action": "start", "telegram": True, "small": False},
        True,
    )
    assert all(valid for _, _, valid in app.asked)
    [token] = app.tokens
    assert token not in output.out + output.err
    assert not (tmp_path / TOKEN_FILE).exists()


@pytest.mark.parametrize(
    ("form", "start"), [("json", "{"), ("markdown", "# TGDrive speed check")]
)
def test_the_result_can_be_saved(app, capsys, form, start):
    app.answers = [(202, state("finished", report=REPORT))]
    assert app.run("--format", form, "--no-telegram", "--small") == 0
    output = capsys.readouterr()
    assert output.out.startswith(start)
    assert "MiB" not in output.err
    assert app.asked[0][1] == {"action": "start", "telegram": False, "small": True}
    if form == "json":
        assert json.loads(output.out) == REPORT


@pytest.mark.parametrize(
    ("answers", "words"),
    [
        ([(409, {"detail": "A speed check is already running."})], "already running"),
        ([(500, {})], "answered 500"),
        ([(202, state("failed", detail="No space."))], "No space."),
        ([(202, state("cancelled"))], "did not finish"),
    ],
)
def test_a_refusal_or_failure_is_explained(app, tmp_path, capsys, answers, words):
    app.answers = [BEFORE, *answers]
    assert app.run() == 1
    output = capsys.readouterr()
    assert words in output.err and not output.out
    assert not (tmp_path / TOKEN_FILE).exists()


def test_ctrl_c_stops_the_check(app, capsys, monkeypatch):
    def interrupted(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(command.time, "sleep", interrupted)
    app.answers = [
        BEFORE,
        (202, state("running", "Asking MongoDB")),
        (200, state("cancelled")),
    ]
    assert app.run() == 1
    assert app.asked[-1][1] == {"action": "cancel"}
    assert "stopped" in capsys.readouterr().err


def test_no_running_app_and_no_data_directory_are_explained(tmp_path, capsys):
    arguments = ["--port", "1", "--data-dir", str(tmp_path)]
    assert command.main(arguments) == 1
    assert "does not answer on port 1" in capsys.readouterr().err
    assert command.main(["--data-dir", str(tmp_path / "missing")]) == 1
    assert "--data-dir" in capsys.readouterr().err

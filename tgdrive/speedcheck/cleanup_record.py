"""Remember on disk what a speed check still has to remove.

The record exists only while a check runs or its test messages are not removed yet.
It is saved before Telegram can publish a message, so a crash at any moment leaves
enough to find that message again.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any, TypedDict

RECORD_FILE = "speedcheck-cleanup.json"
TEMPORARY_FOLDER = "speedcheck"
MAX_MESSAGES = 64
# A message that cannot be removed after this many tries is given up.
MAX_ATTEMPTS = 10


class TestMessage(TypedDict):
    account: str
    random_id: int
    # None while Telegram has not said which message it made.
    message_id: int | None


class CleanupRecord:
    """All methods that write block; call them from a worker thread."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / RECORD_FILE
        self.channel: int | None = None
        self.messages: list[TestMessage] = []
        self.attempts = 0
        self._lock = threading.Lock()

    def load(self) -> bool:
        """Read what an earlier check left; False when there is nothing."""
        try:
            saved: dict[str, Any] = json.loads(self.path.read_text())
            channel, attempts = saved["channel"], saved["attempts"]
            messages = [
                TestMessage(
                    account=str(row["account"]),
                    random_id=int(row["random_id"]),
                    message_id=(
                        None if row["message_id"] is None else int(row["message_id"])
                    ),
                )
                for row in saved["messages"][:MAX_MESSAGES]
            ]
        except FileNotFoundError:
            return False
        except OSError, ValueError, KeyError, TypeError:
            # Only a damaged disk can do this. Nothing in it can be used.
            channel, attempts, messages = None, 0, []
        self.channel = channel if isinstance(channel, int) else None
        self.attempts = attempts if isinstance(attempts, int) else 0
        self.messages = messages
        return True

    def begin(self, channel: int) -> None:
        self.channel, self.messages, self.attempts = channel, [], 0
        self.save()

    def sending(self, account: str, random_id: int) -> None:
        """Call this before Telegram gets the request that makes the message."""
        with self._lock:
            if len(self.messages) >= MAX_MESSAGES:
                raise RuntimeError("Too many test messages")
            self.messages.append(
                TestMessage(account=account, random_id=random_id, message_id=None)
            )
        self.save()

    def sent(self, random_id: int, message_id: int) -> None:
        with self._lock:
            for row in self.messages:
                if row["random_id"] == random_id:
                    row["message_id"] = message_id
        self.save()

    def keep_only(self, messages: list[TestMessage]) -> None:
        with self._lock:
            self.messages = messages
        self.save()

    def save(self) -> None:
        """Replace the file in one step and wait until the disk has it."""
        with self._lock:
            content = json.dumps(
                {
                    "channel": self.channel,
                    "attempts": self.attempts,
                    "messages": self.messages,
                }
            )
            temporary = self.path.with_suffix(".tmp")
            temporary.unlink(missing_ok=True)
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w") as target:
                target.write(content)
                target.flush()
                os.fsync(target.fileno())
            os.replace(temporary, self.path)
            with suppress(OSError):
                directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)

    def remove(self) -> None:
        with self._lock:
            self.path.unlink(missing_ok=True)


def prepare_folder(parent: Path) -> Path:
    """An empty private folder for test files, without what an old check left."""
    folder = parent / TEMPORARY_FOLDER
    remove_folder(parent)
    folder.mkdir(mode=0o700, parents=True)
    return folder


def remove_folder(parent: Path) -> None:
    folder = parent / TEMPORARY_FOLDER
    if folder.is_symlink():
        folder.unlink()
    else:
        shutil.rmtree(folder, ignore_errors=True)

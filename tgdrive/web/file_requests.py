"""Bounded delivery status for the ranges owned by one file viewer."""

import math
import time
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, TypedDict

FileIdentity = tuple[int, int, int]
MAX_TRACKED_VIEWERS = 4096
MAX_RANGES_PER_VIEWER = 8


class FileRequestProgress(TypedDict):
    phase: str | None
    code: str | None
    retry_at: float | None
    # Whether TGDrive had bytes to send. A viewer that failed without any lost
    # its connection; with them, the browser could not show the file.
    started: bool


class FileRequests:
    def __init__(self) -> None:
        self._viewers: OrderedDict[
            tuple[str, FileIdentity], OrderedDict[str, FileRequestProgress]
        ] = OrderedDict()

    def begin(
        self, request_id: str, file: FileIdentity, byte_range: str
    ) -> FileRequestProgress:
        key = request_id, file
        ranges = self._viewers.setdefault(key, OrderedDict())
        self._viewers.move_to_end(key)
        progress: FileRequestProgress = {
            "phase": "checking_file",
            "code": None,
            "retry_at": None,
            "started": False,
        }
        ranges[byte_range] = progress
        ranges.move_to_end(byte_range)
        if len(ranges) > MAX_RANGES_PER_VIEWER:
            ranges.popitem(last=False)
        if len(self._viewers) > MAX_TRACKED_VIEWERS:
            self._viewers.popitem(last=False)
        return progress

    def status(
        self,
        request_id: str,
        file: FileIdentity,
        estimate: Callable[[str], dict[str, Any] | None] | None,
    ) -> dict[str, Any]:
        ranges = self._viewers.get((request_id, file))
        queue = estimate(request_id) if ranges and callable(estimate) else None
        now = time.monotonic()
        retry_at = 0.0
        code = error_code = None
        phases = set()
        for progress in ranges.values() if ranges else ():
            phase = progress["phase"]
            deadline = progress["retry_at"]
            if phase == "retry_wait":
                if deadline is not None and deadline > max(retry_at, now):
                    retry_at, code = deadline, progress["code"]
            elif phase is not None:
                phases.add(phase)
                if phase == "error":
                    error_code = progress["code"] or error_code

        phase = next(
            (
                value
                for value in ("receiving", "checking_file", "error")
                if value in phases
            ),
            None,
        )
        if retry_at:
            phase = "retry_wait"
        elif phase == "error":
            code = error_code
        elif (
            queue
            and queue.get("queued_operations")
            and not queue.get("active_operations")
            and phase in {"checking_file", "receiving"}
        ):
            phase = "waiting_for_telegram"
        return {
            "queue": queue,
            "size": file[2],
            "phase": phase,
            "code": code,
            "retry_after": math.ceil(retry_at - now) if retry_at else None,
            "started": any(progress["started"] for progress in ranges.values())
            if ranges
            else False,
        }

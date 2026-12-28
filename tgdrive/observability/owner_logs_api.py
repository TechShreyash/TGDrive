"""Read the owner's local timeline without requiring a live provider."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any, TypedDict

from fastapi import FastAPI, HTTPException, Request, Response

from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs import LogEvent, OwnerLogs
from tgdrive.web.demo_access import session_access


class LogEventResponse(LogEvent):
    summary: str
    support_text: str

    @classmethod
    def of(cls, event: LogEvent) -> LogEventResponse:
        summary, next_step = event.describe()
        fields: dict[str, Any] = {
            name: getattr(event, name) for name in LogEvent.model_fields
        }
        fields["next_step"] = next_step
        return cls(
            **fields, summary=summary, support_text=event.format_support_details()
        )


class LogResponse(TypedDict):
    events: list[LogEventResponse]
    oldest_at: float | None


def log_operation(operation: SystemOperation):
    """Record the outcome of an explicitly selected owner action.

    A route that finds nothing to change calls ``skip_operation_log``.
    """

    async def record(request: Request) -> AsyncIterator[None]:
        access = session_access(request)
        logs: OwnerLogs | None = getattr(request.app.state, "owner_logs", None)
        if logs is None or not access["authenticated"] or access["demo_read_only"]:
            yield
            return
        try:
            yield
        except Exception:
            logs.record_system(operation, "Failed")
            raise
        else:
            if not getattr(request.state, "skip_operation_log", False):
                logs.record_system(operation, "Completed")

    return record


def skip_operation_log(request: Request) -> None:
    request.state.skip_operation_log = True


def register_owner_logs(app: FastAPI, logs: OwnerLogs) -> None:
    app.state.owner_logs = logs

    @app.get("/api/v1/logs")
    async def owner_logs(request: Request, response: Response) -> LogResponse:
        access = session_access(request)
        if not access["authenticated"]:
            raise HTTPException(401, "Not authenticated")
        if access["demo_read_only"]:
            raise HTTPException(403, "Logs are available to the owner.")
        response.headers["Cache-Control"] = "private, no-store"
        try:
            await logs.flush()
            snapshot = await asyncio.to_thread(logs.read)
        except OSError:
            raise HTTPException(503, "Logs could not be read. Try again.") from None
        return {
            "events": [LogEventResponse.of(event) for event in snapshot["events"]],
            "oldest_at": snapshot["oldest_at"],
        }

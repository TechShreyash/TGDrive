"""Read the owner's local timeline without requiring a live provider."""

import asyncio

from fastapi import FastAPI, HTTPException, Request, Response

from tgdrive.observability.owner_logs import LogSnapshot, OwnerLogs
from tgdrive.web.demo_access import session_access


def register_owner_logs(app: FastAPI, logs: OwnerLogs) -> None:
    @app.get("/api/v1/logs")
    async def owner_logs(request: Request, response: Response) -> LogSnapshot:
        access = session_access(request)
        if not access["authenticated"]:
            raise HTTPException(401, "Not authenticated")
        if access["demo_read_only"]:
            raise HTTPException(403, "Logs are available to the owner.")
        response.headers["Cache-Control"] = "private, no-store"
        try:
            await logs.flush()
            return await asyncio.to_thread(logs.read)
        except OSError:
            raise HTTPException(503, "Logs could not be read. Try again.") from None

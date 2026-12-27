"""FastAPI routes for owner-started thumbnail regeneration."""

from __future__ import annotations

from typing import Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from tgdrive.media.port import MediaUnavailableError
from tgdrive.media.preview_retry import PreviewRetry
from tgdrive.media.thumbnail_rebuild import ThumbnailRebuild


class RebuildRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]
    mode: Literal["missing_or_failed", "force"] = "missing_or_failed"


def register_thumbnail_routes(app, settings, require_admin):
    manager = ThumbnailRebuild(
        settings, lambda: app.state.runtime, app.state.thumbnails
    )
    app.state.thumbnail_rebuild = manager
    app.state.preview_retry = PreviewRetry(settings, lambda: app.state.runtime, manager)
    dependencies = [Depends(require_admin)]

    @app.get("/api/v1/settings/thumbnails/rebuild", dependencies=dependencies)
    async def status():
        return manager.snapshot()

    @app.post(
        "/api/v1/settings/thumbnails/rebuild",
        dependencies=dependencies,
        status_code=202,
    )
    async def start(body: RebuildRequest):
        try:
            return await manager.start(mode=body.mode)
        except MediaUnavailableError as error:
            raise HTTPException(503, str(error)) from None

    @app.post("/api/v1/settings/thumbnails/rebuild/pause", dependencies=dependencies)
    async def pause():
        return await manager.pause()

    @app.post("/api/v1/settings/thumbnails/rebuild/resume", dependencies=dependencies)
    async def resume():
        try:
            return await manager.resume()
        except MediaUnavailableError as error:
            raise HTTPException(503, str(error)) from None

    @app.post("/api/v1/settings/thumbnails/rebuild/cancel", dependencies=dependencies)
    async def cancel():
        return await manager.cancel()

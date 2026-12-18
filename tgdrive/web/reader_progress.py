"""Owner-only, ordered video and PDF reading progress routes."""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import Depends, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from tgdrive.core.concurrency import owned_worker
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.reader_progress import (
    MAX_PDF_PAGES,
    MAX_SEQUENCE,
    MAX_SUMMARY_FILES,
    PROGRESS_SPECS,
    SAVE_INTERVAL_SECONDS,
    SESSION_PATTERN,
    ReaderKind,
    ReaderProgressError,
    page_record,
    position_record,
)
from tgdrive.web.demo_access import is_demo_restricted

_worker = owned_worker

FileId = Annotated[str, Path(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
FileIdValue = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
]
Generation = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class BeginProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_generation: Generation | None = None


class ProgressSummaries(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    kind: ReaderKind = "video"
    file_ids: list[FileIdValue] = Field(max_length=MAX_SUMMARY_FILES)


class SaveVideoProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    session_id: str = Field(pattern="^" + SESSION_PATTERN + "$")
    sequence: int = Field(gt=0, le=MAX_SEQUENCE)
    position_seconds: float = Field(ge=0)
    duration_seconds: float = Field(gt=0)
    final: bool = False

    @model_validator(mode="after")
    def within_duration(self) -> SaveVideoProgress:
        position_record(self.position_seconds, self.duration_seconds, 0)
        return self


class SavePdfProgress(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(pattern="^" + SESSION_PATTERN + "$")
    sequence: int = Field(gt=0, le=MAX_SEQUENCE)
    page_number: int = Field(ge=1, le=MAX_PDF_PAGES)
    page_count: int = Field(ge=1, le=MAX_PDF_PAGES)
    final: bool = False

    @model_validator(mode="after")
    def within_document(self) -> SavePdfProgress:
        page_record(self.page_number, self.page_count, 0)
        return self


def register_reader_progress_routes(app, *, require_admin, get_store) -> None:
    """Register unified reader progress endpoints parameterized by reader kind."""
    admin_dependency = Depends(require_admin)

    async def owner(request: Request, _access=admin_dependency) -> None:
        if is_demo_restricted(request) or "auth" in request.query_params:
            spec = PROGRESS_SPECS.get(request.query_params.get("kind") or "video")  # type: ignore[arg-type]
            label = "Video" if spec is None or spec.kind == "video" else "PDF"
            prefix = spec.code_prefix if spec is not None else "VIDEO_PROGRESS"
            raise SettingsProblem(
                f"{label} progress requires owner access; "
                "share and public-demo views use local progress.",
                code=f"{prefix}_OWNER_ONLY",
                status=403,
            )

    admin = [Depends(owner)]

    @app.exception_handler(ReaderProgressError)
    async def progress_error(_request: Request, error: ReaderProgressError):
        headers = {"Cache-Control": "no-store"}
        body: dict[str, object] = {"detail": str(error), "code": error.code}
        if error.retry_after is not None:
            headers["Retry-After"] = str(error.retry_after)
            body["retry_after"] = error.retry_after
        return JSONResponse(body, status_code=error.status, headers=headers)

    @app.get("/api/v1/files/{file_id}/progress", dependencies=admin)
    async def read(
        file_id: FileId,
        kind: Annotated[ReaderKind, Query()],
        request: Request,
    ):
        value = await asyncio.to_thread(
            get_store(request).reader_progress, file_id, kind
        )
        return JSONResponse({"progress": value}, headers={"Cache-Control": "no-store"})

    @app.post("/api/v1/progress/summaries", dependencies=admin)
    async def summaries(payload: ProgressSummaries, request: Request):
        values = await asyncio.to_thread(
            get_store(request).progress_summaries, payload.file_ids, payload.kind
        )
        return JSONResponse({"progress": values}, headers={"Cache-Control": "no-store"})

    @app.get("/api/v1/files/{file_id}/progress/session", dependencies=admin)
    async def generation(
        file_id: FileId,
        kind: Annotated[ReaderKind, Query()],
        request: Request,
    ):
        value = await asyncio.to_thread(
            get_store(request).reader_progress_generation, file_id, kind
        )
        return JSONResponse(
            {"generation": value}, headers={"Cache-Control": "no-store"}
        )

    @app.post("/api/v1/files/{file_id}/progress/session", dependencies=admin)
    async def begin(
        file_id: FileId,
        kind: Annotated[ReaderKind, Query()],
        payload: BeginProgress,
        request: Request,
    ):
        if "expected_generation" not in payload.model_fields_set:
            spec = PROGRESS_SPECS[kind]
            raise ReaderProgressError(
                "Reopen this file to check for newer progress.",
                code=f"{spec.code_prefix}_REOPEN_REQUIRED",
            )
        value = await _worker(
            get_store(request).begin_reader_progress,
            file_id,
            payload.expected_generation,
            kind=kind,
        )
        return JSONResponse(
            value | {"save_interval_seconds": SAVE_INTERVAL_SECONDS},
            headers={"Cache-Control": "no-store"},
        )

    @app.put("/api/v1/files/{file_id}/progress", dependencies=admin)
    async def save(
        file_id: FileId,
        kind: Annotated[ReaderKind, Query()],
        payload: SaveVideoProgress | SavePdfProgress,
        request: Request,
    ):
        if kind == "video":
            if not isinstance(payload, SaveVideoProgress):
                raise RequestValidationError(
                    [
                        {
                            "loc": ("body",),
                            "msg": "Expected video progress payload",
                            "type": "value_error",
                        }
                    ]
                )
            values: tuple[float, float] | tuple[int, int] = (
                payload.position_seconds,
                payload.duration_seconds,
            )
        else:
            if not isinstance(payload, SavePdfProgress):
                raise RequestValidationError(
                    [
                        {
                            "loc": ("body",),
                            "msg": "Expected PDF progress payload",
                            "type": "value_error",
                        }
                    ]
                )
            values = (payload.page_number, payload.page_count)
        value = await _worker(
            get_store(request).save_reader_progress,
            file_id,
            payload.session_id,
            payload.sequence,
            values,
            kind=kind,
            final=payload.final,
        )
        return JSONResponse({"progress": value}, headers={"Cache-Control": "no-store"})

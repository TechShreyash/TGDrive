"""Receive the one-shot multipart upload directly in the staging area.

Starlette spools an uploaded file to the system's temporary directory first. Copying
it from there into staging would write every byte twice.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Coroutine
from contextlib import aclosing
from pathlib import Path
from typing import IO, Any, cast

from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute
from starlette.datastructures import FormData, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from tgdrive.transfers.staging import INCOMING_DIRECTORY


class IncomingFile:
    """A file in the incoming directory, deleted on close unless it was moved.

    ``UploadFile`` runs every method in a thread. The file is created by the first
    of them that needs it.
    """

    def __init__(self, directory: Path) -> None:
        self._path: Path | None = directory / f"{secrets.token_hex(16)}.part"
        self._file: IO[bytes] | None = None
        self.closed = False

    def _open(self) -> IO[bytes]:
        if self.closed:
            raise ValueError("I/O operation on closed file")
        if self._file is None:
            assert self._path is not None
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self._path.open("x+b")
        return self._file

    def write(self, data: bytes) -> int:
        return self._open().write(data)

    def read(self, size: int = -1) -> bytes:
        return self._open().read(size)

    def seek(self, offset: int) -> int:
        return self._open().seek(offset)

    def move_to(self, target: Path) -> int:
        """Give the complete file its name in staging; returns its descriptor."""
        file = self._open()
        file.flush()
        if self._path is None or target.exists():
            raise FileExistsError(target)
        self._path.rename(target)
        self._path = None
        return file.fileno()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if self._file is None:
            return
        try:
            self._file.close()  # Can fail on a full disk.
        finally:
            if self._path is not None:
                self._path.unlink(missing_ok=True)


class _StagedParser(MultiPartParser):
    directory: Path

    def on_headers_finished(self) -> None:
        super().on_headers_finished()
        upload = self._current_part.file
        if upload is not None:
            upload.file.close()  # Still empty and in memory.
            file = cast(Any, IncomingFile(self.directory))
            self._current_part.file = UploadFile(
                file, size=0, filename=upload.filename, headers=upload.headers
            )
            self._files_to_close_on_error[-1] = file


def staged_upload_route(cache_dir: Path) -> type[APIRoute]:
    """A route whose multipart files arrive in the incoming directory."""

    class StagedRequest(Request):
        async def _get_form(self, **limits: Any) -> FormData:
            content_type = self.headers.get("Content-Type", "").partition(";")[0]
            if (
                self._form is not None
                or content_type.strip().lower() != "multipart/form-data"
            ):
                return await super()._get_form(**limits)
            try:
                async with aclosing(self.stream()) as stream:
                    parser = _StagedParser(self.headers, stream, **limits)
                    parser.directory = cache_dir / INCOMING_DIRECTORY
                    self._form = await parser.parse()
            except MultiPartException as error:
                raise HTTPException(400, error.message) from None
            return self._form

    class StagedUploadRoute(APIRoute):
        def get_route_handler(
            self,
        ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handler = super().get_route_handler()

            async def staged(request: Request) -> Response:
                return await handler(StagedRequest(request.scope, request.receive))

            return staged

    return StagedUploadRoute

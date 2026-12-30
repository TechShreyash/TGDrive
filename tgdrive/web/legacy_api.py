"""Legacy /api/* compatibility routes backed by the typed WebContext."""

from __future__ import annotations

import asyncio
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse

from tgdrive.core.errors import (
    NotDirectoryError,
    NotFoundError,
    RootMutationError,
    TrashedItemError,
)
from tgdrive.core.errors import ValidationError as DriveValidationError
from tgdrive.core.runtime import drive_admission
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.storage.catalog_shares import ShareDenied
from tgdrive.storage.demo_files import annotate, check_path
from tgdrive.storage.store import ROOT_ID
from tgdrive.transfers.manager import (
    TransferCancelled,
    TransferEmptyFile,
    TransferTooLarge,
)
from tgdrive.transfers.tasks import TransferRecord
from tgdrive.web.api_v1_catalog import create_folder_node, rename_node
from tgdrive.web.context import WebContext
from tgdrive.web.request_ids import TransferStart, TransferStarts
from tgdrive.web.schemas import (
    DirectoryRequest,
    FolderCreateRequest,
    ItemPathRequest,
    RemoteInspectRequest,
    RemoteStartRequest,
    RenameRequest,
    TorrentStartRequest,
    TransferCancelRequest,
    TransferLookupRequest,
    TransferRequest,
    TrashRequest,
)
from tgdrive.web.share_links import share_unlock, token_factory
from tgdrive.web.staged_form import staged_upload_route
from tgdrive.web.transfer_api import (
    cancel_transfer_operation,
    check_writable,
    lookup_transfer_by_request,
    start_problem,
    start_remote_transfer,
    start_torrent_transfer,
)


def _json_error(detail: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"status": detail, "detail": detail},
    )


# Anyone with a link can ask for this listing, so one answer stays bounded.
SHARED_PAGE_SIZE = 1000


def build_legacy_router(
    context: WebContext,
    *,
    starts: TransferStarts,
) -> APIRouter:
    router = APIRouter()
    settings = context.settings
    admin = [Depends(context.require_admin)]

    @router.post("/api/getDirectory")
    async def get_directory(
        payload: DirectoryRequest, request: Request
    ) -> JSONResponse:
        requested = payload.path
        if context.is_admin(request) or not requested.startswith("/share_"):
            await context.require_admin(request)
        store = context.store(request)

        def read_directory() -> JSONResponse:
            auth_home_path: str | None = None
            if requested == "/trash":
                data: dict[str, object] = {"contents": store.list_trash()}
            elif requested.startswith("/search_"):
                query = requested.removeprefix("/search_")
                page = store.search_page(query, limit=500)
                data = {
                    "contents": {row["id"]: row for row in page["items"]},
                    "search": {
                        key: value for key, value in page.items() if key != "items"
                    },
                }
            elif requested.startswith("/share_"):
                if drive_admission(
                    context.runtime(request), check_replica=False
                ).blocks_media_and_shares:
                    raise RecoveryConflict(
                        "Shared access is paused until recovery completes"
                    )
                identity = (
                    requested.removeprefix("/share_").rstrip("/").rsplit("/", 1)[-1]
                )
                try:
                    page = store.list_page(
                        "/" if not identity or identity == ROOT_ID else "/" + identity,
                        limit=SHARED_PAGE_SIZE,
                        after=payload.cursor,
                        share_token=payload.auth or "",
                        share_unlock=share_unlock(request, settings, payload.auth),
                    )
                    auth_home_path = page["share_home"]
                    data = page.get("folder", {}) | {
                        "contents": {row["id"]: row for row in page["items"]},
                        "total": page["total"],
                        "next_cursor": page["next_cursor"],
                    }
                except ShareDenied, NotFoundError, NotDirectoryError, TrashedItemError:
                    raise HTTPException(403, "Invalid share link") from None
                except DriveValidationError as error:
                    raise HTTPException(422, str(error)) from None
            else:
                data = store.get_directory(requested)
            if settings.demo_mode:
                annotate(data)
            return JSONResponse(
                {
                    "status": "ok",
                    "data": data,
                    "auth_home_path": auth_home_path,
                }
            )

        return await asyncio.to_thread(read_directory)

    @router.post("/api/createNewFolder", dependencies=admin)
    async def create_folder(
        payload: FolderCreateRequest,
        request: Request,
    ) -> dict[str, str]:
        await create_folder_node(context.store(request), payload.path, payload.name)
        return {"status": "ok"}

    @router.post("/api/renameFileFolder", dependencies=admin)
    async def rename_item(
        payload: RenameRequest,
        request: Request,
    ) -> dict[str, str]:
        return await rename_node(context.store(request), payload.path, payload.name)

    @router.post("/api/trashFileFolder", dependencies=admin)
    async def trash_item(
        payload: TrashRequest,
        request: Request,
    ) -> dict[str, str]:
        store = context.store(request)
        await check_writable(partial(check_path, descendants=True), store, payload.path)
        await asyncio.to_thread(store.set_trashed, payload.path, payload.trash)
        return {"status": "ok"}

    @router.post("/api/deleteFileFolder", dependencies=admin)
    async def delete_item(
        payload: ItemPathRequest,
        request: Request,
    ) -> JSONResponse:
        store = context.store(request)
        await check_writable(partial(check_path, descendants=True), store, payload.path)
        manager = context.transfers(request)
        try:
            await asyncio.to_thread(store.validate_deletion, payload.path)
        except NotFoundError, RootMutationError, TrashedItemError:
            raise HTTPException(
                status_code=409,
                detail="Item must be in trash before permanent deletion",
            ) from None
        record = await manager.start_deletion(payload.path)
        return JSONResponse({"status": "ok", "id": record.id}, status_code=202)

    log_new_share = Depends(
        log_operation(SystemOperation.SHARE_CREATE), scope="function"
    )

    async def create_share(
        payload: ItemPathRequest,
        request: Request,
        expected_type: str,
    ) -> dict[str, str]:
        store = context.store(request)
        await check_writable(partial(check_path, descendants=True), store, payload.path)
        await asyncio.to_thread(
            store.get_directory if expected_type == "folder" else store.get_file,
            payload.path,
        )
        token = await asyncio.to_thread(
            store.create_share,
            payload.path,
            token_factory=token_factory(settings),
        )
        return {"status": "ok", "auth": token}

    @router.post("/api/getFolderShareAuth", dependencies=[*admin, log_new_share])
    async def folder_share(
        payload: ItemPathRequest,
        request: Request,
    ) -> dict[str, str]:
        return await create_share(payload, request, "folder")

    @router.post("/api/getFileShareAuth", dependencies=[*admin, log_new_share])
    async def file_share(
        payload: ItemPathRequest,
        request: Request,
    ) -> dict[str, str]:
        return await create_share(payload, request, "file")

    async def upload_file(
        request: Request,
        file: Annotated[UploadFile, File()],
        path: Annotated[str, Form(min_length=1)],
        client_request_id: Annotated[
            str | None,
            Form(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
        ] = None,
    ) -> JSONResponse:
        await check_writable(check_path, context.store(request), path)
        manager = context.transfers(request)
        entry: TransferStart | None = None
        if client_request_id:
            entry, created = starts.claim(
                client_request_id,
                ("local", path, file.filename or "", str(file.size)),
            )
            if not created:
                await file.close()
                snapshot = entry.snapshot()
                return JSONResponse(
                    {"status": "ok", "id": snapshot["id"], "data": snapshot}
                )

        async def bind_created(record: TransferRecord) -> None:
            if entry is not None and starts.bind(entry, record):
                await manager.registry.cancel(record.id)

        try:
            record = await manager.receive_browser_upload(
                file,
                path,
                is_disconnected=request.is_disconnected,
                on_created=bind_created,
            )
        except TransferTooLarge as exc:
            if entry:
                starts.fail(entry, str(exc))
            return _json_error(str(exc), 413)
        except TransferEmptyFile as exc:
            if entry:
                starts.fail(entry, str(exc))
            return _json_error(str(exc), 422)
        except TransferCancelled as exc:
            if entry:
                starts.cancel(entry.request_id)
            return _json_error(str(exc), 409)
        except Exception as exc:
            if entry:
                starts.fail(entry, start_problem(exc))
            raise
        if entry and entry.record is None:
            await bind_created(record)
        return JSONResponse({"status": "ok", "id": record.id})

    router.add_api_route(
        "/api/upload",
        upload_file,
        methods=["POST"],
        dependencies=admin,
        route_class_override=staged_upload_route(settings.resolved_cache_dir),
    )

    @router.post("/api/getFileInfoFromUrl", dependencies=admin)
    async def inspect_remote(
        payload: RemoteInspectRequest,
        request: Request,
    ) -> dict[str, object]:
        info = await context.transfers(request).inspect_remote(str(payload.url))
        return {
            "status": "ok",
            "data": {
                "file_name": info.filename,
                "file_size": info.size if info.size is not None else -1,
                "content_type": info.content_type,
            },
        }

    @router.post("/api/startFileDownloadFromUrl", dependencies=admin)
    async def start_remote(
        payload: RemoteStartRequest,
        request: Request,
    ) -> dict[str, object]:
        return await start_remote_transfer(
            context.store(request), context.transfers(request), starts, payload
        )

    @router.post("/api/startTorrentDownload", dependencies=admin)
    async def start_torrent(
        payload: TorrentStartRequest,
        request: Request,
    ) -> dict[str, object]:
        return await start_torrent_transfer(
            context.store(request), context.transfers(request), starts, payload
        )

    @router.post("/api/getTransferByRequest", dependencies=admin)
    async def transfer_by_request(
        payload: TransferLookupRequest,
    ) -> dict[str, object]:
        return lookup_transfer_by_request(starts, payload)

    @router.post("/api/getTransferProgress", dependencies=admin)
    async def transfer_progress(
        payload: TransferRequest,
        request: Request,
    ) -> dict[str, object]:
        record = context.transfers(request).registry.get(payload.id)
        return {"status": "ok", "data": record.as_dict()}

    @router.post("/api/cancelUpload", dependencies=admin)
    async def cancel_transfer(
        payload: TransferCancelRequest,
        request: Request,
    ) -> dict[str, object]:
        return await cancel_transfer_operation(
            context.store(request), context.transfers(request), starts, payload
        )

    return router

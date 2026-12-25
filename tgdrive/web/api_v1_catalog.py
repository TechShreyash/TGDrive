"""Catalog browsing, search, starred, trash, folder, and bulk routes for /api/v1."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from tgdrive.core.errors import ValidationError as DriveValidationError
from tgdrive.storage.catalog_common import MAX_CURSOR_LENGTH
from tgdrive.storage.catalog_listings import (
    MarkedCounts,
    MarkedOrder,
    MarkedSort,
    MarkedType,
    MarkedView,
    StaleMarkedCursor,
)
from tgdrive.storage.demo_files import annotate, check_path
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import (
    MAX_NAME_LENGTH,
    ROOT_ID,
    FolderTreeConflictError,
)
from tgdrive.transfers.manager import PartialDeletionError
from tgdrive.web.context import WebContext
from tgdrive.web.schemas import FolderCreateRequest, FolderTreeRequest, RenameRequest

logger = logging.getLogger("tgdrive.web.api_v1")
# Fixed choices keep pages predictable; the cap of 1,000 matches is 10 pages.
SEARCH_PAGE_SIZES = (25, 50, 100)


class StarItem(BaseModel):
    path: str = Field(min_length=1)
    starred: StrictBool


class MarkedQuery(BaseModel):
    q: str = Field(default="", max_length=MAX_NAME_LENGTH)
    limit: int | None = Field(default=None, ge=1, le=500)
    cursor: str | None = Field(default=None, max_length=MAX_CURSOR_LENGTH)
    sort: MarkedSort | None = None
    order: MarkedOrder | None = None
    type: MarkedType | None = None
    counts: bool = False
    revision: int | None = Field(default=None, ge=0)


class MoveItems(BaseModel):
    paths: list[str] = Field(min_length=1)
    destination: str = Field(min_length=1)
    conflict: Literal["keep_both", "skip"] = "keep_both"
    allow_public_exposure: bool = False


class SelectedItems(BaseModel):
    paths: list[str] = Field(min_length=1)


class BulkItems(BaseModel):
    paths: list[str] = Field(min_length=1)
    action: Literal["trash", "restore", "delete"]
    allow_public_exposure: bool = False


async def create_folder_node(store: MongoStore, path: str, name: str) -> dict[str, str]:
    check_path(store, path)
    created = await asyncio.to_thread(store.create_folder, path, name)
    return {
        "status": "ok",
        "id": str(created["id"]),
        "path": str(created["path"]),
        "name": str(created["name"]),
    }


async def rename_node(store: MongoStore, path: str, name: str) -> dict[str, str]:
    check_path(store, path, descendants=True)
    await asyncio.to_thread(store.rename, path, name)
    return {"status": "ok"}


async def folder_page(
    context: WebContext,
    request: Request,
    parent_id: str,
    *,
    share_token: str | None = None,
    share_unlock: Callable[[str], bool] | None = None,
    offset: int,
    limit: int,
    sort: str,
    order: Literal["asc", "desc"],
    after: str | None,
    group: Literal["folder", "media", "docs", "audio", "other"] | None,
    around: str | None,
) -> dict[str, object]:
    if (
        offset < 0
        or not 1 <= limit <= 500
        or sort not in {"name", "size", "type", "date"}
    ):
        raise HTTPException(422, "Invalid pagination or sort")
    # One indexed MongoDB page off the event loop; no folder is read whole.
    try:
        return await asyncio.to_thread(
            context.store(request).list_page,
            parent_id,
            share_token=share_token,
            share_unlock=share_unlock,
            offset=offset,
            limit=limit,
            sort=sort,
            order=order,
            after=after,
            group=group,
            around=around,
        )
    except DriveValidationError as error:
        raise HTTPException(422, str(error)) from None


def _public_destination(store: MongoStore, path: str) -> bool:
    destination = store.upload_destination(path)["path"]
    return any(
        destination == share["path"].rstrip("/")
        or destination.startswith(share["path"].rstrip("/") + "/")
        for share in store.list_shares()
    )


def _links_covering(path: str, shared: set[str]) -> set[str]:
    """Paths of shared items that are ``path`` itself or contain it."""
    path = path.rstrip("/")
    return {root for root in shared if path == root or path.startswith(root + "/")}


def _move_adds_public_access(
    store: MongoStore, paths: list[str], destination: str
) -> bool:
    """Whether an active link would cover a moved item it did not cover before."""
    shared = {share["path"].rstrip("/") for share in store.list_shares()}
    gained = _links_covering(store.upload_destination(destination)["path"], shared)
    return bool(gained) and any(
        gained - _links_covering(store.resolve_id(path.rsplit("/", 1)[-1]), shared)
        for path in paths
    )


def _selection(paths: list[str]) -> list[str]:
    selected = sorted(dict.fromkeys("/" + path.strip("/") for path in paths), key=len)
    return [
        path
        for path in selected
        if not any(
            path.startswith(parent.rstrip("/") + "/")
            for parent in selected
            if parent != path
        )
    ]


def build_catalog_router(context: WebContext) -> APIRouter:
    router = APIRouter()
    settings = context.settings
    admin = [Depends(context.require_admin)]

    def describe(value: dict[str, object]) -> dict[str, object]:
        return annotate(value) if settings.demo_mode else value

    @router.get("/api/v1/search", dependencies=admin)
    async def search(
        request: Request,
        q: str = Query(min_length=1, max_length=MAX_NAME_LENGTH),
        offset: int = Query(default=0, ge=0),
        limit: int = 50,
        sort: Literal["name", "date", "size"] = "name",
        order: Literal["asc", "desc"] | None = None,
    ) -> dict[str, object]:
        if limit not in SEARCH_PAGE_SIZES:
            raise HTTPException(422, "Results per page must be 25, 50 or 100")
        try:
            return describe(
                await asyncio.to_thread(
                    context.store(request).search_page,
                    q,
                    offset=offset,
                    limit=limit,
                    sort=sort,
                    order=order,
                )
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None

    @router.get("/api/v1/recent", dependencies=admin)
    async def recent_items(
        request: Request,
        response: Response,
        limit: int = 50,
        cursor: str | None = Query(default=None, max_length=256),
        type: Literal["folder", "media", "docs", "audio", "other"] | None = None,
    ) -> dict[str, object]:
        """Files the owner opened or uploaded, newest activity first."""
        response.headers["Cache-Control"] = "no-store"
        if limit not in SEARCH_PAGE_SIZES:
            raise HTTPException(422, "Results per page must be 25, 50 or 100")
        try:
            return describe(
                await asyncio.to_thread(
                    context.store(request).list_recent,
                    limit=limit,
                    after=cursor,
                    group=type,
                )
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None

    async def marked_page(
        request: Request, response: Response, view: MarkedView, options: MarkedQuery
    ) -> dict[str, object] | MarkedCounts:
        response.headers["Cache-Control"] = "no-store"
        store = context.store(request)
        q, limit, cursor = options.q, options.limit, options.cursor
        try:
            if options.counts:
                return await asyncio.to_thread(
                    store.marked_counts,
                    view,
                    q,
                    options.type,
                    revision=options.revision,
                )
            sorted_page = (
                options.sort is not None
                or options.order is not None
                or options.type is not None
            )
            if sorted_page:
                page = await asyncio.to_thread(
                    store.sorted_marked_page,
                    view,
                    q,
                    sort=options.sort or "name",
                    order=options.order or "asc",
                    group=options.type,
                    limit=limit or 100,
                    after=cursor,
                )
            else:
                page = await asyncio.to_thread(
                    store.list_marked_page,
                    view,
                    q,
                    limit=(limit or 100) if cursor is not None else limit,
                    after=cursor,
                )
        except StaleMarkedCursor:
            response.status_code = 409
            return {
                "code": "MARKED_CURSOR_STALE",
                "detail": "Files changed. Refresh the listing to continue.",
            }
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None
        if sorted_page:
            return describe(
                {
                    "items": list(page["contents"].values()),
                    "next_cursor": page["next_cursor"],
                    "revision": page["revision"],
                }
            )
        result: dict[str, object] = {"data": {"contents": page["contents"]}}
        if limit is not None or cursor is not None:
            result["next_cursor"] = page["next_cursor"]
        return describe(result)

    @router.get("/api/v1/starred", dependencies=admin, response_model=None)
    async def starred_items(
        request: Request,
        response: Response,
        options: Annotated[MarkedQuery, Query()],
    ) -> dict[str, object] | MarkedCounts:
        return await marked_page(request, response, "starred", options)

    @router.patch("/api/v1/starred", dependencies=admin)
    async def star_item(
        body: StarItem, request: Request, response: Response
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        store = context.store(request)
        check_path(store, body.path)
        result = await asyncio.to_thread(store.set_starred, body.path, body.starred)
        return {"item": result}

    @router.get("/api/v1/trash", dependencies=admin, response_model=None)
    async def search_trash(
        request: Request,
        response: Response,
        options: Annotated[MarkedQuery, Query()],
    ) -> dict[str, object] | MarkedCounts:
        return await marked_page(request, response, "trash", options)

    @router.get("/api/v1/nodes", dependencies=admin)
    async def nodes(
        request: Request,
        parent_id: str = "/",
        offset: int = 0,
        limit: int = 100,
        sort: str = "name",
        order: Literal["asc", "desc"] = "asc",
        cursor: str | None = Query(default=None, max_length=MAX_CURSOR_LENGTH),
        type: Literal["folder", "media", "docs", "audio", "other"] | None = None,
        around: str | None = Query(default=None, max_length=64),
    ) -> dict[str, object]:
        return describe(
            await folder_page(
                context,
                request,
                parent_id,
                offset=offset,
                limit=limit,
                sort=sort,
                order=order,
                after=cursor,
                group=type,
                around=around,
            )
        )

    @router.post("/api/v1/folders", dependencies=admin)
    async def create_folder(
        payload: FolderCreateRequest, request: Request
    ) -> dict[str, str]:
        return await create_folder_node(
            context.store(request), payload.path, payload.name
        )

    @router.post("/api/v1/nodes/rename", dependencies=admin)
    async def rename_item(payload: RenameRequest, request: Request) -> dict[str, str]:
        return await rename_node(context.store(request), payload.path, payload.name)

    @router.post(
        "/api/v1/folders/tree",
        dependencies=admin,
        status_code=201,
        response_model=None,
    )
    async def prepare_folder_tree(
        payload: FolderTreeRequest, request: Request
    ) -> Response | dict[str, object]:
        store = context.store(request)
        check_path(store, payload.destination)
        try:
            return await asyncio.to_thread(
                store.prepare_folder_tree,
                payload.destination,
                payload.root_name,
                payload.folders,
                payload.client_request_id,
            )
        except FolderTreeConflictError as exc:
            return JSONResponse(
                {"detail": str(exc), "code": "FOLDER_TREE_CONFLICT"}, status_code=409
            )

    @router.post("/api/v1/nodes/move", dependencies=admin, response_model=None)
    def move_items(
        payload: MoveItems, request: Request
    ) -> Response | dict[str, object]:
        store = context.store(request)
        check_path(store, payload.destination)
        for path in payload.paths:
            check_path(store, path, descendants=True)
        selected = _selection(payload.paths)
        with store.metadata_batch():
            if not payload.allow_public_exposure and _move_adds_public_access(
                store, selected, payload.destination
            ):
                return JSONResponse(
                    {
                        "detail": "This destination is publicly shared. "
                        "Confirm to expose these items.",
                        "code": "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED",
                    },
                    status_code=409,
                )
            moved = store.move_many(
                selected, payload.destination, conflict=payload.conflict
            )
            results = [
                {
                    "path": path,
                    "status": "moved" if result else "skipped",
                    "item": result,
                }
                for path, result in zip(selected, moved, strict=True)
            ]
        return {"results": results}

    @router.post("/api/v1/nodes/active-links", dependencies=admin)
    def count_active_links(
        payload: SelectedItems, request: Request
    ) -> dict[str, object]:
        """Active links to the items or anything inside them, which Trash revokes."""
        selected = {path.rstrip("/").rsplit("/", 1)[-1] for path in payload.paths}
        return {
            "active_links": sum(
                not selected.isdisjoint(share["path"].split("/"))
                for share in context.store(request).list_shares()
            )
        }

    @router.post("/api/v1/nodes/bulk", dependencies=admin)
    async def bulk_items(payload: BulkItems, request: Request) -> Response:
        store = context.store(request)
        selected = _selection(payload.paths)
        for path in selected:
            check_path(store, path, descendants=True)
        results: list[dict[str, object]] = []
        if payload.action == "delete":
            for path in selected:
                await asyncio.to_thread(store.validate_deletion, path)
            try:
                records = await context.transfers(request).start_deletions(selected)
            except PartialDeletionError as error:
                records = error.accepted
                logger.warning("Could not start the full deletion batch", exc_info=True)
            logger.info("Permanent deletion started for %d item(s)", len(records))
            for path, record in zip(selected, records, strict=False):
                results.append({"path": path, "id": record.id, "status": "deleting"})
            results.extend(
                {"path": path, "status": "error", "error": "Deletion did not start."}
                for path in selected[len(records) :]
            )
        else:

            def apply_metadata() -> JSONResponse | None:
                with store.metadata_batch():
                    if (
                        payload.action == "restore"
                        and not payload.allow_public_exposure
                    ):
                        for path in selected:
                            current = store.resolve_id(
                                ROOT_ID if path == "/" else path.rsplit("/", 1)[-1]
                            )
                            parent = current.rsplit("/", 1)[0] or "/"
                            if _public_destination(store, parent):
                                return JSONResponse(
                                    {
                                        "detail": (
                                            "Restoring here makes content "
                                            "publicly accessible."
                                        ),
                                        "code": "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED",
                                    },
                                    status_code=409,
                                )
                    store.set_trashed_many(selected, payload.action == "trash")
                    results.extend(
                        [
                            {
                                "path": path,
                                "status": "trashed"
                                if payload.action == "trash"
                                else "restored",
                            }
                            for path in selected
                        ]
                    )
                return None

            response = await asyncio.to_thread(apply_metadata)
            if response is None:
                logger.info(
                    "%s %d item(s)",
                    "Trashed" if payload.action == "trash" else "Restored",
                    len(selected),
                )
            if response is not None:
                return response
        return JSONResponse(
            {"results": results}, status_code=202 if payload.action == "delete" else 200
        )

    return router

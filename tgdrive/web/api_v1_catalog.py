"""Catalog browsing, search, starred, trash, folder, and bulk routes for /api/v1."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from tgdrive.core.errors import NotFoundError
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
from tgdrive.storage.demo_files import annotate, check_path, check_paths
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import (
    MAX_NAME_LENGTH,
    ROOT_ID,
    FolderTreeConflictError,
)
from tgdrive.transfers.copies import copy_items
from tgdrive.transfers.manager import PartialDeletionError
from tgdrive.web.api_v1_transfers import JobSnapshot
from tgdrive.web.context import WebContext
from tgdrive.web.demo_access import is_demo_restricted
from tgdrive.web.schemas import FolderCreateRequest, FolderTreeRequest, RenameRequest

logger = logging.getLogger("tgdrive.web.api_v1")
# A selection changes in one transaction, so its size is limited.
MAX_SELECTED_ITEMS = 1000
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
    paths: list[str] = Field(min_length=1, max_length=MAX_SELECTED_ITEMS)
    destination: str = Field(min_length=1)
    conflict: Literal["keep_both", "skip"] = "keep_both"
    allow_public_exposure: bool = False


class CopyItems(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=MAX_SELECTED_ITEMS)
    destination: str = Field(min_length=1)
    allow_public_exposure: bool = False
    client_request_id: str | None = Field(default=None, min_length=16, max_length=128)


class SelectedItems(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=MAX_SELECTED_ITEMS)


class BulkItems(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=MAX_SELECTED_ITEMS)
    action: Literal["trash", "restore", "delete"]
    allow_public_exposure: bool = False


async def create_folder_node(store: MongoStore, path: str, name: str) -> dict[str, str]:
    def create() -> dict[str, object]:
        check_path(store, path)
        return store.create_folder(path, name)

    created = await asyncio.to_thread(create)
    return {
        "status": "ok",
        "id": str(created["id"]),
        "path": str(created["path"]),
        "name": str(created["name"]),
    }


async def rename_node(store: MongoStore, path: str, name: str) -> dict[str, str]:
    def rename() -> None:
        check_path(store, path, descendants=True)
        store.rename(path, name)

    await asyncio.to_thread(rename)
    return {"status": "ok"}


def with_shared(
    store: MongoStore, read: Callable[..., dict[str, Any]], *args: Any, **options: Any
) -> dict[str, Any]:
    """One listing for the owner, with the items marked that a link covers."""
    page = read(*args, **options)
    store.mark_shared(page["items"] if "items" in page else page["contents"].values())
    return page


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
    store = context.store(request)
    read = (
        partial(with_shared, store, store.list_page)
        if share_token is None
        else partial(
            store.list_page, share_token=share_token, share_unlock=share_unlock
        )
    )
    # One indexed MongoDB page off the event loop; no folder is read whole.
    try:
        return await asyncio.to_thread(
            read,
            parent_id,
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


def _selection(paths: list[str]) -> list[str]:
    """The distinct paths, without those inside another selected folder."""
    selected = dict.fromkeys("/" + path.strip("/") for path in paths)
    inside: set[str] = set()
    folder = None
    # With "/" sorted first, a folder comes directly before everything in it.
    for path in sorted(selected, key=lambda path: path.replace("/", "\0")):
        if folder is not None and path.startswith(folder):
            inside.add(path)
        else:
            folder = path.rstrip("/") + "/"
    return sorted((path for path in selected if path not in inside), key=len)


def _confirm_exposure(detail: str) -> JSONResponse:
    return JSONResponse(
        {"detail": detail, "code": "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED"},
        status_code=409,
    )


def build_catalog_router(
    context: WebContext, *, job_snapshot: JobSnapshot
) -> APIRouter:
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
        store = context.store(request)
        try:
            return describe(
                await asyncio.to_thread(
                    with_shared,
                    store,
                    store.search_page,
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
        store = context.store(request)
        try:
            return describe(
                await asyncio.to_thread(
                    with_shared,
                    store,
                    store.list_recent,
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

        def read(listing: Callable[..., Any], *args: Any, **choices: Any) -> Any:
            if view == "trash":  # Nothing in Trash is public.
                return listing(*args, **choices)
            return with_shared(store, listing, *args, **choices)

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
                page: dict[str, Any] = await asyncio.to_thread(
                    read,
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
                    read,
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

        def star() -> dict[str, object]:
            check_path(store, body.path)
            return store.set_starred(body.path, body.starred)

        return {"item": await asyncio.to_thread(star)}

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

        def prepare() -> dict[str, object]:
            check_path(store, payload.destination)
            return store.prepare_folder_tree(
                payload.destination,
                payload.root_name,
                payload.folders,
                payload.client_request_id,
            )

        try:
            return await asyncio.to_thread(prepare)
        except FolderTreeConflictError as exc:
            return JSONResponse(
                {"detail": str(exc), "code": "FOLDER_TREE_CONFLICT"}, status_code=409
            )

    @router.post("/api/v1/nodes/move", dependencies=admin, response_model=None)
    def move_items(
        payload: MoveItems, request: Request
    ) -> Response | dict[str, object]:
        # A plain function, so FastAPI runs all of it in a worker thread.
        store = context.store(request)
        selected = _selection(payload.paths)
        check_paths(store, [payload.destination])
        check_paths(store, selected, descendants=True)

        def move() -> list[dict[str, object] | None] | None:
            if not payload.allow_public_exposure and store.move_adds_access(
                selected, payload.destination
            ):
                return None
            return store.move_many(
                selected, payload.destination, conflict=payload.conflict
            )

        moved = store.metadata_change(move)
        if moved is None:
            return _confirm_exposure(
                "This destination is publicly shared. Confirm to expose these items."
            )
        return {
            "results": [
                {
                    "path": path,
                    "status": "moved" if result else "skipped",
                    "item": result,
                }
                for path, result in zip(selected, moved, strict=True)
            ]
        }

    @router.post("/api/v1/nodes/copy", dependencies=admin)
    async def copy_nodes(payload: CopyItems, request: Request) -> Any:
        """Copy at once, or start a job for more items than one request adds."""
        store = context.store(request)
        selected = _selection(payload.paths)

        def exposes() -> bool:
            check_paths(store, [payload.destination])
            return not payload.allow_public_exposure and store.move_adds_access(
                selected, payload.destination
            )

        if await asyncio.to_thread(exposes):
            return _confirm_exposure(
                "This destination is publicly shared. Confirm to expose the copies."
            )
        copied = await copy_items(
            context.transfers(request),
            selected,
            payload.destination,
            request_id=payload.client_request_id,
            # Visitors could fill the database with copies of copies.
            allow_job=not is_demo_restricted(request),
        )
        job = copied.job and await job_snapshot(copied.job, request)
        return JSONResponse(
            {"items": copied.items, "job": job}, status_code=202 if job else 200
        )

    @router.post("/api/v1/nodes/active-links", dependencies=admin)
    def count_active_links(
        payload: SelectedItems, request: Request
    ) -> dict[str, object]:
        """Active links to the items or anything inside them, which Trash revokes."""
        store = context.store(request)
        return {"active_links": store.count_active_links(payload.paths)}

    @router.post("/api/v1/nodes/bulk", dependencies=admin)
    async def bulk_items(payload: BulkItems, request: Request) -> Response:
        store = context.store(request)
        # One request waits on the database only in worker threads.
        if payload.action == "delete":
            return await delete_items(store, payload, request)
        trashed = payload.action == "trash"

        def restore_is_public(selected: list[str]) -> bool:
            identities = [path.rsplit("/", 1)[-1] or ROOT_ID for path in selected]
            current = store.resolve_ids(identities)
            if any(identity not in current for identity in identities):
                raise NotFoundError("Item not found")
            return store.is_public(
                *{path.rsplit("/", 1)[0] or "/" for path in current.values()}
            )

        def change() -> list[str] | None:
            selected = _selection(payload.paths)
            check_paths(store, selected, descendants=True)

            def apply() -> list[str] | None:
                if (
                    not trashed
                    and not payload.allow_public_exposure
                    and restore_is_public(selected)
                ):
                    return None
                store.set_trashed_many(selected, trashed)
                return selected

            return store.metadata_change(apply)

        changed = await asyncio.to_thread(change)
        if changed is None:
            return _confirm_exposure(
                "Restoring here makes content publicly accessible."
            )
        logger.info("%s %d item(s)", "Trashed" if trashed else "Restored", len(changed))
        status = "trashed" if trashed else "restored"
        return JSONResponse(
            {"results": [{"path": path, "status": status} for path in changed]}
        )

    async def delete_items(
        store: MongoStore, payload: BulkItems, request: Request
    ) -> Response:
        def check() -> list[str]:
            selected = _selection(payload.paths)
            check_paths(store, selected, descendants=True)
            store.validate_deletions(selected)
            return selected

        selected = await asyncio.to_thread(check)
        try:
            records = await context.transfers(request).start_deletions(selected)
        except PartialDeletionError as error:
            records = error.accepted
            logger.warning("Could not start the full deletion batch", exc_info=True)
        logger.info("Permanent deletion started for %d item(s)", len(records))
        results = [
            {"path": path, "id": record.id, "status": "deleting"}
            for path, record in zip(selected, records, strict=False)
        ]
        results.extend(
            {"path": path, "status": "error", "error": "Deletion did not start."}
            for path in selected[len(records) :]
        )
        return JSONResponse({"results": results}, status_code=202)

    return router

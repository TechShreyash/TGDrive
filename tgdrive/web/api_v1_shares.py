"""Share link management and public shared-browse routes for /api/v1."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlencode

import pymongo
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr, StrictBool
from pymongo.errors import PyMongoError

from tgdrive.core.errors import NotDirectoryError, NotFoundError, TrashedItemError
from tgdrive.core.errors import ValidationError as DriveValidationError
from tgdrive.core.runtime import drive_admission
from tgdrive.core.security import LoginLimiter, client_group, verify_password
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation, skip_operation_log
from tgdrive.storage.catalog_common import MAX_CURSOR_LENGTH
from tgdrive.storage.catalog_shares import ShareDenied
from tgdrive.storage.demo_files import annotate, check_path
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import MAX_NAME_LENGTH, ROOT_ID
from tgdrive.web.admission import enforce_share_mutation_admission
from tgdrive.web.api_v1_catalog import SEARCH_PAGE_SIZES, folder_page
from tgdrive.web.archive_api import ArchivePassword
from tgdrive.web.context import WebContext
from tgdrive.web.share_links import (
    SHARE_UNLOCK_TTL,
    create_unlock,
    share_password_hasher,
    share_unlock,
    token_factory,
    unlock_cookie_name,
)

logger = logging.getLogger("tgdrive.web.api_v1")
# Visits counted per minute, for one visitor on one link and for one link in all.
OPENS_PER_VISITOR = 30
OPENS_PER_LINK = 600
# How long, and how many at once, visitors wait for the one password check.
UNLOCK_WAIT_SECONDS = 2.0
UNLOCK_QUEUE = 8
# "Download link" gives an existing link again only if it stays valid this long.
DOWNLOAD_LINK_MIN_LEFT = timedelta(hours=12)
# A visitor's search can read many folders. Only a few run at a time, so the owner
# hardly notices them, and one visitor can neither fill every place nor ask forever.
MAX_VISITOR_SEARCHES = 4
MAX_SEARCHES_EACH = 2
SEARCHES_PER_VISITOR = 120
VISITOR_SEARCH_SECONDS = 10


class ShareCreate(BaseModel):
    path: str = Field(min_length=1)
    expires_in_days: int | None = Field(default=7, ge=1, le=3650)
    expires_at: datetime | None = None
    label: str = Field(default="", max_length=80)
    password: ArchivePassword | None = None


class DownloadLinkCreate(BaseModel):
    path: str = Field(min_length=1)
    # Used only when a link is created. An omitted expiry means one day.
    expires_in_days: int | None = Field(default=1, ge=1, le=3650)
    expires_at: datetime | None = None
    new: StrictBool = False


class RevokeShare(BaseModel):
    path: str | None = Field(default=None, min_length=1)
    share_id: str | None = Field(
        default=None, min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )


class ShareUpdate(BaseModel):
    share_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    label: str = Field(default="", max_length=80)
    expires_at: datetime | None = None
    password: ArchivePassword | None = None


class ShareOpen(BaseModel):
    auth: SecretStr = Field(min_length=1, max_length=512)
    path: str = Field(min_length=1, max_length=128)
    event_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ShareUnlock(BaseModel):
    auth: str = Field(min_length=1, max_length=512)
    password: ArchivePassword
    embedded: bool = False


def chosen_expiry(payload: ShareCreate | DownloadLinkCreate) -> str | None:
    if payload.expires_at:
        return payload.expires_at.isoformat()
    if payload.expires_in_days:
        return (datetime.now(UTC) + timedelta(days=payload.expires_in_days)).isoformat()
    return None


def item_address(path: str) -> str:
    """The item's own address, which stays right after its folder moves."""
    return "/" + path.rstrip("/").rsplit("/", 1)[-1]


def build_shares_router(context: WebContext) -> APIRouter:
    router = APIRouter()
    settings = context.settings
    admin = [Depends(context.require_admin)]
    share_attempts = LoginLimiter()
    share_verify = asyncio.Lock()
    unlock_queue = asyncio.Semaphore(UNLOCK_QUEUE)
    visitor_opens = LoginLimiter(OPENS_PER_VISITOR, 60)
    link_opens = LoginLimiter(OPENS_PER_LINK, 60)
    visitor_searches = LoginLimiter(SEARCHES_PER_VISITOR, 60)
    searching: Counter[str] = Counter()  # Running searches of each visitor.

    def describe(value: dict[str, object]) -> dict[str, object]:
        return annotate(value) if settings.demo_mode else value

    def require_shared_access(request: Request) -> None:
        if drive_admission(
            context.runtime(request), check_replica=False
        ).blocks_media_and_shares:
            raise HTTPException(409, "Shared access is paused until recovery completes")

    @router.get("/api/v1/shared/nodes")
    async def shared_nodes(
        request: Request,
        response: Response,
        auth: str = Query(min_length=1, max_length=512),
        parent_id: str = "/",
        offset: int = 0,
        limit: int = 100,
        sort: str = "name",
        order: Literal["asc", "desc"] = "asc",
        cursor: str | None = Query(default=None, max_length=MAX_CURSOR_LENGTH),
        type: Literal["folder", "media", "docs", "audio", "other"] | None = None,
        around: str | None = Query(default=None, max_length=64),
    ) -> dict[str, object]:
        """A paged folder listing inside a share, authorized by its token."""
        response.headers["Cache-Control"] = "private, no-store"
        require_shared_access(request)
        try:
            page = await folder_page(
                context,
                request,
                parent_id,
                share_token=auth,
                share_unlock=share_unlock(request, settings, auth),
                offset=offset,
                limit=limit,
                sort=sort,
                order=order,
                after=cursor,
                group=type,
                around=around,
            )
        except ShareDenied, NotFoundError, NotDirectoryError, TrashedItemError:
            # One answer for "no such folder" and "not shared": IDs stay secret.
            raise HTTPException(403, "Invalid share link") from None
        return describe(page)

    @router.get("/api/v1/shared/search", response_model=None)
    async def search_shared_folder(
        request: Request,
        response: Response,
        auth: str = Query(min_length=1, max_length=512),
        q: str = Query(min_length=1, max_length=MAX_NAME_LENGTH),
        offset: int = Query(default=0, ge=0),
        limit: int = 50,
        sort: Literal["name", "date", "size"] = "name",
        order: Literal["asc", "desc"] | None = None,
    ) -> dict[str, object] | JSONResponse:
        """Search a whole shared folder, authorized by its token."""
        response.headers["Cache-Control"] = "private, no-store"
        require_shared_access(request)
        if limit not in SEARCH_PAGE_SIZES:
            raise HTTPException(422, "Results per page must be 25, 50 or 100")
        visitor = client_group(request.client.host if request.client else "unknown")
        decision = visitor_searches.check(visitor)
        if (
            not decision.allowed
            or searching.total() >= MAX_VISITOR_SEARCHES
            or searching[visitor] >= MAX_SEARCHES_EACH
        ):
            raise HTTPException(
                429,
                "Search is busy. Try again shortly.",
                headers={"Retry-After": str(max(1, decision.retry_after))},
            )
        visitor_searches.failure(visitor)

        def search() -> dict[str, object]:
            with pymongo.timeout(VISITOR_SEARCH_SECONDS):
                return context.store(request).search_page(
                    q,
                    offset=offset,
                    limit=limit,
                    sort=sort,
                    order=order,
                    share_token=auth,
                    share_unlock=share_unlock(request, settings, auth),
                )

        searching[visitor] += 1
        try:
            page = await asyncio.to_thread(search)
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None
        except ShareDenied, NotFoundError:
            raise HTTPException(403, "Invalid share link") from None
        except PyMongoError as error:
            if not error.timeout:
                raise
            return JSONResponse(
                {
                    "code": "SEARCH_TOO_SLOW",
                    "detail": "This search took too long. Try a longer name.",
                },
                status_code=503,
                headers={"Cache-Control": "private, no-store"},
            )
        finally:
            searching[visitor] -= 1
            if not searching[visitor]:
                del searching[visitor]
        return describe(page)

    @router.post("/api/v1/shared/opens", status_code=204)
    async def open_shared_link(payload: ShareOpen, request: Request) -> Response:
        enforce_share_mutation_admission(context.runtime(request))
        auth = payload.auth.get_secret_value()
        client = request.client.host if request.client else "unknown"
        link_key = unlock_cookie_name(auth)
        visitor_key = client + ":" + link_key
        for decision in (visitor_opens.check(visitor_key), link_opens.check(link_key)):
            if not decision.allowed:
                raise HTTPException(
                    429,
                    "Try again shortly.",
                    headers={"Retry-After": str(decision.retry_after)},
                )
        visitor_opens.failure(visitor_key)
        try:
            await asyncio.to_thread(
                context.store(request).record_share_open,
                payload.path,
                auth,
                payload.event_id,
                share_unlock=share_unlock(request, settings, auth),
            )
        except (
            ShareDenied,
            DriveValidationError,
            NotFoundError,
            NotDirectoryError,
            TrashedItemError,
        ):
            raise HTTPException(403, "Invalid share link") from None
        link_opens.failure(link_key)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @router.post("/api/v1/shared/unlock")
    async def unlock_share(payload: ShareUnlock, request: Request) -> Response:
        enforce_share_mutation_admission(context.runtime(request))
        client = request.client.host if request.client else "unknown"
        cookie_name = unlock_cookie_name(payload.auth)
        attempt_key = client + ":" + cookie_name

        def busy(retry_after: int = 1) -> HTTPException:
            return HTTPException(
                429, "Try again shortly.", headers={"Retry-After": str(retry_after)}
            )

        def check_attempts() -> None:
            attempt = share_attempts.check(attempt_key)
            if not attempt.allowed:
                raise busy(attempt.retry_after)

        check_attempts()
        # Links that do not exist or need no password never wait for the check.
        try:
            password_hash = await asyncio.to_thread(
                context.store(request).share_password_hash, payload.auth
            )
        except ShareDenied:
            raise HTTPException(403, "Invalid share link") from None
        if password_hash is None:
            return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})
        try:
            if unlock_queue.locked():
                raise TimeoutError
            async with unlock_queue, asyncio.timeout(UNLOCK_WAIT_SECONDS):
                await share_verify.acquire()
        except TimeoutError:
            raise busy() from None
        try:
            # Other attempts by this visitor may have failed during the wait.
            check_attempts()
            valid = await asyncio.to_thread(
                verify_password, payload.password.get_secret_value(), password_hash
            )
        finally:
            share_verify.release()
        if not valid:
            share_attempts.failure(attempt_key)
            return JSONResponse(
                {
                    "code": "SHARE_PASSWORD_INCORRECT",
                    "detail": "Incorrect share password.",
                },
                status_code=403,
                headers={"Cache-Control": "private, no-store"},
            )
        share_attempts.success(attempt_key)
        secure = settings.cookie_secure or request.url.scheme == "https"
        partitioned = secure and payload.embedded
        response = JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            cookie_name,
            create_unlock(settings, payload.auth, password_hash),
            max_age=SHARE_UNLOCK_TTL,
            httponly=True,
            secure=secure,
            samesite="none" if partitioned else "lax",
            partitioned=partitioned,
        )
        return response

    @router.get("/api/v1/shares", dependencies=admin)
    async def shares(
        request: Request,
        limit: int | None = Query(default=None, ge=1, le=500),
        cursor: str | None = Query(default=None, max_length=MAX_CURSOR_LENGTH),
    ) -> Response:
        try:
            page = await asyncio.to_thread(
                context.store(request).list_shares_page,
                include_expired=True,
                token_factory=token_factory(settings),
                limit=(limit or 100) if cursor is not None else limit,
                after=cursor,
            )
        except DriveValidationError as error:
            raise HTTPException(422, str(error)) from None
        if limit is None and cursor is None:
            del page["next_cursor"]
        return JSONResponse(page, headers={"Cache-Control": "no-store"})

    def selected_share(store: MongoStore, payload: RevokeShare) -> dict[str, object]:
        factory = token_factory(settings)
        if payload.share_id:
            row = store.share(payload.share_id, token_factory=factory)
            rows = [row] if row is not None else []
        elif payload.path:
            path = store.resolve_id(
                ROOT_ID
                if payload.path == "/"
                else payload.path.rstrip("/").rsplit("/", 1)[-1]
            )
            rows = store.list_shares(path, token_factory=factory)
            if len(rows) > 1:
                raise HTTPException(409, "Choose the individual link in Shared Links.")
        else:
            raise HTTPException(422, "A link ID or item path is required.")
        if not rows:
            raise HTTPException(410, "This link has expired or been revoked.")
        return rows[0]

    @router.post("/api/v1/shares/link", dependencies=admin)
    async def copy_share(payload: RevokeShare, request: Request) -> Response:
        def lookup() -> dict[str, object]:
            row = selected_share(context.store(request), payload)
            if not row["copyable"]:
                raise HTTPException(
                    409,
                    "The original link URL is unavailable. Existing copies still "
                    "work until this link expires or is revoked.",
                )
            return {
                "auth": token_factory(settings)(str(row["id"])),
                "id": row["id"],
                "kind": row["kind"],
                "path": row["path"],
                "type": row["type"],
                "node_id": row["node_id"],
            }

        return JSONResponse(
            await asyncio.to_thread(lookup), headers={"Cache-Control": "no-store"}
        )

    @router.post(
        "/api/v1/shares",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_CREATE), scope="function"),
        ],
        status_code=201,
    )
    async def create_share(payload: ShareCreate, request: Request) -> Response:
        store = context.store(request)
        await asyncio.to_thread(check_path, store, payload.path, descendants=True)
        password_hash = (
            await asyncio.to_thread(
                share_password_hasher.hash, payload.password.get_secret_value()
            )
            if payload.password is not None
            else None
        )
        expires = chosen_expiry(payload)

        def create() -> dict[str, object]:
            token, row = store.create_share_record(
                payload.path,
                expires_at=expires,
                label=payload.label,
                token_factory=token_factory(settings),
                password_hash=password_hash,
            )
            fields = ("id", "path", "expires_at", "label", "password_required")
            return {"auth": token, **{field: row[field] for field in fields}}

        created = await asyncio.to_thread(create)
        # Never log the link token; the share ID identifies it.
        logger.info(
            "Share link created id=%s expires=%s",
            created["id"],
            created["expires_at"] or "never",
        )
        return JSONResponse(
            created, status_code=201, headers={"Cache-Control": "no-store"}
        )

    @router.patch(
        "/api/v1/shares",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_UPDATE), scope="function"),
        ],
    )
    async def update_share(payload: ShareUpdate, request: Request) -> dict[str, str]:
        changes: dict[str, str | None] = {}
        if "label" in payload.model_fields_set:
            changes["label"] = payload.label
        if "expires_at" in payload.model_fields_set:
            changes["expires_at"] = (
                payload.expires_at.isoformat() if payload.expires_at else None
            )
        if "password" in payload.model_fields_set:
            changes["password_hash"] = (
                await asyncio.to_thread(
                    share_password_hasher.hash, payload.password.get_secret_value()
                )
                if payload.password is not None
                else None
            )
        await asyncio.to_thread(
            context.store(request).update_share, payload.share_id, **changes
        )
        return {"status": "ok"}

    @router.get("/api/v1/download-links", dependencies=admin)
    async def file_download_link(
        request: Request, response: Response, path: str = Query(min_length=1)
    ) -> dict[str, object]:
        """The active Download Link of one file, without its address."""
        response.headers["Cache-Control"] = "no-store"

        state = await asyncio.to_thread(
            context.store(request).download_link,
            item_address(path),
            token_factory=token_factory(settings),
        )
        return dict(state)

    @router.post(
        "/api/v1/download-links",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_CREATE), scope="function"),
        ],
    )
    async def download_link(payload: DownloadLinkCreate, request: Request) -> Response:
        def create_or_reuse() -> dict[str, object]:
            store = context.store(request)
            factory = token_factory(settings)
            address = item_address(payload.path)
            link = store.download_link(address, token_factory=factory)["link"]
            lasting = (datetime.now(UTC) + DOWNLOAD_LINK_MIN_LEFT).isoformat()
            if (
                link is not None
                and not payload.new
                and (link["expires_at"] is None or link["expires_at"] > lasting)
            ):
                skip_operation_log(request)
                token = factory(link["id"])
            else:
                token, link = store.create_share_record(
                    address,
                    expires_at=chosen_expiry(payload),
                    token_factory=factory,
                    kind="download",
                )
            url = (
                str(request.base_url).rstrip("/")
                + "/file?"
                + urlencode({"path": link["path"], "auth": token, "download": "1"})
            )
            return {
                "id": link["id"],
                "url": url,
                "expires_at": link["expires_at"],
                "path": link["path"],
            }

        return JSONResponse(
            await asyncio.to_thread(create_or_reuse),
            headers={"Cache-Control": "no-store"},
        )

    @router.delete(
        "/api/v1/shares",
        dependencies=[
            *admin,
            Depends(log_operation(SystemOperation.SHARE_REVOKE), scope="function"),
        ],
    )
    async def revoke_share(payload: RevokeShare, request: Request) -> dict[str, object]:
        def revoke() -> None:
            store = context.store(request)
            if payload.share_id:
                store.revoke_share(payload.share_id)
            elif payload.path:
                path = store.resolve_id(
                    ROOT_ID
                    if payload.path == "/"
                    else payload.path.rstrip("/").rsplit("/", 1)[-1]
                )
                store.revoke_share(path)
            else:
                raise HTTPException(422, "A link ID or item path is required.")

        await asyncio.to_thread(revoke)
        logger.info("Share link revoked id=%s", payload.share_id or "all for an item")
        return {"status": "ok"}

    return router

"""Share link management and public shared-browse routes for /api/v1."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, SecretStr

from tgdrive.core.errors import NotDirectoryError, NotFoundError, TrashedItemError
from tgdrive.core.errors import ValidationError as DriveValidationError
from tgdrive.core.runtime import drive_admission
from tgdrive.core.security import LoginLimiter, verify_password
from tgdrive.observability.log_descriptions import SystemOperation
from tgdrive.observability.owner_logs_api import log_operation
from tgdrive.storage.catalog_common import MAX_CURSOR_LENGTH
from tgdrive.storage.catalog_shares import ShareDenied
from tgdrive.storage.demo_files import annotate, check_path
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.store import ROOT_ID
from tgdrive.web.admission import enforce_share_mutation_admission
from tgdrive.web.api_v1_catalog import folder_page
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


class ShareCreate(BaseModel):
    path: str = Field(min_length=1)
    expires_in_days: int | None = Field(default=7, ge=1, le=3650)
    expires_at: datetime | None = None
    label: str = Field(default="", max_length=80)
    password: ArchivePassword | None = None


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


def build_shares_router(context: WebContext) -> APIRouter:
    router = APIRouter()
    settings = context.settings
    admin = [Depends(context.require_admin)]
    share_attempts = LoginLimiter()
    share_verify = asyncio.Lock()
    unlock_queue = asyncio.Semaphore(UNLOCK_QUEUE)
    visitor_opens = LoginLimiter(OPENS_PER_VISITOR, 60)
    link_opens = LoginLimiter(OPENS_PER_LINK, 60)

    def describe(value: dict[str, object]) -> dict[str, object]:
        return annotate(value) if settings.demo_mode else value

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
        if drive_admission(
            context.runtime(request), check_replica=False
        ).blocks_media_and_shares:
            raise HTTPException(409, "Shared access is paused until recovery completes")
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
        expires = (
            payload.expires_at.isoformat()
            if payload.expires_at
            else (
                datetime.now(UTC) + timedelta(days=payload.expires_in_days)
            ).isoformat()
            if payload.expires_in_days
            else None
        )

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

    @router.post("/api/v1/download-links", dependencies=admin)
    async def download_link(payload: RevokeShare, request: Request) -> Response:
        def create_or_reuse() -> dict[str, object]:
            store = context.store(request)
            if not payload.path:
                raise HTTPException(422, "An item path is required.")
            path = store.resolve_id(payload.path.rstrip("/").rsplit("/", 1)[-1])
            store.get_file(path)
            factory = token_factory(settings)
            lasting = (datetime.now(UTC) + DOWNLOAD_LINK_MIN_LEFT).isoformat()
            for row in store.list_shares(path, token_factory=factory):
                if (
                    row["label"] == "Download link"
                    and row["copyable"]
                    and not row["password_required"]
                    and (row["expires_at"] is None or row["expires_at"] > lasting)
                ):
                    token, expires = factory(row["id"]), row["expires_at"]
                    break
            else:
                expires = (datetime.now(UTC) + timedelta(days=1)).isoformat()
                token = store.create_share(
                    path,
                    expires_at=expires,
                    token_factory=factory,
                    label="Download link",
                )
            url = (
                str(request.base_url).rstrip("/")
                + "/file?"
                + urlencode({"path": path, "auth": token, "download": "1"})
            )
            return {"url": url, "expires_at": expires, "path": path}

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

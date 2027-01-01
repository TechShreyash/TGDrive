"""The WebDAV address of the drive: sign-in, methods, and errors as clients expect."""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException
from pymongo.errors import PyMongoError
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from tgdrive.core import sizing
from tgdrive.core.concurrency import ResizableSemaphore
from tgdrive.core.config import Settings
from tgdrive.core.errors import (
    DriveError,
    DuplicateNameError,
    NotDirectoryError,
    NotFileError,
    NotFoundError,
    TrashedItemError,
)
from tgdrive.core.runtime import drive_admission
from tgdrive.core.security import LoginLimiter, client_group
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.store import ROOT_ID
from tgdrive.transfers.staging import StorageUnavailable
from tgdrive.transfers.tasks import TransferCapacityError
from tgdrive.transfers.uploads import ResumableUploads, UploadError
from tgdrive.web.admission import enforce_route_admission
from tgdrive.web.context import WebContext
from tgdrive.webdav import xml
from tgdrive.webdav.call import Call, Refused
from tgdrive.webdav.empty import EmptyFiles, TooManyEmptyFiles
from tgdrive.webdav.locks import LockTable
from tgdrive.webdav.passwords import AppPassword, WebDavAccess
from tgdrive.webdav.paths import PREFIX, BadAddress, requested_names
from tgdrive.webdav.pending import PendingFiles, StillBusy
from tgdrive.webdav.reading import FileReader, propfind
from tgdrive.webdav.view import DriveView
from tgdrive.webdav.writing import DriveWriter

logger = logging.getLogger(__name__)

SIGNED_IN = "tgdrive.webdav_signed_in"
# Class 2 means locks. Without it Windows and macOS only read.
CLASSES = {"DAV": "1, 2", "MS-Author-Via": "DAV"}
_READS = ("OPTIONS", "GET", "HEAD", "PROPFIND")
_WRITES = ("PUT", "DELETE", "MKCOL", "MOVE", "COPY", "PROPPATCH", "LOCK", "UNLOCK")
# Connections that used a password lately stay usable while the limit on failed
# sign-ins blocks others at the same address, such as a forgotten old mount.
_KNOWN_CLIENTS = 1024
# File answers must never act as a page of this website.
_CONTENT_POLICY = "default-src 'none'; sandbox; frame-ancestors 'none'"
_BUSY = {"Retry-After": "2"}
_CHALLENGE = {"WWW-Authenticate": 'Basic realm="TGDrive WebDAV", charset="UTF-8"'}


def signed_in(access: WebDavAccess, request: Request) -> bool:
    """Whether the password of a WebDAV request is still valid."""
    return access.allows(request.scope.get(SIGNED_IN))


def _basic_password(header: str) -> str | None:
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or len(value) > 4096:
        return None
    try:
        decoded = base64.b64decode(value.strip(), validate=True)
    except binascii.Error, ValueError:
        return None
    # Any user name is fine: the password alone says who this is.
    return decoded.decode("utf-8", "replace").partition(":")[2]


def _refusal(error: Exception) -> Refused | None:
    """What an error of the drive means for a client; None if it is unexpected."""
    match error:
        case Refused():
            return error
        case xml.BadXml() | BadAddress():
            return Refused(400, str(error))
        case PermissionError():
            return Refused(401, str(error), headers=_CHALLENGE)
        case StillBusy():
            detail = "An upload to this place is not finished. Try again shortly."
            return Refused(503, detail, headers=_BUSY)
        case TooManyEmptyFiles():
            return Refused(507, "There are too many empty files. Delete some first.")
        case TransferCapacityError():
            headers = {"Retry-After": str(error.retry_after)}
            return Refused(429, str(error), headers=headers)
        case UploadError() | StorageUnavailable() | SettingsProblem():
            return Refused(error.status, str(error))
        case RecoveryConflict():
            return Refused(503, str(error))
        case DatabaseUnavailable() | PyMongoError():
            detail = "MongoDB is unavailable. Try again shortly."
            return Refused(503, detail, headers=_BUSY)
        case DuplicateNameError():
            return Refused(409, str(error))
        case (
            NotFoundError() | NotDirectoryError() | NotFileError() | TrashedItemError()
        ):
            return Refused(404, str(error))
        case DriveError():
            return Refused(403, str(error))
        case HTTPException():
            return Refused(error.status_code, str(error.detail))
    return None


class WebDav:
    """The ASGI application at ``/dav/``."""

    def __init__(
        self,
        settings: Settings,
        context: WebContext,
        access: WebDavAccess,
        reader: FileReader,
    ) -> None:
        self.settings = settings
        self.context = context
        self.access = access
        self.reader = reader
        # Not the one of the website: a forgotten mount with a revoked password must
        # not keep the owner from signing in there.
        self.limiter = LoginLimiter()
        self._known: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._empty: EmptyFiles | None = None
        self._writer: DriveWriter | None = None
        self.locks = LockTable(lambda password: access.allows(password, write=True))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        scope["route"] = SimpleNamespace(path=PREFIX)  # For the timings by route.
        try:
            response = await self._respond(Request(scope, receive))
        except ClientDisconnect:
            return
        if self.access.enabled:
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers["Content-Security-Policy"] = _CONTENT_POLICY
        await response(scope, receive, send)

    async def _respond(self, request: Request) -> Response:
        try:
            await self.access.load()
            if not self.access.enabled:
                # The same answer as for any address that does not exist.
                return JSONResponse({"detail": "Not Found"}, 404)
            password = self._authenticate(request)
            return await self._answer(request, password)
        except Exception as error:
            refused = _refusal(error)
            if refused is None:
                raise
            return Response(
                xml.error(str(refused), refused.condition, refused.address),
                refused.status,
                headers=refused.headers,
                media_type=xml.CONTENT_TYPE,
            )

    # ---------------------------------------------------------------- access

    def _authenticate(self, request: Request) -> AppPassword:
        if self.settings.cookie_secure and request.url.scheme != "https":
            # The website does not keep a sign-in over plain HTTP either.
            raise Refused(
                403, "Use the https:// address. HTTP would show the password."
            )
        header = request.headers.get("authorization")
        if header is None:
            raise Refused(401, "Sign in with an app password.", headers=_CHALLENGE)
        client = client_group(request.client.host if request.client else "unknown")
        supplied = _basic_password(header)
        password = self.access.check(supplied) if supplied else None
        decision = self.limiter.check(client)
        if password is not None:
            known = (client, password.id)
            if decision.allowed or known in self._known:
                self._known[known] = None
                self._known.move_to_end(known)
                if len(self._known) > _KNOWN_CLIENTS:
                    self._known.popitem(last=False)
                self.access.note_used(password.id)
                request.scope[SIGNED_IN] = password.id
                return password
        if not decision.allowed:
            raise Refused(
                429,
                "Too many failed sign-ins. Try again later.",
                headers={"Retry-After": str(decision.retry_after)},
            )
        self.limiter.failure(client)
        logger.warning("WebDAV sign-in failed: wrong app password")
        raise Refused(
            401,
            "This is not a valid app password. Create one in the TGDrive settings; "
            "your website password does not work here.",
            headers=_CHALLENGE,
        )

    def _check_origin(self, request: Request) -> None:
        """No website may change files with a password that a browser remembers."""
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site", "none") not in {
            "none",
            "same-origin",
        } or (
            origin is not None
            and urlsplit(origin).netloc != request.headers.get("host")
        ):
            raise Refused(403, "Cross-origin requests are not allowed.")

    # --------------------------------------------------------------- methods

    async def _view(self, request: Request) -> DriveView:
        """The drive as it is now. The parts that remember state are kept."""
        if self._writer is not None and self._writer.store is self.context.store(
            request
        ):
            return self._writer.view
        store = self.context.store(request)
        manager = self.context.transfers(request)
        empty = EmptyFiles(lambda: store.backend)
        await empty.load()
        if not hasattr(manager, "uploads"):
            # Only a runtime for tests; the real one opens them at startup.
            manager.uploads = await asyncio.to_thread(
                ResumableUploads, self.settings, manager
            )
        if self._writer is None or self._writer.store is not store:
            view = DriveView(store, PendingFiles(manager.registry), empty)
            runtime = self.context.runtime(request)
            self._writer = DriveWriter(
                view, manager, self.locks, lambda: self._receivers(runtime)
            )
        return self._writer.view

    def _receivers(self, runtime: Any) -> ResizableSemaphore:
        """The limit on chunks in memory, shared with uploads from the website."""
        limiter = getattr(runtime, "chunk_receivers", None)
        if limiter is None:
            limiter = ResizableSemaphore(sizing.chunk_slots(self.settings))
            runtime.chunk_receivers = limiter
        return limiter

    def _methods(self, password: AppPassword) -> str:
        return ", ".join(_READS if password.read_only else (*_READS, *_WRITES))

    async def _answer(self, request: Request, password: AppPassword) -> Response:
        method = request.method
        allowed = {"Allow": self._methods(password)}
        store = self.context.store(request)
        root_id = ROOT_ID
        root_prefix: tuple[str, ...] = ()
        if password.folder_id is not None:
            status, parts = await asyncio.to_thread(
                store.folder_scope, password.folder_id
            )
            if status != "ok":
                raise Refused(
                    403,
                    "The folder for this app password is in Trash or no longer exists.",
                )
            root_id = password.folder_id
            root_prefix = tuple(parts)
        if method == "OPTIONS":
            classes = {"DAV": "1"} if password.read_only else {}
            return Response(
                headers=allowed | CLASSES | classes | {"Accept-Ranges": "bytes"}
            )
        if method not in {*_READS, *_WRITES}:
            raise Refused(
                405, "WebDAV does not have this method here.", headers=allowed
            )
        writes = method in _WRITES
        runtime = self.context.runtime(request)
        if writes:
            self._check_origin(request)
            if password.read_only:
                raise Refused(403, "This app password can only read.")
            await self._require_writable(runtime, method)
        elif drive_admission(runtime, check_replica=False).blocks_media_and_shares:
            raise Refused(503, "The drive is paused until its recovery completes.")
        view = await self._view(request)
        names = requested_names(request.scope)
        call = Call(
            request,
            runtime,
            self.access,
            password,
            names,
            writes,
            root_id=root_id,
            root_prefix=root_prefix,
        )
        if method == "PROPFIND":
            return await propfind(call, view, self.locks)
        if not writes:
            return await self.reader.read(call, view)
        assert self._writer is not None
        handlers: dict[str, Callable[[Call], Awaitable[Response]]] = {
            "PUT": self._writer.put,
            "DELETE": self._writer.delete,
            "MKCOL": self._writer.mkcol,
            "MOVE": self._writer.move,
            "COPY": self._writer.copy,
            "PROPPATCH": self._writer.proppatch,
            "LOCK": self._writer.lock,
            "UNLOCK": self._writer.unlock,
        }
        return await handlers[method](call)

    @staticmethod
    async def _require_writable(runtime: Any, method: str) -> None:
        """Follow the same pauses as the website, for example during a restore."""
        admission = await asyncio.to_thread(drive_admission, runtime)
        try:
            enforce_route_admission(admission, PREFIX, method)
        except HTTPException as error:
            raise Refused(503, str(error.detail)) from None
        except (RecoveryConflict, SettingsProblem) as error:
            raise Refused(503, str(error)) from None

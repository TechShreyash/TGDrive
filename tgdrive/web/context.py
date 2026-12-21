"""Typed dependency seam shared by web routers and route registration facades."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from fastapi import Request

from tgdrive.core.config import Settings
from tgdrive.core.runtime import Runtime
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.transfers.manager import TransferManager

type JsonDict = dict[str, object]
type AdminDependency = Callable[[Request], Awaitable[None]]
type RuntimeGetter = Callable[[Request], Runtime]
type StoreGetter = Callable[[Request], MongoStore]
type TransferGetter = Callable[[Request], TransferManager]
type IsAdminGetter = Callable[[Request], bool]
type AuthorizedFileFn = Callable[
    [Request, str, str | None], tuple[str, dict[str, object]]
]


def _unconfigured_authorized_file(
    _request: Request, _path: str, _auth: str | None
) -> tuple[str, dict[str, object]]:
    raise RuntimeError("authorized_file is not configured on this WebContext")


class WebContext(Protocol):
    """Typed context injected into TGDrive HTTP routers."""

    @property
    def settings(self) -> Settings: ...

    def runtime(self, request: Request) -> Runtime: ...

    def store(self, request: Request) -> MongoStore: ...

    def transfers(self, request: Request) -> TransferManager: ...

    def is_admin(self, request: Request) -> bool: ...

    async def require_admin(self, request: Request) -> None: ...

    def authorized_file(
        self, request: Request, path: str, auth: str | None
    ) -> tuple[str, dict[str, object]]: ...


@dataclass(frozen=True, slots=True)
class AppWebContext:
    """Concrete WebContext backed by app factory dependency callables."""

    settings: Settings
    _runtime: RuntimeGetter
    _store: StoreGetter
    _transfers: TransferGetter
    _is_admin: IsAdminGetter
    _require_admin: AdminDependency
    _authorized_file: AuthorizedFileFn = _unconfigured_authorized_file

    def runtime(self, request: Request) -> Runtime:
        return self._runtime(request)

    def store(self, request: Request) -> MongoStore:
        return self._store(request)

    def transfers(self, request: Request) -> TransferManager:
        return self._transfers(request)

    def is_admin(self, request: Request) -> bool:
        return self._is_admin(request)

    async def require_admin(self, request: Request) -> None:
        await self._require_admin(request)

    def authorized_file(
        self, request: Request, path: str, auth: str | None
    ) -> tuple[str, dict[str, object]]:
        return self._authorized_file(request, path, auth)

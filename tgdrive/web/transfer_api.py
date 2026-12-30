"""Transfer start, lookup, and cancellation routes for /api/v1 and /api adapters."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import ValidationError
from pymongo.errors import PyMongoError

from tgdrive.core.errors import DriveError
from tgdrive.recovery.backup import RecoveryConflict
from tgdrive.storage.demo_files import check_path, check_transfer, restricted_writes
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.connection_errors import TelegramConnectionError
from tgdrive.transfers.link_imports import LinkKind
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.remote import RemoteError, UnsafeRemoteURL
from tgdrive.transfers.staging import StorageUnavailable
from tgdrive.transfers.tasks import (
    TransferCapacityError,
    TransferRecord,
    TransferRegistry,
)
from tgdrive.transfers.torrent import TorrentError
from tgdrive.web.request_ids import (
    RequestCapacityError,
    RequestIdCancelled,
    RequestIdConflict,
    RequestIdNotFound,
    TransferStart,
    TransferStarts,
)
from tgdrive.web.schemas import (
    LinkImport,
    LinkImportsRequest,
    RemoteStartRequest,
    TorrentStartRequest,
    TransferCancelRequest,
    TransferLookupRequest,
)

_WRITTEN_FOR_PEOPLE = (
    DriveError,
    RecoveryConflict,
    RemoteError,
    StorageUnavailable,
    TelegramConnectionError,
    TorrentError,
    TransferCapacityError,
    TransferError,
)


class TransferManagerPort(Protocol):
    registry: TransferRegistry

    def start_remote(
        self,
        *,
        url: str,
        destination: str,
        filename: str | None,
        single_threaded: bool,
    ) -> Awaitable[TransferRecord]: ...

    def start_torrent(
        self,
        *,
        source: str,
        destination: str,
        select_files: bool,
    ) -> Awaitable[TransferRecord]: ...

    def check_link(self, kind: LinkKind, source: str) -> None: ...

    def start_links(
        self,
        kind: LinkKind,
        sources: list[str],
        destination: str,
        *,
        single_threaded: bool,
        select_files: bool,
    ) -> Awaitable[list[TransferRecord]]: ...

    def cancel_job(self, job_id: str) -> Awaitable[TransferRecord]: ...


async def check_writable(check: Callable[..., None], *args: Any) -> None:
    """Run a demo write check in a worker, because it reads the catalog.

    The checks apply only to demo visitors, so other requests skip the worker too.
    """
    if restricted_writes.get():
        await asyncio.to_thread(check, *args)


def start_problem(error: Exception) -> str:
    """What a later lookup may say about a transfer that could not start.

    Other errors can name the database server or a folder of this server.
    """
    if isinstance(error, (DatabaseUnavailable, PyMongoError)):
        return "MongoDB is unavailable. Check its connection and retry."
    shown = str(error) if isinstance(error, _WRITTEN_FOR_PEOPLE) else ""
    return shown or "The transfer could not start. Try again."


def _fingerprint(payload: RemoteStartRequest | TorrentStartRequest) -> tuple[str, ...]:
    """Tell a repeated request from another import that uses the same ID."""
    if isinstance(payload, TorrentStartRequest):
        return ("torrent", payload.path, payload.url, str(payload.select_files))
    return (
        "remote",
        payload.path,
        str(payload.url),
        payload.filename or "",
        str(payload.single_threaded),
    )


async def _claim_and_start(
    store: MongoStore,
    manager: TransferManagerPort,
    starts: TransferStarts,
    *,
    path: str,
    client_request_id: str | None,
    fingerprint: tuple[str, ...],
    start: Callable[[], Awaitable[TransferRecord]],
) -> dict[str, Any]:
    await check_writable(check_path, store, path)
    entry: TransferStart | None = None
    if client_request_id:
        entry, created = starts.claim(client_request_id, fingerprint)
        if not created:
            snapshot = entry.snapshot()
            return {"status": "ok", "id": snapshot["id"], "data": snapshot}
    try:
        # Source DNS, headers, and size admission belong to the cancellable
        # server job. Return its identity without waiting on an external host.
        record = await start()
    except Exception as exc:
        if entry:
            starts.fail(entry, start_problem(exc))
        raise
    if entry and starts.bind(entry, record):
        await manager.cancel_job(record.id)
    return {"status": "ok", "id": record.id}


async def start_remote_transfer(
    store: MongoStore,
    manager: TransferManagerPort,
    starts: TransferStarts,
    payload: RemoteStartRequest,
) -> dict[str, Any]:
    return await _claim_and_start(
        store,
        manager,
        starts,
        path=payload.path,
        client_request_id=payload.client_request_id,
        fingerprint=_fingerprint(payload),
        start=lambda: manager.start_remote(
            url=str(payload.url),
            destination=payload.path,
            filename=payload.filename,
            single_threaded=payload.single_threaded,
        ),
    )


async def start_torrent_transfer(
    store: MongoStore,
    manager: TransferManagerPort,
    starts: TransferStarts,
    payload: TorrentStartRequest,
) -> dict[str, Any]:
    return await _claim_and_start(
        store,
        manager,
        starts,
        path=payload.path,
        client_request_id=payload.client_request_id,
        fingerprint=_fingerprint(payload),
        start=lambda: manager.start_torrent(
            source=payload.url,
            destination=payload.path,
            select_files=payload.select_files,
        ),
    )


def _link_request(
    payload: LinkImportsRequest, link: LinkImport
) -> RemoteStartRequest | TorrentStartRequest:
    """The request that would import this link alone."""
    values = {
        "url": link.url,
        "path": payload.path,
        "client_request_id": link.client_request_id,
    }
    if payload.kind == "torrent":
        return TorrentStartRequest.model_validate(
            values | {"select_files": payload.select_files}
        )
    return RemoteStartRequest.model_validate(
        values | {"singleThreaded": payload.single_threaded}
    )


def _refused_link(identity: str, exc: Exception) -> dict[str, Any]:
    status, code, detail = 422, "INVALID_LINK", str(exc)
    if isinstance(exc, ValidationError):
        detail = "This is not a valid HTTP or HTTPS link."
    elif isinstance(exc, UnsafeRemoteURL):
        detail = detail[:1].upper() + detail[1:]
    elif isinstance(exc, (RequestIdConflict, RequestIdCancelled)):
        status, code = 409, "REQUEST_CONFLICT"
    elif isinstance(exc, RequestCapacityError):
        status, code = 503, "REQUEST_LIMIT_REACHED"
    elif isinstance(exc, TransferCapacityError):
        status, code = 429, exc.code
    return {
        "client_request_id": identity,
        "status": status,
        "code": code,
        "error": detail,
    }


async def start_link_transfers(
    store: MongoStore,
    manager: TransferManagerPort,
    starts: TransferStarts,
    payload: LinkImportsRequest,
) -> dict[str, Any]:
    """Start several imports with one database write and report each link."""
    await check_writable(check_path, store, payload.path)
    refused: dict[str, dict[str, Any]] = {}
    entries: dict[str, TransferStart] = {}
    new: list[tuple[TransferStart, str]] = []
    for link in payload.links:
        identity = link.client_request_id
        try:
            item = _link_request(payload, link)
            manager.check_link(payload.kind, str(item.url))
            entry, created = starts.claim(identity, _fingerprint(item))
        except (
            ValidationError,
            UnsafeRemoteURL,
            TorrentError,
            RequestIdConflict,
            RequestIdCancelled,
            RequestCapacityError,
        ) as exc:
            refused[identity] = _refused_link(identity, exc)
            continue
        entries[identity] = entry
        if created:
            new.append((entry, str(item.url)))
    if new:
        try:
            records = await manager.start_links(
                payload.kind,
                [source for _, source in new],
                payload.path,
                single_threaded=payload.single_threaded,
                select_files=payload.select_files,
            )
        except Exception as exc:
            for entry, _ in new:
                starts.fail(entry, start_problem(exc))
            raise
        # Every job gets its request ID before anything else can wait.
        cancelled = [
            record.id
            for (entry, _), record in zip(new, records, strict=False)
            if starts.bind(entry, record)
        ]
        for entry, _ in new[len(records) :]:
            full = TransferCapacityError()
            starts.fail(entry, str(full))
            refused[entry.request_id] = _refused_link(entry.request_id, full)
        for identity in cancelled:
            await manager.cancel_job(identity)
    return {
        "status": "ok",
        "results": [
            refused.get(link.client_request_id)
            or _accepted_link(entries[link.client_request_id])
            for link in payload.links
        ],
    }


def _accepted_link(entry: TransferStart) -> dict[str, Any]:
    if entry.record is None:
        return {
            "client_request_id": entry.request_id,
            "status": 409,
            "code": "REQUEST_IN_PROGRESS",
            "error": "The server is still accepting this link. Try again in a moment.",
        }
    snapshot = entry.snapshot()
    return {
        "client_request_id": entry.request_id,
        "status": 200,
        "id": snapshot["id"],
        "data": snapshot,
    }


def lookup_transfer_by_request(
    starts: TransferStarts,
    payload: TransferLookupRequest,
) -> dict[str, Any]:
    snapshot = starts.get(payload.client_request_id).snapshot()
    return {"status": "ok", "id": snapshot["id"], "data": snapshot}


async def cancel_transfer_operation(
    store: MongoStore,
    manager: TransferManagerPort,
    starts: TransferStarts,
    payload: TransferCancelRequest,
) -> dict[str, Any]:
    if payload.client_request_id:
        try:
            existing = starts.get(payload.client_request_id)
        except RequestIdNotFound:
            existing = None
        # Refuse a committed upload before setting any cancellation intent.
        if existing is not None and existing.record is not None:
            await check_writable(check_transfer, store, existing.record)
            await manager.cancel_job(existing.record.id)
        entry = starts.cancel(payload.client_request_id)
        snapshot = entry.snapshot()
    else:
        if payload.id is None:
            raise HTTPException(422, "Transfer ID or client_request_id is required")
        await check_writable(check_transfer, store, manager.registry.get(payload.id))
        snapshot = (await manager.cancel_job(payload.id)).as_dict()
    return {"status": "ok", "id": snapshot["id"], "data": snapshot}


def register_transfer_routes(
    app: FastAPI,
    *,
    require_admin: Callable[..., Any],
    get_store: Callable[[Request], MongoStore],
    get_manager: Callable[[Request], TransferManagerPort],
    starts: TransferStarts,
) -> None:
    admin = [Depends(require_admin)]

    @app.post("/api/v1/transfers/url", dependencies=admin)
    async def start_remote_v1(
        payload: RemoteStartRequest, request: Request
    ) -> dict[str, Any]:
        return await start_remote_transfer(
            get_store(request), get_manager(request), starts, payload
        )

    @app.post("/api/v1/transfers/torrent", dependencies=admin)
    async def start_torrent_v1(
        payload: TorrentStartRequest, request: Request
    ) -> dict[str, Any]:
        return await start_torrent_transfer(
            get_store(request), get_manager(request), starts, payload
        )

    @app.post("/api/v1/transfers/links", dependencies=admin)
    async def start_links_v1(
        payload: LinkImportsRequest, request: Request
    ) -> dict[str, Any]:
        return await start_link_transfers(
            get_store(request), get_manager(request), starts, payload
        )

    @app.post("/api/v1/transfers/requests/lookup", dependencies=admin)
    async def lookup_transfer_v1(payload: TransferLookupRequest) -> dict[str, Any]:
        return lookup_transfer_by_request(starts, payload)

    @app.post("/api/v1/transfers/cancel", dependencies=admin)
    async def cancel_transfer_v1(
        payload: TransferCancelRequest, request: Request
    ) -> dict[str, Any]:
        return await cancel_transfer_operation(
            get_store(request), get_manager(request), starts, payload
        )

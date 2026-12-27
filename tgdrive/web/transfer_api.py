"""Transfer start, lookup, and cancellation routes for /api/v1 and /api adapters."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from fastapi import Depends, FastAPI, HTTPException, Request

from tgdrive.storage.demo_files import check_path, check_transfer, restricted_writes
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.transfers.tasks import TransferRecord, TransferRegistry
from tgdrive.web.request_ids import RequestIdNotFound, TransferStart, TransferStarts
from tgdrive.web.schemas import (
    RemoteStartRequest,
    TorrentStartRequest,
    TransferCancelRequest,
    TransferLookupRequest,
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

    def cancel_job(self, job_id: str) -> Awaitable[TransferRecord]: ...


async def check_writable(check: Callable[..., None], *args: Any) -> None:
    """Run a demo write check in a worker, because it reads the catalog.

    The checks apply only to demo visitors, so other requests skip the worker too.
    """
    if restricted_writes.get():
        await asyncio.to_thread(check, *args)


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
            starts.fail(entry, str(exc) or type(exc).__name__)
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
        fingerprint=(
            "remote",
            payload.path,
            str(payload.url),
            payload.filename or "",
            str(payload.single_threaded),
        ),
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
        fingerprint=(
            "torrent",
            payload.path,
            payload.url,
            str(payload.select_files),
        ),
        start=lambda: manager.start_torrent(
            source=payload.url,
            destination=payload.path,
            select_files=payload.select_files,
        ),
    )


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

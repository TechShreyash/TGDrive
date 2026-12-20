"""Transfer start, lookup, and cancellation routes for /api/v1 and /api adapters."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request

from tgdrive.storage.demo_files import check_path, check_transfer
from tgdrive.web.request_ids import RequestIdNotFound, TransferStart, TransferStarts
from tgdrive.web.schemas import (
    RemoteStartRequest,
    TorrentStartRequest,
    TransferCancelRequest,
    TransferLookupRequest,
)


async def start_remote_transfer(
    store: Any,
    manager: Any,
    starts: TransferStarts,
    payload: RemoteStartRequest,
) -> dict[str, Any]:
    check_path(store, payload.path)
    entry: TransferStart | None = None
    if payload.client_request_id:
        entry, created = starts.claim(
            payload.client_request_id,
            (
                "remote",
                payload.path,
                str(payload.url),
                payload.filename or "",
                str(payload.single_threaded),
            ),
        )
        if not created:
            snapshot = entry.snapshot()
            return {"status": "ok", "id": snapshot["id"], "data": snapshot}
    try:
        # Source DNS, headers and size admission belong to the cancellable
        # server job. Return its identity without waiting on an external host.
        record = await manager.start_remote(
            url=str(payload.url),
            destination=payload.path,
            filename=payload.filename,
            single_threaded=payload.single_threaded,
        )
    except Exception as exc:
        if entry:
            starts.fail(entry, str(exc) or type(exc).__name__)
        raise
    if entry and starts.bind(entry, record):
        await manager.cancel_job(record.id)
    return {"status": "ok", "id": record.id}


async def start_torrent_transfer(
    store: Any,
    manager: Any,
    starts: TransferStarts,
    payload: TorrentStartRequest,
) -> dict[str, Any]:
    check_path(store, payload.path)
    entry: TransferStart | None = None
    if payload.client_request_id:
        entry, created = starts.claim(
            payload.client_request_id,
            ("torrent", payload.path, payload.url, str(payload.select_files)),
        )
        if not created:
            snapshot = entry.snapshot()
            return {"status": "ok", "id": snapshot["id"], "data": snapshot}
    try:
        record = await manager.start_torrent(
            source=payload.url,
            destination=payload.path,
            select_files=payload.select_files,
        )
    except Exception as exc:
        if entry:
            starts.fail(entry, str(exc) or type(exc).__name__)
        raise
    if entry and starts.bind(entry, record):
        await manager.cancel_job(record.id)
    return {"status": "ok", "id": record.id}


def lookup_transfer_by_request(
    starts: TransferStarts,
    payload: TransferLookupRequest,
) -> dict[str, Any]:
    snapshot = starts.get(payload.client_request_id).snapshot()
    return {"status": "ok", "id": snapshot["id"], "data": snapshot}


async def cancel_transfer_operation(
    store: Any,
    manager: Any,
    starts: TransferStarts,
    payload: TransferCancelRequest,
) -> dict[str, Any]:
    cancel = getattr(manager, "cancel_job", manager.registry.cancel)
    if payload.client_request_id:
        try:
            existing = starts.get(payload.client_request_id)
        except RequestIdNotFound:
            existing = None
        # Refuse a committed upload before setting any cancellation intent.
        if existing is not None and existing.record is not None:
            check_transfer(store, existing.record)
            await cancel(existing.record.id)
        entry = starts.cancel(payload.client_request_id)
        snapshot = entry.snapshot()
    else:
        assert payload.id is not None
        check_transfer(store, manager.registry.get(payload.id))
        snapshot = (await cancel(payload.id)).as_dict()
    return {"status": "ok", "id": snapshot["id"], "data": snapshot}


def register_transfer_routes(
    app: FastAPI,
    *,
    require_admin: Callable[..., Any],
    get_store: Callable[[Request], Any],
    get_manager: Callable[[Request], Any],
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

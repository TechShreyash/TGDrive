"""Contract tests for /api/v1/transfers/* routes and /api/* adapters."""

from __future__ import annotations

from unittest.mock import AsyncMock

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login

TORRENT_SOURCE = "magnet:?xt=urn:btih:" + "a" * 40


def test_v1_url_import_lookup_and_cancel_share_request_identity(app_client):
    client, _store, runtime, _settings = app_client
    payload = {
        "url": "https://example.com/archive.tar",
        "path": "/",
        "filename": "archive.tar",
        "singleThreaded": False,
        "client_request_id": "v1-url-request-0001",
    }

    assert client.post("/api/v1/transfers/url", json=payload).status_code == 401
    assert (
        client.post(
            "/api/v1/transfers/requests/lookup",
            json={"client_request_id": payload["client_request_id"]},
        ).status_code
        == 401
    )
    assert client.post("/api/v1/transfers/cancel", json={}).status_code == 401

    login(client)
    started = client.post("/api/v1/transfers/url", json=payload)
    assert started.status_code == 200
    job_id = started.json()["id"]

    # Compatibility adapter deduplicates against the same request store.
    duplicate = client.post("/api/startFileDownloadFromUrl", json=payload)
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == job_id

    lookup = client.post(
        "/api/v1/transfers/requests/lookup",
        json={"client_request_id": payload["client_request_id"]},
    )
    assert lookup.status_code == 200
    assert lookup.json()["id"] == job_id

    cancelled = client.post(
        "/api/v1/transfers/cancel",
        json={"client_request_id": payload["client_request_id"]},
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["id"] == job_id
    assert cancelled.json()["data"]["status"] == "cancelled"
    assert runtime.transfers.registry.get(job_id).cancel_event.is_set()


def test_v1_torrent_import_deduplicates_with_legacy_adapter(app_client):
    client, _store, runtime, _settings = app_client

    async def create(**kwargs):
        return await runtime.transfers.registry.create(
            "torrent_metadata", context={"kind": "torrent", "name": "Album"}
        )

    runtime.transfers.start_torrent = AsyncMock(side_effect=create)
    payload = {
        "url": TORRENT_SOURCE,
        "path": "/",
        "select_files": True,
        "client_request_id": "v1-torrent-request-0001",
    }

    assert client.post("/api/v1/transfers/torrent", json=payload).status_code == 401
    login(client)

    first = client.post("/api/v1/transfers/torrent", json=payload)
    assert first.status_code == 200
    job_id = first.json()["id"]

    repeat = client.post("/api/startTorrentDownload", json=payload)
    assert repeat.status_code == 200
    assert repeat.json()["id"] == job_id
    assert runtime.transfers.start_torrent.await_count == 1
    runtime.transfers.start_torrent.assert_awaited_with(
        source=TORRENT_SOURCE, destination="/", select_files=True
    )

    changed = payload | {"select_files": False}
    assert client.post("/api/v1/transfers/torrent", json=changed).status_code == 409

    cancelled = client.post("/api/v1/transfers/cancel", json={"id": job_id})
    assert cancelled.status_code == 200
    assert cancelled.json()["id"] == job_id
    assert cancelled.json()["data"]["status"] == "cancelled"

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.responses import Response

import tests.support.app_fixtures as fixtures
from tgdrive.media.port import MediaQueueFull, TelegramFileNotFound
from tgdrive.web.media_streaming import _prime_response

app_client = fixtures.app_client


def test_file_status_keeps_retry_guidance_scoped_to_authorized_file(
    app_client, monkeypatch
):
    client, store, runtime, _settings = app_client
    file = store.add_file("/", "image.png", 77, 5)
    path = "/" + file["id"]
    auth = store.create_share(path)
    params = {"path": path, "auth": auth, "request_id": "viewer"}
    runtime.pool = SimpleNamespace(queue_estimate=lambda _id: None)

    async def overloaded(**kwargs):
        assert kwargs["request_status"]["phase"] == "checking_file"
        raise MediaQueueFull(retry_after=17)

    monkeypatch.setattr("tgdrive.web.app.stream_telegram_file", overloaded)
    response = client.get("/file", params=params)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "17"
    status = client.get("/api/v1/file-status", params=params).json()
    assert status["phase"] == "retry_wait"
    assert status["code"] == "TELEGRAM_QUEUE_FULL"
    assert 0 < status["retry_after"] <= 17
    assert status["queue"] is None

    other = store.add_file("/", "other.png", 78, 8)
    other_path = "/" + other["id"]
    unrelated = client.get(
        "/api/v1/file-status",
        params=params | {"path": other_path, "auth": store.create_share(other_path)},
    ).json()
    assert unrelated["phase"] is None and unrelated["code"] is None
    assert unrelated["retry_after"] is None and unrelated["queue"] is None
    assert (
        client.get(
            "/api/v1/file-status", params={"path": path, "request_id": "viewer"}
        ).status_code
        == 403
    )

    async def conditional(**kwargs):
        assert kwargs["request_status"]["phase"] == "checking_file"
        assert kwargs["request_status"]["code"] is None
        return Response(status_code=304)

    monkeypatch.setattr("tgdrive.web.app.stream_telegram_file", conditional)
    assert client.get("/file", params=params).status_code == 304
    status = client.get("/api/v1/file-status", params=params).json()
    assert status["phase"] is None and status["retry_after"] is None
    store.revoke_share(path)
    assert client.get("/api/v1/file-status", params=params).status_code == 403


@pytest.mark.parametrize(
    "endpoint,loader,name",
    [
        ("/file", "tgdrive.web.app.stream_telegram_file", "photo.png"),
        ("/api/v1/preview", "tgdrive.web.app.describe_preview", "notes.txt"),
        ("/api/v1/media", "tgdrive.web.app.describe_media", "photo.png"),
        ("/api/v1/books", "tgdrive.media.archive_preview.parse_archive", "a.zip"),
    ],
)
def test_file_missing_from_telegram_advises_owner_and_only_informs_visitor(
    app_client, monkeypatch, endpoint, loader, name
):
    client, store, runtime, _ = app_client
    runtime.pool = SimpleNamespace(queue_estimate=lambda _id: None)
    path = "/" + store.add_file("/", name, 77, 5)["id"]
    params = {"path": path, "request_id": "viewer"}
    visitor = params | {"auth": store.create_share(path)}
    fixtures.login(client)

    async def missing(*_args, **_kwargs):
        raise TelegramFileNotFound("Message 77 is gone")

    monkeypatch.setattr(loader, missing)
    answers = []
    for query, expected in ((params, "Restore it from"), (visitor, "who shared it")):
        response = client.get(endpoint, params=query)
        assert response.status_code == 404
        answer = response.json()
        assert answer["code"] == "TELEGRAM_FILE_MISSING"
        assert expected in answer["detail"]
        assert "77" not in answer["detail"]
        answers.append(answer)
        if endpoint == "/file":
            # An image or audio element cannot read the answer; its viewer asks here.
            status = client.get("/api/v1/file-status", params=query).json()
            assert status["phase"] == "error"
            assert status["code"] == answer["code"]
            assert status["detail"] == answer["detail"]
            assert status["started"] is False
    assert "channel" not in answers[1]["detail"]


def test_file_status_tells_a_lost_connection_from_a_delivered_file(app_client):
    client, store, runtime, settings = app_client
    file = store.add_file("/", "image.png", 77, 5)
    path = "/" + file["id"]
    params = {"path": path, "auth": store.create_share(path), "request_id": "viewer"}
    runtime.pool = SimpleNamespace(queue_estimate=lambda _id: None)

    def started() -> bool:
        return client.get("/api/v1/file-status", params=params).json()["started"]

    assert started() is False
    progress = client.app.state.file_requests.begin(
        "viewer", (settings.storage_channel, 77, 5), ""
    )
    assert started() is False
    progress.update(phase=None, started=True)
    assert started() is True


def test_file_status_reports_metadata_and_origin_admission_separately(app_client):
    client, store, runtime, settings = app_client
    file = store.add_file("/", "image.png", 77, 5)
    path = "/" + file["id"]
    params = {"path": path, "auth": store.create_share(path), "request_id": "viewer"}
    queue = None
    runtime.pool = SimpleNamespace(queue_estimate=lambda _id: queue)
    progress = client.app.state.file_requests.begin(
        "viewer", (settings.storage_channel, 77, 5), "bytes=0-4"
    )
    status = client.get("/api/v1/file-status", params=params).json()
    assert status["phase"] == "checking_file" and status["queue"] is None
    queue = dict(position=2, queued_operations=1, active_operations=0)
    status = client.get("/api/v1/file-status", params=params).json()
    assert status["phase"] == "waiting_for_telegram" and status["queue"] == queue
    progress["phase"] = "receiving"
    queue = None
    assert (
        client.get("/api/v1/file-status", params=params).json()["phase"] == "receiving"
    )


def test_prefetch_does_not_erase_overlapping_range_failure(app_client, monkeypatch):
    client, store, runtime, _ = app_client
    file = store.add_file("/", "original.mkv", 77, 8)
    path = "/" + file["id"]
    params = {"path": path, "auth": store.create_share(path), "request_id": "viewer"}
    runtime.pool = SimpleNamespace(queue_estimate=lambda _id: None)
    main_started, finish_main = Event(), Event()
    release = AsyncMock()

    async def stream(**kwargs):
        if kwargs["request"].headers["range"] == "bytes=4-7":
            return Response(b"next", status_code=206)

        async def body():
            yield b"a"
            main_started.set()
            assert await asyncio.to_thread(finish_main.wait, 5)
            raise MediaQueueFull(retry_after=8)

        return await _prime_response(
            body(),
            release=release,
            status=206,
            mime_type="video/x-matroska",
            headers={},
            request_status=kwargs["request_status"],
        )

    monkeypatch.setattr("tgdrive.web.app.stream_telegram_file", stream)
    with ThreadPoolExecutor(max_workers=1) as executor:
        main = executor.submit(
            client.get, "/file", params=params, headers={"Range": "bytes=0-3"}
        )
        try:
            assert main_started.wait(5)
            prefetch = client.get(
                "/file", params=params, headers={"Range": "bytes=4-7"}
            )
            assert prefetch.status_code == 206
        finally:
            finish_main.set()
        failure = main.exception(timeout=5)
        assert failure is not None and isinstance(failure.__cause__, MediaQueueFull)

    status = client.get("/api/v1/file-status", params=params).json()
    assert status["phase"] == "retry_wait"
    assert status["code"] == "TELEGRAM_QUEUE_FULL"
    assert 0 < status["retry_after"] <= 8

    async def recovered(**_kwargs):
        return Response(b"main", status_code=206)

    monkeypatch.setattr("tgdrive.web.app.stream_telegram_file", recovered)
    assert (
        client.get("/file", params=params, headers={"Range": "bytes=0-3"}).status_code
        == 206
    )
    assert client.get("/api/v1/file-status", params=params).json()["code"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("after_headers", [False, True])
@pytest.mark.parametrize("asgi_version", ["2.3", "2.4"])
async def test_stream_overload_preserves_retry_status_before_and_after_headers(
    after_headers, asgi_version
):
    progress = dict(phase="checking_file", code=None, retry_at=None)
    release = AsyncMock()

    async def source():
        if after_headers:
            yield b"first"
        raise MediaQueueFull(retry_after=9)

    response = await _prime_response(
        source(),
        release=release,
        status=200,
        mime_type="image/png",
        headers={},
        request_status=progress,
    )
    assert progress.get("started", False) is after_headers
    if after_headers:
        assert progress["phase"] == "receiving"

        async def receive():
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        with pytest.raises(MediaQueueFull):
            await response(
                {"type": "http", "asgi": {"spec_version": asgi_version}},
                receive,
                AsyncMock(),
            )
    else:
        assert response.status_code == 503 and response.headers["retry-after"] == "9"
    assert progress["phase"] == "retry_wait"
    assert progress["code"] == "TELEGRAM_QUEUE_FULL"
    assert progress["retry_at"] is not None
    release.assert_awaited_once()


@pytest.mark.asyncio
async def test_completed_response_clears_receiving_status():
    progress = dict(phase="checking_file", code=None, retry_at=None)

    async def source():
        yield b"image"

    response = await _prime_response(
        source(),
        release=AsyncMock(),
        status=200,
        mime_type="image/png",
        headers={},
        request_status=progress,
    )
    assert progress["phase"] == "receiving"
    await response(
        {"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), AsyncMock()
    )
    assert progress["phase"] is None


@pytest.mark.asyncio
async def test_cancelled_lease_cleanup_still_clears_receiving_status():
    progress = dict(phase="checking_file", code=None, retry_at=None)

    async def source():
        yield b"image"

    response = await _prime_response(
        source(),
        release=AsyncMock(side_effect=asyncio.CancelledError()),
        status=200,
        mime_type="image/png",
        headers={},
        request_status=progress,
    )
    with pytest.raises(asyncio.CancelledError):
        await response(
            {"type": "http", "asgi": {"spec_version": "2.4"}},
            AsyncMock(),
            AsyncMock(),
        )
    assert progress["phase"] is None

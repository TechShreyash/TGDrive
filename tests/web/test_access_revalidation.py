"""Capabilities are checked again after slow metadata/preview work."""

import pytest
from fastapi import HTTPException

import tgdrive.web.app as app_module
from tests.support.app_fixtures import app_client as client_fixture
from tests.support.app_fixtures import login
from tests.support.mongo_fixtures import commit_unseen_change, new_store
from tgdrive.media.media_reader import media_cache_for
from tgdrive.media.port import TelegramFileNotFound
from tgdrive.web.media_streaming import stream_telegram_file

app_client = client_fixture


@pytest.mark.parametrize(
    "endpoint,helper",
    [
        ("/api/v1/preview", "describe_preview"),
        ("/api/v1/media", "describe_media"),
    ],
)
def test_revoked_during_preview_work_is_not_delivered_even_to_owner(
    app_client, monkeypatch, endpoint, helper
):
    client, store, _, _ = app_client
    identity = store.add_file("/", "secret.txt", 123, 4)["id"]
    path = "/" + identity
    token = store.create_share(path)
    login(client)

    async def slow_result(**kwargs):
        assert store.authorize_file(path, token)
        store.revoke_share(path)
        return {"kind": "text", "text": "secret", "size": 4}

    monkeypatch.setattr(app_module, helper, slow_result)
    response = client.get(endpoint, params={"path": path, "auth": token})
    assert response.status_code == 403
    assert "secret" not in response.text


@pytest.mark.parametrize(
    "endpoint,loader,name,error,status",
    [
        (
            "/api/v1/preview",
            "tgdrive.web.app.describe_preview",
            "preview.txt",
            TelegramFileNotFound(),
            404,
        ),
        (
            "/api/v1/media",
            "tgdrive.web.app.describe_media",
            "preview.mkv",
            TelegramFileNotFound(),
            404,
        ),
        (
            "/api/v1/books",
            "tgdrive.media.archive_preview.parse_archive",
            "preview.zip",
            HTTPException(422, "The ZIP could not be read."),
            422,
        ),
    ],
)
@pytest.mark.parametrize("revoked", [False, True])
def test_preview_errors_require_current_access(
    app_client, monkeypatch, endpoint, loader, name, error, status, revoked
):
    client, store, _, _ = app_client
    login(client)
    path = "/" + store.add_file("/", name, 123, 4)["id"]
    auth = store.create_share(path)

    async def unreadable(*args, **kwargs):
        if revoked:
            store.revoke_share(path)
        raise error

    monkeypatch.setattr(loader, unreadable)
    response = client.get(endpoint, params={"path": path, "auth": auth})
    assert response.status_code == (403 if revoked else status)


@pytest.mark.parametrize("change", ["password", "expiry"])
def test_cached_zip_listing_requires_current_link_access(
    app_client, monkeypatch, change
):
    client, store, _, _ = app_client
    login(client)
    path = "/" + store.add_file("/", "preview.zip", 123, 4)["id"]
    creation = client.post(
        "/api/v1/shares", json={"path": path, "password": "original"}
    )
    assert creation.status_code == 201
    share = creation.json()
    auth = share["auth"]
    assert client.post(
        "/api/v1/shared/unlock", json={"auth": auth, "password": "original"}
    ).is_success
    calls = []

    async def parse(*args):
        calls.append(True)
        return {"kind": "archive", "entries": []}

    monkeypatch.setattr("tgdrive.media.archive_preview.parse_archive", parse)
    params = {"path": path, "auth": auth}
    initial = client.get("/api/v1/books", params=params)
    assert initial.status_code == 200
    headers = {"If-None-Match": initial.headers["etag"]}
    conditional = client.get("/api/v1/books", params=params, headers=headers)
    assert conditional.status_code == 304
    assert conditional.content == b""

    if change == "password":
        assert client.patch(
            "/api/v1/shares",
            json={"share_id": share["id"], "password": "replacement"},
        ).is_success
    else:
        expiry = store.list_shares()[0]["expires_at"]
        monkeypatch.setattr("tgdrive.storage.store._utc_now", lambda: expiry)
    denied = client.get("/api/v1/books", params=params, headers=headers)
    assert denied.status_code == 403
    assert "entries" not in denied.json()
    assert "etag" not in denied.headers

    owner = client.get("/api/v1/books", params={"path": path})
    assert owner.status_code == 200
    assert owner.json() == initial.json()
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("owner,paced", [(False, False), (True, False), (True, True)])
async def test_revoking_a_share_stops_cached_http_body_even_with_owner_cookie(
    tmp_path, owner, paced
):
    import asyncio
    from urllib.parse import urlencode

    from starlette.types import Message

    from tests.media.test_pooled_media import account
    from tests.media.test_stream_delivery import request
    from tests.media.test_streaming import response_body
    from tests.support.app_fixtures import FakeRuntime, make_settings
    from tgdrive.core.security import SESSION_COOKIE
    from tgdrive.media.media_reader import BLOCK
    from tgdrive.telegram.client_pool import ClientPool
    from tgdrive.transfers.bandwidth import FileBandwidth

    settings = make_settings(tmp_path)
    payload = b"".join(bytes([index]) * BLOCK for index in range(8))
    client = account("bot", payload)
    pool = ClientPool([client], media_cache_dir=tmp_path / "media-cache")
    await pool.start()
    store = new_store(tmp_path / "drive")
    identity = store.add_file("/", "private.mkv", 77, len(payload))["id"]
    path = "/" + identity
    token = store.create_share(path)
    limits = FileBandwidth()

    class PacedRuntime(FakeRuntime):
        bandwidth = limits

    runtime = PacedRuntime(store) if paced else FakeRuntime(store)
    runtime.pool = pool
    wire_chunk = limits.upload.quantum() if paced else BLOCK
    app = app_module.create_app(settings, runtime=runtime)
    headers = [(b"host", b"testserver")]
    cookie = None
    if owner:
        cookie = app.state.sessions.create()
        headers.append((b"cookie", f"{SESSION_COOKIE}={cookie}".encode()))

    def scope(*, supplied_token=True):
        params = {"path": path}
        if supplied_token:
            params["auth"] = token
        return {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/file",
            "raw_path": b"/file",
            "query_string": urlencode(params).encode(),
            "headers": headers,
            "server": ("testserver", 443),
            "client": ("test", 123),
            "asgi": {"version": "3.0", "spec_version": "2.4"},
        }

    receive = asyncio.Queue[Message]().get

    async def let_wire_wait():
        if paced:
            # A slow downstream connection can stall between wire slices.
            await asyncio.sleep(0.6)

    sent = []
    try:
        warm = await stream_telegram_file(
            pool=pool,
            channel_id=settings.storage_channel,
            message_id=77,
            file_name="private.mkv",
            expected_size=len(payload),
            request=request(),
        )
        assert await response_body(warm) == payload
        reads = sum(client.native.requests.values())

        async def revoke_on_first_body(value):
            first_body = not any(message.get("body") for message in sent)
            sent.append(value)
            if first_body and value.get("body"):
                store.revoke_share(path)
                await let_wire_wait()

        # Once headers/body have started, ASGI cannot replace the status with
        # 403. It aborts delivery instead, keeping already-sent bytes unrecalled.
        with pytest.raises(RuntimeError, match="response already started"):
            await app(scope(), receive, revoke_on_first_body)
        delivered = b"".join(
            value.get("body", b"")
            for value in sent
            if value["type"] == "http.response.body"
        )
        assert delivered == payload[:wire_chunk]
        assert sum(client.native.requests.values()) == reads
        assert media_cache_for(pool).scratch.used == 0
        assert media_cache_for(pool)._active_streams == 0
        assert not media_cache_for(pool).memory.flights
        assert all(row.active_leases == 0 for row in await pool.status())

        denied = []

        async def collect(value):
            denied.append(value)

        await app(scope(), receive, collect)
        assert denied[0]["status"] == 403
        if cookie is not None:
            denied.clear()
            await app(scope(supplied_token=False), receive, collect)
            assert denied[0]["status"] == 200
            assert b"".join(value.get("body", b"") for value in denied) == payload
            sent.clear()

            async def replace_on_first_body(value):
                first_body = not any(message.get("body") for message in sent)
                sent.append(value)
                if first_body and value.get("body"):
                    store.db.nodes.update_one(
                        {"_id": identity}, {"$set": {"message_id": 78}}
                    )
                    commit_unseen_change(store)
                    await let_wire_wait()

            with pytest.raises(
                RuntimeError, match="response already started"
            ) as replaced:
                await app(scope(supplied_token=False), receive, replace_on_first_body)
            assert getattr(replaced.value.__cause__, "status_code", None) == 409
            assert (
                b"".join(value.get("body", b"") for value in sent)
                == payload[:wire_chunk]
            )
            assert all(row.active_leases == 0 for row in await pool.status())
            store.db.nodes.update_one({"_id": identity}, {"$set": {"message_id": 77}})
            commit_unseen_change(store)
            sent.clear()

            async def logout_on_first_body(value):
                first_body = not any(message.get("body") for message in sent)
                sent.append(value)
                if first_body and value.get("body"):
                    app.state.sessions.revoke(cookie)
                    await let_wire_wait()

            with pytest.raises(RuntimeError, match="response already started"):
                await app(scope(supplied_token=False), receive, logout_on_first_body)
            assert (
                b"".join(value.get("body", b"") for value in sent)
                == payload[:wire_chunk]
            )
            assert sum(client.native.requests.values()) == reads
            assert all(row.active_leases == 0 for row in await pool.status())
        assert store.get_file(path)["size"] == len(payload)
    finally:
        await media_cache_for(pool).close()
        await pool.stop()
        app.state.sessions.close()
        runtime.transfers.registry.close()
        store.close()

"""Poster reads preserve file access boundaries and never fetch original video bytes."""

from __future__ import annotations

import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

import tests.support.app_fixtures as fixtures
from tests.media.test_multipart_streaming import MultipartClient
from tests.support.media_fixtures import build_parts
from tests.support.mongo_fixtures import commit_unseen_change
from tgdrive.media.generated_thumbnails import location, save
from tgdrive.media.media_reader import media_cache_for
from tgdrive.media.posters import load_poster
from tgdrive.media.thumbnails import Thumbnail, ThumbnailCache
from tgdrive.storage.file_parts import MAX_POSTER_BYTES
from tgdrive.telegram.client_pool import ClientPool

app_client = fixtures.app_client

# Transport/signature fixture; browser tests own actual image decoding quality.
JPEG = b"\xff\xd8\xff" + b"poster-frame" * 14000 + b"\xff\xd9"
SMALL_JPEG = b"\xff\xd8\xffsmall\xff\xd9"
POSTER = {
    "message_id": 201,
    "size": len(JPEG),
    "sha256": hashlib.sha256(JPEG).hexdigest(),
    "document_id": 9001,
}
THUMBNAIL = {
    "message_id": 202,
    "size": len(SMALL_JPEG),
    "sha256": hashlib.sha256(SMALL_JPEG).hexdigest(),
    "document_id": 9002,
}


def setup_poster(app_client, monkeypatch, *, content=JPEG, before_read=None):
    client, store, _, _ = app_client
    item = store.add_file(
        "/", "video.mkv", 101, 9_000_000_000, poster=POSTER, thumbnail=THUMBNAIL
    )
    reads = []

    async def read(_pool, _channel, data, start, count, authorize, *, background):
        await authorize()
        reads.append((data, start, count, background))
        if before_read:
            before_read()
        if data["message_id"] == THUMBNAIL["message_id"]:
            return SMALL_JPEG
        return content

    monkeypatch.setattr("tgdrive.media.file_range.read_range", read)
    return client, store, "/" + item["id"], reads


def test_grid_thumbnail_uses_verified_poster_and_versioned_disk_cache_only(
    app_client, monkeypatch
):
    client, _, path, reads = setup_poster(app_client, monkeypatch)

    async def forbidden(*args, **kwargs):
        raise AssertionError(
            "Serving /api/v1/thumbnail must not render or hit provider"
        )

    monkeypatch.setattr(client.app.state.thumbnail_repair, "render_image", forbidden)
    monkeypatch.setattr("tgdrive.web.app.load_thumbnail", forbidden)
    fixtures.login(client)
    response = client.get("/api/v1/thumbnail", params={"path": path})
    assert response.status_code == 200 and response.content == SMALL_JPEG
    assert len(reads) == 1
    client.app.state.thumbnails._entries.clear()
    client.app.state.thumbnails.bytes = 0
    assert client.get("/api/v1/thumbnail", params={"path": path}).content == SMALL_JPEG
    assert len(reads) == 1
    assert (
        client.get(
            "/api/v1/thumbnail",
            params={"path": path},
            headers={"If-None-Match": response.headers["etag"]},
        ).status_code
        == 304
    )
    assert (
        client.get(
            "/api/v1/thumbnail", params={"path": path, "auth": "invalid"}
        ).status_code
        == 403
    )


@pytest.mark.parametrize("field,value", [("document_id", 9009), ("nonce", "a" * 32)])
def test_changed_poster_does_not_reuse_small_disk_or_ram_cover(
    app_client, monkeypatch, field, value
):
    client, store, path, reads = setup_poster(app_client, monkeypatch)
    changed = False
    original = store.get_file

    def get_file(path, **kwargs):
        data = original(path, **kwargs)
        return (
            {**data, "thumbnail": {**data["thumbnail"], field: value}}
            if changed
            else data
        )

    monkeypatch.setattr(store, "get_file", get_file)
    fixtures.login(client)
    first = client.get("/api/v1/thumbnail", params={"path": path})
    assert first.status_code == 200 and first.content == SMALL_JPEG
    changed = True
    commit_unseen_change(store)
    second = client.get(
        "/api/v1/thumbnail",
        params={"path": path},
        headers={"If-None-Match": first.headers["etag"]},
    )
    assert second.status_code == 304
    assert len(reads) == 1


def test_poster_added_after_negative_cache_is_reconsidered(app_client, monkeypatch):
    from tests.media.test_thumbnails import use_thumbnail_pool

    client, store, _, _, path = use_thumbnail_pool(app_client, content=None)
    original = store.get_file
    added = False

    def get_file(path, **kwargs):
        data = original(path, **kwargs)
        return {**data, "thumbnail": THUMBNAIL} if added else data

    async def thumb_read(*args, **kwargs):
        return SMALL_JPEG

    monkeypatch.setattr(store, "get_file", get_file)
    monkeypatch.setattr("tgdrive.media.file_range.read_range", thumb_read)
    fixtures.login(client)
    assert client.get("/api/v1/thumbnail", params={"path": path}).status_code == 204
    added = True
    commit_unseen_change(store)
    assert client.get("/api/v1/thumbnail", params={"path": path}).status_code == 200


@pytest.mark.parametrize("change", ["revoke", "replace"])
def test_grid_poster_render_rechecks_share_and_full_poster_identity(
    app_client, monkeypatch, change
):
    client, store, path, _ = setup_poster(app_client, monkeypatch)
    token = store.create_share(path)
    original = store.get_file
    replaced = False

    def get_file(path, **kwargs):
        data = original(path, **kwargs)
        return (
            {**data, "thumbnail": {**data["thumbnail"], "nonce": "a" * 32}}
            if replaced
            else data
        )

    async def read(_pool, _channel, data, start, count, authorize, *, background):
        nonlocal replaced
        await authorize()
        if change == "revoke":
            store.revoke_share(path)
        else:
            replaced = True
            commit_unseen_change(store)
        return SMALL_JPEG

    monkeypatch.setattr(store, "get_file", get_file)
    monkeypatch.setattr("tgdrive.media.file_range.read_range", read)
    response = client.get("/api/v1/thumbnail", params={"path": path, "auth": token})
    assert response.status_code == (403 if change == "revoke" else 409)


def test_poster_owner_cache_and_conditional_response_always_require_access(
    app_client, monkeypatch
):
    client, _, path, reads = setup_poster(app_client, monkeypatch)
    assert client.get("/api/v1/poster", params={"path": path}).status_code == 403
    assert reads == []
    fixtures.login(client)
    response = client.get("/api/v1/poster", params={"path": path})
    assert response.status_code == 200
    assert response.content == JPEG
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "private, no-cache"
    assert response.headers["vary"] == "Cookie"
    assert response.headers["x-content-type-options"] == "nosniff"
    source, start, count, background = reads[0]
    assert source == {
        "message_id": 201,
        "size": len(JPEG),
        "parts": [{"index": 0, "offset": 0, **POSTER}],
        "name": "video.mkv",
        "purpose": "poster",
    }
    assert (start, count, background) == (0, len(JPEG), False)
    headers = {"If-None-Match": response.headers["etag"]}
    assert (
        client.get("/api/v1/poster", params={"path": path}, headers=headers).status_code
        == 304
    )
    assert len(reads) == 1
    assert (
        client.get(
            "/api/v1/poster", params={"path": path, "auth": "invalid"}
        ).status_code
        == 403
    )
    client.post("/api/logout")
    assert (
        client.get("/api/v1/poster", params={"path": path}, headers=headers).status_code
        == 403
    )
    assert len(reads) == 1


def test_poster_share_scope_revocation_and_trash_recheck_cached_payload(
    app_client, monkeypatch
):
    client, store, path, reads = setup_poster(app_client, monkeypatch)
    private = store.add_file("/", "private.mkv", 102, 10, poster=POSTER)
    token = store.create_share(path)
    params = {"path": path, "auth": token}
    response = client.get("/api/v1/poster", params=params)
    assert response.status_code == 200
    assert (
        client.get(
            "/api/v1/poster", params={"path": "/" + private["id"], "auth": token}
        ).status_code
        == 403
    )
    store.revoke_share(path)
    assert (
        client.get(
            "/api/v1/poster",
            params=params,
            headers={"If-None-Match": response.headers["etag"]},
        ).status_code
        == 403
    )
    fixtures.login(client)
    store.set_trashed(path, True)
    assert client.get("/api/v1/poster", params={"path": path}).status_code == 404
    assert len(reads) == 1


def test_poster_revoked_while_reading_never_returns_the_body(app_client, monkeypatch):
    client, store, path, reads = setup_poster(app_client, monkeypatch)
    token = store.create_share(path)

    async def read(_pool, _channel, data, start, count, authorize, *, background):
        reads.append(data["message_id"])
        store.revoke_share(path)
        return JPEG

    monkeypatch.setattr("tgdrive.media.file_range.read_range", read)
    response = client.get("/api/v1/poster", params={"path": path, "auth": token})
    assert response.status_code == 403
    assert response.content != JPEG
    assert len(reads) == 1


@pytest.mark.parametrize("kind", ["poster", "thumbnail"])
def test_owner_can_open_cover_when_concurrent_share_loses_access(
    app_client, monkeypatch, kind
):
    expected = JPEG if kind == "poster" else b"\xff\xd8\xffsmall\xff\xd9"
    client, store, path, _ = setup_poster(app_client, monkeypatch)
    fixtures.login(client)
    token = store.create_share(path)
    release = asyncio.Event()
    share_read, owner_waiting = Event(), Event()

    async def read(_pool, _channel, data, start, count, authorize, *, background):
        share_read.set()
        await release.wait()
        await authorize()
        return expected

    async def render(content, *, authorize):
        await authorize()
        return expected

    cache = getattr(client.app.state, kind + "s")
    cache_get = cache.get

    async def observe_requests(*args, **kwargs):
        if share_read.is_set():
            owner_waiting.set()
        return await cache_get(*args, **kwargs)

    monkeypatch.setattr("tgdrive.media.file_range.read_range", read)
    monkeypatch.setattr(client.app.state.thumbnail_repair, "render_image", render)
    monkeypatch.setattr(cache, "get", observe_requests)
    endpoint = f"/api/v1/{kind}"
    assert client.portal is not None
    with ThreadPoolExecutor(max_workers=2) as workers:
        share = workers.submit(
            client.get, endpoint, params={"path": path, "auth": token}
        )
        try:
            assert share_read.wait(5)
            owner = workers.submit(client.get, endpoint, params={"path": path})
            assert owner_waiting.wait(5)
            store.revoke_share(path)
        finally:
            client.portal.call(release.set)
        denied, allowed = share.result(timeout=5), owner.result(timeout=5)

    assert denied.status_code == 403
    assert allowed.status_code == 200
    assert allowed.content == expected


def test_older_file_has_no_poster_reads_or_new_cache_writes(app_client, monkeypatch):
    client, store, _, settings = app_client
    item = store.add_file("/", "older.mkv", 101, 123)

    async def forbidden(*args, **kwargs):
        raise AssertionError("No poster reference must not fetch original bytes")

    monkeypatch.setattr("tgdrive.media.file_range.read_range", forbidden)
    fixtures.login(client)
    assert (
        client.get("/api/v1/poster", params={"path": "/" + item["id"]}).status_code
        == 204
    )
    assert not (settings.resolved_cache_dir / "posters").exists()


@pytest.mark.parametrize(
    "content", [JPEG[:-2], b"<svg>unsafe</svg>", b"x" * MAX_POSTER_BYTES]
)
def test_invalid_remote_poster_bytes_never_serve_as_an_image(
    app_client, monkeypatch, content
):
    client, _, path, _ = setup_poster(app_client, monkeypatch, content=content)
    fixtures.login(client)
    response = client.get("/api/v1/poster", params={"path": path})
    assert response.status_code == 204
    assert response.content == b""


def test_poster_transport_failure_is_retryable_and_not_negative_cached(
    app_client, monkeypatch
):
    client, _, path, _ = setup_poster(app_client, monkeypatch)
    fixtures.login(client)

    async def unavailable(*args, **kwargs):
        raise OSError("Disconnected")

    monkeypatch.setattr("tgdrive.media.file_range.read_range", unavailable)
    response = client.get("/api/v1/poster", params={"path": path})
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    assert response.json()["code"] == "POSTER_BUSY"

    async def available(*args, **kwargs):
        return JPEG

    monkeypatch.setattr("tgdrive.media.file_range.read_range", available)
    assert client.get("/api/v1/poster", params={"path": path}).status_code == 200


def test_corrupt_disk_poster_is_refetched_and_checked(app_client, monkeypatch):
    client, _, path, reads = setup_poster(app_client, monkeypatch)
    settings = app_client[3]
    from tgdrive.media.generated_thumbnails import preview_cache_dir

    directory = preview_cache_dir(settings.resolved_cache_dir)
    save(
        directory,
        settings.storage_channel,
        201,
        JPEG[:-3] + b"x\xff\xd9",
        maximum=MAX_POSTER_BYTES,
    )
    fixtures.login(client)
    response = client.get("/api/v1/poster", params={"path": path})
    assert response.status_code == 200 and response.content == JPEG
    assert len(reads) == 1
    assert location(directory, settings.storage_channel, 201).read_bytes() == JPEG


def test_changed_file_or_recovery_pause_cannot_return_a_poster(app_client, monkeypatch):
    changed = False

    def change():
        nonlocal changed
        changed = True
        commit_unseen_change(store)

    client, store, path, reads = setup_poster(
        app_client, monkeypatch, before_read=change
    )
    original = store.get_file

    def get_file(value, **kwargs):
        data = original(value, **kwargs)
        if changed:
            data["poster"] = {**data["poster"], "message_id": 202}
        return data

    monkeypatch.setattr(store, "get_file", get_file)
    fixtures.login(client)
    response = client.get("/api/v1/poster", params={"path": path})
    assert response.status_code == 409 and response.content != JPEG
    app_client[2].backup = SimpleNamespace(recovery_required=True)
    assert client.get("/api/v1/poster", params={"path": path}).status_code == 409
    assert len(reads) == 1


async def test_poster_document_identity_is_checked_before_payload_read(tmp_path):
    client = MultipartClient([JPEG])
    pool = ClientPool([client])
    await pool.start()

    async def authorize():
        pass

    try:
        result = await load_poster(
            pool=pool,
            channel_id=-100,
            poster={**POSTER, "message_id": 101, "document_id": 9999},
            directory=tmp_path / "posters",
            authorize=authorize,
        )
        assert result is None
        assert client.fetches == [101]
        assert client.reads == []
        assert (await pool.health()).active_leases == 0
    finally:
        await pool.stop()


async def test_poster_common_reader_registers_its_authoritative_owner_name(tmp_path):
    from tests.media.test_telegram_cache import message

    client = MultipartClient([JPEG])

    async def fetch(_channel, *, message_ids):
        native = message(9001, len(JPEG))
        native.id = message_ids
        return SimpleNamespace(
            id=message_ids,
            native=native,
            document=SimpleNamespace(id=9001, file_size=len(JPEG)),
        )

    client.get_messages = fetch
    pool = ClientPool([client])
    await pool.start()

    async def authorize():
        pass

    try:
        result = await load_poster(
            pool=pool,
            channel_id=-1000000000123,
            poster={**POSTER, "message_id": 101},
            directory=tmp_path / "posters",
            authorize=authorize,
            name="Dr Stone.mkv",
        )
        assert result is not None
        snapshot = await media_cache_for(pool).snapshot()
        assert len(snapshot["files"]) == 1
        row = snapshot["files"][0]
        assert (row["name"], row["purpose"]) == ("Dr Stone.mkv", "poster")
        assert row["size"] == len(JPEG) and row["complete"]
    finally:
        await pool.stop()


async def test_poster_cache_coalesces_and_accepts_images_above_grid_thumbnail_cap():
    cache = ThumbnailCache(max_image_bytes=MAX_POSTER_BYTES)
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return Thumbnail(JPEG, "image/jpeg")

    try:
        first, second = await asyncio.gather(
            cache.get((1,), load), cache.get((1,), load)
        )
        assert first is not None
        assert first is second and first.content == JPEG
        assert calls == 1 and cache.bytes == len(JPEG)
    finally:
        await cache.close()


def test_versioned_thumbnail_is_kept_only_by_the_owner_browser(app_client, monkeypatch):
    client, store, path, _reads = setup_poster(app_client, monkeypatch)
    fixtures.login(client)

    def get(**params):
        response = client.get("/api/v1/thumbnail", params={"path": path, **params})
        return response.status_code, response.headers.get("cache-control")

    [row] = client.get("/api/v1/nodes").json()["items"]
    version = row["thumbnail_version"]
    assert version == THUMBNAIL["sha256"][:16]
    assert "thumbnail" not in row and "message_id" not in row
    keep, ask = "private, max-age=31536000, immutable", "private, no-cache"
    assert get(version=version) == (200, keep)
    # Any other address must ask again each time.
    assert get() == (200, ask)
    assert get(version="0" * 16) == (200, ask)
    assert get(version="abc")[0] == 422
    assert get(version=version, auth=store.create_share(path)) == (200, ask)
    # Regeneration changes the listed address, so the new image is fetched.
    replacement = {**THUMBNAIL, "message_id": 203, "sha256": "ab" * 32}
    store.set_file_previews(path, thumbnail=replacement)
    [row] = client.get("/api/v1/nodes").json()["items"]
    assert row["thumbnail_version"] == "ab" * 8
    assert get(version=version)[1] == ask
    client.post("/api/logout")
    assert get(version=version)[0] == 403


@pytest.mark.parametrize("reason", ["encrypted", "no_artwork"])
def test_known_missing_artwork_never_asks_telegram(app_client, monkeypatch, reason):
    client, store, _, _ = app_client
    if reason == "encrypted":
        [part] = build_parts([b"song"])
        item = store.add_file(
            "/", "song.mp3", 101, 4, parts=[{**part, "nonce": "a" * 32}]
        )
    else:
        item = store.add_file(
            "/", "song.mp3", 101, 4, preview_failures={"thumbnail": "no_artwork"}
        )

    async def forbidden(**_kwargs):
        raise AssertionError("Telegram cannot have an image for this file")

    monkeypatch.setattr("tgdrive.web.app.load_thumbnail", forbidden)
    fixtures.login(client)
    response = client.get("/api/v1/thumbnail", params={"path": "/" + item["id"]})
    assert response.status_code == 204


@pytest.mark.parametrize("route,field", [("poster", "posters"), ("thumbnail", None)])
def test_images_on_disk_need_no_load_slot(app_client, monkeypatch, route, field):
    client, _, path, reads = setup_poster(app_client, monkeypatch)
    fixtures.login(client)
    url = "/api/v1/" + route
    first = client.get(url, params={"path": path})
    assert first.status_code == 200 and len(reads) == 1
    cache = getattr(client.app.state, field or "thumbnails")
    cache._entries.clear()
    cache.bytes = 0
    # Every load slot is busy with images that come from Telegram.
    cache._slots = asyncio.Semaphore(0)
    cache.timeout = 1
    second = client.get(url, params={"path": path})
    assert second.status_code == 200 and second.content == first.content
    assert len(reads) == 1

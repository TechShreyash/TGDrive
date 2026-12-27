"""Warm-cache cover repair never extends current file or share access."""

import asyncio
from types import SimpleNamespace

import pytest

from tests.media.test_thumbnails import use_thumbnail_pool
from tests.support.app_fixtures import login
from tests.support.mongo_fixtures import commit_unseen_change
from tgdrive.media.media_reader import set_media_cache_for

pytest_plugins = ("tests.media.test_thumbnails",)

COVER = b"\xff\xd8\xffcached-cover\xff\xd9"


def install_repair(client, pool, *, before_return=None):
    version = SimpleNamespace(data_revision=("cached-original", 1))
    cache = SimpleNamespace(cached_source_version=lambda **_source: version)
    client.app.state.runtime.media_cache = cache
    set_media_cache_for(pool, cache)  # type: ignore[arg-type]
    calls = []

    async def repair(received_cache, **kwargs):
        assert received_cache is cache
        assert kwargs["version"] is version
        await kwargs["authorize"]()
        calls.append(kwargs["source"])
        if before_return is not None:
            before_return()
        return COVER

    client.app.state.thumbnail_repair = SimpleNamespace(get=repair)
    return calls


def test_repaired_thumbnail_reuses_payload_but_rechecks_access(app_client):
    client, store, pool, account, path = use_thumbnail_pool(app_client, content=None)
    calls = install_repair(client, pool)
    login(client)
    token = store.create_share(path)
    client.post("/api/logout")
    params = {"path": path, "auth": token}
    response = client.get("/api/v1/thumbnail", params=params)
    assert response.status_code == 204
    assert calls == []
    assert account.reads == 1
    store.revoke_share(path)
    assert client.get("/api/v1/thumbnail", params=params).status_code == 403
    assert calls == []


def test_all_thumbnail_catalog_rechecks_run_off_the_event_loop(app_client, monkeypatch):
    client, store, pool, _, path = use_thumbnail_pool(app_client, content=None)
    original = store.get_file
    checks = []

    def get_file(path, **kwargs):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            checks.append(True)
        else:
            raise AssertionError("Catalog authorization blocked the event loop")
        return original(path, **kwargs)

    monkeypatch.setattr(store, "get_file", get_file)
    calls = install_repair(client, pool)
    login(client)
    # An unchanged catalog needs one lookup; a change forces the next one.
    pool.client.before_download = lambda: commit_unseen_change(store)
    assert client.get("/api/v1/thumbnail", params={"path": path}).status_code == 204
    assert calls == []
    assert len(checks) == 2


@pytest.mark.parametrize("change", ["revoke", "replace"])
def test_repair_cannot_return_bytes_after_access_or_source_changes(
    app_client, monkeypatch, change
):
    client, store, pool, _account, path = use_thumbnail_pool(app_client, content=None)
    login(client)
    token = store.create_share(path)
    client.post("/api/logout")
    original = store.get_file
    replaced = False

    def file_data(value, **kwargs):
        data = original(value, **kwargs)
        return {**data, "message_id": 999} if replaced else data

    def change_during_repair():
        nonlocal replaced
        if change == "revoke":
            store.revoke_share(path)
        else:
            replaced = True

    monkeypatch.setattr(store, "get_file", file_data)
    calls = install_repair(client, pool, before_return=change_during_repair)
    response = client.get("/api/v1/thumbnail", params={"path": path, "auth": token})
    assert response.status_code == 204
    assert calls == []

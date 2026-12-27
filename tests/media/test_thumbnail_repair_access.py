"""A missing thumbnail never extends current file or share access."""

import asyncio

from tests.media.test_thumbnails import use_thumbnail_pool
from tests.support.app_fixtures import login
from tests.support.mongo_fixtures import commit_unseen_change

pytest_plugins = ("tests.media.test_thumbnails",)


def test_a_remembered_missing_thumbnail_still_rechecks_access(app_client):
    client, store, _pool, account, path = use_thumbnail_pool(app_client, content=None)
    login(client)
    token = store.create_share(path)
    client.post("/api/logout")
    params = {"path": path, "auth": token}
    response = client.get("/api/v1/thumbnail", params=params)
    assert response.status_code == 204
    assert account.reads == 1
    store.revoke_share(path)
    assert client.get("/api/v1/thumbnail", params=params).status_code == 403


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
    login(client)
    # An unchanged catalog needs one lookup; a change forces the next one.
    pool.client.before_download = lambda: commit_unseen_change(store)
    assert client.get("/api/v1/thumbnail", params={"path": path}).status_code == 204
    assert len(checks) == 2

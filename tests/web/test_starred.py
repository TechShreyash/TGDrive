from __future__ import annotations

import pytest

import tests.support.app_fixtures as fixtures
from tests.support.mongo_fixtures import new_store, reopen_store, store_from_payload
from tgdrive.core.errors import ValidationError

app_client = fixtures.app_client


def starred(store, query=""):
    return store.list_marked_page("starred", query)["contents"]


def check_starred(store):
    folder = store.create_folder("/", "Projects")
    parent = "/" + folder["id"]
    file = store.add_file(parent, "Report.pdf", 901, 20)
    target = parent + "/" + file["id"]
    store.set_starred(parent, True)
    store.set_starred(target, True)
    assert set(starred(store)) == {folder["id"], file["id"]}
    assert starred(store, "REPORT")[file["id"]]["parent_names"] == ["Projects"]
    revision = store.revision
    store.set_starred(target, True)
    assert store.revision == revision
    store.rename(target, "Revised.pdf")
    destination = store.create_folder("/", "Destination")
    store.move(target, "/" + destination["id"])
    row = starred(store)[file["id"]]
    assert row["name"] == "Revised.pdf" and row["parent_names"] == ["Destination"]
    clone = store_from_payload(store.export())
    try:
        assert set(starred(clone)) == {folder["id"], file["id"]}
    finally:
        clone.close()
    store.set_trashed("/" + destination["id"], True)
    assert file["id"] not in starred(store)
    store.set_trashed("/" + destination["id"], False)
    assert file["id"] in starred(store)
    store.set_starred(store.resolve_id(file["id"]), False)
    assert set(starred(store)) == {folder["id"]}
    with pytest.raises(ValidationError):
        store.set_starred(parent, 1)


def test_starred_survives_paths_backup_and_reopen(tmp_path):
    path = tmp_path / "drive"
    store = new_store(path)
    check_starred(store)
    expected = store.export()
    store.close()
    reopened = reopen_store(path)
    assert reopened.export() == expected
    reopened.close()


def test_starred_api_owner_only_and_strict_boolean(app_client):
    client, store, _, _ = app_client
    folder = store.create_folder("/", "Star me")
    path = "/" + folder["id"]
    assert client.get("/api/v1/starred").status_code == 401
    fixtures.login(client)
    assert (
        client.patch(
            "/api/v1/starred", json={"path": path, "starred": True}
        ).status_code
        == 200
    )
    assert folder["id"] in client.get("/api/v1/starred").json()["data"]["contents"]
    assert client.get("/api/v1/starred?q=missing").json()["data"]["contents"] == {}
    assert (
        client.patch("/api/v1/starred", json={"path": path, "starred": 1}).status_code
        == 422
    )
    assert (
        client.patch(
            "/api/v1/starred", json={"path": path, "starred": False}
        ).status_code
        == 200
    )
    assert client.get("/api/v1/starred").json()["data"]["contents"] == {}


def test_owner_listings_page_without_losing_tied_rows(app_client):
    client, store, _, _ = app_client
    fixtures.login(client)
    for index in range(3):
        folder = store.create_folder("/", f"Folder {index}")
        base = "/" + folder["id"]
        node = store.add_file(base, "same.txt", index + 1, 3)
        path = base + "/" + node["id"]
        store.set_starred(path, True)
        store.create_share(path)
        trashed = store.add_file(base, "trashed.txt", index + 10, 3)
        store.set_trashed(base + "/" + trashed["id"], True)

    for view in ("starred", "trash", "shares"):
        endpoint = "/api/v1/" + view

        def identifiers(payload, view=view):
            if view == "shares":
                return [share["id"] for share in payload["shares"]]
            return list(payload["data"]["contents"])

        legacy = client.get(endpoint).json()
        assert "next_cursor" not in legacy
        params = {"limit": "1"}
        seen = []
        for page_number in range(3):
            response = client.get(endpoint, params=params)
            assert response.status_code == 200, response.text
            page = response.json()
            items = identifiers(page)
            assert len(items) == 1
            seen.extend(items)
            if page_number < 2:
                assert page["next_cursor"]
                params["cursor"] = page["next_cursor"]
            else:
                assert page["next_cursor"] is None
        assert seen == identifiers(legacy)
        assert client.get(endpoint, params={"cursor": "invalid"}).status_code == 422


@pytest.mark.parametrize("view", ["starred", "trash"])
def test_marked_options_apply_before_paging(app_client, view):
    client, store, _, _ = app_client
    fixtures.login(client)
    endpoint = "/api/v1/" + view
    folder = store.create_folder("/", "z10")
    names = ["file10.pdf", "file2.pdf", "file1.mp3", "file20.pdf"]
    files = [
        store.add_file("/", name, 10 + i, size)
        for i, (name, size) in enumerate(zip(names, [7, 7, 2, 9], strict=True))
    ]
    mark = store.set_starred if view == "starred" else store.set_trashed
    for node in [folder, *files]:
        mark("/" + node["id"], True)

    def page(**params):
        response = client.get(endpoint, params=params)
        assert response.status_code == 200, response.text
        result = response.json()
        rows = (
            result["items"]
            if "items" in result
            else result["data"]["contents"].values()
        )
        return [row["name"] for row in rows], result

    names, first = page(sort="size", order="desc", limit=3)
    assert names == ["z10", "file20.pdf", "file2.pdf"]
    assert "total" not in first
    names, last = page(sort="size", order="desc", limit=3, cursor=first["next_cursor"])
    assert names == ["file10.pdf", "file1.mp3"]
    assert last["next_cursor"] is None

    names, first = page(sort="name", order="asc", type="docs", q="FILE", limit=2)
    assert names == ["file2.pdf", "file10.pdf"]
    cursor = first["next_cursor"]
    names, _ = page(
        sort="name", order="asc", type="docs", q="FILE", limit=2, cursor=cursor
    )
    assert names == ["file20.pdf"]
    for changed in ({"type": "audio"}, {"q": "file2"}, {"order": "desc"}, {"limit": 1}):
        params = dict(
            sort="name", order="asc", type="docs", q="FILE", limit=2, cursor=cursor
        )
        assert client.get(endpoint, params=params | changed).status_code == 422

    counts = client.get(
        endpoint, params={"counts": "true", "q": "file", "type": "docs"}
    )
    assert counts.json() == {
        "total": 3,
        "type_counts": {"docs": 3, "audio": 1},
    }
    assert page(limit=3)[0] == ["file1.mp3", "file10.pdf", "file2.pdf"]


def test_marked_cursor_can_continue_after_maximum_unicode_name(app_client):
    client, store, _, _ = app_client
    fixtures.login(client)
    long = store.add_file("/", "\ufdfa" * 255, 25, 5)
    short = store.add_file("/", "a.txt", 26, 1)
    for row in (long, short):
        store.set_starred("/" + row["id"], True)
    endpoint = "/api/v1/starred"
    options = {"sort": "size", "order": "desc", "limit": 1}
    first = client.get(endpoint, params=options).json()
    assert [row["id"] for row in first["items"]] == [long["id"]]
    second = client.get(endpoint, params=options | {"cursor": first["next_cursor"]})
    assert second.status_code == 200, second.text[:160]
    assert [row["id"] for row in second.json()["items"]] == [short["id"]]


def test_sorted_cursor_becomes_stale_after_rename(app_client):
    client, store, _, _ = app_client
    fixtures.login(client)
    first = store.add_file("/", "a.txt", 27, 1)
    second = store.add_file("/", "m.txt", 28, 1)
    first_path = "/" + first["id"]
    store.set_starred(first_path, True)
    store.set_starred("/" + second["id"], True)
    url = "/api/v1/starred"
    options = {"sort": "name", "order": "asc", "limit": 1}
    page = client.get(url, params=options).json()
    cursor = page["next_cursor"]
    legacy_cursor = client.get(url, params={"limit": 1}).json()["next_cursor"]
    store.rename(first_path, "z.txt")
    stale = client.get(url, params=options | {"cursor": cursor})
    assert stale.status_code == 409
    assert stale.json()["code"] == "MARKED_CURSOR_STALE"
    stale_count = client.get(url, params={"counts": True, "revision": page["revision"]})
    assert stale_count.status_code == 409
    assert (
        client.get(url, params={"limit": 1, "cursor": legacy_cursor}).status_code == 200
    )
    assert client.get(url, params=options).json()["items"][0]["id"] == second["id"]

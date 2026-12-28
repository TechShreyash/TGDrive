"""Limits and round trips of the selection and share link routes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tgdrive.web import api_v1_shares
from tgdrive.web.api_v1_catalog import MAX_SELECTED_ITEMS, _selection
from tgdrive.web.share_links import share_password_hasher

EVENT = "/api/v1/shared/opens"


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["/b/c", "a/", "/a", "/b"], ["/a", "/b"]),
        (["/a", "/ab", "/a-b", "/a/b", "/a/b/c"], ["/a", "/ab", "/a-b"]),
        (["/x/y", "/", "/z"], ["/"]),
        (["/one", "/two", "/six"], ["/one", "/two", "/six"]),
    ],
)
def test_a_selection_leaves_out_repeats_and_nested_items(paths, expected):
    assert _selection(paths) == expected


def test_a_request_accepts_a_limited_number_of_items(app_client):
    client, store, _, _ = app_client
    login(client)
    target = "/" + store.create_folder("/", "Target")["id"]
    path = "/" + store.add_file("/", "a.txt", 1, 1)["id"]
    too_many = [path] * (MAX_SELECTED_ITEMS + 1)
    for route, body in (
        ("bulk", {"action": "trash"}),
        ("move", {"destination": target}),
    ):
        url = f"/api/v1/nodes/{route}"
        assert client.post(url, json=body | {"paths": too_many}).status_code == 422
    allowed = {"paths": too_many[1:], "action": "trash"}
    response = client.post("/api/v1/nodes/bulk", json=allowed)
    assert response.json() == {"results": [{"path": path, "status": "trashed"}]}


def test_restoring_into_a_shared_folder_still_asks_first(app_client):
    client, store, _, _ = app_client
    login(client)
    folder = "/" + store.create_folder("/", "Folder")["id"]
    paths = [
        folder + "/" + store.add_file(folder, name, index + 1, 1)["id"]
        for index, name in enumerate(("a.txt", "b.txt"))
    ]
    body = {"paths": paths, "action": "restore"}
    store.set_trashed_many(paths, True)
    store.create_share(folder)
    refused = client.post("/api/v1/nodes/bulk", json=body)
    assert refused.status_code == 409
    assert refused.json()["code"] == "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED"
    assert len(store.list_trash()) == 2
    body["allow_public_exposure"] = True
    assert client.post("/api/v1/nodes/bulk", json=body).status_code == 200
    assert store.list_page(folder)["total"] == 2


def test_link_visits_are_limited_for_each_visitor(app_client, monkeypatch):
    client, store, _, _ = app_client
    path = "/" + store.create_folder("/", "Shared")["id"]
    first, second = (store.create_share(path) for _ in range(2))

    def visit(token, number):
        body = {"auth": token, "path": path, "event_id": f"{number:032x}"}
        return client.post(EVENT, json=body)

    codes = [
        visit(first, number).status_code
        for number in range(api_v1_shares.OPENS_PER_VISITOR + 1)
    ]
    assert codes == [204] * api_v1_shares.OPENS_PER_VISITOR + [429]
    assert int(visit(first, 99).headers["retry-after"]) >= 1
    assert visit(second, 1).status_code == 204  # Another link is not affected.


def test_an_unknown_link_never_waits_for_the_password_check(app_client, monkeypatch):
    client, store, _, _ = app_client
    login(client)
    path = "/" + store.create_folder("/", "Shared")["id"]
    created = client.post("/api/v1/shares", json={"path": path, "password": "secret"})
    auth = created.json()["auth"]
    checks = []
    verify = api_v1_shares.verify_password

    def counted(*args):
        checks.append(True)
        return verify(*args)

    monkeypatch.setattr(api_v1_shares, "verify_password", counted)

    def unlock(token, value="secret"):
        body = {"auth": token, "password": value}
        return client.post("/api/v1/shared/unlock", json=body).status_code

    assert [unlock(f"unknown-{number}") for number in range(20)] == [403] * 20
    assert unlock(store.create_share(path)) == 200  # It has no password.
    assert checks == []
    assert unlock(auth) == 200
    assert [unlock(auth, "wrong") for _ in range(6)] == [403] * 5 + [429]
    assert len(checks) == 6


def test_a_new_link_is_described_from_what_was_saved(app_client, monkeypatch):
    client, store, _, _ = app_client
    login(client)
    path = "/" + store.create_folder("/", "Shared")["id"]
    for number in range(3):
        store.create_share(path, label=f"{number}")
    monkeypatch.setattr(store, "list_shares", None)  # Other links do not matter.
    created = client.post(
        "/api/v1/shares", json={"path": path, "label": "Team", "password": "x"}
    ).json()
    assert created.keys() == {
        "auth",
        "id",
        "path",
        "expires_at",
        "label",
        "password_required",
    }
    assert created["label"] == "Team" and created["password_required"] is True
    copied = client.post("/api/v1/shares/link", json={"share_id": created["id"]})
    assert copied.json()["auth"] == created["auth"]
    store.revoke_share(created["id"])
    gone = client.post("/api/v1/shares/link", json={"share_id": created["id"]})
    assert gone.status_code == 410


def test_a_download_link_is_reused_only_while_it_works_for_everyone(app_client):
    client, store, _, _ = app_client
    login(client)
    path = "/" + store.add_file("/", "file.bin", 7, 3)["id"]

    def link():
        return client.post("/api/v1/download-links", json={"path": path}).json()["url"]

    first = link()
    assert link() == first
    (share,) = store.list_shares()
    soon = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    store.update_share(share["id"], expires_at=soon)
    second = link()
    assert second != first and link() == second
    (newest,) = (row for row in store.list_shares() if row["id"] != share["id"])
    protected = {"share_id": newest["id"], "password": "secret"}
    # A Download Link stays open to everyone who has it, so it takes no password.
    assert client.patch("/api/v1/shares", json=protected).status_code == 400
    assert link() == second
    # Without one, an older version could still protect it. Then it is not reused.
    store.db.shares.update_one(
        {"_id": newest["id"]},
        {"$set": {"password_hash": share_password_hasher.hash("secret")}},
    )
    assert link() not in {first, second}

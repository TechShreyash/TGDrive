"""The copy route: who may use it, what it answers and what it refuses."""

import pytest

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login

ROUTE = "/api/v1/nodes/copy"


def test_copy_answers_with_the_new_items(app_client):
    client, store, _, _ = app_client
    folder = "/" + store.create_folder("/", "Folder")["id"]
    item = "/" + store.add_file("/", "a.txt", 9101, 4)["id"]
    login(client)
    body = {
        "paths": [folder, item],
        "destination": "/",
        "client_request_id": "copy-request-0001",
    }
    response = client.post(ROUTE, json=body)
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["job"] is None
    assert [(row["type"], row["name"]) for row in answer["items"]] == [
        ("folder", "Folder (1)"),
        ("file", "a (1).txt"),
    ]
    # A client that lost the answer can ask again.
    assert client.post(ROUTE, json=body).json() == answer
    assert store.statistics()["files"] == 2


def test_a_large_copy_answers_with_its_job(app_client, monkeypatch):
    client, store, runtime, _ = app_client
    folder = "/" + store.create_folder("/", "Folder")["id"]
    store.add_file(folder, "a.txt", 9101, 4)
    monkeypatch.setattr("tgdrive.transfers.copies.ITEMS_AT_ONCE", 1)
    runtime.transfers._ensure_catalog = None
    login(client)
    response = client.post(ROUTE, json={"paths": [folder], "destination": "/"})
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    assert (job["kind"], job["name"]) == ("copy", "Folder")
    shown = {}
    for _ in range(200):
        shown = client.get("/api/v1/jobs/" + job["id"]).json()
        if shown["status"] == "completed":
            break
    assert (shown["status"], shown["percentage"]) == ("completed", 100)
    assert store.statistics()["files"] == 2


@pytest.mark.parametrize(
    "change, status",
    [
        ({"paths": []}, 422),
        ({"paths": ["/x"] * 1001}, 422),
        ({"client_request_id": "short"}, 422),
        ({"destination": "/missing-folder-1"}, 404),
        ({"paths": ["/missing-item-123"]}, 404),
        ({"paths": ["/"]}, 400),
    ],
)
def test_wrong_requests_are_refused(app_client, change, status):
    client, store, _, _ = app_client
    item = "/" + store.add_file("/", "a.txt", 9101, 4)["id"]
    login(client)
    body = {"paths": [item], "destination": "/"} | change
    assert client.post(ROUTE, json=body).status_code == status
    assert store.statistics()["files"] == 1


def test_only_the_owner_can_copy(app_client):
    client, store, _, _ = app_client
    folder = "/" + store.create_folder("/", "Shared")["id"]
    item = folder + "/" + store.add_file(folder, "a.txt", 9101, 4)["id"]
    token = store.create_share(folder)
    body = {"paths": [item], "destination": folder}
    for address in (ROUTE, ROUTE + "?auth=" + token):
        assert client.post(address, json=body).status_code == 401
    assert store.statistics()["files"] == 1


def test_copies_into_a_shared_folder_need_a_confirmation(app_client):
    client, store, _, _ = app_client
    folder = "/" + store.create_folder("/", "Shared")["id"]
    item = "/" + store.add_file("/", "a.txt", 9101, 4)["id"]
    store.create_share(folder)
    store.create_share(item)
    login(client)
    body = {"paths": [item], "destination": folder}
    asked = client.post(ROUTE, json=body)
    assert asked.status_code == 409
    assert asked.json()["code"] == "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED"
    assert store.statistics()["files"] == 1
    body["allow_public_exposure"] = True
    [copied] = client.post(ROUTE, json=body).json()["items"]
    # A link belongs to one item and is not copied with it.
    links = store.db.shares.count_documents({"node_id": copied["id"]})
    assert links == 0

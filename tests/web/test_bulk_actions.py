"""Bulk owner actions either commit complete metadata or leave it unchanged."""

import pytest

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tgdrive.storage.mongo import DatabaseUnavailable


def test_move_rolls_back_earlier_item_when_later_path_is_missing(app_client):
    client, store, _, _ = app_client
    item = store.add_file("/", "original.txt", 9101, 4)
    destination = store.create_folder("/", "Destination")
    snapshot = store.export()
    login(client)

    response = client.post(
        "/api/v1/nodes/move",
        json={
            "paths": ["/" + item["id"], "/" + "missing" * 8],
            "destination": "/" + destination["id"],
        },
    )

    assert response.status_code == 404
    assert store.export() == snapshot
    assert store.get_file("/" + item["id"])["name"] == "original.txt"


def test_trash_rollback_restores_shares_and_revision(app_client):
    client, store, _, _ = app_client
    item = store.add_file("/", "shared.txt", 9102, 4)
    path = "/" + item["id"]
    token = store.create_share(path)
    snapshot = store.export()
    login(client)

    response = client.post(
        "/api/v1/nodes/bulk",
        json={"paths": [path, "/" + "missing" * 8], "action": "trash"},
    )

    assert response.status_code == 404
    assert store.export() == snapshot
    assert store.authorize_file(path, token)


def test_bulk_trash_removes_all_selected_shares_and_restoring_keeps_them_revoked(
    app_client,
):
    client, store, _, _ = app_client
    folder = store.create_folder("/", "Shared folder")
    folder_path = "/" + folder["id"]
    child = store.add_file(folder_path, "child.txt", 9120, 4)
    child_path = folder_path + "/" + child["id"]
    file = store.add_file("/", "Shared file.txt", 9121, 5)
    file_path = "/" + file["id"]
    survivor = store.add_file("/", "Other file.txt", 9122, 6)
    survivor_path = "/" + survivor["id"]
    login(client)

    def create_link(path):
        response = client.post("/api/v1/shares", json={"path": path})
        assert response.status_code == 201
        return response.json()

    revoked = [
        create_link(path) for path in (folder_path, child_path, file_path, file_path)
    ]
    kept = create_link(survivor_path)
    paths = [file_path, folder_path]
    for action in ("trash", "restore"):
        response = client.post(
            "/api/v1/nodes/bulk", json={"paths": paths, "action": action}
        )
        assert response.status_code == 200
        assert [row["id"] for row in client.get("/api/v1/shares").json()["shares"]] == [
            kept["id"]
        ]
        for link in revoked:
            response = client.post("/api/v1/shares/link", json={"share_id": link["id"]})
            assert response.status_code == 410
    assert store.authorize_file(survivor_path, kept["auth"])


def test_restore_rollback_preserves_trash_names_and_shares(app_client):
    client, store, _, _ = app_client
    first = store.add_file("/", "same.txt", 9103, 4)
    first_path = "/" + first["id"]
    store.set_trashed(first_path, True)
    store.add_file("/", "same.txt", 9104, 5)
    parent = store.create_folder("/", "Parent")
    parent_path = "/" + parent["id"]
    child = store.add_file(parent_path, "child.txt", 9105, 6)
    child_path = parent_path + "/" + child["id"]
    store.set_trashed(child_path, True)
    store.set_trashed(parent_path, True)
    snapshot = store.export()
    login(client)

    response = client.post(
        "/api/v1/nodes/bulk",
        json={"paths": [first_path, child_path], "action": "restore"},
    )

    assert response.status_code == 404
    assert store.export() == snapshot
    assert store.list_trash()[first["id"]]["name"] == "same.txt"


@pytest.mark.parametrize("action", ["move", "trash", "restore"])
def test_storage_failure_cannot_commit_only_part_of_metadata_batch(
    app_client, action, monkeypatch
):
    client, store, _, _ = app_client
    first = store.add_file("/", "first.txt", 9106, 4)
    second = store.add_file("/", "second.txt", 9107, 5)
    destination = store.create_folder("/", "Destination")
    paths = ["/" + first["id"], "/" + second["id"]]
    if action == "restore":
        for path in paths:
            store.set_trashed(path, True)
    snapshot = store.export()

    def fail_bulk_write(*_args, **_kwargs):
        raise DatabaseUnavailable("simulated bulk storage failure")

    monkeypatch.setattr(
        store.backend.db.catalog, "find_one_and_update", fail_bulk_write
    )
    login(client)

    if action == "move":
        response = client.post(
            "/api/v1/nodes/move",
            json={"paths": paths, "destination": "/" + destination["id"]},
        )
    else:
        response = client.post(
            "/api/v1/nodes/bulk", json={"paths": paths, "action": action}
        )

    assert response.status_code == 503
    assert store.export() == snapshot


@pytest.mark.parametrize("action", ["trash", "restore", "move"])
def test_complete_metadata_batch_preserves_every_selected_identity(app_client, action):
    client, store, _, _ = app_client
    first = store.add_file("/", "first.txt", 9108, 4)
    second = store.add_file("/", "second.txt", 9109, 5)
    destination = store.create_folder("/", "Destination")
    paths = ["/" + first["id"], "/" + second["id"]]
    if action == "restore":
        for path in paths:
            store.set_trashed(path, True)
    login(client)

    if action == "move":
        response = client.post(
            "/api/v1/nodes/move",
            json={"paths": paths, "destination": "/" + destination["id"]},
        )
        actual = store.list_directory("/" + destination["id"])
    else:
        response = client.post(
            "/api/v1/nodes/bulk", json={"paths": paths, "action": action}
        )
        actual = store.list_trash() if action == "trash" else store.list_directory("/")

    assert response.status_code == 200
    assert [item["path"] for item in response.json()["results"]] == paths
    assert {first["id"], second["id"]} <= set(actual)
    parent = "/" + destination["id"] if action == "move" else ""
    assert store.message_ids(parent + "/" + first["id"], include_trashed=True) == [9108]
    assert store.message_ids(parent + "/" + second["id"], include_trashed=True) == [
        9109
    ]


def test_invalid_delete_selection_does_not_start_earlier_valid_item(app_client):
    client, store, runtime, _ = app_client
    item = store.add_file("/", "trashed.txt", 9110, 4)
    path = "/" + item["id"]
    store.set_trashed(path, True)
    snapshot = store.export()
    login(client)

    response = client.post(
        "/api/v1/nodes/bulk",
        json={"paths": [path, "/" + "missing" * 8], "action": "delete"},
    )

    assert response.status_code == 404
    assert store.export() == snapshot
    assert runtime.transfers.registry.list() == []
    assert runtime.transfers.deleted_messages == []
    assert store.pending_deletions() == []


def test_delete_selection_preflights_trash_policy_before_creating_jobs(app_client):
    client, store, runtime, _ = app_client
    trashed = store.add_file("/", "trashed.txt", 9111, 4)
    visible = store.add_file("/", "visible.txt", 9112, 4)
    path = "/" + trashed["id"]
    store.set_trashed(path, True)
    snapshot = store.export()
    login(client)

    response = client.post(
        "/api/v1/nodes/bulk",
        json={"paths": [path, "/" + visible["id"]], "action": "delete"},
    )

    assert response.status_code == 404
    assert store.export() == snapshot
    assert runtime.transfers.registry.list() == []
    assert store.pending_deletions() == []


@pytest.mark.parametrize("accept_first", [False, True])
def test_delete_reports_all_items_whose_deletion_could_not_start(
    app_client, monkeypatch, accept_first
):
    from tgdrive.transfers.manager import PartialDeletionError
    from tgdrive.transfers.tasks import TransferRecord

    client, store, runtime, _ = app_client
    login(client)
    paths = []
    for name, message_id in (("accepted.txt", 19201), ("unavailable.txt", 19202)):
        item = store.add_file("/", name, message_id, 1)
        path = "/" + item["id"]
        store.set_trashed(path, True)
        paths.append(path)

    async def start_deletions(selected):
        assert selected == paths
        records = [TransferRecord(id="accepted-job", phase="deleting")]
        raise PartialDeletionError(
            records if accept_first else [], "Catalog unavailable"
        )

    monkeypatch.setattr(runtime.transfers, "start_deletions", start_deletions)
    response = client.post(
        "/api/v1/nodes/bulk", json={"action": "delete", "paths": paths}
    )
    assert response.status_code == 202
    results = response.json()["results"]
    assert results[0] == (
        {"path": paths[0], "id": "accepted-job", "status": "deleting"}
        if accept_first
        else {"path": paths[0], "status": "error", "error": "Deletion did not start."}
    )
    assert results[1] == {
        "path": paths[1],
        "status": "error",
        "error": "Deletion did not start.",
    }


def test_bulk_delete_confirmation_retries_a_backup_blocked_job(
    app_client, monkeypatch, tmp_path
):
    from unittest.mock import AsyncMock

    from tests.support.transfer_fixtures import Telegram, manager_for
    from tgdrive.settings.managed_settings import SettingsProblem
    from tgdrive.telegram.client_pool import ClientPool
    from tgdrive.transfers.tasks import TransferRegistry, TransferStatus

    client, store, runtime, _ = app_client
    manager = manager_for(
        tmp_path, ClientPool([Telegram()]), store=store, registry=TransferRegistry()
    )
    protect = AsyncMock(
        side_effect=SettingsProblem("The backup channel is unavailable.")
    )
    manager._ensure_replica = protect
    item = store.add_file("/", "blocked.txt", 771, 12)
    path = "/" + item["id"]
    store.set_trashed(path, True)
    login(client)
    assert client.portal is not None

    async def wait_for_job(identity):
        record = manager.registry.get(identity)
        assert record.task is not None
        await record.task
        return record.status

    with monkeypatch.context() as production_deletion:
        production_deletion.setattr(runtime, "transfers", manager)
        try:
            first = client.post(
                "/api/v1/nodes/bulk", json={"action": "delete", "paths": [path]}
            )
            assert first.status_code == 202
            [initial] = first.json()["results"]
            identity = initial["id"]
            assert client.portal.call(wait_for_job, identity) is TransferStatus.ERROR
            assert set(store.list_trash()) == {item["id"]}

            protect.side_effect = None
            second = client.post(
                "/api/v1/nodes/bulk", json={"action": "delete", "paths": [path]}
            )
            assert second.status_code == 202
            assert second.json()["results"] == [
                {"path": path, "id": identity, "status": "deleting"}
            ]
            assert (
                client.portal.call(wait_for_job, identity) is TransferStatus.COMPLETED
            )
            assert protect.await_count == 2
            assert store.list_trash() == {}
        finally:
            client.portal.call(manager.close)


def test_move_asks_only_when_a_link_newly_covers_an_item(app_client):
    client, store, _, _ = app_client
    login(client)

    def folder(parent, name):
        return "/" + store.create_folder(parent, name)["id"]

    shared = folder("/", "Shared")
    first, second = folder(shared, "First"), folder(shared, "Second")
    nested = folder(shared, "Nested link")
    private = folder("/", "Private")
    store.create_share(shared)
    store.create_share(nested)
    inside = "/" + store.add_file(first, "inside.txt", 9130, 4)["id"]
    outside = "/" + store.add_file("/", "outside.txt", 9131, 4)["id"]

    def move(paths, destination, **options):
        response = client.post(
            "/api/v1/nodes/move",
            json={"paths": paths, "destination": destination, **options},
        )
        return response.status_code, response.json().get("code")

    asks = (409, "PUBLIC_EXPOSURE_CONFIRMATION_REQUIRED")
    assert move([inside], second) == (200, None)
    # Holders of the nested folder's own link would gain this file.
    assert move([inside], nested) == asks
    assert move([inside, outside], first) == asks
    assert move([inside], private) == (200, None)
    assert move([inside], shared) == asks
    assert move([inside], shared, allow_public_exposure=True) == (200, None)


def test_expired_and_direct_links_do_not_make_a_move_ask(app_client):
    client, store, _, _ = app_client
    login(client)
    destination = "/" + store.create_folder("/", "Expired")["id"]
    link = client.post(
        "/api/v1/shares", json={"path": destination, "expires_in_days": 1}
    ).json()
    file = "/" + store.add_file("/", "file.txt", 9132, 4)["id"]
    store.create_share(file)
    body = {"paths": [file], "destination": destination}
    assert client.post("/api/v1/nodes/move", json=body).status_code == 409
    store.backend.db.shares.update_one(
        {"_id": link["id"]}, {"$set": {"expires_at": "2020-01-01T00:00:00Z"}}
    )
    assert client.post("/api/v1/nodes/move", json=body).status_code == 200


def test_owner_can_count_active_links_that_trash_would_revoke(app_client):
    client, store, _, _ = app_client
    folder = "/" + store.create_folder("/", "Folder")["id"]
    child = "/" + store.add_file(folder, "child.txt", 9133, 4)["id"]
    other = "/" + store.add_file("/", "other.txt", 9134, 4)["id"]
    plain = "/" + store.add_file("/", "plain.txt", 9135, 4)["id"]

    def count(*paths):
        response = client.post("/api/v1/nodes/active-links", json={"paths": paths})
        return response.status_code, response.json().get("active_links")

    assert count(folder)[0] == 401
    login(client)
    store.create_share(folder)
    assert client.post("/api/v1/download-links", json={"path": child}).is_success
    store.create_share(other)
    expired = client.post("/api/v1/shares", json={"path": folder}).json()
    store.backend.db.shares.update_one(
        {"_id": expired["id"]}, {"$set": {"expires_at": "2020-01-01T00:00:00Z"}}
    )
    assert count(folder) == (200, 2)
    # A child selected together with its folder is one link, not two.
    assert count(folder, folder + child, other) == (200, 3)
    assert count(plain) == (200, 0)
    # API clients can still trash without asking first.
    trash = {"paths": [folder], "action": "trash"}
    assert client.post("/api/v1/nodes/bulk", json=trash).status_code == 200
    assert count(folder) == (200, 0)

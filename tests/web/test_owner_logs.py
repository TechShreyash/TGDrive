"""The owner can read recent transfer outcomes through an independent local log."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tests.web.test_demo_admin_auth import ADMIN, VISITOR, auth_client, sign_in


def test_only_a_signed_in_owner_can_read_logs(app_client: tuple[Any, ...]) -> None:
    client, _, _, _ = app_client
    assert client.get("/api/v1/logs").status_code == 401
    login(client)
    response = client.get("/api/v1/logs")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json() == {"events": [], "oldest_at": None}


def test_public_demo_session_cannot_read_logs(tmp_path) -> None:
    with auth_client(tmp_path) as (client, _, _):
        assert sign_in(client, VISITOR).status_code == 200
        assert client.get("/api/v1/logs").status_code == 403


def test_demo_administrator_can_read_logs(tmp_path) -> None:
    with auth_client(tmp_path) as (client, _, _):
        assert sign_in(client, ADMIN).status_code == 200
        assert client.get("/api/v1/logs").status_code == 200


def test_logs_show_committed_failure_during_provider_outage(app_client, monkeypatch):
    from tgdrive.observability.owner_logs import OwnerLogs

    client, _, runtime, settings = app_client
    login(client)
    assert client.portal is not None

    async def fail(name):
        registry = runtime.transfers.registry
        job = await registry.create(
            "checking_source", context={"kind": "remote", "name": name}
        )

        async def broken(_job):
            raise RuntimeError(
                "Private source https://shared.invalid/?auth=private-link"
            )

        await registry.spawn(job.id, broken)

    nonce = "Q7dZ9-kLt2P5g_jN4X1s6TBY"
    redacted_names = [
        "https://shared.invalid/?auth=private-filename",
        "eyJzdWIiOiJvd25lciJ9." + "s" * 43,
        "Q7dZ9-kLt2P5g_jN4X1s6TBYvqRywz8U",
        nonce,
        nonce + ".txt",
        "archive " + nonce + ".pdf",
        "12345:" + "Z" * 19 + "-",
        "copy 123456789012345:" + "Z" * 19 + "-.txt",
        "1" + "A" * 351 + "=",
        "1" + "A" * 367 + "=.txt",
    ]
    client.portal.call(fail, "movie.mkv")
    for name in redacted_names:
        client.portal.call(fail, name)
    unavailable = Mock(side_effect=AssertionError("Logs contacted a provider"))
    monkeypatch.setattr(runtime.mongo, "write", unavailable)
    monkeypatch.setattr(runtime.mongo.db.sessions, "find", unavailable)
    monkeypatch.setattr(runtime, "store", None)
    response = client.get("/api/v1/logs")
    assert response.status_code == 200
    body = response.json()
    assert [event["filename"] for event in body["events"]] == [
        *([None] * len(redacted_names)),
        "movie.mkv",
    ]
    assert {event["outcome"] for event in body["events"]} == {"Failed"}
    failed = body["events"][-1]
    assert failed["summary"] == "The import failed."
    assert failed["next_step"] == "Open Transfers to see the error, then try again."
    assert failed["details"]["error"] == "RuntimeError"
    assert body["oldest_at"] == body["events"][-1]["at"]
    retained = OwnerLogs(settings.resolved_data_dir)
    assert retained.read()["events"][-1].filename == "movie.mkv"
    document = retained.path.read_text()
    assert "private" not in document
    assert all(name not in document for name in redacted_names)
    unavailable.assert_not_called()


def test_failed_log_write_does_not_change_the_completed_transfer(app_client):
    from tgdrive.transfers.tasks import TransferStatus

    client, _, runtime, settings = app_client
    registry = runtime.transfers.registry
    assert client.portal is not None
    directory = settings.resolved_data_dir / "owner-transfer-logs.jsonl"
    directory.mkdir(parents=True)

    async def complete():
        job = await registry.create(
            "uploading", context={"kind": "upload", "name": "saved.txt"}
        )
        completed = await registry.update(job.id, status=TransferStatus.COMPLETED)
        assert registry.owner_logs is not None
        await registry.owner_logs.flush()
        return completed.status

    assert client.portal.call(complete) == TransferStatus.COMPLETED


def test_log_records_share_outcomes_without_private_details(app_client):
    client, store, _, _ = app_client
    login(client)
    item = store.add_file("/", "private-brief.pdf", 12, 42)
    created = client.post(
        "/api/v1/shares",
        json={
            "path": "/" + item["id"],
            "label": "private-client",
            "password": "private-password",
        },
    )
    assert created.status_code == 201
    missing = client.post(
        "/api/v1/shares",
        json={"path": "/unknown-item", "password": "other-private-password"},
    )
    assert missing.status_code == 404

    assert client.get("/api/v1/shares").status_code == 200
    logs = client.get("/api/v1/logs")
    failed, completed = logs.json()["events"]
    assert [event["area"] for event in (failed, completed)] == ["Sharing", "Sharing"]
    assert failed["outcome"] == "Failed"
    assert failed["summary"] == "A share link could not be created."
    assert "Check that the item is still in My Files" in failed["support_text"]
    assert completed["outcome"] == "Completed"
    assert completed["summary"] == "A share link was created."
    for private in (
        "private-",
        item["id"],
        created.json()["id"],
        created.json()["auth"],
    ):
        assert private not in logs.text


def test_log_records_new_links_from_every_route_but_not_reused_links(app_client):
    client, store, _, _ = app_client
    login(client)
    file = store.add_file("/", "private-brief.pdf", 12, 42)
    folder = store.create_folder("/", "private-folder")
    path = "/" + file["id"]

    def summaries():
        logs = client.get("/api/v1/logs")
        for private in ("private-", file["id"], folder["id"]):
            assert private not in logs.text
        return [event["summary"] for event in logs.json()["events"]]

    for route, target in (
        ("/api/v1/download-links", path),
        ("/api/getFileShareAuth", path),
        ("/api/getFolderShareAuth", "/" + folder["id"]),
    ):
        before = len(summaries())
        assert client.post(route, json={"path": target}).status_code == 200
        assert summaries()[: len(summaries()) - before] == ["A share link was created."]

    before = summaries()
    assert client.post("/api/v1/download-links", json={"path": path}).status_code == 200
    assert summaries() == before

    missing = client.post("/api/v1/download-links", json={"path": "/unknown-item"})
    assert missing.status_code == 404
    assert summaries()[0] == "A share link could not be created."


def test_refused_sign_ins_are_counted_without_addresses(app_client):
    client, _, _, _ = app_client
    for _ in range(3):
        refused = client.post("/api/checkPassword", json={"pass": "private-guess"})
        assert refused.status_code == 401
    login(client)
    logs = client.get("/api/v1/logs")
    [event] = logs.json()["events"]
    assert (event["area"], event["outcome"]) == ("Sign-ins", "Warning")
    assert event["summary"] == "3 sign-ins with a wrong password were refused."
    assert event["details"]["count"] == 3
    assert "private-guess" not in logs.text and "testclient" not in logs.text

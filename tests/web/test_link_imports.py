"""Several pasted links start together and get one result each."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tests.web.test_jobs_api import on_loop
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers import link_imports
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferCapacityError, TransferStatus

ENDPOINT = "/api/v1/transfers/links"
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


def links(*urls: str, prefix: str = "link-request") -> list[dict[str, str]]:
    return [
        {"url": url, "client_request_id": f"{prefix}-{index:06}"}
        for index, url in enumerate(urls)
    ]


@pytest.fixture
def imports(app_client):
    client, _store, runtime, _settings = app_client
    transfers = runtime.transfers
    transfers.remote = RemoteClient(max_bytes=100)
    calls: list[dict[str, Any]] = []
    state = SimpleNamespace(client=client, registry=transfers.registry, calls=calls)
    state.room = 100
    state.error = None

    async def start_links(kind, sources, destination, **options):
        calls.append({"sources": sources, "destination": destination, **options})
        if state.error:
            raise state.error
        return await transfers.registry.create_group(
            "checking_source",
            [
                (f"{kind}-job-{len(calls)}-{index}", 0, {"kind": "remote", "url": url})
                for index, url in enumerate(sources[: state.room])
            ],
        )

    transfers.check_link = lambda kind, source: link_imports.check_link(
        transfers, kind, source
    )
    transfers.start_links = start_links
    return state


def test_valid_links_start_and_refused_ones_say_why(imports):
    body = {
        "kind": "url",
        "path": "/",
        "singleThreaded": True,
        "links": links(
            "https://files.example/a.bin",
            MAGNET,
            "http://192.168.1.10/b.bin",
            "https://user:pass@files.example/c.bin",
            "https://files.example/d.bin",
        ),
    }
    assert imports.client.post(ENDPOINT, json=body).status_code == 401
    login(imports.client)
    reply = imports.client.post(ENDPOINT, json=body)
    assert reply.status_code == 200
    results = reply.json()["results"]
    assert [row["client_request_id"] for row in results] == [
        link["client_request_id"] for link in body["links"]
    ]
    assert [row["status"] for row in results] == [200, 422, 422, 422, 200]
    assert results[1]["error"] == "This is not a valid HTTP or HTTPS link."
    assert results[2]["error"] == "Remote URL uses a non-public IP address"
    assert {row["code"] for row in results[1:4]} == {"INVALID_LINK"}
    assert results[0]["data"]["id"] == results[0]["id"] != results[4]["id"]
    assert imports.calls == [
        {
            "sources": ["https://files.example/a.bin", "https://files.example/d.bin"],
            "destination": "/",
            "single_threaded": True,
            "select_files": False,
        }
    ]


def test_a_repeated_submission_imports_nothing_twice(imports):
    client = imports.client
    login(client)
    body = {
        "kind": "url",
        "path": "/",
        "links": links("https://files.example/a", "https://files.example/b"),
    }
    first = client.post(ENDPOINT, json=body).json()["results"]
    # The answer was lost, and the owner added a line before sending again.
    body["links"] += links("https://files.example/c", prefix="another-one")
    again = client.post(ENDPOINT, json=body).json()["results"]
    assert [row["id"] for row in again[:2]] == [row["id"] for row in first]
    assert [call["sources"] for call in imports.calls] == [
        ["https://files.example/a", "https://files.example/b"],
        ["https://files.example/c"],
    ]
    # The routes for one link know the same request IDs.
    single = {**body["links"][0], "path": "/"}
    assert (
        client.post("/api/v1/transfers/url", json=single).json()["id"] == first[0]["id"]
    )
    # Reusing an ID for another import is refused for that link only.
    body["links"][0]["url"] = "https://files.example/other"
    changed = client.post(ENDPOINT, json=body).json()["results"]
    assert [row["status"] for row in changed] == [409, 200, 200]
    assert len(imports.calls) == 2


def test_links_without_room_can_be_sent_again(imports):
    client = imports.client
    login(client)
    imports.room = 1
    body = {
        "kind": "url",
        "path": "/",
        "links": links("https://files.example/a", "https://files.example/b"),
    }
    first, refused = client.post(ENDPOINT, json=body).json()["results"]
    assert (first["status"], refused["status"]) == (200, 429)
    assert refused["code"] == TransferCapacityError.code
    retried = client.post(ENDPOINT, json=body).json()["results"]
    assert [row["status"] for row in retried] == [200, 200]
    assert retried[0]["id"] == first["id"]
    assert imports.calls[-1]["sources"] == ["https://files.example/b"]


def test_an_outage_refuses_the_request_and_keeps_the_ids_usable(imports):
    client = imports.client
    login(client)
    imports.error = DatabaseUnavailable("offline")
    body = {"kind": "url", "path": "/", "links": links("https://files.example/a")}
    assert client.post(ENDPOINT, json=body).status_code == 503
    imports.error = None
    [result] = client.post(ENDPOINT, json=body).json()["results"]
    assert result["status"] == 200


def test_a_link_cancelled_before_it_starts_stays_cancelled(imports):
    client = imports.client
    login(client)
    body = {
        "kind": "url",
        "path": "/",
        "links": links("https://files.example/a", "https://files.example/b"),
    }
    client.post(
        "/api/v1/transfers/cancel",
        json={"client_request_id": body["links"][0]["client_request_id"]},
    )
    results = client.post(ENDPOINT, json=body).json()["results"]
    assert [row["status"] for row in results] == [409, 200]
    assert on_loop(client, lambda: _status(imports, results[1]["id"])) == (
        TransferStatus.QUEUED
    )


async def _status(imports, identity):
    return imports.registry.get(identity).status


def test_torrent_links_keep_the_file_choice(imports):
    client = imports.client
    login(client)
    body = {
        "kind": "torrent",
        "path": "/",
        "select_files": True,
        "links": links(MAGNET, "https://files.example/a.torrent", "ftp://x/y"),
    }
    results = client.post(ENDPOINT, json=body).json()["results"]
    assert [row["status"] for row in results] == [200, 200, 422]
    assert "magnet link" in results[2]["error"]
    assert imports.calls[0]["select_files"] is True


def test_the_request_is_bounded(imports):
    client = imports.client
    login(client)
    base = {"kind": "url", "path": "/"}
    many = links(*(f"https://files.example/{index}" for index in range(101)))
    assert client.post(ENDPOINT, json=base | {"links": many}).status_code == 422
    assert client.post(ENDPOINT, json=base | {"links": []}).status_code == 422
    twice = [many[0], many[0]]
    assert client.post(ENDPOINT, json=base | {"links": twice}).status_code == 422
    # A hundred long magnet links are accepted, unlike an endless body.
    longest = [{**link, "url": MAGNET + "&dn=" + "a" * 16_000} for link in many[:100]]
    reply = client.post(ENDPOINT, json=base | {"kind": "torrent", "links": longest})
    assert {row["status"] for row in reply.json()["results"]} == {200}
    huge = client.post(ENDPOINT, content=b"x" * (2 * 1024**2 + 1))
    assert huge.status_code == 413

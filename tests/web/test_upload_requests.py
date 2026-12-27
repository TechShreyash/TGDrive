"""Upload requests that a browser may repeat, replace or cancel together."""

from __future__ import annotations

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login


def test_a_repeated_creation_answers_with_the_same_receipt(app_client):
    client, _store, _runtime, _ = app_client
    login(client)
    payload = {
        "name": "one.bin",
        "parent_id": "/",
        "total_size": 3,
        "client_request_id": "device-upload-0001",
    }
    first = client.post("/api/v1/uploads", json=payload)
    assert first.status_code == 201
    assert "request" not in first.json()
    assert client.post("/api/v1/uploads", json=payload).json() == first.json()

    conflict = client.post("/api/v1/uploads", json=payload | {"total_size": 4})
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "UPLOAD_REQUEST_CONFLICT"
    invalid = client.post("/api/v1/uploads", json=payload | {"client_request_id": "x"})
    assert invalid.status_code == 422

    # The same ID from another sign-in is another request.
    client.cookies.clear()
    login(client)
    other = client.post("/api/v1/uploads", json=payload)
    assert other.status_code == 201
    assert other.json()["id"] != first.json()["id"]
    unnamed = {k: v for k, v in payload.items() if k != "client_request_id"}
    ids = {client.post("/api/v1/uploads", json=unnamed).json()["id"] for _ in range(2)}
    assert len(ids) == 2

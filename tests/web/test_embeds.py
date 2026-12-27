"""Only public embed pages may be framed; file metadata always needs a capability."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login


def test_only_successful_embed_page_allows_external_frames(app_client):
    client, _, _, _ = app_client
    embedded = client.get("/embed")
    assert embedded.status_code == 200
    assert embedded.text == client.get("/").text
    assert "frame-ancestors *;" in embedded.headers["content-security-policy"]
    assert "x-frame-options" not in embedded.headers
    assert embedded.headers["referrer-policy"] == "no-referrer"
    assert embedded.headers["cache-control"] == "no-store"

    for path in ("/", "/?embed=1", "/embed/missing", "/api/v1/embed"):
        response = client.get(path)
        assert "frame-ancestors 'none';" in response.headers["content-security-policy"]
        assert response.headers["x-frame-options"] == "DENY"
    rejected = client.post("/embed")
    assert rejected.status_code == 405
    assert rejected.headers["x-frame-options"] == "DENY"


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_file_embed_metadata_is_minimal_and_requires_a_capability(app_client, kind):
    client, store, _, _ = app_client
    folder = store.create_folder("/", "Private parent name")
    folder_path = "/" + folder["id"]
    node = store.add_file(folder_path, "report.pdf", 123, 456)
    file_path = folder_path + "/" + node["id"]
    auth = store.create_share(folder_path if kind == "folder" else file_path)
    private = store.add_file("/", "private.txt", 124, 8)
    params = {"path": "/" + node["id"], "auth": auth}
    login(client)

    for token, status in ((None, 422), ("", 422), ("invalid", 403)):
        invalid = {"path": params["path"]}
        if token is not None:
            invalid["auth"] = token
        assert client.get("/api/v1/embed", params=invalid).status_code == status

    for authenticated in (True, False):
        if not authenticated:
            client.cookies.clear()
        response = client.get("/api/v1/embed", params=params)
        assert response.status_code == 200
        assert response.json() == {
            "id": node["id"],
            "name": "report.pdf",
            "path": "",
            "type": "file",
            "size": 456,
            "upload_date": node["upload_date"],
        }
        assert response.headers["cache-control"] == "no-store"
        assert (
            client.get(
                "/api/v1/embed", params={"path": "/" + private["id"], "auth": auth}
            ).status_code
            == 403
        )


@pytest.mark.parametrize("kind", ["file", "folder"])
@pytest.mark.parametrize("unavailable", ["expired", "revoked", "trashed"])
def test_embed_reuses_share_expiry_revocation_and_trash_rules(
    app_client, monkeypatch, kind, unavailable
):
    client, store, _, _ = app_client
    folder = store.create_folder("/", "Shared folder")
    folder_path = "/" + folder["id"]
    node = store.add_file(folder_path, "report.pdf", 123, 456)
    file_path = folder_path + "/" + node["id"]
    share_path = folder_path if kind == "folder" else file_path
    auth = store.create_share(share_path)
    assert (
        client.get(
            "/api/v1/embed", params={"path": "/" + node["id"], "auth": auth}
        ).status_code
        == 200
    )

    if unavailable == "expired":
        later = (datetime.now(UTC) + timedelta(days=8)).isoformat()
        monkeypatch.setattr("tgdrive.storage.store._utc_now", lambda: later)
    elif unavailable == "revoked":
        store.revoke_share(store.list_shares(share_path)[0]["id"])
    else:
        store.set_trashed(share_path, True)

    login(client)
    assert (
        client.get(
            "/api/v1/embed", params={"path": "/" + node["id"], "auth": auth}
        ).status_code
        == 403
    )
    assert (
        client.head(
            "/file", params={"path": "/" + node["id"], "auth": auth}
        ).status_code
        == 403
    )
    if kind == "folder":
        assert (
            client.post(
                "/api/getDirectory",
                json={"path": "/share_" + folder["id"], "auth": auth},
            ).status_code
            == 403
        )


def test_legacy_and_paged_shared_folder_visibility_tracks_catalog_changes(app_client):
    client, store, _, _ = app_client
    login(client)
    shared = store.create_folder("/", "Shared")
    shared_path = "/" + shared["id"]
    folder = store.create_folder(shared_path, "Folder")
    folder_path = shared_path + "/" + folder["id"]
    private = store.create_folder("/", "Private")
    private_path = "/" + private["id"]
    report = store.add_file(folder_path, "report.pdf", 115, 8)
    report_path = folder_path + "/" + report["id"]
    store.set_starred(folder_path, True)
    store.set_starred(report_path, True)
    folder_token = store.create_share(shared_path)
    file_token = store.create_share(report_path)

    def listings(item_id):
        return (
            client.post(
                "/api/getDirectory",
                json={"path": "/share_" + item_id, "auth": folder_token},
            ),
            client.get(
                "/api/v1/shared/nodes",
                params={"parent_id": "/" + item_id, "auth": folder_token},
            ),
        )

    store.rename(folder_path, "Renamed")
    legacy, paged = listings(folder["id"])
    assert legacy.status_code == paged.status_code == 200
    legacy_data = legacy.json()
    paged_data = paged.json()
    assert set(legacy_data) == {"status", "data", "auth_home_path"}
    assert legacy_data["auth_home_path"] == paged_data["share_home"] == shared_path
    assert legacy_data["data"]["breadcrumbs"] == paged_data["folder"]["breadcrumbs"]
    assert [crumb["name"] for crumb in paged_data["folder"]["breadcrumbs"]] == [
        "Shared",
        "Renamed",
    ]
    assert list(legacy_data["data"]["contents"].values()) == paged_data["items"]
    assert paged_data["items"][0]["id"] == report["id"]
    assert "starred" not in paged_data["items"][0]
    assert "starred" not in legacy_data["data"]

    store.move(folder_path, private_path)
    for item_id in (folder["id"], report["id"], "missing"):
        for response in listings(item_id):
            assert response.status_code == 403
            assert response.json() == {"detail": "Invalid share link"}

    file_params = {"path": report_path, "auth": file_token}
    moved = client.get("/api/v1/embed", params=file_params)
    assert moved.status_code == 200
    assert moved.json()["name"] == "report.pdf"
    store.set_trashed("/" + report["id"], True)
    store.set_trashed("/" + report["id"], False)
    assert client.get("/api/v1/embed", params=file_params).status_code == 403


def test_every_response_asks_search_engines_not_to_index_it(app_client, monkeypatch):
    client, store, _, _ = app_client
    file = store.add_file("/", "report.pdf", 11, 10)
    path = "/" + file["id"]
    auth = store.create_share(path)
    for method, url in (
        ("GET", "/"),
        ("GET", f"/?path=/share_{file['id']}&auth={auth}"),
        ("GET", f"/embed?path={path}&auth={auth}"),
        ("GET", "/stream"),
        ("GET", "/static/brand/social-preview.png"),
        ("GET", "/healthz"),
        ("GET", "/api/config"),
        ("GET", f"/api/v1/embed?path={path}&auth={auth}"),
        ("GET", f"/file?path={path}&auth=wrong"),
        ("GET", "/robots.txt"),
        ("GET", "/missing-page"),
        ("POST", "/api/v1/shares"),
    ):
        response = client.request(method, url)
        assert response.headers["x-robots-tag"] == "noindex", (method, url)
    # A robots.txt block would hide the instruction from the crawler.
    assert client.get("/robots.txt").status_code == 404

    def broken(*_args, **_kwargs):
        raise RuntimeError("private detail")

    # An unexpected failure is answered outside the usual middleware.
    monkeypatch.setattr(store, "list_page", broken)
    guest = TestClient(
        client.app, base_url="https://testserver", raise_server_exceptions=False
    )
    failed = guest.get("/api/v1/shared/nodes", params={"auth": auth})
    assert (failed.status_code, failed.text) == (500, "Internal Server Error")
    assert failed.headers["x-robots-tag"] == "noindex"


@pytest.mark.parametrize("page", ["index.html", "public/VideoPlayer.html"])
def test_pages_stay_out_of_search_results_but_keep_their_link_preview(page):
    """The page repeats the instruction for a proxy that drops unknown headers."""
    content = (Path(__file__).parents[2] / "website" / page).read_text()
    assert '<meta name="robots" content="noindex" />' in content
    assert '<meta property="og:title"' in content
    assert '<meta property="og:image" content="/static/brand/social-' in content

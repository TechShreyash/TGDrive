"""Download Links are their own kind of link, whatever their label says."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tests.support.mongo_fixtures import store_from_payload
from tgdrive.core.errors import ValidationError


@pytest.fixture
def drive(app_client):
    client, store, _, _ = app_client
    login(client)
    return client, store, "/" + store.add_file("/", "report.pdf", 11, 10)["id"]


def links(client):
    return {row["id"]: row for row in client.get("/api/v1/shares").json()["shares"]}


def download_link(client, path, **options):
    response = client.post("/api/v1/download-links", json={"path": path, **options})
    assert response.status_code == 200, response.text
    return response.json()


def days_left(link):
    return (datetime.fromisoformat(link["expires_at"]) - datetime.now(UTC)) / timedelta(
        days=1
    )


def test_a_link_keeps_its_kind_whatever_its_label_says(drive):
    client, _, path = drive
    named = client.post(
        "/api/v1/shares", json={"path": path, "label": "Download link"}
    ).json()
    created = download_link(client, path)
    assert created["id"] != named["id"]
    assert {row["id"]: row["kind"] for row in links(client).values()} == {
        named["id"]: "share",
        created["id"]: "download",
    }

    renamed = {"share_id": created["id"], "label": "For Pat"}
    assert client.patch("/api/v1/shares", json=renamed).status_code == 200
    assert download_link(client, path)["url"] == created["url"]
    assert links(client)[created["id"]]["kind"] == "download"
    copied = client.post("/api/v1/shares/link", json={"share_id": created["id"]})
    assert copied.json()["kind"] == "download"
    assert copied.json()["auth"] == parse_qs(urlsplit(created["url"]).query)["auth"][0]


def test_download_links_never_have_a_password(drive):
    client, _, path = drive
    created = download_link(client, path)
    response = client.patch(
        "/api/v1/shares", json={"share_id": created["id"], "password": "secret"}
    )
    assert response.status_code == 400
    assert "Share Link" in response.json()["detail"]
    row = links(client)[created["id"]]
    assert (row["kind"], row["password_required"]) == ("download", False)


def test_download_links_are_for_files_only(drive):
    client, store, _ = drive
    folder = "/" + store.create_folder("/", "Folder")["id"]
    response = client.post("/api/v1/download-links", json={"path": folder})
    assert response.status_code >= 400
    assert links(client) == {}
    with pytest.raises(ValidationError):
        store.create_share(folder, kind="download")


def older_drive(store):
    """The same drive as saved before links recorded their kind."""
    payload = store.export()
    for row in payload["shares"]:
        row.pop("kind", None)
    return store_from_payload(payload)


def test_older_links_are_sorted_by_label_item_and_password(app_client):
    client, store, _, _ = app_client
    login(client)
    file = "/" + store.add_file("/", "report.pdf", 11, 10)["id"]
    folder = "/" + store.create_folder("/", "Folder")["id"]
    expected = {}
    for path, label, password, kind in (
        (file, "Download link", None, "download"),
        (file, "Download link", "secret", "share"),
        (file, "download link", None, "share"),
        (file, "Pat", None, "share"),
        (folder, "Download link", None, "share"),
    ):
        body = {"path": path, "label": label, "password": password}
        expected[client.post("/api/v1/shares", json=body).json()["id"]] = kind

    older = older_drive(store)
    try:
        kinds = {row["id"]: row["kind"] for row in older.list_shares()}
        assert kinds == expected
        # An edit must not change what the link already is.
        for identity in expected:
            older.update_share(identity, label="Renamed")
        assert {row["id"]: row["kind"] for row in older.list_shares()} == expected
        restored = store_from_payload(older.export())
        try:
            assert {
                row["id"]: row["kind"] for row in restored.list_shares()
            } == expected
        finally:
            restored.close()
    finally:
        older.close()


def test_a_kind_is_recorded_only_where_an_older_version_would_get_it_wrong(drive):
    """Earlier 2.3 builds refuse to back up a drive with a link that has one."""
    client, store, path = drive
    recorded = store.db.shares.find_one

    def create(**options):
        body = {"path": path, **options}
        return client.post("/api/v1/shares", json=body).json()["id"]

    def edit(identity, **changes):
        body = {"share_id": identity, **changes}
        assert client.patch("/api/v1/shares", json=body).status_code == 200
        return recorded({"_id": identity}).get("kind")

    plain = create()
    protected = create(label="Download link", password="secret")
    for identity in (plain, protected):
        assert "kind" not in recorded({"_id": identity})
        assert edit(identity, expires_at=None) is None
    # The label or password would now say Download Link.
    assert edit(plain, label="Download link") == "share"
    assert edit(protected, password=None) == "share"
    assert recorded({"_id": create(label="Download link")})["kind"] == "share"

    # A new Download Link carries the label that older versions look for.
    made = download_link(client, path)["id"]
    assert "kind" not in recorded({"_id": made})
    assert recorded({"_id": made})["label"] == "Download link"
    assert links(client)[made]["label"] == ""
    assert edit(made, label="For Pat") == "download"
    older = create(label="Pat")
    store.db.shares.update_one({"_id": older}, {"$set": {"label": "Download link"}})
    assert edit(older, expires_at=None) is None
    assert edit(older, label="Pat") == "download"
    assert {row["id"] for row in store.list_shares() if row["kind"] == "download"} == {
        made,
        older,
    }


def test_both_addresses_of_a_download_link_keep_working(drive):
    client, store, path = drive
    created = download_link(client, path)
    query = parse_qs(urlsplit(created["url"]).query)
    assert query["download"] == ["1"]
    guest = TestClient(client.app, base_url="https://testserver")
    viewer = guest.get("/api/v1/embed", params={"path": path, "auth": query["auth"][0]})
    assert viewer.status_code == 200
    assert store.authorize_file(path, query["auth"][0])


def test_owner_chooses_how_long_a_download_link_lasts(drive):
    client, _, path = drive
    default = download_link(client, path)
    assert 0.9 < days_left(default) <= 1
    # A path alone reuses the link, as older API clients expect.
    assert download_link(client, path, expires_in_days=30)["id"] == default["id"]

    month = download_link(client, path, expires_in_days=30, new=True)
    assert 29.9 < days_left(month) <= 30
    exact = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    custom = download_link(client, path, expires_at=exact, new=True)
    assert 2.9 < days_left(custom) <= 3
    assert len({default["id"], month["id"], custom["id"]}) == 3
    # With several, the one that lasts longest is reused.
    assert download_link(client, path)["id"] == month["id"]
    never = download_link(client, path, expires_in_days=None, new=True)
    assert never["expires_at"] is None
    assert download_link(client, path)["id"] == never["id"]


@pytest.mark.parametrize(
    "options", [{"expires_in_days": 0}, {"expires_in_days": 3651}, {"new": "maybe"}]
)
def test_download_link_rejects_invalid_options(drive, options):
    client, _, path = drive
    response = client.post(
        "/api/v1/download-links", json={"path": path, "new": True, **options}
    )
    assert response.status_code == 422
    assert links(client) == {}

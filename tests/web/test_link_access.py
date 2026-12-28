"""Neither a link's kind nor a visitor's search gives more access than the link."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tgdrive.storage import catalog_listings
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.web.share_links import share_password_hasher

SEARCH = "/api/v1/shared/search"
LATER = "2099-01-01T00:00:00Z"
PAST = "2020-01-01T00:00:00Z"


@pytest.fixture
def shared(app_client):
    """A shared folder beside and below private ones that hold similar names."""
    client, store, runtime, _ = app_client

    def folder(parent, name):
        return "/" + store.create_folder(parent, name)["id"]

    def file(parent, name):
        return "/" + store.add_file(parent, name, next(messages), 4)["id"]

    messages = count(100)
    above = folder("/", "Secret above")
    home = folder(above, "Shared")
    inner = folder(home, "Inner")
    private = folder("/", "Secret beside")
    items = {
        name: file(parent, f"photo {name}.jpg")
        for name, parent in {
            "above": above,
            "home": home,
            "inner": inner,
            "private": private,
        }.items()
    }
    token = store.create_share(home)
    guest = TestClient(client.app, base_url="https://testserver")

    def search(q="photo", auth=token, **options):
        return guest.get(SEARCH, params={"q": q, "auth": auth, **options})

    def names(q="photo", **options):
        response = search(q, **options)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["total"] == len(page["items"])
        assert "Secret" not in response.text
        return sorted(row["name"] for row in page["items"])

    return SimpleNamespace(
        client=client,
        guest=guest,
        store=store,
        runtime=runtime,
        token=token,
        above=above,
        home=home,
        inner=inner,
        private=private,
        items=items,
        folder=folder,
        file=file,
        search=search,
        names=names,
        link=store.list_shares()[0]["id"],
    )


# ------------------------------------------------------- what a search covers


def test_a_search_follows_items_into_and_out_of_the_shared_folder(shared):
    store, names = shared.store, shared.names
    everything = ["photo home.jpg", "photo inner.jpg"]
    assert names() == everything
    store.move(shared.items["private"], shared.inner)
    assert names() == [*everything, "photo private.jpg"]
    store.move(shared.items["private"], shared.private)
    assert names() == everything
    # A whole subfolder leaves with everything inside it, and comes back.
    store.move(shared.inner, shared.private)
    assert names() == ["photo home.jpg"]
    assert names("inner") == []
    store.move(shared.inner, shared.home)
    assert names() == everything
    # The shared folder itself may move; its link keeps covering just that folder.
    store.move(shared.home, shared.private)
    assert names() == everything
    locations = [row["parent_names"] for row in shared.search().json()["items"]]
    assert sorted(locations) == [["Shared"], ["Shared", "Inner"]]


def test_a_search_never_reaches_into_trash(shared):
    store = shared.store
    deep = shared.folder(shared.inner, "Photo deep")
    shared.file(deep, "photo deepest.jpg")
    assert len(shared.names()) == 4
    # Items below a trashed folder are not marked themselves.
    store.set_trashed(shared.inner, True)
    assert shared.names() == ["photo home.jpg"]
    store.set_trashed(shared.inner, False)
    store.set_trashed(deep, True)
    assert shared.names() == ["photo home.jpg", "photo inner.jpg"]
    intent = store.begin_deletion(deep)
    assert shared.names() == ["photo home.jpg", "photo inner.jpg"]
    store.finish_deletion(intent["id"])
    assert shared.names() == ["photo home.jpg", "photo inner.jpg"]


def test_matches_elsewhere_cost_a_visitor_search_nothing(shared, monkeypatch):
    """The number of requests must not tell a visitor what else the drive holds."""
    monkeypatch.setattr(catalog_listings, "MAX_SEARCH_MATCHES", 5)
    session = shared.store._catalog_session
    requests = []
    find = session.find

    def counted(collection, query, *args, **options):
        requests.append(collection)
        return find(collection, query, *args, **options)

    monkeypatch.setattr(session, "find", counted)

    def cost(q):
        requests.clear()
        page = shared.search(q).json()
        return len(requests), page["total"], page["capped"]

    before = cost("video")
    assert before[1:] == (0, False)
    for index in range(30):
        shared.file(shared.private, f"video {index}.mp4")
    assert cost("video") == before
    shared.file(shared.home, "video.mp4")
    assert cost("video") == (before[0], 1, False)
    # The limit counts, and the best name wins, inside the folder only.
    for index in range(20):
        shared.file(shared.inner, f"my video {index}.mp4")
    page = shared.search("video", limit=25).json()
    assert (page["total"], page["capped"]) == (5, True)
    assert page["items"][0]["name"] == "video.mp4"


def test_a_search_is_not_a_visit(shared):
    for _ in range(3):
        assert shared.search().status_code == 200
    assert shared.store.list_shares()[0]["open_count"] == 0


# ------------------------------------------------- when a search must refuse


def pass_expiry(shared, monkeypatch):
    monkeypatch.setattr(
        "tgdrive.storage.store._utc_now",
        lambda: shared.store.db.shares.rows[0]["expires_at"],
    )


def delete_for_good(shared, path):
    shared.store.set_trashed(path, True)
    shared.store.finish_deletion(shared.store.begin_deletion(path)["id"])


ENDS = {
    "revoke one link": lambda d, _: d.store.revoke_share(d.link),
    "revoke by path": lambda d, _: d.store.revoke_share(d.home),
    "replace link": lambda d, _: d.store.create_share(d.home, replace_existing=True),
    "expiry passes": pass_expiry,
    "trash folder": lambda d, _: d.store.set_trashed(d.home, True),
    "trash folder above": lambda d, _: d.store.set_trashed(d.above, True),
    "trash many": lambda d, _: d.store.set_trashed_many([d.above], True),
    "trash and restore": lambda d, _: [
        d.store.set_trashed(d.home, value) for value in (True, False)
    ],
    "delete for good": lambda d, _: delete_for_good(d, d.home),
    # Another process owns the drive now, so nothing remembered here counts.
    "removed elsewhere": lambda d, patch: [
        patch.setattr(d.store.backend, "check_owner", lose_ownership),
        d.store.db.shares.delete_many({}),
    ],
    "trashed elsewhere": lambda d, patch: [
        patch.setattr(d.store.backend, "check_owner", lose_ownership),
        d.store.db.nodes.update_one(
            {"_id": d.above.strip("/")}, {"$set": {"trashed": True}}
        ),
    ],
}


def lose_ownership():
    raise DatabaseUnavailable("ownership is unavailable")


@pytest.mark.parametrize("change", ENDS)
def test_a_link_that_ended_answers_every_search_like_an_unknown_one(
    shared, monkeypatch, change
):
    assert shared.names() == ["photo home.jpg", "photo inner.jpg"]
    unknown = shared.search(auth="unknown-token")
    ENDS[change](shared, monkeypatch)
    # The same answer whether or not the drive holds such a name.
    for query in ("photo", "photo private", "nothing here"):
        refused = shared.search(query)
        assert (refused.status_code, refused.json()) == (403, unknown.json())
        assert refused.headers["cache-control"] == unknown.headers["cache-control"]


def test_links_to_one_file_and_other_folders_do_not_search(shared):
    unknown = shared.search(auth="unknown-token")
    for kind in ("share", "download"):
        token = shared.store.create_share(shared.items["home"], kind=kind)
        refused = shared.search(auth=token)
        assert (refused.status_code, refused.json()) == (403, unknown.json())
    beside = shared.store.create_share(shared.private)
    assert [row["name"] for row in shared.search(auth=beside).json()["items"]] == [
        "photo private.jpg"
    ]


def test_the_owners_session_does_not_widen_a_visitor_search(shared):
    login(shared.client)
    params = {"q": "photo", "auth": shared.token}
    page = shared.client.get(SEARCH, params=params).json()
    assert page["total"] == 2
    params["auth"] = "unknown-token"
    assert shared.client.get(SEARCH, params=params).status_code == 403


def test_a_password_protects_the_search_until_it_changes(shared):
    store, guest = shared.store, shared.guest

    def protect(password):
        store.update_share(
            shared.link, password_hash=share_password_hasher.hash(password)
        )

    def unlock(password, auth=shared.token):
        body = {"auth": auth, "password": password}
        return guest.post("/api/v1/shared/unlock", json=body).status_code

    def refusal():
        response = shared.search()
        assert response.headers["cache-control"] == "private, no-store"
        return response.status_code, response.json().get("code")

    locked = (403, "SHARE_PASSWORD_REQUIRED")
    protect("first")
    assert refusal() == locked
    assert unlock("wrong") == 403
    assert refusal() == locked
    assert unlock("first") == 200
    assert shared.names() == ["photo home.jpg", "photo inner.jpg"]
    protect("second")
    assert refusal() == locked
    # An unlock belongs to one link, not to the folder or the visitor.
    other = store.create_share(
        shared.home, password_hash=share_password_hasher.hash("first")
    )
    assert unlock("first", other) == 200
    assert shared.search(auth=other).status_code == 200
    assert refusal() == locked


# --------------------------------------------------- link kinds and access


@pytest.fixture
def owned(shared):
    """The owner's view of one file and a way to try its links as a visitor."""
    login(shared.client)
    path = shared.items["inner"]

    def create(**options):
        response = shared.client.post(
            "/api/v1/download-links", json={"path": path, **options}
        )
        assert response.status_code == 200, response.text
        return response.json()

    def state(target=path):
        response = shared.client.get("/api/v1/download-links", params={"path": target})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    def allowed(url_or_token, target=path):
        token = (
            parse_qs(urlsplit(url_or_token).query)["auth"][0]
            if "?" in url_or_token
            else url_or_token
        )
        params = {"path": target, "auth": token}
        return [
            shared.guest.request(method, route, params=params).status_code == 200
            for method, route in (("HEAD", "/file"), ("GET", "/api/v1/embed"))
        ]

    return SimpleNamespace(path=path, create=create, state=state, allowed=allowed)


@pytest.mark.parametrize("kind", ["share", "download"])
def test_both_kinds_open_only_their_own_file(shared, owned, kind):
    token = shared.store.create_share(owned.path, kind=kind)
    assert owned.allowed(token) == [True, True]
    assert owned.allowed(token, shared.items["home"]) == [False, False]
    for route in ("/api/v1/shared/nodes", SEARCH):
        params = {"auth": token, "parent_id": shared.inner, "q": "photo"}
        assert shared.guest.get(route, params=params).status_code == 403


@pytest.mark.parametrize("kind", ["share", "download"])
@pytest.mark.parametrize(
    "end",
    ["revoke", "expire", "trash", "trash above", "delete"],
)
def test_both_kinds_end_the_same_way(shared, owned, monkeypatch, kind, end):
    store = shared.store
    store.revoke_share(shared.link)
    token = store.create_share(owned.path, kind=kind)
    assert owned.allowed(token) == [True, True]
    if end == "revoke":
        store.revoke_share(store.list_shares()[0]["id"])
    elif end == "expire":
        pass_expiry(shared, monkeypatch)
    elif end == "delete":
        delete_for_good(shared, owned.path)
    else:
        store.set_trashed(owned.path if end == "trash" else shared.above, True)
    assert owned.allowed(token) == [False, False]


def test_extending_keeps_the_address_and_cannot_bring_a_link_back(shared, owned):
    client, store = shared.client, shared.store
    created = owned.create()
    body = {"share_id": created["id"], "expires_at": LATER}

    assert client.patch("/api/v1/shares", json=body).status_code == 200
    assert owned.state()["link"]["expires_at"] == LATER
    assert owned.create()["url"] == created["url"]
    assert owned.allowed(created["url"]) == [True, True]

    def cannot_extend():
        assert client.patch("/api/v1/shares", json=body).status_code == 404
        assert owned.allowed(created["url"]) == [False, False]
        assert store.db.shares.find_one({"_id": created["id"]}) is None

    store.revoke_share(created["id"])
    cannot_extend()
    # A new link has its own address, so the revoked one stays dead.
    replacement = owned.create()
    assert replacement["id"] != created["id"]
    cannot_extend()

    # Trash revokes for good, also after the file returns.
    body["share_id"], created = replacement["id"], replacement
    store.set_trashed(owned.path, True)
    cannot_extend()
    store.set_trashed(owned.path, False)
    cannot_extend()
    assert owned.state()["link"] is None


def test_an_expired_link_works_again_only_when_the_owner_extends_it(shared, owned):
    created = owned.create()
    shared.store.db.shares.update_one(
        {"_id": created["id"]}, {"$set": {"expires_at": PAST}}
    )
    assert owned.state()["link"] is None
    assert owned.create()["id"] != created["id"]
    assert owned.allowed(created["url"]) == [False, False]
    body = {"share_id": created["id"], "expires_at": LATER}
    assert shared.guest.patch("/api/v1/shares", json=body).status_code == 401
    assert owned.allowed(created["url"]) == [False, False]
    assert shared.client.patch("/api/v1/shares", json=body).status_code == 200
    assert owned.allowed(created["url"]) == [True, True]


def test_the_dialog_state_names_the_longest_working_link(shared, owned):
    store = shared.store
    assert owned.state() == {"link": None, "password_link": False}
    # Neither a Share Link nor one whose address was not kept can be offered.
    store.create_share(owned.path, expires_at=None)
    store.create_share(owned.path, expires_at=None, kind="download")
    assert owned.state()["link"] is None

    def days(count):
        return (datetime.now(UTC) + timedelta(days=count)).isoformat()

    week = owned.create(expires_at=days(7), new=True)
    owned.create(expires_at=days(2), new=True)
    link = owned.state()["link"]
    assert (link["id"], link["kind"]) == (week["id"], "download")
    assert "auth" not in link and "token_hash" not in link
    never = owned.create(expires_in_days=None, new=True)
    assert owned.state()["link"]["id"] == never["id"]
    store.revoke_share(never["id"])
    assert owned.state()["link"]["id"] == week["id"]


def test_a_nearly_expired_link_is_shown_but_not_given_to_a_new_download(shared, owned):
    soon = (datetime.now(UTC) + timedelta(hours=11)).isoformat()
    ending = owned.create(expires_at=soon, new=True)
    assert owned.state()["link"]["id"] == ending["id"]
    fresh = owned.create()
    assert fresh["id"] != ending["id"]
    assert owned.allowed(ending["url"]) == [True, True]
    assert owned.create()["id"] == fresh["id"]


@pytest.mark.parametrize("place", ["file", "parent", "above", "root"])
def test_the_dialog_warns_about_a_password_that_covers_the_file(shared, owned, place):
    store = shared.store
    target = {
        "file": owned.path,
        "parent": shared.inner,
        "above": shared.above,
        "root": "/",
    }[place]
    protected = share_password_hasher.hash("secret")
    store.create_share(shared.private, password_hash=protected)
    assert not owned.state()["password_link"]
    store.create_share(target, password_hash=protected)
    assert owned.state()["password_link"]
    link = store.list_shares(target)[-1]["id"]
    store.db.shares.update_one({"_id": link}, {"$set": {"expires_at": PAST}})
    assert not owned.state()["password_link"]


def test_only_the_owner_sees_and_makes_download_links(shared, owned):
    guest, params = shared.guest, {"path": owned.path}
    assert guest.get("/api/v1/download-links", params=params).status_code == 401
    assert guest.post("/api/v1/download-links", json=params).status_code == 401
    selection = {"paths": [shared.home]}
    assert guest.post("/api/v1/nodes/active-links", json=selection).status_code == 401
    # A link's own token is no owner session either.
    params["auth"] = shared.token
    assert guest.get("/api/v1/download-links", params=params).status_code == 401
    client = shared.client
    for path in (shared.home, "/", "/missing"):
        refused = client.get("/api/v1/download-links", params={"path": path})
        assert 400 <= refused.status_code < 500, path
        refused = client.post("/api/v1/download-links", json={"path": path})
        assert 400 <= refused.status_code < 500, path
    shared.store.set_trashed(owned.path, True)
    params = {"path": owned.path}
    refused = client.get("/api/v1/download-links", params=params)
    assert 400 <= refused.status_code < 500


def test_a_password_added_by_an_older_version_still_protects_the_link(shared, owned):
    """An older version knows no kinds and lets the owner protect any link."""
    created = owned.create()
    shared.store.db.shares.update_one(
        {"_id": created["id"]},
        {"$set": {"password_hash": share_password_hasher.hash("secret")}},
    )
    assert owned.allowed(created["url"]) == [False, False]
    [listed] = shared.store.list_shares(owned.path)
    assert (listed["kind"], listed["password_required"]) == ("share", True)
    # It is never handed out as a link that asks for nothing.
    assert owned.state() == {"link": None, "password_link": True}
    assert owned.create()["id"] != created["id"]
    shared.store.update_share(created["id"], label="Pat")
    kinds = {row["id"]: row["kind"] for row in shared.store.list_shares(owned.path)}
    assert kinds[created["id"]] == "share"


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["photo home"], 2),
        (["inner", "photo private"], 4),
        (["home"], 5),
        (["private", "above"], 9),
    ],
)
def test_the_warning_counts_exactly_the_links_that_trash_revokes(
    shared, monkeypatch, names, expected
):
    client, store = shared.client, shared.store
    login(client)
    monkeypatch.setattr(store._graph, "batch_size", 2)
    for path in shared.items.values():
        for kind in ("share", "download"):
            store.create_share(path, kind=kind)
    drive = store.create_share("/")
    paths = {
        "home": shared.home,
        "inner": shared.inner,
        "private": shared.private,
        "above": shared.above,
    } | {f"photo {name}": path for name, path in shared.items.items()}
    body = {"paths": [paths[name] for name in names]}

    def active():
        response = client.post("/api/v1/nodes/active-links", json=body)
        assert response.status_code == 200, response.text
        return response.json()["active_links"]

    before = len(store.list_shares())
    assert active() == expected
    trash = body | {"action": "trash"}
    assert client.post("/api/v1/nodes/bulk", json=trash).status_code == 200
    assert before - len(store.list_shares()) == expected
    assert active() == 0
    assert store.authorize_directory("/", drive) == "/"

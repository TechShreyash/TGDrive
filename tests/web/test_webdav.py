"""WebDAV clients against the real application, with a synthetic Telegram account."""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, unquote
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from tests.support.app_fixtures import FakeRuntime, login, make_settings
from tests.support.mongo_fixtures import new_store, register_test_backend
from tests.transfers.test_multipart_transfers import Account, Ledger
from tgdrive.core.encryption import crypt
from tgdrive.recovery.mongo_backup import COLLECTIONS
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferRegistry
from tgdrive.transfers.uploads import CHUNK_SIZE, ResumableUploads
from tgdrive.web.app import create_app
from tgdrive.webdav import view as view_module
from tgdrive.webdav import writing
from tgdrive.webdav.empty import EmptyFiles
from tgdrive.webdav.pending import PendingFiles

D = "{DAV:}"
SETTINGS = "/api/v1/settings/webdav"


class StoredAccount(Account):
    """Keeps what Telegram would keep, and sends it back in blocks."""

    async def send_staged(self, channel, path, *, nonce=None, **options):
        message = await super().send_staged(channel, path, nonce=nonce, **options)
        offset, size = options["offset"], options["size"]
        content = path.read_bytes()[offset : offset + size]
        message.content = crypt(nonce, 0, content)
        return message

    async def stream_media(self, message, *, limit, offset):
        block = 1024 * 1024
        for index in range(offset, offset + limit):
            yield message.content[index * block : (index + 1) * block]


class Item(SimpleNamespace):
    href: str
    status: str
    props: dict[str, str]
    missing: list[str]


def items(response: Response) -> list[Item]:
    assert response.status_code == 207, response.text
    found = []
    for row in ElementTree.fromstring(response.content).iter(D + "response"):  # noqa: S314
        props, missing = {}, []
        for propstat in row.iter(D + "propstat"):
            status = propstat.findtext(D + "status") or ""
            content = propstat.find(D + "prop")
            assert content is not None
            for prop in content:
                if "200" in status:
                    folder = prop.find(D + "collection") is not None
                    props[prop.tag] = "folder" if folder else (prop.text or "")
                else:
                    missing.append(f"{status.split()[1]} {prop.tag}")
        found.append(Item(href=row.findtext(D + "href"), props=props, missing=missing))
    return found


class Drive:
    """The owner's website session and one client with an app password."""

    def __init__(self, client: TestClient, store: MongoStore, runtime: Any) -> None:
        self.client, self.store, self.runtime = client, store, runtime
        self.ledger: Ledger = runtime.ledger
        self.password = ""

    def new_password(self, name: str = "Laptop", *, read_only: bool = False) -> str:
        created = self.client.post(
            SETTINGS + "/passwords", json={"name": name, "read_only": read_only}
        )
        assert created.status_code == 201, created.text
        return created.json()["password"]

    def enable(self) -> None:
        assert self.client.patch(SETTINGS, json={"enabled": True}).status_code == 200
        self.password = self.new_password()

    def call(self, method: str, path: str = "", **options: Any) -> Response:
        password = options.pop("password", self.password)
        headers = {"Authorization": basic(password)} | options.pop("headers", {})
        address = path if path.startswith("/dav") else "/dav/" + quote(path)
        return self.client.request(method, address, headers=headers, **options)

    def list(self, path: str = "", depth: str = "1", body: str = "") -> list[Item]:
        return items(
            self.call("PROPFIND", path, headers={"Depth": depth}, content=body)
        )

    def names(self, path: str = "") -> list[str]:
        """What a client sees in a folder, as decoded names."""
        _, *found = self.list(path)
        return [unquote(item.href.rstrip("/").rsplit("/", 1)[-1]) for item in found]

    def size(self, path: str) -> int:
        [item] = self.list(path, "0")
        return int(item.props[D + "getcontentlength"])

    def move(self, source: str, target: str, **headers: str) -> Response:
        address = "https://testserver/dav/" + quote(target)
        return self.call("MOVE", source, headers={"Destination": address, **headers})

    def run[T](self, action: Callable[[], Any]) -> Any:
        assert self.client.portal is not None
        return self.client.portal.call(action)

    def hold(self) -> None:
        """Telegram does not answer uploads until ``finish``."""
        self.ledger.hold = True
        self.ledger.release = asyncio.Event()

    def finish(self) -> None:
        async def finish() -> None:
            self.ledger.hold = False
            self.ledger.release.set()
            tasks = [r.task for r in self.runtime.transfers.registry.list() if r.task]
            await asyncio.wait_for(asyncio.gather(*tasks), 20)

        self.run(finish)
        for record in self.runtime.transfers.registry.list():
            assert str(record.status) == "completed", record.as_dict()

    def contents(self) -> list[dict[str, Any]]:
        return self.store.list_page("/", limit=100)["items"]

    def stored(self) -> dict[str, int]:
        """The names and sizes in My Files, without what is only on its way."""
        return {row["name"]: row["size"] for row in self.contents()}

    def trash(self) -> list[tuple[str, int]]:
        return sorted(
            (row["name"], row["size"]) for row in self.store.list_trash().values()
        )


def basic(password: str, user: str = "tgdrive") -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


@pytest.fixture
def options() -> dict[str, Any]:
    return {}


@pytest.fixture
def drive(tmp_path: Path, monkeypatch, options) -> Iterator[Drive]:
    settings = make_settings(tmp_path).model_copy(
        update={"min_free_bytes": 0, **options}
    )
    store = new_store(tmp_path / "drive")
    runtime: Any = FakeRuntime(store)
    register_test_backend(monkeypatch, settings, runtime.mongo)
    runtime.ledger = Ledger()
    runtime.pool = ClientPool([StoredAccount("storage-bot", runtime.ledger)])
    runtime.transfers = manager = TransferManager(
        settings=settings,
        pool=runtime.pool,
        store=store,
        registry=TransferRegistry(
            mongo=runtime.mongo.db.jobs, mongo_backend=runtime.mongo
        ),
        remote=RemoteClient(),
    )
    manager.uploads = ResumableUploads(settings, manager)
    app = create_app(settings, runtime=runtime)
    with TestClient(app, base_url="https://testserver") as client:
        login(client)
        assert client.portal is not None
        client.portal.call(runtime.pool.start)
        try:
            yield Drive(client, store, runtime)
        finally:
            client.portal.call(manager.close)
            client.portal.call(runtime.pool.stop)


@pytest.fixture
def dav(drive: Drive) -> Drive:
    drive.enable()
    return drive


# ------------------------------------------------------------------ access


def test_the_address_does_not_exist_until_the_owner_turns_it_on(drive: Drive) -> None:
    missing = drive.client.get("/there-is-nothing-here")
    for method in ("GET", "PROPFIND", "PUT", "OPTIONS"):
        for path in ("/dav", "/dav/", "/dav/file.txt"):
            answer = drive.client.request(method, path)
            assert (answer.status_code, answer.json()) == (404, missing.json())
            assert "WWW-Authenticate" not in answer.headers
    drive.enable()
    answer = drive.client.request("PROPFIND", "/dav/", headers={"Depth": "0"})
    assert answer.status_code == 401
    assert answer.headers["WWW-Authenticate"].startswith("Basic ")
    assert drive.call("PROPFIND", headers={"Depth": "0"}).status_code == 207

    drive.client.patch(SETTINGS, json={"enabled": False})
    assert drive.call("PROPFIND", headers={"Depth": "0"}).status_code == 404


def test_only_app_passwords_open_the_drive(dav: Drive) -> None:
    owner = "correct horse battery staple"
    # The client sends the session cookie of the website with every request here.
    assert dav.client.request("PROPFIND", "/dav/").status_code == 401
    refused = dav.call("PROPFIND", password=owner)
    assert refused.status_code == 401
    assert "website password" in refused.text
    dav.client.cookies.clear()
    authorization = {"Authorization": basic(dav.password)}
    assert dav.client.get("/api/v1/nodes", headers=authorization).status_code == 401
    assert dav.call("PROPFIND", headers={"Depth": "0"}).status_code == 207


@pytest.mark.parametrize(
    "header",
    ["Basic", "Basic %%%", "Bearer token", "Basic " + "a" * 5000, "Basic YWJj"],
)
def test_malformed_sign_ins_are_refused(dav: Drive, header: str) -> None:
    answer = dav.client.get("/dav/", headers={"Authorization": header})
    assert answer.status_code == 401


def test_app_passwords_are_shown_once_and_stop_working_at_once(dav: Drive) -> None:
    second = dav.new_password("  Büro PC  ", read_only=True)
    saved = repr(dav.runtime.mongo.db.webdav.rows)
    assert second not in saved and dav.password not in saved
    assert hashlib.sha256(second.encode()).hexdigest() in saved
    assert dav.call("PROPFIND", password=second).status_code == 403  # No depth.

    shown = dav.client.get(SETTINGS)
    assert second not in shown.text and "digest" not in shown.text
    first, other = shown.json()["passwords"]
    assert (first["name"], first["read_only"]) == ("Laptop", False)
    assert (other["name"], other["read_only"]) == ("Büro PC", True)
    assert first["last_used_at"] is None and other["last_used_at"] > 0

    revoked = dav.client.delete(f"{SETTINGS}/passwords/{other['id']}")
    assert [row["id"] for row in revoked.json()["passwords"]] == [first["id"]]
    assert dav.call("PROPFIND", password=second).status_code == 401
    assert dav.list("", "0")
    again = dav.client.delete(f"{SETTINGS}/passwords/{other['id']}")
    assert again.status_code == 404

    events = dav.client.get("/api/v1/logs").json()["events"]
    codes = [event["code"] for event in events]
    assert codes.count("WEBDAV_ACCESS_CREATE") == 2
    assert "WEBDAV_ACCESS_REVOKE" in codes and "WEBDAV_SETTINGS" in codes
    assert second not in repr(events) and "Büro" not in repr(events)


def test_app_passwords_have_a_limit_and_need_a_name(dav: Drive) -> None:
    for name in ("", "   ", "a\nb", "x" * 65):
        bad = dav.client.post(SETTINGS + "/passwords", json={"name": name})
        assert bad.status_code == 422
    for index in range(19):
        dav.new_password(f"Computer {index}")
    full = dav.client.post(SETTINGS + "/passwords", json={"name": "One more"})
    assert full.status_code == 409
    assert full.json()["code"] == "WEBDAV_PASSWORD_LIMIT"


def test_failed_sign_ins_are_limited_but_a_working_mount_continues(dav: Drive) -> None:
    unused = dav.new_password("Unused")
    assert dav.list("", "0")  # This connection works before the failures.
    for _ in range(5):
        assert dav.call("PROPFIND", password="wrong").status_code == 401
    blocked = dav.call("PROPFIND", password="wrong")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0
    # A right guess must look like a wrong one now.
    assert dav.call("PROPFIND", password=unused).status_code == 429
    assert dav.list("", "0")
    login(dav.client)  # The owner can still sign in to the website.


def test_backups_never_contain_app_passwords() -> None:
    # A revoked password would come back with an old backup.
    assert "webdav" not in COLLECTIONS


def test_plain_http_is_refused_like_a_website_sign_in(dav: Drive) -> None:
    headers = {"Authorization": basic(dav.password), "Depth": "0"}
    insecure = "http://testserver/dav/"
    answer = dav.client.request("PROPFIND", insecure, headers=headers)
    assert answer.status_code == 403 and "https://" in answer.text


@pytest.mark.parametrize("options", [{"cookie_secure": False}])
def test_plain_http_works_where_the_website_allows_it(dav: Drive) -> None:
    headers = {"Authorization": basic(dav.password), "Depth": "0"}
    answer = dav.client.request("PROPFIND", "http://testserver/dav/", headers=headers)
    assert answer.status_code == 207


@pytest.mark.parametrize("options", [{"demo_mode": True}])
def test_a_demo_never_offers_webdav(drive: Drive) -> None:
    assert drive.client.get(SETTINGS).json() == {
        "available": False,
        "enabled": False,
        "passwords": [],
    }
    drive.runtime.mongo.db.webdav.insert_one(
        {"_id": "settings", "kind": "settings", "enabled": True}
    )
    assert drive.client.patch(SETTINGS, json={"enabled": True}).status_code == 403
    assert drive.client.request("PROPFIND", "/dav/").status_code == 404


def test_other_websites_cannot_use_a_remembered_password(dav: Drive) -> None:
    dav.store.create_folder("/", "Photos")
    for headers in (
        {"Origin": "https://evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        answer = dav.call("DELETE", "Photos", headers=headers)
        assert answer.status_code == 403
    assert dav.names() == ["Photos"]
    same = {"Origin": "https://testserver"}
    assert dav.call("DELETE", "Photos", headers=same).status_code == 204


def test_read_only_passwords_cannot_change_anything(dav: Drive) -> None:
    password = dav.new_password("Reader", read_only=True)
    dav.store.create_folder("/", "Photos")
    options = dav.call("OPTIONS", password=password)
    assert options.headers["DAV"] == "1"
    assert "PUT" not in options.headers["Allow"]
    for method in ("PUT", "DELETE", "MKCOL", "MOVE", "LOCK", "PROPPATCH", "UNLOCK"):
        target = {"Destination": "/dav/Other"}
        answer = dav.call(
            method, "Photos", password=password, headers=target, content=b"x"
        )
        assert answer.status_code == 403, method
    assert dav.names() == ["Photos"]


def test_methods_that_clients_ask_for(dav: Drive) -> None:
    options = dav.call("OPTIONS")
    assert options.status_code == 200 and options.headers["DAV"] == "1, 2"
    assert {"PROPFIND", "PUT", "MOVE"} <= set(options.headers["Allow"].split(", "))
    assert "COPY" not in options.headers["Allow"]
    assert dav.call("COPY", "a").status_code == 501
    assert dav.call("POST", "a").status_code == 405


def test_changes_pause_during_a_recovery(dav: Drive) -> None:
    dav.runtime.archive_restore_restart_required = True
    # Not 409, which clients read as a missing folder.
    assert dav.call("MKCOL", "New").status_code == 503


# ----------------------------------------------------------------- listing


def test_listing_shows_correct_properties_and_awkward_names(dav: Drive) -> None:
    names = [
        "100% & <b>.txt",
        "a+b #1?.txt",
        "naïve é.pdf",
        "照片 🎉.jpg",
        "quote'\".md",
        "odd\uffff.bin",
    ]
    for index, name in enumerate(names, 1):
        dav.store.add_file("/", name, index, index)
    folder = dav.store.create_folder("/", "Ordner & Söhne")
    dav.store.add_file("/" + folder["id"], "inner.bin", 50, 7)

    root, *rows = dav.list()
    assert root.href == "/dav/" and root.props[D + "resourcetype"] == "folder"
    assert sorted(dav.names()) == sorted([*names, "Ordner & Söhne"])
    assert rows[0].href.endswith("/")  # Folders first, with a slash.
    found = {row.props[D + "displayname"]: row.props for row in rows}
    book = found["naïve é.pdf"]
    assert book[D + "getcontentlength"] == "3"
    assert book[D + "getcontenttype"] == "application/pdf"
    assert book[D + "resourcetype"] == ""
    assert book[D + "getlastmodified"].endswith(" GMT")
    assert book[D + "getetag"].startswith('"')
    assert D + "getcontentlength" not in found["Ordner & Söhne"]
    for row in rows:
        [alone] = items(dav.call("PROPFIND", row.href, headers={"Depth": "0"}))
        assert (alone.href, alone.props) == (row.href, row.props)
    assert dav.names("Ordner & Söhne") == ["inner.bin"]
    assert dav.call("PROPFIND", "missing", headers={"Depth": "0"}).status_code == 404


def test_listing_repeats_the_address_that_the_client_used(dav: Drive) -> None:
    folder = dav.store.create_folder("/", "Caf\u00e9")
    dav.store.add_file("/" + folder["id"], "menu.txt", 5, 5)
    # macOS sends the letter and its accent as two characters.
    rows = dav.list("Cafe\u0301")
    assert [unquote(row.href) for row in rows] == [
        "/dav/Cafe\u0301/",
        "/dav/Cafe\u0301/menu.txt",
    ]


def test_requested_properties_and_their_names(dav: Drive) -> None:
    dav.store.add_file("/", "a.txt", 1, 1)
    body = (
        '<?xml version="1.0"?><propfind xmlns="DAV:" xmlns:o="http://owncloud.org/ns">'
        "<prop><getcontentlength/><quota/><o:checksums/></prop></propfind>"
    )
    [item] = dav.list("a.txt", "0", body)
    assert item.props == {D + "getcontentlength": "1"}
    assert item.missing == ["404 {DAV:}quota", "404 {http://owncloud.org/ns}checksums"]
    [item] = dav.list("a.txt", "0", '<propfind xmlns="DAV:"><propname/></propfind>')
    assert item.props[D + "getetag"] == ""


@pytest.mark.parametrize("depth", ["infinity", None, "2"])
def test_a_whole_drive_is_never_listed_at_once(dav: Drive, depth: str | None) -> None:
    headers = {} if depth is None else {"Depth": depth}
    answer = dav.call("PROPFIND", headers=headers)
    assert answer.status_code == 403
    assert "propfind-finite-depth" in answer.text


BOMB = """<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa">
<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;">]><propfind xmlns="DAV:"><prop>&b;</prop>
</propfind>"""
EXTERNAL = """<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a SYSTEM
"file:///etc/passwd">]><propfind xmlns="DAV:"><prop>&a;</prop></propfind>"""


@pytest.mark.parametrize(
    ("body", "status"),
    [
        (BOMB, 400),
        (EXTERNAL, 400),
        ("<propfind", 400),
        ("hello", 400),
        ('<other xmlns="DAV:"/>', 400),
        ("<a>" * 100 + "</a>" * 100, 400),
        ("<a>" + " " * 70_000 + "</a>", 413),
        ('<?xml version="1.0" encoding="nonsense"?><a/>', 400),
    ],
)
def test_hostile_xml_is_refused(dav: Drive, body: str, status: int) -> None:
    for method in ("PROPFIND", "PROPPATCH", "LOCK"):
        if method == "LOCK" and body.endswith("/>"):
            continue  # Valid XML, and a lock does not use what it says.
        answer = dav.call(method, headers={"Depth": "0"}, content=body)
        assert answer.status_code == status, method
        assert "root:" not in answer.text


def test_large_folders_arrive_page_by_page(dav: Drive, monkeypatch) -> None:
    monkeypatch.setattr(view_module, "PAGE_ITEMS", 3)
    for index in range(8):
        dav.store.add_file("/", f"{index}.txt", index + 1, 1)
    dav.store.create_folder("/", "folder")
    pages = []
    list_page = dav.store.list_page
    monkeypatch.setattr(
        dav.store,
        "list_page",
        lambda *a, **k: pages.append(k["limit"]) or list_page(*a, **k),
    )
    assert dav.names() == ["folder", *(f"{index}.txt" for index in range(8))]
    assert pages == [3, 3, 3]


def test_a_repeated_name_from_an_old_drive_shows_one_item(dav: Drive) -> None:
    first = dav.store.add_file("/", "same.txt", 1, 1)
    second = dav.store.add_file("/", "other.txt", 2, 2)
    fields = {"name": "same.txt", "name_key": "same.txt"}
    dav.runtime.mongo.db.nodes.update_one({"_id": second["id"]}, {"$set": fields})
    kept = min(first["id"], second["id"])
    [_, row] = dav.list()
    assert row.props[D + "getetag"] == f'"{kept}"'
    [alone] = dav.list("same.txt", "0")
    assert alone.props == row.props


# --------------------------------------------------------- upload, download


def test_an_upload_is_complete_for_the_client_before_telegram_has_it(
    dav: Drive,
) -> None:
    content = bytes(range(256)) * 8
    dav.hold()
    created = dav.call("PUT", "report.bin", content=content)
    assert created.status_code == 201
    tag = created.headers["ETag"]
    assert dav.stored() == {}
    for finished in (False, True):
        if finished:
            dav.finish()
            assert dav.stored() == {"report.bin": 2048}
        assert dav.names() == ["report.bin"]
        [item] = dav.list("report.bin", "0")
        assert item.props[D + "getcontentlength"] == "2048"
        assert item.props[D + "getetag"] == tag
        whole = dav.call("GET", "report.bin")
        assert (whole.status_code, whole.content) == (200, content)
        assert whole.headers["ETag"] == tag
        part = dav.call("GET", "report.bin", headers={"Range": "bytes=100-299"})
        assert (part.status_code, part.content) == (206, content[100:300])
        assert part.headers["Content-Range"] == "bytes 100-299/2048"
        end = dav.call("GET", "report.bin", headers={"Range": "bytes=-10"})
        assert end.content == content[-10:]
        beyond = dav.call("GET", "report.bin", headers={"Range": "bytes=9999-"})
        assert beyond.status_code == 416
        head = dav.call("HEAD", "report.bin")
        assert head.headers["Content-Length"] == "2048" and head.content == b""
        assert (
            dav.call("GET", "report.bin", headers={"If-None-Match": tag}).status_code
            == 304
        )
        for condition, status in ((tag, 206), ('"other"', 200)):
            headers = {"Range": "bytes=0-9", "If-Range": condition}
            answer = dav.call("GET", "report.bin", headers=headers)
            assert answer.status_code == status


def test_stored_pages_cannot_run_in_a_browser(dav: Drive) -> None:
    dav.hold()
    dav.call("PUT", "page.html", content=b"<script>alert(1)</script>")
    for finished in (False, True):
        if finished:
            dav.finish()
        headers = dav.call("GET", "page.html").headers
        assert "sandbox" in headers["Content-Security-Policy"]
        assert headers["Content-Disposition"].startswith("attachment")
        assert headers["X-Content-Type-Options"] == "nosniff"


def test_uploads_use_the_checked_chunks_and_exact_names(dav: Drive) -> None:
    content = b"0123456789abcdef" * (CHUNK_SIZE // 16) + b"the rest"
    assert dav.call("PUT", ".hidden config. ü", content=content).status_code == 201
    dav.finish()
    assert dav.stored() == {".hidden config. ü": len(content)}
    assert dav.call("GET", ".hidden config. ü").content == content


def test_overwriting_keeps_the_old_file_until_the_new_one_is_stored(
    dav: Drive,
) -> None:
    dav.call("PUT", "notes.txt", content=b"old")
    dav.finish()
    dav.hold()
    replaced = dav.call("PUT", "notes.txt", content=b"newer")
    assert replaced.status_code == 204
    # The client sees its new file, and the drive still has the old one.
    assert dav.names() == ["notes.txt"]
    assert dav.call("GET", "notes.txt").content == b"newer"
    assert (dav.stored(), dav.trash()) == ({"notes.txt": 3}, [])
    dav.finish()
    assert (dav.stored(), dav.trash()) == ({"notes.txt": 5}, [("notes.txt", 3)])
    assert dav.names() == ["notes.txt"] and dav.size("notes.txt") == 5
    statistics = dav.store.statistics()
    assert (statistics["files"], statistics["trashed_files"]) == (1, 1)
    assert (statistics["total_bytes"], statistics["trashed_bytes"]) == (5, 3)


def test_saving_again_before_the_first_upload_ends_leaves_one_file(
    dav: Drive,
) -> None:
    dav.call("PUT", "a.txt", content=b"1")
    dav.finish()
    dav.hold()
    for content in (b"22", b"333", b"4444"):
        assert dav.call("PUT", "a.txt", content=content).status_code == 204
        assert dav.size("a.txt") == len(content)
    assert dav.names() == ["a.txt"]
    dav.finish()
    assert dav.names() == ["a.txt"]
    assert dav.stored() == {"a.txt": 4}
    assert dav.trash() == [("a.txt", 1), ("a.txt", 2), ("a.txt", 3)]


def test_a_failed_upload_brings_the_old_file_back(dav: Drive) -> None:
    dav.call("PUT", "a.txt", content=b"old")
    dav.finish()
    dav.hold()
    dav.call("PUT", "a.txt", content=b"newer")
    [record] = [r for r in dav.runtime.transfers.registry.list() if not r.terminal]
    record.status = type(record.status).ERROR
    assert dav.size("a.txt") == 3 and dav.names() == ["a.txt"]
    assert dav.trash() == []
    record.status = type(record.status).RUNNING
    dav.finish()


def staged(dav: Drive) -> list[str]:
    manager = dav.runtime.transfers
    assert manager.uploads.reservations() == []
    return [path.name for path in manager.uploads.root.iterdir()]


def test_an_interrupted_upload_leaves_nothing(dav: Drive) -> None:
    dav.call("PUT", "a.txt", content=b"old")
    dav.finish()
    authorization = basic(dav.password).encode()

    async def interrupted() -> None:
        messages = [
            {"type": "http.request", "body": b"x" * 10, "more_body": True},
            {"type": "http.disconnect"},
        ]

        async def receive() -> Any:
            return messages.pop(0)

        async def send(_message: Any) -> None:
            raise AssertionError("Nobody is there to answer")

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "PUT",
            "scheme": "https",
            "path": "/dav/a.txt",
            "raw_path": b"/dav/a.txt",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"testserver"),
                (b"authorization", authorization),
                (b"content-length", b"100"),
            ],
            "client": ("testclient", 1),
            "server": ("testserver", 443),
        }
        await dav.client.app(scope, receive, send)  # type: ignore[operator]

    dav.run(interrupted)
    assert staged(dav) == []
    assert (dav.stored(), dav.trash()) == ({"a.txt": 3}, [])
    assert dav.size("a.txt") == 3


def test_the_size_must_be_known_and_true(dav: Drive) -> None:
    def chunked(*parts: bytes) -> Iterator[bytes]:
        yield from parts

    answer = dav.call("PUT", "a.bin", content=chunked(b"abc"))
    assert answer.status_code == 411 and "Content-Length" in answer.text
    # Finder on macOS names the size in this header.
    size = {"X-Expected-Entity-Length": "6"}
    assert (
        dav.call("PUT", "a.bin", headers=size, content=chunked(b"abc", b"def"))
    ).status_code == 201
    for parts in ((b"abc",), (b"abcd", b"efgh"), (b"abcdef", b"g")):
        answer = dav.call("PUT", "b.bin", headers=size, content=chunked(*parts))
        assert answer.status_code == 400
    wrong = {"X-Expected-Entity-Length": "-6"}
    answer = dav.call("PUT", "b.bin", headers=wrong, content=chunked(b"a"))
    assert answer.status_code == 400
    dav.finish()
    assert dav.stored() == {"a.bin": 6} and staged(dav) == []


@pytest.mark.parametrize("options", [{"max_file_size": 10}])
def test_a_file_above_the_limit_is_refused_before_it_is_sent(dav: Drive) -> None:
    answer = dav.call("PUT", "a.bin", content=b"x" * 11)
    assert answer.status_code == 413
    assert staged(dav) == [] and dav.names() == []


def test_a_revoked_password_ends_an_upload_and_a_download(
    dav: Drive, monkeypatch
) -> None:
    dav.hold()
    dav.call("PUT", "large.bin", content=b"x" * (3 * 1024 * 1024))
    access = dav.client.app.state.webdav  # type: ignore[attr-defined]
    checks = 0

    def allows(*_args: Any, **_kwargs: Any) -> bool:
        nonlocal checks
        checks += 1
        return checks < 3

    with monkeypatch.context() as patch:
        patch.setattr(access, "allows", allows)
        with pytest.raises(PermissionError):
            dav.call("GET", "large.bin")
        refused = dav.call("PUT", "second.bin", content=b"x")
    # Clients ask for another password then, instead of trying again for ever.
    assert refused.status_code == 401 and "WWW-Authenticate" in refused.headers
    assert dav.names() == ["large.bin"]
    dav.finish()


def test_conditions_protect_a_file_that_changed(dav: Drive) -> None:
    only_new = {"If-None-Match": "*"}
    tag = dav.call("PUT", "a.txt", headers=only_new, content=b"1").headers["ETag"]
    assert dav.call("PUT", "a.txt", headers=only_new, content=b"2").status_code == 412
    stale = {"If-Match": '"other"'}
    assert dav.call("PUT", "a.txt", headers=stale, content=b"2").status_code == 412
    current = {"If-Match": tag}
    assert dav.call("PUT", "a.txt", headers=current, content=b"2").status_code == 204
    dav.finish()


# ------------------------------------------------------------------- names


def test_names_that_the_drive_cannot_keep_are_refused(dav: Drive) -> None:
    for path in ("a%5Cb.txt", "%20space", "a%09b", "a%2Fb", "%FF", "x" * 256):
        answer = dav.call("PUT", "/dav/" + path, content=b"x")
        assert answer.status_code == 400, path
        assert dav.call("MKCOL", "/dav/" + path).status_code == 400
    assert dav.call("PUT", "missing/a.txt", content=b"x").status_code == 409
    assert dav.names() == []


def test_names_that_differ_in_capital_letters_never_replace_each_other(
    dav: Drive,
) -> None:
    dav.call("PUT", "Report.txt", content=b"1")
    for _ in ("on its way", "stored"):
        assert dav.call("GET", "report.txt").status_code == 404
        assert dav.call("DELETE", "report.txt").status_code == 404
        refused = dav.call("PUT", "report.txt", content=b"22")
        assert refused.status_code == 409 and "Report.txt" in refused.text
        assert dav.call("MKCOL", "report.txt").status_code == 409
        dav.finish()
    assert dav.move("Report.txt", "report.txt").status_code == 201
    assert dav.names() == ["report.txt"] and dav.trash() == []


# ----------------------------------------------------------------- folders


def test_creating_folders(dav: Drive) -> None:
    assert dav.call("MKCOL", "Photos/").status_code == 201
    assert dav.call("MKCOL", "Photos/2026").status_code == 201
    assert dav.call("MKCOL", "Photos").status_code == 405
    assert dav.call("MKCOL", "").status_code == 405
    assert dav.call("MKCOL", "missing/inner").status_code == 409
    assert dav.call("MKCOL", "New", content=b"<a/>").status_code == 415
    assert dav.names("Photos") == ["2026"]
    assert dav.call("PUT", "Photos", content=b"x").status_code == 405
    assert dav.call("GET", "Photos").status_code == 200


def test_deleting_moves_to_trash(dav: Drive) -> None:
    dav.call("MKCOL", "Photos")
    dav.call("PUT", "Photos/a.jpg", content=b"abc")
    dav.finish()
    assert dav.call("DELETE", "Photos").status_code == 204
    assert dav.names() == []
    assert dav.call("DELETE", "Photos").status_code == 404
    assert dav.call("DELETE", "").status_code == 403
    assert dav.trash() == [("Photos", 0)]
    [folder] = dav.store.list_trash().values()
    dav.store.set_trashed("/" + folder["id"], False)
    assert dav.call("GET", "Photos/a.jpg").content == b"abc"


def test_a_file_deleted_during_its_upload_ends_in_trash(dav: Drive) -> None:
    dav.call("PUT", "a.txt", content=b"old")
    dav.finish()
    dav.hold()
    dav.call("PUT", "a.txt", content=b"newer")
    assert dav.call("DELETE", "a.txt").status_code == 204
    # Neither the new file nor the one that it would have replaced comes back.
    assert dav.names() == [] and dav.call("GET", "a.txt").status_code == 404
    dav.finish()
    assert dav.stored() == {}
    assert dav.trash() == [("a.txt", 3), ("a.txt", 5)]
    statistics = dav.store.statistics()
    assert (statistics["files"], statistics["trashed_files"]) == (0, 2)


def test_a_folder_waits_for_uploads_before_it_moves_to_trash(
    dav: Drive, monkeypatch
) -> None:
    monkeypatch.setattr(writing, "FOLDER_WAIT_SECONDS", 0.0)
    dav.call("MKCOL", "Outer")
    dav.call("MKCOL", "Outer/Inner")
    dav.hold()
    dav.call("PUT", "Outer/Inner/a.txt", content=b"abc")
    busy = dav.call("DELETE", "Outer")
    assert busy.status_code == 503 and busy.headers["Retry-After"]
    dav.finish()
    assert dav.call("DELETE", "Outer").status_code == 204
    assert dav.trash() == [("Outer", 0)]


# -------------------------------------------------------------------- move


def test_moving_and_renaming_stored_items(dav: Drive) -> None:
    for folder in ("A", "B"):
        dav.call("MKCOL", folder)
    dav.call("PUT", "A/one.tmp", content=b"1")
    dav.call("PUT", "B/two.txt", content=b"22")
    dav.finish()
    assert dav.move("A/one.tmp", "B/two.txt", Overwrite="F").status_code == 412
    assert dav.move("A/one.tmp", "missing/x").status_code == 409
    assert dav.move("A/missing", "B/x").status_code == 404
    assert dav.move("A", "A/B").status_code == 403
    dav.call("MKCOL", "A/Inner")
    assert dav.move("A", "A/Inner").status_code == 403
    assert dav.move("A/Inner", "A").status_code == 403
    assert dav.names("A") == ["Inner", "one.tmp"] and dav.trash() == []
    dav.call("DELETE", "A/Inner")
    assert dav.call("MOVE", "A").status_code == 400
    # Programs save a temporary file and give it the real name afterwards.
    assert dav.move("A/one.tmp", "B/two.txt").status_code == 204
    assert (dav.names("A"), dav.names("B")) == ([], ["two.txt"])
    assert dav.call("GET", "B/two.txt").content == b"1"
    assert dav.trash() == [("Inner", 0), ("two.txt", 2)]
    assert dav.move("B", "A/Moved").status_code == 201
    assert dav.names("A/Moved") == ["two.txt"]


@pytest.mark.parametrize("target_on_its_way", [False, True])
def test_moving_a_file_that_is_on_its_way(dav: Drive, target_on_its_way: bool) -> None:
    dav.call("MKCOL", "Docs")
    dav.call("PUT", "Docs/real.txt", content=b"old")
    dav.finish()
    dav.hold()
    if target_on_its_way:
        dav.call("PUT", "Docs/real.txt", content=b"older")
    dav.call("PUT", "save.tmp", content=b"the new text")
    assert dav.move("save.tmp", "Docs/real.txt").status_code == 204
    assert (dav.names(), dav.names("Docs")) == (["Docs"], ["real.txt"])
    assert dav.call("GET", "Docs/real.txt").content == b"the new text"
    dav.finish()
    assert (dav.names(), dav.names("Docs")) == (["Docs"], ["real.txt"])
    assert dav.call("GET", "Docs/real.txt").content == b"the new text"
    older = [("real.txt", 5)] if target_on_its_way else []
    assert dav.trash() == [("real.txt", 3), *older]


def test_a_stored_file_can_replace_one_that_is_on_its_way(dav: Drive) -> None:
    dav.call("PUT", "a.txt", content=b"1")
    dav.call("PUT", "b.txt", content=b"22")
    dav.finish()
    dav.hold()
    dav.call("PUT", "b.txt", content=b"333")
    assert dav.move("a.txt", "b.txt").status_code == 204
    assert dav.size("b.txt") == 1
    dav.finish()
    assert dav.stored() == {"b.txt": 1} and dav.names() == ["b.txt"]
    assert dav.trash() == [("b.txt", 2), ("b.txt", 3)]


# ------------------------------------------------------------- empty files


def test_empty_files_exist_for_clients_and_survive_a_restart(dav: Drive) -> None:
    dav.call("MKCOL", "src")
    assert dav.call("PUT", "src/__init__.py", content=b"").status_code == 201
    assert dav.call("PUT", "src/__init__.py", content=b"").status_code == 204
    assert dav.names("src") == ["__init__.py"] and dav.size("src/__init__.py") == 0
    empty = dav.call("GET", "src/__init__.py")
    assert (empty.status_code, empty.content) == (200, b"")
    assert dav.stored() == {"src": 0}  # Not a file for the website.
    folder = dav.contents()[0]["id"]
    dav.runtime.mongo.db.webdav.insert_one(
        {
            "_id": "empty-lost",
            "kind": "empty",
            "parent_id": "deleted-folder",
            "name": "x",
            "created_at": "2026-01-01T00:00:00Z",
        }
    )

    async def after_restart() -> list[str]:
        files = EmptyFiles(lambda: dav.runtime.mongo)
        await files.load()
        assert files.inside("deleted-folder") == []
        return [file.name for file in files.inside(folder)]

    assert dav.run(after_restart) == ["__init__.py"]
    assert dav.move("src/__init__.py", "src/main.py").status_code == 201
    assert dav.names("src") == ["main.py"]
    # Programs create a file first and fill it afterwards.
    assert dav.call("PUT", "src/main.py", content=b"code").status_code == 204
    assert dav.size("src/main.py") == 4
    dav.finish()
    assert dav.names("src") == ["main.py"]
    assert dav.call("PUT", "src/main.py", content=b"").status_code == 204
    assert dav.size("src/main.py") == 0 and dav.trash() == [("main.py", 4)]
    assert dav.call("DELETE", "src/main.py").status_code == 204
    assert dav.names("src") == []


def test_an_empty_file_hidden_by_one_from_the_website_never_reappears(
    dav: Drive,
) -> None:
    for name in ("deleted.txt", "moved.txt"):
        assert dav.call("PUT", name, content=b"").status_code == 201
    for message, name in enumerate(("deleted.txt", "moved.txt"), 900):
        dav.store.add_file("/", name, message, 5)
    assert dav.size("deleted.txt") == dav.size("moved.txt") == 5
    assert dav.call("DELETE", "deleted.txt").status_code == 204
    assert dav.move("moved.txt", "new.txt").status_code == 201
    assert dav.names() == ["new.txt"]
    # The same for one that another empty file replaces.
    for name in ("target.txt", "source.txt"):
        dav.call("PUT", name, content=b"")
    dav.store.add_file("/", "target.txt", 903, 5)
    assert dav.move("source.txt", "target.txt").status_code == 204
    assert dav.runtime.mongo.db.webdav.count_documents({"kind": "empty"}) == 1
    assert dav.names() == ["new.txt", "target.txt"] and dav.size("target.txt") == 0


# ---------------------------------------------------- file manager specials


def test_locks_let_windows_and_macos_write(dav: Drive) -> None:
    body = (
        '<lockinfo xmlns="DAV:"><lockscope><exclusive/></lockscope>'
        "<locktype><write/></locktype><owner>me</owner></lockinfo>"
    )
    created = dav.call("LOCK", "new.docx", content=body)
    assert created.status_code == 201
    token = created.headers["Lock-Token"]
    assert token.strip("<>") in created.text
    assert dav.names() == ["new.docx"]
    renewed = dav.call("LOCK", "new.docx", headers={"If": f"({token})"})
    assert renewed.status_code == 200 and token.strip("<>") in renewed.text
    assert dav.call("LOCK", "new.docx").status_code == 400
    assert dav.call("LOCK", "new.docx", content=body).status_code == 200
    held = {"If": f"({token})"}
    assert dav.call("PUT", "new.docx", headers=held, content=b"x").status_code == 204
    assert dav.call("UNLOCK", "new.docx").status_code == 204
    dav.finish()


def test_windows_can_set_its_file_times(dav: Drive) -> None:
    dav.call("PUT", "a.txt", content=b"x")

    def patch(inner: str) -> Item:
        body = (
            '<D:propertyupdate xmlns:D="DAV:" xmlns:Z="urn:schemas-microsoft-com:">'
            f"<D:set><D:prop>{inner}</D:prop></D:set></D:propertyupdate>"
        )
        [item] = items(dav.call("PROPPATCH", "a.txt", content=body))
        return item

    windows = "{urn:schemas-microsoft-com:}Win32CreationTime"
    time = "<Z:Win32CreationTime>now</Z:Win32CreationTime>"
    assert patch(time).props == {windows: ""}
    mixed = patch(time + "<D:getlastmodified>now</D:getlastmodified>")
    assert mixed.props == {}
    assert mixed.missing == [f"403 {D}getlastmodified", f"424 {windows}"]
    assert dav.call("PROPPATCH", "none", content="<a/>").status_code == 400
    dav.finish()


# ----------------------------------------------------------------- restart


def test_uploads_stay_visible_after_a_restart(dav: Drive) -> None:
    dav.hold()
    dav.call("PUT", "a.txt", content=b"abc")
    dav.call("PUT", "b.txt", content=b"abc")
    dav.call("DELETE", "b.txt")

    def reopened() -> list[str]:
        backend = dav.runtime.mongo
        registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
        pending = PendingFiles(registry)
        assert pending.folders() == {"root"}
        return [record.context["name"] for record in pending.inside("root")]

    assert reopened() == ["a.txt"]
    dav.finish()


def test_a_crash_during_an_upload_leaves_no_receipt_to_resume(dav: Drive) -> None:
    manager = dav.runtime.transfers

    async def crash() -> None:
        item = await manager.uploads.create_async("a.bin", "/", 10, webdav=True)
        await manager.uploads.append(item["id"], 0, b"x" * 10)
        manager.uploads = await asyncio.to_thread(
            ResumableUploads, manager.settings, manager
        )
        await manager.uploads.settle_interrupted()

    dav.run(crash)
    assert staged(dav) == []
    assert manager.registry.list() == []  # No failed row for the owner to handle.

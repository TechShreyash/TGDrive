"""Locks: two WebDAV programs never save over each other's open file."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable, Iterator
from typing import Any
from xml.etree import ElementTree

import pytest
from httpx2 import Response

from tests.web.test_webdav import D, Drive, items, staged
from tests.web.test_webdav import dav as dav
from tests.web.test_webdav import drive as drive
from tests.web.test_webdav import options as options
from tgdrive.transfers.uploads import CHUNK_SIZE
from tgdrive.webdav import locks, writing
from tgdrive.webdav.call import Refused
from tgdrive.webdav.locks import (
    MAX_LOCK_SECONDS,
    LockTable,
    Target,
    read_if,
    wanted_seconds,
)
from tgdrive.webdav.xml import LockRequest

EXCLUSIVE, SHARED = LockRequest(exclusive=True), LockRequest(exclusive=False)
UNKNOWN = "opaquelocktoken:00000000-0000-0000-0000-000000000000"


def body(scope: str = "exclusive", owner: str = "<D:href>me</D:href>") -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?><D:lockinfo xmlns:D="DAV:">'
        f"<D:lockscope><D:{scope}/></D:lockscope><D:locktype><D:write/></D:locktype>"
        f"<D:owner>{owner}</D:owner></D:lockinfo>"
    )


def lock(dav: Drive, path: str, scope: str = "exclusive", **options: Any) -> str:
    """Lock and return the token."""
    headers = {"Depth": "0"} | options.pop("headers", {})
    answer = dav.call("LOCK", path, content=body(scope), headers=headers, **options)
    assert answer.status_code in {200, 201}, answer.text
    token = answer.headers["Lock-Token"]
    assert token.startswith("<opaquelocktoken:") and token.endswith(">")
    assert token[1:-1] in answer.text
    return token[1:-1]


def with_token(token: str, **headers: str) -> dict[str, str]:
    return {"If": f"(<{token}>)", **headers}


def put(dav: Drive, path: str, content: bytes = b"x", **options: Any) -> int:
    return dav.call("PUT", path, content=content, **options).status_code


def unlock(dav: Drive, path: str, token: str, **options: Any) -> int:
    headers = {"Lock-Token": f"<{token}>"}
    return dav.call("UNLOCK", path, headers=headers, **options).status_code


def reason(answer: Response) -> tuple[int, str, str]:
    """The status, the failed precondition of RFC 4918, and the locked address."""
    error = ElementTree.fromstring(answer.content)  # noqa: S314
    [condition] = [item for item in error if item.tag.startswith(D)]
    tag = condition.tag.removeprefix(D)
    return answer.status_code, tag, condition.findtext(D + "href") or ""


def table(dav: Drive) -> LockTable:
    for route in dav.client.app.routes:  # type: ignore[attr-defined]
        found = getattr(getattr(route, "app", None), "locks", None)
        if found is not None:
            return found
    raise AssertionError("WebDAV is not there")


def end_all(dav: Drive, seconds: float = 3600) -> None:
    """The clients of all locks have crashed or slept for this long."""
    for held in table(dav)._tokens.values():
        held.expires = time.monotonic() - seconds


@pytest.fixture
def two(dav: Drive) -> Iterator[tuple[Drive, str]]:
    """A drive with ``Docs/a.docx``, and the app password of a second device."""
    assert dav.call("MKCOL", "Docs").status_code == 201
    assert put(dav, "Docs/a.docx", b"first") == 201
    dav.finish()
    yield dav, dav.new_password("Second")
    dav.finish()


# -------------------------------------------------------------- one file, two clients


def test_a_locked_file_belongs_to_the_client_that_locked_it(
    two: tuple[Drive, str],
) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")
    # The token is what counts: a second program can have the same app password.
    for client in ({}, {"password": other}):
        refused = dav.call("PUT", "Docs/a.docx", content=b"other", **client)
        assert reason(refused) == (423, "lock-token-submitted", "/dav/Docs/a.docx")
        for method in ("DELETE", "PROPPATCH", "MOVE", "LOCK"):
            headers = {"Destination": "/dav/b.docx"}
            content = {
                "PROPPATCH": '<propertyupdate xmlns="DAV:"/>',
                "LOCK": body(),
            }.get(method)
            answer = dav.call(
                method, "Docs/a.docx", headers=headers, content=content, **client
            )
            assert answer.status_code == 423, method
    assert dav.call("GET", "Docs/a.docx", password=other).content == b"first"
    # Somebody else's token is worth nothing.
    stolen = with_token(token)
    assert put(dav, "Docs/a.docx", headers=stolen, password=other) == 412
    assert unlock(dav, "Docs/a.docx", token, password=other) == 403

    assert put(dav, "Docs/a.docx", b"mine", headers=with_token(token)) == 204
    assert unlock(dav, "Docs/a.docx", token) == 204
    assert put(dav, "Docs/a.docx", b"other", password=other) == 204
    dav.finish()
    assert dav.trash() == [("a.docx", 4), ("a.docx", 5)]


def test_other_spellings_of_an_address_have_the_same_lock(
    two: tuple[Drive, str],
) -> None:
    dav, _ = two
    lock(dav, "Docs/a.docx")
    assert put(dav, "/dav/Docs/%61.docx") == 423
    # A name that differs only in capital letters can never be a second file.
    assert put(dav, "Docs/A.docx") in {409, 423}


def test_unlock_needs_the_token_of_a_lock_that_is_here(two: tuple[Drive, str]) -> None:
    dav, _ = two
    token = lock(dav, "Docs/a.docx")
    assert dav.call("UNLOCK", "Docs/a.docx").status_code == 400
    assert unlock(dav, "Docs/a.docx", UNKNOWN) == 409
    assert unlock(dav, "Docs", token) == 409
    # Windows sometimes sends the token without brackets.
    headers = {"Lock-Token": token}
    assert dav.call("UNLOCK", "Docs/a.docx", headers=headers).status_code == 204
    assert unlock(dav, "Docs/a.docx", token) == 409


def test_a_crashed_client_blocks_a_file_only_for_a_while(
    two: tuple[Drive, str],
) -> None:
    dav, other = two
    headers = {"Timeout": "Infinite, Second-4100000000"}
    answer = dav.call("LOCK", "Docs/a.docx", content=body(), headers=headers)
    assert f"<D:timeout>Second-{MAX_LOCK_SECONDS}</D:timeout>" in answer.text
    assert MAX_LOCK_SECONDS <= 600
    assert put(dav, "Docs/a.docx", password=other) == 423
    end_all(dav)
    assert put(dav, "Docs/a.docx", password=other) == 204
    # The first client comes back. It must not replace what changed meanwhile.
    token = answer.headers["Lock-Token"].strip("<>")
    assert put(dav, "Docs/a.docx", headers=with_token(token)) == 412
    renewal = dav.call("LOCK", "Docs/a.docx", headers=with_token(token))
    assert renewal.status_code == 412


def test_a_restart_does_not_stop_an_upload_that_knows_the_present_version(
    two: tuple[Drive, str],
) -> None:
    """davfs2 sends its files later, with the lock and the ETag that it had before."""
    dav, other = two
    etag = dav.call("HEAD", "Docs/a.docx").headers["ETag"]
    token = lock(dav, "Docs/a.docx")
    table(dav).__init__(table(dav)._allowed)  # What a restart does.
    headers = with_token(token)
    assert put(dav, "Docs/a.docx", headers=headers | {"If-Match": '"old"'}) == 412
    assert put(dav, "Docs/a.docx", headers=headers | {"If-Match": "*"}) == 412
    known = headers | {"If-Match": etag}
    second = lock(dav, "Docs/a.docx", password=other)
    assert put(dav, "Docs/a.docx", headers=known) == 423
    assert unlock(dav, "Docs/a.docx", second, password=other) == 204
    assert put(dav, "Docs/a.docx", b"mine", headers=known) == 204
    assert put(dav, "Docs/a.docx", b"late", headers=known) == 412
    assert dav.call("GET", "Docs/a.docx").content == b"mine"


def test_renewing_a_lock(two: tuple[Drive, str]) -> None:
    dav, _ = two
    token = lock(dav, "Docs/a.docx", headers={"Timeout": "Second-5"})
    [held] = table(dav)._tokens.values()
    before = held.expires
    headers = with_token(token, Timeout="Second-90")
    renewed = dav.call("LOCK", "Docs/a.docx", headers=headers)
    assert renewed.status_code == 200 and "Lock-Token" not in renewed.headers
    assert token in renewed.text and "Second-90<" in renewed.text
    assert held.expires > before + 60
    assert dav.call("LOCK", "Docs/a.docx").status_code == 400
    refused = dav.call("LOCK", "Docs/a.docx", headers=with_token(UNKNOWN))
    assert refused.status_code == 412


def test_revoking_a_password_ends_its_locks(two: tuple[Drive, str]) -> None:
    dav, other = two
    lock(dav, "Docs/a.docx", password=other)
    assert put(dav, "Docs/a.docx") == 423
    rows = dav.client.get("/api/v1/settings/webdav").json()["passwords"]
    [identity] = [row["id"] for row in rows if row["name"] == "Second"]
    dav.client.delete(f"/api/v1/settings/webdav/passwords/{identity}")
    assert put(dav, "Docs/a.docx") == 204


def test_the_website_does_not_know_locks(two: tuple[Drive, str]) -> None:
    dav, _ = two
    token = lock(dav, "Docs/a.docx")
    folder = next(row for row in dav.contents() if row["name"] == "Docs")
    [file] = dav.store.list_page("/" + folder["id"], limit=10)["items"]
    dav.store.set_trashed("/" + file["id"], True)
    assert dav.names("Docs") == []
    # The client that has the lock can still save its version.
    assert put(dav, "Docs/a.docx", b"mine", headers=with_token(token)) == 201


# ------------------------------------------------- a laptop that was asleep


@pytest.fixture(params=["found at once", "swept before"])
def sleep(request, two: tuple[Drive, str]) -> Callable[..., None]:
    dav, _ = two

    def sleep(seconds: float = 3600) -> None:
        end_all(dav, seconds)
        if request.param == "swept before":
            table(dav)._sweep(now=True)
            assert not table(dav)._tokens

    return sleep


def website_saves(dav: Drive, content: bytes) -> None:
    """Replace ``Docs/a.docx`` as the website does: to Trash, then a new upload."""
    [file] = dav.store.list_page(folder_path(dav), limit=10)["items"]
    dav.store.set_trashed("/" + file["id"], True)

    async def upload() -> None:
        uploads = dav.runtime.transfers.uploads
        item = await uploads.create_async("a.docx", folder_path(dav), len(content))
        await uploads.append(item["id"], 0, content)
        await uploads.complete(item["id"])

    dav.run(upload)
    dav.finish()


def folder_path(dav: Drive) -> str:
    [folder] = [row for row in dav.contents() if row["name"] == "Docs"]
    return "/" + folder["id"]


def test_saving_after_a_long_sleep(two: tuple[Drive, str], sleep) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")
    sleep()
    assert put(dav, "Docs/a.docx", b"mine", headers=with_token(token)) == 204
    # The client goes on normally, with its lock.
    assert put(dav, "Docs/a.docx", password=other) == 423
    sleep()
    assert put(dav, "Docs/a.docx", b"again", headers=with_token(token)) == 204
    assert unlock(dav, "Docs/a.docx", token) == 204
    assert dav.call("GET", "Docs/a.docx").content == b"again"
    # Unlocking is final.
    assert put(dav, "Docs/a.docx", headers=with_token(token)) == 412


def test_renewing_after_a_long_sleep(two: tuple[Drive, str], sleep) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")
    sleep()
    renewed = dav.call("LOCK", "Docs/a.docx", headers=with_token(token))
    assert renewed.status_code == 200 and token in renewed.text
    assert put(dav, "Docs/a.docx", password=other) == 423
    assert put(dav, "Docs/a.docx", b"mine", headers=with_token(token)) == 204
    sleep()
    assert unlock(dav, "Docs/a.docx", token) == 204
    assert unlock(dav, "Docs/a.docx", token) == 409


@pytest.mark.parametrize("who", ["program", "website", "deleted", "restored"])
def test_a_file_that_changed_during_the_sleep_is_safe(
    two: tuple[Drive, str], sleep, who: str
) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")
    if who == "restored":  # The client's own version is gone, an older one is back.
        assert put(dav, "Docs/a.docx", b"mine", headers=with_token(token)) == 204
        dav.finish()
    sleep()
    if who == "program":
        assert put(dav, "Docs/a.docx", b"other", password=other) == 204
    elif who == "website":
        website_saves(dav, b"other")
    elif who == "deleted":
        assert dav.call("DELETE", "Docs/a.docx", password=other).status_code == 204
    else:
        [file] = dav.store.list_page(folder_path(dav), limit=10)["items"]
        [old] = dav.store.list_trash()
        dav.store.set_trashed("/" + file["id"], True)
        dav.store.set_trashed("/" + old.strip("/"), False)
    before = dav.call("GET", "Docs/a.docx").content
    headers = with_token(token)
    assert dav.call("LOCK", "Docs/a.docx", headers=headers).status_code == 412
    assert put(dav, "Docs/a.docx", b"mine", headers=headers) == 412
    assert dav.call("GET", "Docs/a.docx").content == before


def test_a_lock_of_somebody_else_after_the_sleep_counts(
    two: tuple[Drive, str], sleep
) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")
    sleep()
    second = lock(dav, "Docs/a.docx", password=other)
    headers = with_token(token)
    assert put(dav, "Docs/a.docx", b"mine", headers=headers) == 412
    assert dav.call("LOCK", "Docs/a.docx", headers=headers).status_code == 412
    assert dav.call("GET", "Docs/a.docx").content == b"first"
    # It only looked, so the first client can still save.
    assert unlock(dav, "Docs/a.docx", second, password=other) == 204
    assert put(dav, "Docs/a.docx", b"mine", headers=headers) == 204
    assert unlock(dav, "Docs/a.docx", token) == 204


def test_only_the_password_that_made_a_lock_gets_it_back(
    two: tuple[Drive, str], sleep
) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx", password=other)
    sleep()
    assert put(dav, "Docs/a.docx", headers=with_token(token)) == 412
    rows = dav.client.get("/api/v1/settings/webdav").json()["passwords"]
    [identity] = [row["id"] for row in rows if row["name"] == "Second"]
    dav.client.delete(f"/api/v1/settings/webdav/passwords/{identity}")
    assert put(dav, "Docs/a.docx", headers=with_token(token), password=other) == 401
    assert table(dav).ended(token, identity) is None


def test_an_upload_that_ends_during_the_sleep_changes_nothing(
    two: tuple[Drive, str], sleep
) -> None:
    dav, _ = two
    dav.hold()
    token = lock(dav, "Docs/new.docx")  # An empty file.
    headers = with_token(token)
    sleep()
    assert put(dav, "Docs/new.docx", b"", headers=headers) == 204
    sleep()
    assert put(dav, "Docs/new.docx", b"one", headers=headers) == 204
    sleep()
    dav.finish()
    assert put(dav, "Docs/new.docx", b"two", headers=headers) == 204
    dav.finish()
    assert dav.call("GET", "Docs/new.docx").content == b"two"


@pytest.mark.parametrize("path", ["Docs/a.docx", "Docs/new.docx"])
def test_an_upload_that_fails_during_the_sleep_can_be_saved_again(
    two: tuple[Drive, str], sleep, path: str
) -> None:
    dav, _ = two
    token = lock(dav, path)
    dav.hold()
    assert put(dav, path, b"lost", headers=with_token(token)) == 204
    [record] = [r for r in dav.runtime.transfers.registry.list() if not r.terminal]
    record.status = type(record.status).ERROR
    sleep()
    saved = put(dav, path, b"mine", headers=with_token(token))
    assert saved == (204 if path == "Docs/a.docx" else 201)
    assert dav.call("GET", path).content == b"mine"
    record.status = type(record.status).RUNNING  # So that the drive can close.


def test_office_replaces_its_document_and_goes_on_after_a_sleep(
    two: tuple[Drive, str], sleep
) -> None:
    dav, _ = two
    token = lock(dav, "Docs/a.docx")
    tagged = {"If": f"</dav/Docs/a.docx> (<{token}>)"}
    for action in (dav.move, dav.copy):
        assert put(dav, "Docs/temporary", b"new") == 201
        dav.finish()
        assert action("Docs/temporary", "Docs/a.docx", **tagged).status_code == 204
        sleep()
        assert put(dav, "Docs/a.docx", headers=with_token(token)) == 204
        dav.finish()


def test_ended_locks_are_forgotten_after_a_day_and_in_number(
    two: tuple[Drive, str], sleep, monkeypatch
) -> None:
    dav, _ = two
    token = lock(dav, "Docs/a.docx")
    sleep(locks.REMEMBERED_SECONDS + 1)
    assert put(dav, "Docs/a.docx", headers=with_token(token)) == 412
    monkeypatch.setattr(locks, "MAX_REMEMBERED", 2)
    tokens = [lock(dav, f"Docs/{number}.txt") for number in range(3)]
    end_all(dav)
    table(dav)._sweep(now=True)
    assert list(table(dav)._ended) == tokens[1:]
    # The files in a locked folder can change without a sign of it on the folder.
    folder = lock(dav, "Docs")
    end_all(dav)
    renewal = dav.call("LOCK", "Docs", headers=with_token(folder))
    assert renewal.status_code == 412


# --------------------------------------------------------- uploads and their timing


def test_a_lock_that_comes_during_an_upload_wins(
    two: tuple[Drive, str], monkeypatch
) -> None:
    dav, other = two
    tokens: list[str] = []
    [first, _] = dav.client.app.state.webdav._passwords  # type: ignore[attr-defined]
    received = writing.DriveWriter._check_received

    def lock_now(self, request, upload_id) -> None:
        received(self, request, upload_id)
        if not tokens:
            held = table(dav).add(
                ["Docs", "a.docx"],
                EXCLUSIVE,
                folder=False,
                deep=False,
                password_id=first,
                seconds=60,
            )
            tokens.append(held.token)

    monkeypatch.setattr(writing.DriveWriter, "_check_received", lock_now)
    assert put(dav, "Docs/a.docx", b"late", password=other) == 423
    assert dav.call("GET", "Docs/a.docx").content == b"first"
    assert staged(dav) == []
    assert put(dav, "Docs/a.docx", b"mine", headers=with_token(tokens[0])) == 204


def test_an_upload_keeps_its_lock_longer_than_the_time_of_the_lock(
    two: tuple[Drive, str],
) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")

    def blocks() -> Iterator[bytes]:
        yield b"a" * CHUNK_SIZE
        end_all(dav)  # The upload takes longer than the lock.
        yield b"b" * CHUNK_SIZE

    sent = with_token(token)
    saved = dav.call("PUT", "Docs/a.docx", headers=sent, content=blocks())
    assert saved.status_code == 204
    assert put(dav, "Docs/a.docx", password=other) == 423
    assert unlock(dav, "Docs/a.docx", token) == 204


def test_a_new_lock_waits_for_a_change_that_is_being_made(
    two: tuple[Drive, str], monkeypatch
) -> None:
    dav, _ = two
    now = table(dav)
    target = Target(("docs", "new.txt"), membership=True)
    waited: list[float] = []

    async def sleep(seconds: float) -> None:
        waited.append(seconds)
        now._changes.clear()

    monkeypatch.setattr(writing, "asyncio", _Asyncio(sleep))
    now._changes.append(target)
    lock(dav, "Docs")  # Its list of names is changing.
    assert waited == [0.05]


class _Asyncio:
    def __init__(self, sleep: Any) -> None:
        self.sleep = sleep

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


# ------------------------------------------------------------------ folders


def test_a_locked_folder_protects_everything_in_it(two: tuple[Drive, str]) -> None:
    dav, other = two
    answer = dav.call("LOCK", "Docs", content=body())  # Without Depth: infinity.
    assert "<D:depth>infinity</D:depth>" in answer.text
    assert "<D:href>/dav/Docs/</D:href>" in answer.text
    held = with_token(answer.headers["Lock-Token"].strip("<>"))
    put(dav, "b.txt")

    def attempts(headers: dict[str, str], password: str) -> list[int]:
        def call(method: str, path: str, target: str = "", content: str = "") -> int:
            sent = headers | ({"Destination": "/dav/" + target} if target else {})
            answer = dav.call(
                method, path, headers=sent, content=content, password=password
            )
            return answer.status_code

        return [
            call("PUT", "Docs/a.docx", content="new"),
            call("PUT", "Docs/new.txt", content="new"),
            call("PUT", "Docs/empty.txt"),
            call("MKCOL", "Docs/Sub"),
            call("COPY", "Docs/empty.txt", "Docs/copy.txt"),
            call("MOVE", "Docs/new.txt", "Docs/moved.txt"),
            call("MOVE", "b.txt", "Docs/b.txt"),
            call("LOCK", "Docs/a.docx", content=body()),
            call("DELETE", "Docs/a.docx"),
            call("DELETE", "Docs"),
        ]

    # Nothing is there yet for the two requests that need a new file.
    assert attempts({}, other) == [423, 423, 423, 423, 404, 404, 423, 423, 423, 423]
    dav.finish()
    assert attempts(held, dav.password) == [
        *(204, 201, 201, 201, 201, 201, 201),
        423,  # Nobody gets a second exclusive lock, not even the same client.
        *(204, 204),
    ]
    assert table(dav).empty  # They went with the folder.
    assert dav.call("MKCOL", "Docs", password=other).status_code == 201


def test_depth_zero_protects_only_the_names_in_a_folder(
    two: tuple[Drive, str],
) -> None:
    dav, _ = two
    token = lock(dav, "Docs")
    assert put(dav, "Docs/a.docx") == 204
    assert put(dav, "Docs/new.txt") == 423
    assert dav.call("DELETE", "Docs/a.docx").status_code == 423
    assert dav.move("Docs/a.docx", "a.docx").status_code == 423
    tagged = {"If": f"</dav/Docs/> (<{token}>)"}
    assert put(dav, "Docs/new.txt", headers=tagged) == 201
    assert put(dav, "Docs/other.txt", headers=with_token(token)) == 201


def test_a_folder_with_a_locked_file_stays(two: tuple[Drive, str]) -> None:
    dav, other = two
    token = lock(dav, "Docs/a.docx")
    refused = dav.call("DELETE", "Docs", password=other)
    assert reason(refused) == (423, "lock-token-submitted", "/dav/Docs/a.docx")
    assert dav.move("Docs", "Old").status_code == 423
    deep = dav.call("LOCK", "Docs", content=body(), password=other)
    assert reason(deep) == (423, "no-conflicting-lock", "/dav/Docs/a.docx")
    dav.call("MKCOL", "New")
    assert dav.move("New", "Docs").status_code == 423
    assert dav.copy("New", "Docs").status_code == 423
    assert dav.names() == ["Docs", "New"]
    # Its own client may, and the lock does not move with the file.
    assert dav.move("Docs", "Old", **with_token(token)).status_code == 201
    assert table(dav).empty


def test_locks_of_the_destination(two: tuple[Drive, str]) -> None:
    dav, _ = two
    assert put(dav, "b.docx", b"copy") == 201
    dav.finish()
    token = lock(dav, "Docs/a.docx")
    # Reading a locked file for a copy is always possible.
    assert dav.copy("Docs/a.docx", "c.docx").status_code == 201
    for action in (dav.copy, dav.move):
        assert action("b.docx", "Docs/a.docx").status_code == 423
        tagged = {"If": f"<https://host/dav/Docs/a.docx> (<{token}>)"}
        assert action("b.docx", "Docs/a.docx", **tagged).status_code == 204
        # The address stays locked until its client unlocks it.
        assert put(dav, "Docs/a.docx") == 423
    assert unlock(dav, "Docs/a.docx", token) == 204


# ------------------------------------------------------------- shared locks, If


def test_shared_locks(two: tuple[Drive, str]) -> None:
    dav, other = two
    first = lock(dav, "Docs/a.docx", "shared")
    second = lock(dav, "Docs/a.docx", "shared", password=other)
    assert dav.call("LOCK", "Docs/a.docx", content=body()).status_code == 423
    assert put(dav, "Docs/a.docx") == 423
    assert put(dav, "Docs/a.docx", headers=with_token(first)) == 204
    assert put(dav, "Docs/a.docx", headers=with_token(second), password=other) == 204
    assert unlock(dav, "Docs/a.docx", first) == 204
    assert put(dav, "Docs/a.docx") == 423
    assert unlock(dav, "Docs/a.docx", second, password=other) == 204
    assert put(dav, "Docs/a.docx") == 204


def test_conditions_with_tokens_and_etags(two: tuple[Drive, str]) -> None:
    dav, _ = two
    etag = dav.call("HEAD", "Docs/a.docx").headers["ETag"]
    assert put(dav, "Docs/a.docx", headers=with_token(UNKNOWN)) == 412
    token = lock(dav, "Docs/a.docx")

    def status(header: str) -> int:
        """PROPPATCH changes nothing here, so that the ETag stays the same."""
        content = '<propertyupdate xmlns="DAV:"/>'
        return dav.call(
            "PROPPATCH", "Docs/a.docx", headers={"If": header}, content=content
        ).status_code

    good = [
        f"(<{token}>)",
        f"(<{token}> [{etag}])",
        f"([{etag}] <{token}>)",
        f'(["other"]) (<{token}>)',
        f"(Not <{UNKNOWN}> <{token}>)",
        f"(<{token}>) (Not <DAV:no-lock>)",
        f"<https://host/dav/Docs/a.docx> (<{token}> [{etag}])",
        f'</dav/none> (["other"]) </dav/Docs/a.docx> (<{token}>)',
    ]
    assert [status(header) for header in good] == [207] * len(good)
    failed = [
        f"(<{UNKNOWN}>)",
        f'(<{token}> ["other"])',
        f"(Not <{token}>)",
        f"(<{token}> Not [{etag}])",
        f"</dav/other.docx> (<{token}>)",
        f"<https://host/other/a.docx> (<{token}>)",
    ]
    assert [status(header) for header in failed] == [412] * len(failed)
    # True, but the client does not name the lock.
    assert status(f"([{etag}])") == status("(Not <DAV:no-lock>)") == 423
    broken = ["", "()", "(", "nonsense", f"<{token}>", f"(<{token}>", "(Not)", "(a)"]
    assert [status(header) for header in broken] == [400] * len(broken)


def test_reading_the_if_header() -> None:
    [first, second] = read_if('(<a:b>["x y"]) (Not<c:d>  [W/"z"])')
    assert first.names is None
    assert [(c.value, c.is_etag, c.negated) for c in first.conditions] == [
        ("a:b", False, False),
        ('"x y"', True, False),
    ]
    assert [(c.value, c.is_etag, c.negated) for c in second.conditions] == [
        ("c:d", False, True),
        ('"z"', True, False),
    ]
    tagged = read_if("</dav/a%20b> (<a:b>) (<c:d>) </dav/> (<e:f>) <no> (<g:h>)")
    assert [row.names for row in tagged] == [("a b",), ("a b",), (), None]
    assert [row.elsewhere for row in tagged] == [False, False, False, True]
    with pytest.raises(Refused):
        read_if("(<a:b>) </dav/a> (<c:d>)")
    with pytest.raises(Refused):
        read_if("(" * 100_000)


# ----------------------------------------------------------- what clients see


def test_clients_see_the_locks_of_others(two: tuple[Drive, str]) -> None:
    dav, other = two
    owner = "<D:href>Anna &amp; Büro</D:href>"
    dav.call("LOCK", "Docs", content=body("shared", owner), headers={"Depth": "0"})
    token = lock(dav, "Docs/a.docx")
    names = "<D:lockdiscovery/><D:supportedlock/>"
    asked = f'<D:propfind xmlns:D="DAV:"><D:prop>{names}</D:prop></D:propfind>'

    def found(path: str, depth: str) -> list[list[dict[str, str]]]:
        answer = dav.call(
            "PROPFIND", path, headers={"Depth": depth}, content=asked, password=other
        )
        assert answer.text.count("<D:lockentry>") == 2 * len(items(answer))
        return [
            [
                {
                    item.tag.removeprefix(D): "".join(item.itertext())
                    or next(iter(item)).tag.removeprefix(D)
                    for item in active
                }
                for active in row.iter(D + "activelock")
            ]
            for row in ElementTree.fromstring(answer.content)  # noqa: S314
        ]

    [[folder], [file]] = found("Docs", "1")
    assert folder["lockscope"] == "shared" and folder["owner"] == "Anna & Büro"
    assert folder["lockroot"] == "/dav/Docs/" and folder["depth"] == "0"
    assert file["lockscope"] == "exclusive"
    # davfs2 would take a token that it sees here for its own and overwrite the file.
    assert "locktoken" not in file and "locktoken" not in folder
    assert token not in dav.call("PROPFIND", "Docs", headers={"Depth": "1"}).text
    assert re.fullmatch(r"Second-\d+", file["timeout"])
    assert file["lockroot"] == "/dav/Docs/a.docx"
    assert found("", "0") == [[]]
    # Everything in a completely locked folder shows its lock.
    end_all(dav)
    dav.call("LOCK", "Docs", content=body())
    [[folder], [file]] = found("Docs", "1")
    assert folder == file and file["lockroot"] == "/dav/Docs/"
    assert "lockdiscovery" in dav.call("PROPFIND", headers={"Depth": "0"}).text


@pytest.mark.parametrize(
    "content",
    [
        "<a/>",
        '<D:lockinfo xmlns:D="DAV:"/>',
        body("other"),
        body().replace("write", "read"),
    ],
)
def test_only_write_locks_exist(two: tuple[Drive, str], content: str) -> None:
    dav, _ = two
    assert dav.call("LOCK", "Docs/a.docx", content=content).status_code == 400
    headers = {"Depth": "1"}
    answer = dav.call("LOCK", "Docs", content=body(), headers=headers)
    assert answer.status_code == 400
    assert table(dav).empty


def test_a_lock_that_cannot_create_its_file_does_not_stay(
    two: tuple[Drive, str], monkeypatch
) -> None:
    dav, _ = two
    assert dav.call("LOCK", "None/a.txt", content=body()).status_code == 409
    assert dav.call("LOCK", "Docs/A.docx", content=body()).status_code == 409
    monkeypatch.setattr("tgdrive.webdav.empty.MAX_EMPTY_FILES", 0)
    assert dav.call("LOCK", "Docs/new.txt", content=body()).status_code == 507
    assert table(dav).empty


# --------------------------------------------------------------- the table itself


def test_the_number_of_locks_is_limited_for_each_password(monkeypatch) -> None:
    monkeypatch.setattr(locks, "MAX_LOCKS", 3)
    known = LockTable(lambda _password: True)

    def add(name: str, password: str) -> locks.Lock:
        return known.add(
            [name], EXCLUSIVE, folder=False, deep=False, password_id=password, seconds=9
        )

    first, *_ = [add(name, "one") for name in "abc"]
    with pytest.raises(Refused) as refused:
        add("d", "one")
    assert refused.value.status == 503
    add("d", "two")
    first.expires = 0.0
    add("e", "one")  # An ended lock makes room.
    assert len(known._tokens) == 4
    for held in tuple(known._tokens.values()):
        known.remove(held)
    assert known.empty and not +known._counts


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        ("", 600),
        ("Infinite", 600),
        ("Second-3600", 600),
        ("Second-60", 60),
        ("Second-0", 1),
        ("Infinite, second-30", 30),
        ("Second-" + "9" * 5000, 600),
        ("Second--5", 600),
        ("nonsense", 600),
    ],
)
def test_the_time_of_a_lock(header: str, seconds: int) -> None:
    assert wanted_seconds(header) == seconds


# ---------------------------------------------- the requests of real programs


def test_finder_saves_a_new_file(two: tuple[Drive, str]) -> None:
    """LOCK creates the name, an empty PUT keeps it, then the content arrives."""
    dav, other = two
    assert put(dav, "Docs/f.txt", b"") == 201
    token = lock(dav, "Docs/f.txt", headers={"Timeout": "Second-600"})
    assert put(dav, "Docs/f.txt", b"", headers=with_token(token)) == 204
    headers = with_token(token) | {"X-Expected-Entity-Length": "4"}
    answer = dav.call("PUT", "Docs/f.txt", headers=headers, content=iter([b"text"]))
    assert answer.status_code == 204
    assert put(dav, "Docs/f.txt", password=other) == 423
    assert dav.call("LOCK", "Docs/f.txt", headers=headers).status_code == 200
    assert unlock(dav, "Docs/f.txt", token) == 204
    assert dav.call("GET", "Docs/f.txt").content == b"text"


def test_windows_saves_a_new_file(two: tuple[Drive, str]) -> None:
    dav, _ = two
    assert put(dav, "Docs/w.txt", b"") == 201
    token = lock(dav, "Docs/w.txt", headers={"Timeout": "Second-3600"})
    held = with_token(token)
    time = "<Z:Win32LastModifiedTime>Tue, 10 Feb 2026 08:09:10 GMT</Z:{0}>"
    change = (
        '<D:propertyupdate xmlns:D="DAV:" xmlns:Z="urn:schemas-microsoft-com:">'
        f"<D:set><D:prop>{time.format('Win32LastModifiedTime')}</D:prop></D:set>"
        "</D:propertyupdate>"
    )
    patch = {"headers": held, "content": change}
    assert dav.call("PROPPATCH", "Docs/w.txt", **patch).status_code == 207
    assert dav.call("HEAD", "Docs/w.txt").status_code == 200
    assert put(dav, "Docs/w.txt", b"text", headers=held) == 204
    assert dav.call("PROPPATCH", "Docs/w.txt", **patch).status_code == 207
    assert unlock(dav, "Docs/w.txt", token) == 204
    answer = dav.call("GET", "Docs/w.txt")
    assert answer.content == b"text"
    assert answer.headers["Last-Modified"] == "Tue, 10 Feb 2026 08:09:10 GMT"


def test_locks_are_canonical_across_folder_roots_and_hide_parent_names(
    dav: Drive,
) -> None:
    photos = dav.store.create_folder("/", "Photos")
    created = dav.client.post(
        "/api/v1/settings/webdav/passwords",
        json={"name": "Photos Only", "folder_id": photos["id"]},
    )
    assert created.status_code == 201
    scoped = created.json()["password"]

    # Same relative name /dav/a.txt in different roots does NOT collide.
    assert put(dav, "a.txt", b"root") == 201
    assert put(dav, "a.txt", b"photos", password=scoped) == 201
    dav.finish()
    root_token = lock(dav, "a.txt")
    assert put(dav, "a.txt", b"photos2", password=scoped) == 204
    dav.finish()
    assert unlock(dav, "a.txt", root_token) == 204

    # Same underlying file across whole-drive and scoped roots DOES conflict.
    photos_token = lock(dav, "Photos/a.txt")
    conflict = dav.call("PUT", "a.txt", content=b"blocked", password=scoped)
    assert conflict.status_code == 423
    assert "Photos" not in conflict.text
    assert "/dav/a.txt" in conflict.text
    assert unlock(dav, "Photos/a.txt", photos_token) == 204

    # Deep lock on ancestor above scoped folder reports /dav/ without leaking parent.
    deep_token = lock(dav, "Photos", headers={"Depth": "infinity"})
    conflict = dav.call("PUT", "a.txt", content=b"blocked", password=scoped)
    assert conflict.status_code == 423
    assert "Photos" not in conflict.text
    assert "<D:href>/dav/</D:href>" in conflict.text
    assert unlock(dav, "Photos", deep_token) == 204

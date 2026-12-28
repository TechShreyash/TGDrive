"""A single file from a stored archive follows the rules of every other file."""

import gzip
import io
import tarfile
from contextlib import asynccontextmanager
from typing import Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import httpx2 as httpx
import pytest

import tgdrive.web.app as app_module
from tests.media.test_pooled_media import account
from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import new_store
from tgdrive.core.security import SESSION_COOKIE
from tgdrive.media.media_reader import BLOCK, media_cache_for
from tgdrive.telegram.client_pool import ClientPool

ROUTE = "/api/v1/archive-entry"
PAGE = b"<script>alert(document.domain)</script>"
LARGE = b"".join(bytes([index]) * BLOCK for index in range(1, 7))
FILES = {
    "docs/page.html": PAGE,
    "docs/drawing.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
    'docs/a "b"\u00fc.txt': b"hello",
    "photo.png": b"\x89PNG\r\n\x1a\n",
    "large.bin": LARGE,
}


def make_zip(method):
    output = io.BytesIO()
    with ZipFile(output, "w", method) as archive:
        for name, content in FILES.items():
            archive.writestr(name, content)
    return output.getvalue()


def make_tar():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for name, content in FILES.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))
    return output.getvalue()


ARCHIVES = {
    "stored.zip": lambda: make_zip(ZIP_STORED),
    "deflated.zip": lambda: make_zip(ZIP_DEFLATED),
    "plain.tar": make_tar,
}


@asynccontextmanager
async def drive(tmp_path, payload, name="files.zip"):
    settings = make_settings(tmp_path)
    account_client = account("bot", payload)
    pool = ClientPool([account_client], media_cache_dir=tmp_path / "media-cache")
    await pool.start()
    store = new_store(tmp_path / "drive")
    path = "/" + store.add_file("/", name, 77, len(payload))["id"]
    runtime = FakeRuntime(store)
    runtime.pool = pool
    app = app_module.create_app(settings, runtime=runtime)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver"
        ) as client:
            yield client, store, path, app, pool
    finally:
        await media_cache_for(pool).close()
        await pool.stop()
        app.state.sessions.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ARCHIVES)
async def test_every_file_is_delivered_only_as_a_download(tmp_path, kind):
    async with drive(tmp_path, ARCHIVES[kind](), kind) as opened:
        client, _, path, app, pool = opened
        client.cookies.set(SESSION_COOKIE, app.state.sessions.create())
        for name, content in FILES.items():
            for preview in ({}, {"preview": "1"}):
                response = await client.get(
                    ROUTE, params={"path": path, "entry": name} | preview
                )
                assert response.status_code == 200, response.text
                assert response.content == content
                headers = response.headers
                assert headers["content-length"] == str(len(content))
                assert headers["content-type"] == (
                    "image/png" if name == "photo.png" else "application/octet-stream"
                )
                assert headers["content-disposition"].startswith("attachment; ")
                assert headers["x-content-type-options"] == "nosniff"
                assert headers["cache-control"] == "private, no-store, no-transform"
                assert "sandbox" in headers["content-security-policy"]
                assert "docs" not in headers["content-disposition"]
        # Names from the ZIP cannot add a header or end the quoted name.
        response = await client.get(
            ROUTE, params={"path": path, "entry": 'docs/a "b"\u00fc.txt'}
        )
        assert response.headers["content-disposition"] == (
            "attachment; filename=\"a 'b'?.txt\"; "
            "filename*=UTF-8''a%20%22b%22%C3%BC.txt"
        )
        assert app.state.traffic.snapshot()["active"] == 0
        assert media_cache_for(pool)._active_streams == 0
        assert all(row.active_leases == 0 for row in await pool.status())


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ARCHIVES)
async def test_access_is_that_of_the_archive(tmp_path, kind):
    async with drive(tmp_path, ARCHIVES[kind](), kind) as (client, store, path, _, _):
        token = store.create_share(path)
        other = "/" + store.add_file("/", "private.zip", 78, 100)["id"]
        params = {"path": path, "entry": "docs/page.html"}
        assert (await client.get(ROUTE, params=params)).status_code == 403
        shared = await client.get(ROUTE, params=params | {"auth": token})
        assert shared.content == PAGE
        listing = {"path": path, "auth": token}
        listed = await client.get("/api/v1/books", params=listing)
        assert [entry["name"] for entry in listed.json()["entries"]] == list(FILES)
        denied = await client.get(ROUTE, params=params | {"auth": token, "path": other})
        assert denied.status_code == 403
        store.revoke_share(path)
        revoked = await client.get(ROUTE, params=params | {"auth": token})
        assert revoked.status_code == 403
        assert b"script" not in revoked.content
        # Neither a kept list nor its tag opens the archive again.
        for headers in ({}, {"If-None-Match": listed.headers["etag"]}):
            again = await client.get("/api/v1/books", params=listing, headers=headers)
            assert again.status_code == 403


@pytest.mark.asyncio
async def test_a_compressed_tar_lists_its_files_but_sends_none(tmp_path):
    content = gzip.compress(make_tar())
    async with drive(tmp_path, content, "files.tar.gz") as opened:
        client, store, path, _, _ = opened
        params = {"path": path, "auth": store.create_share(path)}
        preview = await client.get("/api/v1/preview", params=params)
        assert preview.json()["kind"] == "archive"
        listed = (await client.get("/api/v1/books", params=params)).json()["entries"]
        assert [entry["name"] for entry in listed] == list(FILES)
        assert all(entry["packed"] for entry in listed)
        answer = await client.get(ROUTE, params=params | {"entry": "photo.png"})
        assert answer.status_code == 415
        assert "Extract the archive" in answer.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["a.tar", "a.tar.gz", "a.7z", "a.rar"])
async def test_a_file_that_is_no_archive_gets_a_plain_answer(tmp_path, name):
    async with drive(tmp_path, b"Not an archive. " * 100, name) as opened:
        client, store, path, _, _ = opened
        params = {"path": path, "auth": store.create_share(path)}
        for route in ("/api/v1/books", ROUTE):
            answer = await client.get(route, params=params | {"entry": "a.txt"})
            assert answer.status_code in (415, 422)
            assert "rchive" in answer.json()["detail"]


@pytest.mark.asyncio
async def test_losing_access_ends_a_running_download(tmp_path):
    async with drive(tmp_path, make_zip(ZIP_STORED)) as (client, store, path, app, _):
        token = store.create_share(path)
        request = client.build_request(
            "GET", ROUTE, params={"path": path, "entry": "large.bin", "auth": token}
        )
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)
            if len(sent) == 2:
                store.revoke_share(path)

        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": ROUTE,
            "raw_path": ROUTE.encode(),
            "query_string": request.url.query,
            "headers": [(b"host", b"testserver")],
            "server": ("testserver", 443),
            "client": ("test", 1),
            "asgi": {"version": "3.0", "spec_version": "2.4"},
        }
        with pytest.raises(RuntimeError, match="response already started"):
            await app(scope, receive, send)
        assert sent[0]["status"] == 200
        delivered = b"".join(message.get("body", b"") for message in sent)
        assert 0 < len(delivered) < len(LARGE)
        assert LARGE.startswith(delivered)


@pytest.mark.asyncio
async def test_a_file_that_cannot_open_gets_a_plain_answer(tmp_path):
    content = bytearray(make_zip(ZIP_DEFLATED))
    # Change the stored bytes of the first file, so its checksum is wrong.
    content[30 + len("docs/page.html")] ^= 1
    # Say that the second file is encrypted.
    second = content.index(b"PK\x01\x02", content.index(b"PK\x01\x02") + 4)
    content[second + 8] |= 1
    async with drive(tmp_path, bytes(content)) as (client, store, path, _, _):
        params = {"path": path, "auth": store.create_share(path)}
        for entry, status, reason in (
            ("docs/page.html", 422, "damaged"),
            ("docs/drawing.svg", 415, "password protected"),
            ("missing.txt", 422, "not in the ZIP"),
        ):
            response = await client.get(ROUTE, params=params | {"entry": entry})
            assert response.status_code == status
            assert reason in response.json()["detail"]
            assert "content-disposition" not in response.headers
        listed = (await client.get("/api/v1/books", params=params)).json()["entries"]
        assert [entry["name"] for entry in listed if "problem" in entry] == [
            "docs/drawing.svg"
        ]


@pytest.mark.asyncio
async def test_a_second_read_uses_the_cache(tmp_path, monkeypatch):
    async with drive(tmp_path, make_zip(ZIP_STORED)) as (client, store, path, _, pool):
        params = {"path": path, "auth": store.create_share(path), "entry": "large.bin"}
        assert (await client.get(ROUTE, params=params)).content == LARGE

        async def parse(*_args):
            raise AssertionError("The place of this file is known")

        monkeypatch.setattr("tgdrive.media.archive_preview.parse_archive", parse)
        slots: list[Any] = list(pool._slots)
        loaded = [dict(slot.client.native.requests) for slot in slots]
        assert any(loaded)
        assert (await client.get(ROUTE, params=params)).content == LARGE
        assert [slot.client.native.requests for slot in slots] == loaded

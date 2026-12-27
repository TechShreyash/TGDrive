"""Names, encodings, cookies and identification of real local HTTP sources."""

from __future__ import annotations

import gzip
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from tests.transfers.test_remote import (
    PUBLIC_DNS,
    FakeResolver,
    FakeResponse,
    FakeSession,
)
from tgdrive import __version__
from tgdrive.transfers.remote import (
    RemoteClient,
    RemoteIncompleteResponse,
    RemoteProtocolError,
    RemoteTooLarge,
)
from tgdrive.transfers.remote_encoding import GzipBody

TEXT = b"plain text " * 1000


def client_for(*responses, **options):
    session = FakeSession(list(responses))
    return RemoteClient(session=session, resolver=FakeResolver(PUBLIC_DNS), **options)


def encoded(body, *, chunk=7, **headers):
    return FakeResponse(
        200,
        headers={
            "Content-Encoding": "gzip",
            "Content-Length": str(len(body)),
            "ETag": '"version-1"',
            **{name.replace("_", "-"): value for name, value in headers.items()},
        },
        chunks=[body[start : start + chunk] for start in range(0, len(body), chunk)],
    )


@pytest.mark.parametrize(
    "link,content_type",
    [("backup.tar.gz", "application/x-tar"), ("backup", "application/gzip")],
)
async def test_gzip_file_labelled_as_encoded_is_saved_as_received(
    tmp_path, link, content_type
):
    body = gzip.compress(TEXT)
    client = client_for(encoded(body, Content_Type=content_type))
    result = await client.download(f"https://files.example/{link}", tmp_path)
    assert result.path.read_bytes() == body


async def test_interrupted_encoded_response_is_never_continued(tmp_path, monkeypatch):
    body = gzip.compress(TEXT)
    broken = encoded(body[:-20])
    broken.headers["Content-Length"] = str(len(body))
    client = client_for(broken, encoded(body))
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    kept = []
    result = await client.download(
        "https://files.example/a.tar.gz",
        tmp_path,
        retry=lambda *args: kept.append(args[-1]),
    )
    assert result.path.read_bytes() == body
    assert kept == [0]


async def test_compressed_response_is_decoded_within_the_size_limit(tmp_path):
    body = gzip.compress(TEXT) + gzip.compress(b"second member") + b"\0" * 20
    progress = []
    result = await client_for(encoded(body)).download(
        "https://files.example/notes.txt",
        tmp_path,
        progress=lambda current, total: progress.append((current, total)),
    )
    assert result.path.read_bytes() == TEXT + b"second member"
    # The stated length counts compressed bytes, so it is not the file size.
    assert {total for _, total in progress} == {None}

    bomb = gzip.compress(bytes(10_000_000))
    with pytest.raises(RemoteTooLarge) as error:
        await client_for(encoded(bomb, chunk=65536), chunk_size=1000).download(
            "https://files.example/bomb.txt", tmp_path, max_bytes=50_000
        )
    assert error.value.observed is not None and error.value.observed <= 51_000


@pytest.mark.parametrize(
    "body,error",
    [
        (gzip.compress(TEXT)[:-9], RemoteIncompleteResponse),
        (b"", RemoteIncompleteResponse),
        (b"not gzip data", RemoteProtocolError),
        (gzip.compress(TEXT)[:-8] + bytes(8), RemoteProtocolError),
    ],
)
async def test_damaged_compressed_response_is_refused(body, error):
    content = GzipBody(encoded(body).content)
    with pytest.raises(error):
        while await content.read(1000):
            pass


async def test_unknown_encodings_are_still_refused(tmp_path):
    response = FakeResponse(200, headers={"Content-Encoding": "br"}, chunks=[b"x"])
    with pytest.raises(RemoteProtocolError):
        await client_for(response).download("https://files.example/a", tmp_path)


@pytest.mark.parametrize(
    "entered,final,headers,expected",
    [
        ("My%20Movie.mkv", "8f3a-blob-0001", {}, "My Movie.mkv"),
        ("get.php", "8f3a-blob-0001", {}, "8f3a-blob-0001"),
        ("latest", "app-2.1.zip", {}, "app-2.1.zip"),
        ("old.zip", "new.zip", {}, "new.zip"),
        (
            "My%20Movie.mkv",
            "8f3a",
            {"Content-Disposition": 'attachment; filename="real.mkv"'},
            "real.mkv",
        ),
    ],
)
async def test_name_comes_from_the_entered_link_when_the_final_one_has_none(
    tmp_path, entered, final, headers, expected
):
    def responses():
        return (
            FakeResponse(302, headers={"Location": f"https://files.example/{final}"}),
            FakeResponse(
                200, headers={"Content-Length": "1", **headers}, chunks=[b"x"]
            ),
        )

    link = f"https://files.example/{entered}"
    result = await client_for(*responses()).download(link, tmp_path)
    assert (result.filename, result.path.name) == (expected, expected)
    assert (await client_for(*responses()).inspect(link)).filename == expected


async def test_long_names_are_staged_under_a_shorter_name(tmp_path):
    name = "\u0939" * 150 + ".mkv"
    response = FakeResponse(200, headers={"Content-Length": "1"}, chunks=[b"x"])
    result = await client_for(response).download(
        "https://files.example/a", tmp_path, filename=name
    )
    assert result.filename == name
    assert result.path.read_bytes() == b"x"
    assert result.path.suffix == ".mkv"


@asynccontextmanager
async def local_source():
    seen = []

    async def serve(request):
        seen.append((request.headers["User-Agent"], dict(request.cookies)))
        if "session" not in request.cookies:
            response = web.HTTPFound(request.path)
            response.set_cookie("session", "one-import")
            raise response
        return web.Response(body=b"data")

    app = web.Application()
    app.router.add_get("/file.bin", serve)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        yield f"http://source.example:{port}/file.bin", seen
    finally:
        await runner.cleanup()


async def test_each_import_has_its_own_cookies_and_names_tgdrive(tmp_path):
    client = RemoteClient(
        allow_private=True, resolver=FakeResolver({"source.example": ["127.0.0.1"]})
    )
    async with local_source() as (url, seen), client as own:
        for index in range(2):
            result = await own.download(url, tmp_path / str(index))
            assert result.path.read_bytes() == b"data"
        await own.inspect(url)
    assert [cookies for _, cookies in seen] == [{}, {"session": "one-import"}] * 3
    assert {agent for agent, _ in seen} == {
        f"Mozilla/5.0 (compatible; TGDrive/{__version__})"
    }

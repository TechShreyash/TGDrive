"""Interface files and JSON are compressed; bytes of stored files never are."""

from __future__ import annotations

import gzip
import json
from compression import zstd
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.staticfiles import StaticFiles

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tgdrive.web import compression
from tgdrive.web.compression import (
    ASSET_CACHE,
    CompressedStaticFiles,
    InterfacePage,
    JsonCompressionMiddleware,
    accepted_encoding,
)

SCRIPT = b"console.log('a repeated line of script');\n" * 200
ROWS = {"rows": [{"id": index, "name": "A stored file"} for index in range(200)]}


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("", None),
        ("br", None),
        ("gzip, deflate, br", "gzip"),
        ("gzip, deflate, br, zstd", "zstd"),
        ("zstd;q=0.5, gzip", "gzip"),
        ("gzip;q=0, zstd;q=0", None),
        ("GZIP ; q=0.3", "gzip"),
        ("*", "gzip"),
        ("identity;q=1, *;q=0", None),
        ("gzip;q=broken", None),
    ],
)
def test_encoding_choice_follows_the_request(header, expected):
    assert accepted_encoding(header) == expected


@pytest.fixture
def assets(tmp_path):
    (tmp_path / "index-Ab12.js").write_bytes(SCRIPT)
    (tmp_path / "small-Cd34.js").write_bytes(b"1;")
    (tmp_path / "photo-Ef56.png").write_bytes(b"\x89PNG" * 1000)
    (tmp_path / "fonts").mkdir()
    (tmp_path / "fonts" / "text.woff2").write_bytes(b"font" * 1000)
    app = FastAPI()
    app.mount(
        "/assets", CompressedStaticFiles(directory=tmp_path, cache_control=ASSET_CACHE)
    )
    with TestClient(app) as client:
        yield client


def raw(client: TestClient, path: str, **headers: str) -> tuple[Any, bytes]:
    with client.stream("GET", path, headers=headers) as response:
        return response, b"".join(response.iter_raw())


def test_hashed_assets_are_compressed_once_and_cached_for_good(assets, monkeypatch):
    calls: list[str] = []
    original = compression.compress

    def counted(data, encoding, *, once):
        calls.append(encoding)
        return original(data, encoding, once=once)

    monkeypatch.setattr(compression, "compress", counted)
    path = "/assets/index-Ab12.js"
    tags = set()
    for encoding, decode in (
        ("gzip", gzip.decompress),
        ("zstd", zstd.decompress),
        ("gzip", gzip.decompress),
    ):
        response, body = raw(assets, path, **{"Accept-Encoding": encoding})
        assert response.headers["content-encoding"] == encoding
        assert int(response.headers["content-length"]) == len(body) < len(SCRIPT) / 4
        assert decode(body) == SCRIPT
        assert response.headers["cache-control"] == ASSET_CACHE
        assert "immutable" in ASSET_CACHE
        assert response.headers["vary"] == "Accept-Encoding"
        assert response.headers["content-type"].startswith("text/javascript")
        tags.add(response.headers["etag"])
        unchanged, empty = raw(
            assets,
            path,
            **{
                "Accept-Encoding": encoding,
                "If-None-Match": response.headers["etag"],
            },
        )
        assert (unchanged.status_code, empty) == (304, b"")
        assert unchanged.headers["cache-control"] == ASSET_CACHE
    assert calls == ["gzip", "zstd"]
    plain, body = raw(assets, path, **{"Accept-Encoding": "identity"})
    assert body == SCRIPT and "content-encoding" not in plain.headers
    assert plain.headers["vary"] == "Accept-Encoding"
    tags.add(plain.headers["etag"])
    assert len(tags) == 3  # A cache never mixes two encodings up.


def test_ranges_small_files_and_images_stay_as_they_are(assets):
    accept = {"Accept-Encoding": "gzip, zstd"}
    part, body = raw(assets, "/assets/index-Ab12.js", Range="bytes=5-9", **accept)
    assert (part.status_code, body) == (206, SCRIPT[5:10])
    assert "content-encoding" not in part.headers
    for name in ("small-Cd34.js", "photo-Ef56.png"):
        response, _ = raw(assets, f"/assets/{name}", **accept)
        assert response.is_success and "content-encoding" not in response.headers
        assert response.headers["cache-control"] == ASSET_CACHE
    font, _ = raw(assets, "/assets/fonts/text.woff2", **accept)
    assert font.headers["cache-control"] == "public, max-age=2592000"
    assert assets.get("/assets/missing-Zz99.js").status_code == 404


def test_known_files_are_answered_without_searching_the_folder_again(
    assets, tmp_path, monkeypatch
):
    lookups = []
    original = StaticFiles.lookup_path

    def counted(self, path):
        lookups.append(path)
        return original(self, path)

    monkeypatch.setattr(StaticFiles, "lookup_path", counted)
    path, file = "/assets/small-Cd34.js", tmp_path / "small-Cd34.js"
    first = assets.get(path)
    again = assets.get(path)
    assert (first.content, again.content) == (b"1;", b"1;")
    assert again.headers == first.headers
    assert lookups == ["small-Cd34.js"]
    assert assets.post(path).status_code == 405
    # A changed file is served with its new content, length and tag.
    file.write_bytes(b"changed;")
    changed = assets.get(path, headers={"If-None-Match": first.headers["etag"]})
    assert (changed.status_code, changed.content) == (200, b"changed;")
    file.unlink()
    assert assets.get(path).status_code == 404
    file.mkdir()
    assert assets.get(path).status_code == 404
    # Other spellings of a name do not take more memory.
    lookups.clear()
    for odd in ("fonts/%2e%2e/", "%2e/", "/", "fonts/%2e%2e//%2e/", ""):
        assert assets.get(f"/assets/{odd}index-Ab12.js").content == SCRIPT
    assert lookups == ["index-Ab12.js"]
    # Nothing that was refused is remembered.
    (tmp_path.parent / "secret.txt").write_text("private")
    for _ in range(2):
        assert assets.get("/assets/%2e%2e/secret.txt").status_code == 404


def test_the_interface_page_is_read_again_only_when_it_changes(tmp_path, monkeypatch):
    file = tmp_path / "dist" / "index.html"
    page = InterfacePage(file)
    assert page.content() is None
    file.parent.mkdir()
    file.write_text("one")
    reads = []
    original = type(file).read_bytes

    def counted(self):
        reads.append(self)
        return original(self)

    monkeypatch.setattr(type(file), "read_bytes", counted)
    assert [page.content() for _ in range(3)] == [b"one"] * 3
    file.write_text("second")
    assert [page.content() for _ in range(3)] == [b"second"] * 3
    assert len(reads) == 2
    file.unlink()
    assert page.content() is None


@pytest.fixture
def api():
    app = FastAPI()
    app.add_middleware(JsonCompressionMiddleware)

    @app.get("/api/rows")
    async def rows():
        return JSONResponse(ROWS, headers={"ETag": '"7"', "Cache-Control": "no-store"})

    @app.get("/api/large")
    async def large():
        return JSONResponse({"text": "a stored name " * 20_000})

    @app.get("/api/small")
    async def small():
        return JSONResponse({"status": "ok"})

    @app.get("/api/encoded")
    async def encoded():
        content = gzip.compress(json.dumps(ROWS).encode())
        return Response(
            content,
            media_type="application/json",
            headers={"Content-Encoding": "gzip"},
        )

    @app.get("/api/stream")
    async def stream():
        async def body():
            yield b'{"rows": ['
            yield b"1," * 2000 + b"1]}"

        return StreamingResponse(body(), media_type="application/json")

    @app.get("/api/part")
    async def part():
        return Response(
            b"1" * 4000,
            206,
            media_type="application/json",
            headers={"Content-Range": "bytes 0-3999/9000"},
        )

    @app.get("/file")
    @app.get("/api/v1/books")
    async def stored():
        return JSONResponse(ROWS)

    @app.get("/api/image")
    async def image():
        return Response(b"x" * 4000, media_type="image/png")

    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("path", ["/api/rows", "/api/large"])
def test_json_answers_are_compressed(api, path):
    plain, expected = raw(api, path, **{"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    for encoding, decode in (("gzip", gzip.decompress), ("zstd", zstd.decompress)):
        response, body = raw(api, path, **{"Accept-Encoding": encoding})
        assert response.headers["content-encoding"] == encoding
        assert int(response.headers["content-length"]) == len(body) < len(expected) / 4
        assert decode(body) == expected
        assert response.headers["vary"] == "Accept-Encoding"
    if path == "/api/rows":
        # Settings use the ETag as a revision in If-Match, so it stays the same.
        assert plain.headers["etag"] == response.headers["etag"] == '"7"'


@pytest.mark.parametrize(
    "path",
    ["/api/small", "/api/stream", "/api/part", "/api/image", "/file", "/api/v1/books"],
)
def test_everything_else_passes_through_unchanged(api, path):
    plain = raw(api, path, **{"Accept-Encoding": "identity"})
    offered = raw(api, path, **{"Accept-Encoding": "gzip, zstd"})
    assert offered[1] == plain[1]
    assert "content-encoding" not in offered[0].headers


def test_encoded_answers_are_not_compressed_twice(api):
    response, body = raw(api, "/api/encoded", **{"Accept-Encoding": "gzip, zstd"})
    assert response.headers["content-encoding"] == "gzip"
    assert json.loads(gzip.decompress(body)) == ROWS
    ranged, _ = raw(
        api, "/api/rows", **{"Accept-Encoding": "gzip", "Range": "bytes=0-9"}
    )
    assert "content-encoding" not in ranged.headers


def test_app_compresses_listings_and_never_caches_missing_files(app_client):
    client, store, _, _ = app_client
    login(client)
    for index in range(40):
        store.create_folder("/", f"Folder {index}")
    response, body = raw(client, "/api/v1/nodes", **{"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["cache-control"] == "no-store"
    assert b"Folder 39" in gzip.decompress(body)
    font = client.get("/static/fonts/fraunces.woff2")
    assert font.headers["cache-control"] == "public, max-age=2592000"
    logo = client.get("/static/brand/favicon.svg")
    assert logo.headers["cache-control"] == "public, max-age=3600"
    missing = client.get("/static/fonts/missing.woff2")
    assert (missing.status_code, missing.headers["cache-control"]) == (404, "no-store")
    assert client.get("/").headers["cache-control"] == "no-store"

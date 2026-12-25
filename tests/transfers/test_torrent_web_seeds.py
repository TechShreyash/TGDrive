"""Offline tests for web-seed transfers through the loopback proxy."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest

from tgdrive.transfers import torrent
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.torrent_proxy import LoopbackValidatingProxy


async def _no_network(host, _port):
    raise AssertionError(f"unexpected lookup of {host}")


@pytest.mark.parametrize("sends,received", [(12, 12), (0, 0)])
async def test_tunnel_closes_only_when_both_directions_are_idle(sends, received):
    async def upstream(reader, writer):
        await reader.readline()
        for _ in range(sends):
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(0.05)
        await reader.read()
        writer.close()

    async def resolver(_host, _port):
        return ["127.0.0.1"]

    server = await asyncio.start_server(upstream, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with (
        server,
        LoopbackValidatingProxy(
            resolver=resolver, allow_private=True, relay_timeout_seconds=0.3
        ) as proxy,
    ):
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(f"CONNECT seed.example:{port} HTTP/1.1\r\n\r\n".encode())
        await reader.readuntil(b"\r\n\r\n")
        # The client sends one request, then only receives, like a TLS download.
        writer.write(b"GET\n")
        assert await asyncio.wait_for(reader.read(), 5) == b"x" * received
        writer.close()
        await writer.wait_closed()


@pytest.mark.parametrize(
    "path,range_header,status,body",
    [
        ("/5", "", b"200 OK", b"\0" * 5),
        ("/5", "bytes=1-3", b"206 Partial Content", b"\0" * 3),
        ("/5", "bytes=3-", b"206 Partial Content", b"\0" * 2),
        ("/5", "bytes=5-9", b"416 Range Not Satisfiable", None),
        ("/x", "", b"404 Not Found", None),
    ],
)
async def test_proxy_serves_padding_without_network_access(
    path, range_header, status, body
):
    async with LoopbackValidatingProxy(resolver=_no_network) as proxy:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        url = proxy.padding_url(5).removesuffix("/5") + path
        header = f"Range: {range_header}\r\n" if range_header else ""
        writer.write(f"GET {url} HTTP/1.1\r\n{header}\r\n".encode())
        response = await asyncio.wait_for(reader.read(), 3)
        writer.close()
        await writer.wait_closed()
    head, _, content = response.partition(b"\r\n\r\n")
    assert head.startswith(b"HTTP/1.1 " + status)
    if body is not None:
        assert content == body


async def test_only_padding_that_shares_a_wanted_piece_moves_to_the_proxy(
    tmp_path, monkeypatch
):
    seed = "https://seed.example/Collection"
    entries = [
        {b"length": 4, b"path": [b"one.txt"]},
        {b"length": 12, b"path": [b".pad", b"12"], b"attr": b"p"},
        {b"length": 6, b"path": [b"two.txt"]},
        {b"length": 10, b"path": [b".pad", b"10"], b"attr": b"p"},
        {b"length": 6, b"path": [b"three.txt"]},
    ]
    source = {
        b"info": {
            b"name": b"Collection",
            b"piece length": 16,
            b"pieces": b"x" * 60,
            b"files": entries,
        },
        b"url-list": [seed.encode()],
    }
    root = (tmp_path / "Collection").resolve()
    changed = []

    class Engine:
        proxy = LoopbackValidatingProxy()

        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addTorrent":
                return "gid"
            if method == "getFiles":
                return [
                    {
                        "path": str(root.joinpath(*map(bytes.decode, entry[b"path"]))),
                        "length": str(entry[b"length"]),
                        "uris": [{"uri": f"{seed}/{index}", "status": "waiting"}] * 2,
                    }
                    for index, entry in enumerate(entries)
                ]
            if method == "tellStatus":
                return {"pieceLength": "16"}
            if method == "changeUri":
                changed.append(params)

        async def wait(self, _gid, *, progress):
            root.mkdir()
            (root / "one.txt").write_bytes(b"1111")

    async def download(_url, directory, **_kwargs):
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    await torrent.download_torrent(
        "https://files.example/hybrid.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=AsyncMock(return_value=[0]),
    )
    # aria2 numbers files from 1; the second pad belongs to an unselected file.
    assert changed == [("gid", 2, [f"{seed}/1"], [Engine.proxy.padding_url(12)])]

"""Torrent intake tests use synthetic metadata and a fake downloader."""

import asyncio
import base64
import hashlib
import json
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import aiohttp
import pytest

from tgdrive.core import sizing
from tgdrive.transfers import torrent
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.worker_process import yielding


async def test_torrent_process_holds_workspace_lock_until_exit(tmp_path, monkeypatch):
    metadata_dir = tmp_path / "metadata"
    metadata_dir.mkdir()
    spawn = asyncio.create_subprocess_exec

    async def start_native_worker(_executable, *_options, **kwargs):
        return await spawn(
            sys.executable, "-c", "import time; time.sleep(60)", **kwargs
        )

    monkeypatch.setattr(torrent.shutil, "which", lambda _: "aria2c")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start_native_worker)
    engine = torrent._Aria2(metadata_dir, workspace=tmp_path)
    monkeypatch.setattr(engine, "call", AsyncMock())
    async with engine:
        with pytest.raises(BlockingIOError), torrent.lock_torrent_workspace(tmp_path):
            pytest.fail("The workspace can be deleted while the child is running")
    with torrent.lock_torrent_workspace(tmp_path):
        assert engine.process is not None
        assert engine.process.returncode is not None


@pytest.mark.parametrize(
    "status,code,retryable",
    [
        ("error", "2", True),
        ("error", "6", True),
        ("error", "9", False),
        ("error", "1", False),
        ("removed", "6", False),
    ],
)
async def test_only_known_aria2_transport_outcomes_are_retryable(
    tmp_path, status, code, retryable
):
    engine = torrent._Aria2(tmp_path)
    engine.call = AsyncMock(return_value={"status": status, "errorCode": code})
    with pytest.raises(torrent.TorrentError) as caught:
        await engine.wait("gid")
    assert isinstance(caught.value, torrent.TorrentTransportError) is retryable


@pytest.mark.parametrize("error", [TimeoutError(), aiohttp.ClientConnectionError()])
async def test_rpc_transport_failure_has_a_safe_typed_error(tmp_path, error):
    engine = torrent._Aria2(tmp_path)
    engine.url = "http://127.0.0.1/jsonrpc"

    def failed(*_args, **_kwargs):
        raise error

    engine.session = cast(aiohttp.ClientSession, SimpleNamespace(post=failed))
    with pytest.raises(
        torrent.TorrentTransportError, match="connection was interrupted"
    ):
        await engine.call("tellStatus", "gid")


async def test_no_peer_stall_is_reported_for_a_later_attempt(tmp_path, monkeypatch):
    engine = torrent._Aria2(tmp_path)
    engine.call = AsyncMock(return_value={"status": "active", "connections": "0"})
    clock = iter([0, 0, torrent.STALL_TIMEOUT + 1])
    monkeypatch.setattr(torrent, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    with pytest.raises(torrent.TorrentStalled, match="no progress for 5 minutes"):
        await engine.wait("gid")
    # aria2 can end a stalled download itself, just before TGDrive does.
    monkeypatch.setattr(torrent, "time", SimpleNamespace(monotonic=lambda: 0))
    engine = torrent._Aria2(tmp_path)
    engine.call = AsyncMock(return_value={"status": "error", "errorCode": "7"})
    with pytest.raises(torrent.TorrentStalled):
        await engine.wait("gid")
    method, _gid, fields = engine.call.await_args_list[-1].args
    assert method == "tellStatus" and "files" not in fields and "status" in fields


async def test_magnet_metadata_timeout_has_its_own_error(tmp_path, monkeypatch):
    class Engine:
        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            self.call = AsyncMock(return_value="gid")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def wait(self, _gid):
            raise torrent.TorrentStalled("stalled")

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    with pytest.raises(torrent.TorrentMetadataTimeout, match="within 5 minutes"):
        await torrent.download_torrent(
            "magnet:?xt=urn:btih:" + "a" * 40,
            tmp_path / "job",
            remote=cast(RemoteClient, SimpleNamespace(min_free_bytes=0)),
            cancel_event=asyncio.Event(),
            progress=AsyncMock(),
            admit=AsyncMock(),
        )


def test_long_names_are_staged_under_a_shorter_path():
    cyrillic = "\u0436" * 130 + ".mkv"
    assert torrent.staged_path("Album/short.mkv").as_posix() == "Album/short.mkv"
    first = torrent.staged_path(f"Album/{cyrillic}")
    second = torrent.staged_path(f"Album/Disc/{cyrillic}")
    assert first != second and first.suffix == ".mkv"
    assert all(len(part.encode()) <= 255 for part in first.parts)
    folder = torrent.staged_path("\u0436" * 130 + "/a.txt")
    assert folder.parts[0] == first.parts[0] and folder.suffix == ".txt"
    # A torrent cannot put its own file in the folder used for long names.
    with pytest.raises(torrent.TorrentError):
        torrent._name(first.parts[0].encode())


async def test_long_names_are_mapped_and_checked_at_their_staged_path(
    monkeypatch, tmp_path
):
    name = "\u0436" * 130 + ".mkv"
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 6, b"path": [name.encode()]},
        ]
    )
    staged = tmp_path / torrent.staged_path(f"Collection/{name}")
    options = {}

    class Engine:
        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addTorrent":
                options.update(params[2])
                return "gid"
            if method == "getFiles":
                return [
                    {"path": str(tmp_path / "Collection/one.txt"), "length": "4"},
                    {"path": str(staged), "length": "6"},
                ]

        async def wait(self, _gid, *, progress):
            staged.parent.mkdir()
            staged.write_bytes(b"222222")

    async def download(_url, directory, **_kwargs):
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    manifest = await torrent.download_torrent(
        "https://files.example/a.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=AsyncMock(return_value=[1]),
    )
    # The file that is not wanted can share a piece, so its name matters too.
    assert options["index-out"] == [f"2={staged.relative_to(tmp_path)}"]
    assert manifest.files[1].path == f"Collection/{name}"


def metadata(files=None) -> dict[bytes, object]:
    info = {
        b"name": b"Collection",
        b"piece length": 16,
        b"pieces": b"x" * 20,
    }
    if files is None:
        info[b"length"] = 4
    else:
        info[b"files"] = files
    return {b"info": info}


def test_nested_folder_manifest_retains_relative_paths():
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 5, b"path": [b"nested", b"two.txt"]},
        ]
    )
    manifest = torrent._manifest(torrent._decode(torrent._encode(source)))

    assert manifest.name == "Collection"
    assert manifest.is_folder
    assert manifest.total_size == 9
    assert manifest.files == (
        torrent.TorrentFile("Collection/one.txt", 4, 0),
        torrent.TorrentFile("Collection/nested/two.txt", 5, 1),
    )


def test_hybrid_torrent_omits_pad_file_and_validates_full_piece_length():
    # Total declared bytes = 4 + 12 (pad) + 6 = 22 -> ceil(22/16) = 2 pieces.
    # Retained selectable bytes = 4 + 6 = 10 -> ceil(10/16) = 1 piece.
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 12, b"path": [b".pad", b"12"], b"attr": b"p"},
            {b"length": 6, b"path": [b"two.txt"]},
        ]
    )
    info = cast(dict[bytes, object], source[b"info"])
    info[b"pieces"] = b"x" * 40
    manifest = torrent._manifest(torrent._decode(torrent._encode(source)))

    assert manifest.total_size == 10
    assert manifest.files == (
        torrent.TorrentFile("Collection/one.txt", 4, 0),
        torrent.TorrentFile("Collection/two.txt", 6, 2),
    )


def test_manifest_omits_zero_byte_files_and_preserves_original_indexes():
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 0, b"path": [b"empty_dir", b"placeholder.txt"]},
            {b"length": 6, b"path": [b"two.txt"]},
        ]
    )
    manifest = torrent._manifest(torrent._decode(torrent._encode(source)))

    assert manifest.total_size == 10
    assert manifest.files == (
        torrent.TorrentFile("Collection/one.txt", 4, 0),
        torrent.TorrentFile("Collection/two.txt", 6, 2),
    )


@pytest.mark.parametrize(
    "source",
    [
        metadata([{b"length": 0, b"path": [b"empty.txt"]}]),
        metadata(
            [
                {b"length": 0, b"path": [b"empty.txt"]},
                {b"length": 16, b"path": [b".pad", b"16"], b"attr": b"p"},
            ]
        ),
        {
            b"info": {
                b"name": b"empty.bin",
                b"length": 0,
                b"piece length": 16,
                b"pieces": b"x" * 20,
            }
        },
    ],
)
def test_rejects_torrent_with_no_non_empty_non_pad_files(source):
    with pytest.raises(torrent.TorrentError, match="at least one non-empty file"):
        torrent._manifest(source)


async def test_download_hybrid_torrent_sends_true_select_file_indexes(
    monkeypatch, tmp_path
):
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 12, b"path": [b".pad", b"12"], b"attr": b"p"},
            {b"length": 6, b"path": [b"two.txt"]},
        ]
    )
    info = cast(dict[bytes, object], source[b"info"])
    info[b"pieces"] = b"x" * 40
    options = {}

    class Engine:
        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addTorrent":
                options.update(params[2])
                return "gid"
            if method == "getFiles":
                root = (tmp_path / "Collection").resolve()
                return [
                    {"path": str(root / "one.txt"), "length": "4"},
                    {"path": str(root / ".pad" / "12"), "length": "12"},
                    {"path": str(root / "two.txt"), "length": "6"},
                ]

        async def wait(self, _gid, *, progress):
            (tmp_path / "Collection").mkdir()
            (tmp_path / "Collection/one.txt").write_bytes(b"1111")
            (tmp_path / "Collection/two.txt").write_bytes(b"222222")
            await progress(10, 10)

    async def download(_url, directory, **_kwargs):
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    async def admit(manifest):
        assert manifest.files == (
            torrent.TorrentFile("Collection/one.txt", 4, 0),
            torrent.TorrentFile("Collection/two.txt", 6, 2),
        )
        return [0, 1]

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    await torrent.download_torrent(
        "https://files.example/hybrid.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=admit,
    )
    assert options["select-file"] == "1,3"


async def test_download_with_omitted_zero_byte_file_sets_select_file(
    monkeypatch, tmp_path
):
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 0, b"path": [b"empty_dir", b"placeholder.txt"]},
            {b"length": 6, b"path": [b"two.txt"]},
        ]
    )
    options = {}

    class Engine:
        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addTorrent":
                options.update(params[2])
                return "gid"
            if method == "getFiles":
                root = (tmp_path / "Collection").resolve()
                return [
                    {"path": str(root / "one.txt"), "length": "4"},
                    {
                        "path": str(root / "empty_dir" / "placeholder.txt"),
                        "length": "0",
                    },
                    {"path": str(root / "two.txt"), "length": "6"},
                ]

        async def wait(self, _gid, *, progress):
            (tmp_path / "Collection").mkdir()
            (tmp_path / "Collection/one.txt").write_bytes(b"1111")
            (tmp_path / "Collection/two.txt").write_bytes(b"222222")
            await progress(10, 10)

    async def download(_url, directory, **_kwargs):
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    await torrent.download_torrent(
        "https://files.example/sparse.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=AsyncMock(return_value=None),
    )
    assert options["select-file"] == "1,3"


async def test_child_parser_preserves_original_file_indexes(tmp_path):
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 12, b"path": [b".pad", b"12"], b"attr": b"p"},
            {b"length": 0, b"path": [b"empty.txt"]},
            {b"length": 6, b"path": [b"two.txt"]},
        ]
    )
    info = cast(dict[bytes, object], source[b"info"])
    info[b"pieces"] = b"x" * 40
    raw = tmp_path / "source.torrent"
    raw.write_bytes(torrent._encode(source))

    manifest, _payload, _trackers, _private = await torrent._parse_metadata(
        raw, tmp_path / "sanitized.torrent"
    )
    assert manifest.total_size == 10
    assert manifest.files == (
        torrent.TorrentFile("Collection/one.txt", 4, 0),
        torrent.TorrentFile("Collection/two.txt", 6, 3),
    )


@pytest.mark.parametrize(
    "files",
    [
        [{b"length": 4, b"path": [b"..", b"escaped"]}],
        [{b"length": 4, b"path": [b"/absolute"]}],
        [{b"length": 4, b"path": [b"nested\\escape"]}],
        [{b"length": 4, b"path": [b"link"], b"attr": b"l"}],
        [{b"length": 0, b"path": [b"empty"]}],
        [
            {b"length": 4, b"path": [b"same"]},
            {b"length": 4, b"path": [b"SAME"]},
        ],
        [
            {b"length": 4, b"path": [b"same"]},
            {b"length": 4, b"path": [b"same", b"child"]},
        ],
        [
            {b"length": 4, b"path": [b"Folder", b"one"]},
            {b"length": 4, b"path": [b"folder", b"two"]},
        ],
    ],
)
def test_rejects_unsafe_or_unuploadable_files_before_download(files):
    with pytest.raises(torrent.TorrentError):
        torrent._manifest(metadata(files))


@pytest.mark.parametrize(
    "source",
    [
        b"degarbage",
        b"d1:ai1e1:ai2ee",
        b"d1:ai01ee",
        b"d1:al",
        b"d1:a99999:xe",
    ],
)
def test_rejects_malformed_bencode(source):
    with pytest.raises(torrent.TorrentError):
        torrent._decode(source)


def test_magnet_preserves_validated_web_seeds_and_drops_invalid_ones():
    source = (
        "magnet:?xt=urn:btih:"
        + "ab" * 20
        + "&tr=udp%3A%2F%2Ftracker.example%3A80%2Fannounce"
        + "&tr=https%3A%2F%2Ftracker.example%2Fannounce"
        + "&xs=http%3A%2F%2F127.0.0.1%2Fsecret"
        + "&ws=http%3A%2F%2F127.0.0.1%2Fprivate"
        + "&ws=ftp%3A%2F%2Fseed.example%2Ffile"
        + "&ws=https%3A%2F%2Fuser%3Apass%40seed.example%2Ffile"
        + "&ws=https%3A%2F%2Farchive.example%2Fdownload%2Fitem%2F"
    )
    magnet, trackers, web_seeds = torrent._magnet(source)

    assert magnet == (
        "magnet:?xt=urn:btih:"
        + "ab" * 20
        + "&ws=https%3A%2F%2Farchive.example%2Fdownload%2Fitem%2F"
    )
    assert trackers == [
        "udp://tracker.example:80/announce",
        "https://tracker.example/announce",
    ]
    assert web_seeds == ["https://archive.example/download/item/"]


async def test_download_magnet_carries_ws_web_seeds_into_add_torrent(
    monkeypatch, tmp_path
):
    source = metadata([{b"length": 4, b"path": [b"one.txt"]}])
    info_hash = hashlib.sha1(
        torrent._encode(source[b"info"]), usedforsecurity=False
    ).hexdigest()
    captured = {}

    class Engine:
        def __init__(self, directory, **_kwargs):
            self.directory = directory

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addUri":
                (self.directory / f"{info_hash}.torrent").write_bytes(
                    torrent._encode(source)
                )
                return "meta-gid"
            if method == "addTorrent":
                captured["sanitized"] = torrent._decode(base64.b64decode(params[0]))
                return "data-gid"
            if method == "getFiles":
                root = (tmp_path / "Collection").resolve()
                return [{"path": str(root / "one.txt"), "length": "4"}]

        async def wait(self, gid, progress=None):
            if gid == "data-gid":
                (tmp_path / "Collection").mkdir()
                (tmp_path / "Collection/one.txt").write_bytes(b"1111")
                if progress is not None:
                    await progress(4, 4)

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(), min_free_bytes=0)
    await torrent.download_torrent(
        f"magnet:?xt=urn:btih:{info_hash}&ws=https%3A%2F%2Farchive.example%2Fitem%2F",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=AsyncMock(return_value=[0]),
    )
    assert captured["sanitized"][b"url-list"] == [b"https://archive.example/item/"]
    cached_bytes = (tmp_path / ".tgdrive-torrent/source.torrent").read_bytes()
    cached = torrent._decode(cached_bytes)
    assert cached[b"url-list"] == [b"https://archive.example/item/"]


async def test_resolve_trackers_keeps_http_and_https_and_pins_udp(monkeypatch):
    answers = {
        "loopback.example": ["127.0.0.1"],
        "public.example": ["93.184.216.34"],
    }

    def resolve(host, port, **_kwargs):
        if host == "missing.example":
            raise OSError("no address")
        return [(2, 2, 17, "", (address, port)) for address in answers[host]]

    monkeypatch.setattr(torrent.socket, "getaddrinfo", resolve)

    result = await torrent._resolve_trackers(
        [
            "udp://missing.example:80/announce",
            "udp://loopback.example:80/announce",
            "udp://public.example:1337/announce",
            "http://tracker.example:6969/announce",
            "https://tracker.example/announce",
            "https://user:pass@tracker.example/announce",
            "http://127.0.0.1:8080/announce",
            "http://bad,tracker.example/announce",
            "ftp://ignored.example/announce",
            "http://tracker.example:6969/announce",
        ]
    )
    assert result == [
        "udp://93.184.216.34:1337/announce",
        "http://tracker.example:6969/announce",
        "https://tracker.example/announce",
    ]


async def test_hung_tracker_lookup_does_not_drop_healthy_trackers(monkeypatch):
    release = threading.Event()

    def resolve(host, port, **_kwargs):
        if host == "hung.example":
            release.wait(5)
        return [(2, 2, 17, "", ("93.184.216.34", port))]

    monkeypatch.setattr(torrent.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(torrent, "TRACKER_LOOKUP_SECONDS", 0.2)
    try:
        assert await torrent._resolve_trackers(
            ["udp://hung.example:1/announce", "udp://healthy.example:2/announce"]
        ) == ["udp://93.184.216.34:2/announce"]
    finally:
        release.set()


async def test_unsupported_trackers_do_not_use_up_the_tracker_limit():
    unsupported = [f"wss://{i}.example/" for i in range(torrent.MAX_TRACKERS)]
    healthy = "https://tracker.example/announce"
    assert await torrent._resolve_trackers([*unsupported, healthy]) == [healthy]
    tiers = [[value.encode()] for value in [*unsupported, healthy]]
    assert torrent._tracker_urls({b"announce-list": tiers}) == [healthy]


async def test_aria2_passes_loopback_proxy_flags_and_closes_proxy(
    tmp_path, monkeypatch
):
    metadata_dir = tmp_path / "metadata"
    metadata_dir.mkdir()
    captured_args: list[str] = []
    environment: dict[str, str] = {}
    process = SimpleNamespace(returncode=None, wait=AsyncMock())
    process.terminate = lambda: setattr(process, "returncode", -15)

    async def fake_spawn(*args, **kwargs):
        captured_args.extend(str(a) for a in args)
        environment.update(kwargs["env"])
        return process

    monkeypatch.setenv("ENCRYPTION_KEY", "not for the engine")

    monkeypatch.setattr(torrent.shutil, "which", lambda _: "aria2c")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    engine = torrent._Aria2(metadata_dir, workspace=tmp_path)
    monkeypatch.setattr(engine, "call", AsyncMock())

    async with engine:
        assert engine.proxy is not None
        assert engine.proxy.port is not None
        expected_proxy = f"http://127.0.0.1:{engine.proxy.port}"
        assert f"--http-proxy={expected_proxy}" in captured_args
        assert f"--https-proxy={expected_proxy}" in captured_args
        assert "--bt-exclude-tracker=*" in captured_args
        assert "--all-proxy=" in captured_args
        assert "--no-proxy=" in captured_args
    assert engine.proxy is None
    assert set(environment) <= {
        "PATH",
        "LANG",
        "HOME",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
    assert captured_args[:4] == list(yielding())
    assert "--core=0" in captured_args and "--split=8" in captured_args
    sizes = sizing.current()
    assert f"--disk-cache={sizes.torrent_write_cache}" in captured_args
    assert f"--bt-max-peers={sizes.torrent_peers}" in captured_args
    assert f"--listen-port={torrent.PEER_PORTS}" in captured_args


async def test_default_peer_upload_limit_yields_to_the_owners_limit(tmp_path):
    engine = torrent._Aria2(tmp_path)
    applied = {}

    async def call(method, *params):
        if method == "changeGlobalOption":
            applied.update(params[0])
        return applied

    engine.call = call
    await engine.set_bandwidth(None, None)
    assert applied == {
        "max-overall-upload-limit": str(2 * 1024 * 1024),
        "max-overall-download-limit": "0",
    }
    await engine.set_bandwidth(5_000_000, 7)
    assert applied["max-overall-upload-limit"] == "5000000"


def test_configured_peer_port_is_used_only_while_it_is_free():
    assert torrent._peer_ports(None) == torrent.PEER_PORTS
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert torrent._peer_ports(port) == torrent.PEER_PORTS
    assert torrent._peer_ports(port) == str(port)


async def test_known_peers_are_kept_for_the_next_torrent(tmp_path, monkeypatch):
    async def fake_spawn(*_args, **_kwargs):
        process = SimpleNamespace(returncode=None, wait=AsyncMock())
        process.terminate = lambda: setattr(process, "returncode", -15)
        return process

    monkeypatch.setattr(torrent.shutil, "which", lambda _: "aria2c")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_spawn)
    known = []
    for name in ("first", "second"):
        directory = tmp_path / name / "metadata"
        directory.mkdir(parents=True)
        engine = torrent._Aria2(directory, workspace=tmp_path / name)
        monkeypatch.setattr(engine, "call", AsyncMock())
        async with engine:
            table = directory / "dht.dat"
            known.append(table.read_bytes() if table.exists() else None)
            table.write_bytes(name.encode())
    assert known == [None, b"first"]
    assert (tmp_path / "dht.dat").read_bytes() == b"second"


def test_unsafe_peer_tables_are_ignored(tmp_path):
    target = tmp_path / "dht.dat"
    target.write_bytes(b"good")
    secret = tmp_path / "secret"
    secret.write_bytes(b"secret")
    link = tmp_path / "link"
    link.symlink_to(secret)
    large = tmp_path / "large"
    large.write_bytes(bytes(torrent.MAX_PEER_TABLE_BYTES + 1))
    empty = tmp_path / "empty"
    empty.touch()
    for source in (link, large, empty, tmp_path, tmp_path / "missing"):
        torrent._copy_peer_table(source, target)
    assert target.read_bytes() == b"good"
    assert not list(tmp_path.glob(".dht.dat.*"))


@pytest.mark.skipif(sys.platform != "linux", reason="Uses the Linux process files")
async def test_helper_processes_give_way_to_the_server():
    script = (
        "import os; print(os.getpid(), os.nice(0),"
        " open('/proc/self/oom_score_adj').read().strip())"
    )
    process = await asyncio.create_subprocess_exec(
        *yielding(sys.executable, "-c", script), stdout=asyncio.subprocess.PIPE
    )
    output, _ = await process.communicate()
    identity, niceness, score = map(int, output.split())
    # The same process ID means that stopping the helper still reaches it.
    assert identity == process.pid
    assert niceness >= 10 and score == 1000


async def test_child_preserves_validated_url_list_and_drops_invalid_seeds(tmp_path):
    source = metadata()
    source[b"url-list"] = [
        b"https://archive.example/pub/file.iso",
        b"http://127.0.0.1/private",
        b"http://user:pass@seed.example/file",
        b"ftp://seed.example/file",
        b"http://seed.example/ok",
    ]
    raw = tmp_path / "source.torrent"
    raw.write_bytes(torrent._encode(source))
    _manifest, payload, _trackers, _private = await torrent._parse_metadata(
        raw, tmp_path / "sanitized.torrent"
    )
    decoded = torrent._decode(payload)
    assert decoded == {
        b"info": source[b"info"],
        b"url-list": [
            b"https://archive.example/pub/file.iso",
            b"http://seed.example/ok",
        ],
    }


async def test_private_torrent_with_http_tracker_is_accepted(monkeypatch, tmp_path):
    source = metadata()
    info = cast(dict[bytes, object], source[b"info"])
    info[b"private"] = 1
    source[b"announce"] = b"https://private-tracker.example/announce"
    added_options: dict[str, object] = {}

    class Engine:
        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addTorrent":
                added_options.update(params[2])
                return "gid"
            if method == "getFiles":
                return [
                    {"path": str((tmp_path / "Collection").resolve()), "length": "4"}
                ]

        async def wait(self, _gid, *, progress):
            (tmp_path / "Collection").write_bytes(b"data")
            await progress(4, 4)

    async def download(_url, directory, **_kwargs):
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    await torrent.download_torrent(
        "https://files.example/private.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=AsyncMock(),
    )
    assert added_options["bt-tracker"] == "https://private-tracker.example/announce"


async def test_udp_trackers_skip_unsafe_hosts_and_pin_public_ipv4(monkeypatch):
    answers = {
        "loopback.example": ["127.0.0.1"],
        "mixed.example": ["93.184.216.34", "10.0.0.1"],
        "empty.example": [],
        "public.example": ["93.184.216.34"],
    }

    def resolve(host, port, **_kwargs):
        if host == "missing.example":
            raise OSError("no address")
        return [(2, 2, 17, "", (address, port)) for address in answers[host]]

    monkeypatch.setattr(torrent.socket, "getaddrinfo", resolve)

    assert await torrent._resolve_trackers(
        [
            "ftp://ignored.example/announce",
            "udp://loopback.example:80/announce",
            "udp://mixed.example:80/announce",
            "udp://empty.example:80/announce",
            "udp://missing.example:80/announce",
            "udp://public.example:1337/announce",
            "udp://public.example:1337/announce",
        ]
    ) == ["udp://93.184.216.34:1337/announce"]
    assert await torrent._resolve_trackers(["udp://loopback.example:80/announce"]) == []


async def test_cancellation_drains_worker_before_return(monkeypatch, tmp_path):
    started, stopped, cancel = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def blocked(*_args):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(torrent, "_download", blocked)
    task = asyncio.create_task(
        torrent.download_torrent(
            "magnet:?xt=urn:btih:" + "ab" * 20,
            tmp_path,
            remote=cast(RemoteClient, None),
            cancel_event=cancel,
            progress=AsyncMock(),
            admit=AsyncMock(),
        )
    )
    await started.wait()
    cancel.set()

    with pytest.raises(torrent.TorrentCancelled):
        await task
    assert stopped.is_set()


async def test_validates_and_admits_before_unpausing_payload(monkeypatch, tmp_path):
    calls, metadata_dir = [], None
    source = metadata()
    source[b"url-list"] = b"http://127.0.0.1/private"

    class Engine:
        def __init__(self, directory, *, workspace=None, bandwidth=None):
            nonlocal metadata_dir
            metadata_dir = directory

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            calls.append("stopped")

        async def call(self, method, *params):
            calls.append(method)
            if method == "addTorrent":
                sanitized = torrent._decode(base64.b64decode(params[0]))
                assert sanitized == {b"info": source[b"info"]}
                assert params[2]["pause"] == "true"
                return "gid"
            if method == "getFiles":
                return [
                    {"path": str((tmp_path / "Collection").resolve()), "length": "4"}
                ]

        async def wait(self, _gid, *, progress):
            (tmp_path / "Collection").write_bytes(b"data")
            await progress(4, 4)

    async def download(_url, directory, **kwargs):
        assert kwargs["max_bytes"] == torrent.MAX_METADATA_BYTES
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    async def admit(manifest):
        calls.append("admit")
        assert not (tmp_path / manifest.files[0].path).exists()

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    capacity = AsyncMock()
    manifest = await torrent.download_torrent(
        "https://files.example/source.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=admit,
        check_capacity=capacity,
    )

    assert [call.args[0] for call in capacity.await_args_list] == [
        torrent.MAX_METADATA_BYTES,
        torrent.MAX_SANITIZED_BYTES,
        len(torrent._encode({b"info": source[b"info"]})),
        0,
    ]
    assert manifest.total_size == 4
    assert calls == ["admit", "addTorrent", "getFiles", "unpause", "stopped"]
    assert metadata_dir is not None
    assert not Path(metadata_dir).exists()

    capacity.reset_mock()
    retried = await torrent.download_torrent(
        "https://files.example/expired.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=AsyncMock(),
        check_capacity=capacity,
    )
    assert [call.args[0] for call in capacity.await_args_list] == [
        torrent.MAX_SANITIZED_BYTES,
        len(torrent._encode({b"info": source[b"info"]})),
        0,
    ]
    assert retried.info_hash == manifest.info_hash
    remote.download.assert_awaited_once()


async def test_downloader_shutdown_waits_for_process_and_closes_rpc():
    process = SimpleNamespace(returncode=None, wait=AsyncMock())
    process.terminate = lambda: setattr(process, "returncode", -15)
    engine = torrent._Aria2(Path("unused"))
    engine.process = cast(asyncio.subprocess.Process, process)
    engine.session = cast(aiohttp.ClientSession, SimpleNamespace(close=AsyncMock()))

    await engine.__aexit__(None, None, None)

    process.wait.assert_awaited_once()
    assert engine.session is not None
    cast(AsyncMock, engine.session.close).assert_awaited_once()


async def test_selected_files_are_the_only_ones_aria2c_downloads(monkeypatch, tmp_path):
    source = metadata(
        [
            {b"length": 4, b"path": [b"one.txt"]},
            {b"length": 5, b"path": [b"two.txt"]},
            {b"length": 6, b"path": [b"three.txt"]},
        ]
    )
    options = {}

    class Engine:
        def __init__(self, _directory, *, workspace=None, bandwidth=None):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        async def call(self, method, *params):
            if method == "addTorrent":
                options.update(params[2])
                return "gid"
            if method == "getFiles":
                root = (tmp_path / "Collection").resolve()
                return [
                    {"path": str(root / name), "length": str(size)}
                    for name, size in (("one.txt", 4), ("two.txt", 5), ("three.txt", 6))
                ]

        async def wait(self, _gid, *, progress):
            # aria2c leaves unselected files absent; only chosen ones are checked.
            (tmp_path / "Collection").mkdir()
            (tmp_path / "Collection/one.txt").write_bytes(b"1111")
            (tmp_path / "Collection/three.txt").write_bytes(b"333333")
            await progress(10, 10)

    async def download(_url, directory, **_kwargs):
        path = directory / "source.torrent"
        path.write_bytes(torrent._encode(source))
        return SimpleNamespace(path=path)

    async def admit(_manifest):
        return [2, 0]

    monkeypatch.setattr(torrent, "_Aria2", Engine)
    remote = SimpleNamespace(download=AsyncMock(side_effect=download), min_free_bytes=0)
    await torrent.download_torrent(
        "https://files.example/source.torrent",
        tmp_path,
        remote=cast(RemoteClient, remote),
        cancel_event=asyncio.Event(),
        progress=AsyncMock(),
        admit=admit,
    )
    assert options["select-file"] == "1,3"


async def test_retry_progress_counts_verified_pieces_instead_of_restarting(tmp_path):
    engine = torrent._Aria2(tmp_path)
    states = iter(
        [
            # Re-hashing pieces kept from the failed attempt.
            {"status": "active", "completedLength": "0", "verifiedLength": "600"},
            {"status": "complete", "completedLength": "1000", "totalLength": "1000"},
        ]
    )

    async def call(method, *params):
        return next(states)

    engine.call = call
    seen = []

    async def progress(current, total):
        seen.append(current)

    original = asyncio.sleep
    torrent.asyncio.sleep = AsyncMock()
    try:
        await engine.wait("gid", progress=progress)
    finally:
        torrent.asyncio.sleep = original
    assert seen == [600, 1000]


@pytest.mark.parametrize(
    "limit,value,source,match",
    [
        ("MAX_CONTAINERS", 3, b"d1:al" + b"le" * 3 + b"ee", "container limit"),
        ("MAX_TOKENS", 5, b"d1:ali1ei2ei3eee", "token limit"),
        ("MAX_CONTAINER_ITEMS", 2, b"d1:ali1ei2ei3eee", "container entries"),
        ("MAX_SANITIZED_BYTES", 4, b"d1:a5:12345e", "byte limit"),
        ("MAX_VALUE_BYTES", 9, b"d1:a4:12341:b4:5678e", "byte limit"),
    ],
)
def test_decoded_budgets_reject_before_next_allocation(
    monkeypatch, limit, value, source, match
):
    monkeypatch.setattr(torrent, limit, value)
    with pytest.raises(torrent.TorrentError, match=match):
        torrent._decode(source)


def test_torrent_path_components_are_bounded_before_folder_expansion(monkeypatch):
    monkeypatch.setattr(torrent, "MAX_PATH_COMPONENTS", 3)
    with pytest.raises(torrent.TorrentError, match="component limit"):
        torrent._manifest(
            metadata(
                [
                    {b"length": 4, b"path": [b"one"]},
                    {b"length": 5, b"path": [b"two"]},
                ]
            )
        )


async def test_child_returns_only_bounded_sanitized_metadata(tmp_path, monkeypatch):
    source = metadata()
    source[b"url-list"] = b"http://127.0.0.1/private"
    source[b"announce"] = b"udp://tracker.example:80/announce"
    raw = tmp_path / "source.torrent"
    raw.write_bytes(torrent._encode(source))
    expected = torrent._manifest(source)
    sanitized = torrent._encode({b"info": source[b"info"]})

    def no_parent_decode(_data):
        pytest.fail("The parent must never reconstruct the raw metadata graph.")

    monkeypatch.setattr(torrent, "_decode", no_parent_decode)
    actual, payload, trackers, private = await torrent._parse_metadata(
        raw, tmp_path / "sanitized.torrent"
    )
    assert actual == expected
    assert payload == sanitized
    assert trackers == ["udp://tracker.example:80/announce"]
    assert private is False
    assert raw.read_bytes() == torrent._encode(source)


async def test_child_rejects_container_expansion_without_producing_metadata(tmp_path):
    raw = tmp_path / "hostile.torrent"
    raw.write_bytes(b"d1:al" + b"le" * torrent.MAX_CONTAINERS + b"ee")
    output = tmp_path / "sanitized.torrent"
    with pytest.raises(torrent.TorrentError, match="container limit"):
        await torrent._parse_metadata(raw, output)
    assert not output.exists()


async def test_child_rechecks_serialized_limit_for_cached_or_magnet_metadata(tmp_path):
    raw = tmp_path / "source.torrent"
    with raw.open("wb") as source:
        source.truncate(torrent.MAX_METADATA_BYTES + 1)
    output = tmp_path / "sanitized.torrent"
    with pytest.raises(torrent.TorrentError, match="256 MiB"):
        await torrent._parse_metadata(raw, output)
    assert not output.exists()


async def test_rpc_size_bound_covers_exact_body_and_sends_checked_bytes(
    tmp_path, monkeypatch
):
    engine = torrent._Aria2(tmp_path)
    engine.url = "http://127.0.0.1/jsonrpc"
    sent = []

    class Response:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        def raise_for_status(self):
            pass

        async def json(self):
            return {"result": "gid"}

    def post(_url, **kwargs):
        sent.append(kwargs)
        return Response()

    engine.session = cast(aiohttp.ClientSession, SimpleNamespace(post=post))
    arguments = ["encoded", [], {"dir": "/é", "pause": "true"}]
    expected = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "aria2.addTorrent",
            "params": [f"token:{engine.secret}", *arguments],
        },
        separators=(",", ":"),
    ).encode()
    monkeypatch.setattr(torrent, "MAX_RPC_BYTES", len(expected))
    assert await engine.call("addTorrent", *arguments) == "gid"
    assert sent == [{"data": expected, "headers": {"Content-Type": "application/json"}}]
    monkeypatch.setattr(torrent, "MAX_RPC_BYTES", len(expected) - 1)
    with pytest.raises(torrent.TorrentError, match="RPC request limit"):
        await engine.call("addTorrent", *arguments)
    assert len(sent) == 1


async def test_parser_kills_and_reaps_child_after_repeated_cancellation(
    monkeypatch, tmp_path
):
    reading, stopping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def readline():
        reading.set()
        await asyncio.Event().wait()

    async def wait():
        stopping.set()
        await release.wait()

    process = SimpleNamespace(
        stdout=SimpleNamespace(readline=readline, read=AsyncMock(return_value=b"")),
        returncode=None,
        wait=wait,
    )
    process.kill = lambda: setattr(process, "returncode", -9)
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    task = asyncio.create_task(
        torrent._parse_metadata(tmp_path / "in", tmp_path / "out")
    )
    await reading.wait()
    task.cancel()
    await stopping.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.returncode == -9


async def test_parser_owns_child_even_if_cancelled_during_spawn(monkeypatch, tmp_path):
    starting, release = asyncio.Event(), asyncio.Event()
    process = SimpleNamespace(returncode=None, stdout=None, wait=AsyncMock())
    process.kill = lambda: setattr(process, "returncode", -9)

    async def launch(*_args, **_kwargs):
        starting.set()
        await release.wait()
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    task = asyncio.create_task(
        torrent._parse_metadata(tmp_path / "in", tmp_path / "out")
    )
    await starting.wait()
    task.cancel()
    await asyncio.sleep(0)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert process.returncode == -9
    process.wait.assert_awaited_once()


async def test_parser_rejects_oversized_child_response(monkeypatch, tmp_path):
    monkeypatch.setattr(torrent, "MAX_MANIFEST_BYTES", 64)
    output = asyncio.StreamReader()
    output.feed_data(b"x" * 65 + b"\n")
    output.feed_eof()
    process = SimpleNamespace(stdout=output, returncode=None, wait=AsyncMock())
    process.kill = lambda: setattr(process, "returncode", -9)
    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", AsyncMock(return_value=process)
    )
    with pytest.raises(torrent.TorrentError, match="invalid response"):
        await torrent._parse_metadata(tmp_path / "in", tmp_path / "out")
    assert process.returncode == -9
    process.wait.assert_awaited_once()


async def test_metadata_capacity_rejected_before_downloader_or_network(
    tmp_path, monkeypatch
):
    engine = AsyncMock()
    monkeypatch.setattr(torrent, "_Aria2", engine)
    remote = SimpleNamespace(download=AsyncMock(), min_free_bytes=0)
    capacity = AsyncMock(side_effect=torrent.TorrentError("Backing storage is full."))
    with pytest.raises(torrent.TorrentError, match="Backing storage"):
        await torrent.download_torrent(
            "https://files.example/source.torrent",
            tmp_path,
            remote=cast(RemoteClient, remote),
            cancel_event=asyncio.Event(),
            progress=AsyncMock(),
            admit=AsyncMock(),
            check_capacity=capacity,
        )
    capacity.assert_awaited_once_with(torrent.MAX_METADATA_BYTES)
    engine.assert_not_called()
    remote.download.assert_not_awaited()


async def test_child_bounds_sanitized_output_before_parent_reads_it(tmp_path):
    # One byte string fits its own budget; dictionary framing pushes info over
    # the independent sanitized-output limit.
    source = metadata()
    pieces = torrent.MAX_SANITIZED_BYTES // 20
    info = cast(dict[bytes, object], source[b"info"])
    info[b"pieces"] = b"x" * (pieces * 20)
    info[b"length"] = pieces
    info[b"piece length"] = 1
    raw = tmp_path / "source.torrent"
    raw.write_bytes(torrent._encode(source))
    output = tmp_path / "sanitized.torrent"
    with pytest.raises(torrent.TorrentError, match="Sanitized torrent metadata"):
        await torrent._parse_metadata(raw, output)
    assert not output.exists()

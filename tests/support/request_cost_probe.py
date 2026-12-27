"""Measure the event-loop time of one page request and of one streamed MiB.

One Python process has one event loop, so its time per request decides how many
people a server can take. This probe calls the real ASGI app in this process. It
opens no socket and uses synthetic Telegram accounts and an in-memory catalog:

    .venv/bin/python -m tests.support.request_cost_probe
    .venv/bin/python -m tests.support.request_cost_probe --only pages --requests 5000

``loop_us`` counts only processor time of the event-loop thread. Worker threads
(database reads, decryption) are in ``process_us``. Compare two versions on the
same quiet machine; the numbers of two machines cannot be compared.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

import uvloop

from tests.media.test_pooled_media import account
from tests.media.test_telegram_cache import message
from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import new_store
from tgdrive.core import encryption
from tgdrive.core.security import SESSION_COOKIE
from tgdrive.media.media_policy import MediaCachePolicy
from tgdrive.media.media_reader import BLOCK, MediaReadCache, set_media_cache_for
from tgdrive.media.preloading import PreloadManager
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.telegram.clients import TelegramMessage
from tgdrive.transfers.bandwidth import FileBandwidth
from tgdrive.web import app as app_module

PAGES = (
    ("/", ""),
    ("/assets/main.js", ""),
    ("/assets/font.woff2", ""),
    ("/api/v1/session", ""),
    ("/api/v1/status", ""),
    ("/api/v1/nodes", "parent_id=/&limit=100"),
    ("/api/v1/recent", "limit=50"),
    ("/api/v1/search", "q=file&limit=50"),
    ("/api/v1/jobs", ""),
)
FILES = 100


class ProbeRuntime(FakeRuntime):
    bandwidth: FileBandwidth
    media_cache: MediaReadCache


class ProbeApp:
    """The real app over synthetic resources, with one signed-in owner."""

    def __init__(self, directory: Path, *, blocks: int, memory_blocks: int) -> None:
        settings = make_settings(directory)
        settings.resolved_cache_dir.mkdir(parents=True)
        settings.resolved_data_dir.mkdir(parents=True)
        encryption.configure(settings.encryption_key)
        size = blocks * BLOCK
        plain = b"".join(index.to_bytes(4, "big") * (BLOCK // 4) for index in range(64))
        plain = (plain * (blocks // 64 + 1))[:size]
        nonce = encryption.new_nonce()
        self.plain, self.blocks = plain, blocks
        stored = encryption.crypt(nonce, 0, plain)
        clients = [account(f"probe-{index}", stored) for index in range(3)]
        for client in clients:

            def bound(_channel, message_ids, owner=client):
                native = message(1, size)
                native.id = message_ids
                return TelegramMessage(owner, native)

            client.get_messages = AsyncMock(side_effect=bound)
        store = new_store(directory / "store")
        self.file = store.add_file(
            "/",
            "movie.mp4",
            77,
            size,
            parts=[
                {
                    "index": 0,
                    "offset": 0,
                    "size": size,
                    "message_id": 77,
                    "document_id": 1,
                    "nonce": nonce,
                    "sha256": hashlib.sha256(plain).hexdigest(),
                }
            ],
        )["id"]
        for index in range(FILES):
            store.add_file("/", f"file {index:04}.bin", 1000 + index, 4096)
        self.runtime = runtime = ProbeRuntime(store)
        runtime.bandwidth = FileBandwidth()
        media = directory / "media"
        self.pool = runtime.pool = ClientPool(
            clients, media_cache_dir=media, media_per_bot=4
        )
        self.pool.bandwidth = runtime.bandwidth
        policy = MediaCachePolicy(
            memory_max_bytes=memory_blocks * BLOCK,
            disk_max_bytes=2 * size,
            min_free_bytes=0,
        )
        self.cache = runtime.media_cache = MediaReadCache(media, policy)
        set_media_cache_for(self.pool, self.cache)
        runtime.preloads = PreloadManager(self.pool, cache=self.cache, policy=policy)
        built = directory / "website" / "dist"
        (built / "assets").mkdir(parents=True)
        (built / "index.html").write_text("<!doctype html>" + "<p>page</p>" * 250)
        (built / "assets" / "main.js").write_text("export const value = 1;" * 5000)
        (built / "assets" / "font.woff2").write_bytes(bytes(40_000))
        with patch.object(app_module, "WEBSITE_DIR", directory / "website"):
            self.app = app_module.create_app(settings, runtime=runtime)
        self.cookie = f"{SESSION_COOKIE}={self.app.state.sessions.create()}".encode()

    async def request(self, path: str, query: str = "", *extra) -> tuple[int, int]:
        scope = {
            "type": "http",
            "http_version": "1.1",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query.encode(),
            "root_path": "",
            "headers": [
                (b"host", b"probe.invalid"),
                (b"user-agent", b"Mozilla/5.0 (X11; Linux x86_64) Probe/1.0"),
                (b"accept", b"application/json"),
                (b"accept-encoding", b"gzip, deflate, br, zstd"),
                (b"cookie", self.cookie),
                *extra,
            ],
            "server": ("probe.invalid", 443),
            "client": ("192.0.2.1", 1),
            "state": {},
        }
        status = delivered = 0
        asked = False

        async def receive() -> dict[str, object]:
            nonlocal asked
            if asked:
                await asyncio.Event().wait()
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(event) -> None:
            nonlocal status, delivered
            if event["type"] == "http.response.start":
                status = event["status"]
            else:
                delivered += len(event.get("body", b""))

        await self.app(scope, receive, send)
        return status, delivered

    async def watch(self, start: int, length: int, *, whole: bool = False) -> None:
        query = urlencode({"path": "/" + self.file})
        extra = () if whole else ((b"range", f"bytes={start}-{start + length - 1}"),)
        status, delivered = await self.request(
            "/file", query, *((name, value.encode()) for name, value in extra)
        )
        if status not in {200, 206} or delivered != length:
            raise AssertionError((status, delivered, length))


async def measured(call, count: int, *, together: int = 1) -> dict[str, float]:
    """Run ``call(index)`` ``count`` times, ``together`` at once."""
    numbers = iter(range(count))

    async def work() -> None:
        for number in numbers:
            await call(number)

    wall, loop, process = time.perf_counter(), time.thread_time(), time.process_time()
    await asyncio.gather(*(work() for _ in range(together)))
    return {
        "loop_us": (time.thread_time() - loop) / count * 1e6,
        "process_us": (time.process_time() - process) / count * 1e6,
        "wall_us": (time.perf_counter() - wall) / count * 1e6,
    }


async def best(call, count: int, *, together: int = 1, rounds: int = 8) -> dict:
    """The fastest of several rounds, which other programs disturbed least."""
    results = [await measured(call, count, together=together) for _ in range(rounds)]
    return {name: round(min(row[name] for row in results), 1) for name in results[0]}


async def pages(probe: ProbeApp, requests: int) -> dict[str, dict]:
    store = probe.runtime.store
    # The fixture database is slower than MongoDB, so its answers are kept: the
    # numbers are TGDrive's own work around one database read.
    for name in ("list_page", "list_recent", "search_page"):
        original = getattr(store, name)
        kept: dict[str, object] = {}

        def answer(*args, original=original, kept=kept, **kwargs):
            key = repr((args, kwargs))
            if key not in kept:
                kept[key] = original(*args, **kwargs)
            return kept[key]

        setattr(store, name, answer)
    for index in range(20):
        await probe.runtime.transfers.registry.create(
            "uploading", context={"name": f"upload {index}"}
        )
    report = {}
    for path, query in PAGES:

        async def call(_number, path=path, query=query) -> None:
            status, _ = await probe.request(path, query)
            if status != 200:
                raise AssertionError((path, status))

        await measured(call, 50)
        report[path] = await best(call, requests // 8)
    return report


async def streams(probe: ProbeApp, viewers: int, blocks: int) -> dict[str, dict]:
    report = {}
    size = probe.blocks * BLOCK

    async def ranges(number: int) -> None:
        await probe.watch(number % probe.blocks * BLOCK, BLOCK)

    async def player(number: int) -> None:
        await probe.watch(number % 8 * (size // 16), size // 2)

    async def download(_number: int) -> None:
        await probe.watch(0, size, whole=True)

    await measured(ranges, probe.blocks, together=8)
    await probe.cache.flush()
    for name, call, unit in (
        ("1 MiB ranges", ranges, 1),
        ("long ranges", player, probe.blocks // 2),
        ("whole file, with its checksum", download, probe.blocks),
    ):
        count = max(viewers, blocks // unit)
        row = await best(call, count, together=viewers, rounds=6)
        row = {key.replace("_us", "_us_per_mib"): v / unit for key, v in row.items()}
        row["mb_per_second"] = BLOCK / row["wall_us_per_mib"]
        report[name] = {key: round(value, 1) for key, value in row.items()}
    return report


async def main(args) -> dict:
    report: dict[str, dict] = {}
    # The in-memory catalog has no telemetry history; do not measure its warnings.
    logging.disable(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="tgdrive-cost-", dir=args.dir) as name:
        for label, memory in (("RAM", 256), ("disk", 0)):
            if label == "disk" and args.only == "pages":
                break
            directory = Path(name) / label
            directory.mkdir()
            probe = ProbeApp(directory, blocks=64, memory_blocks=memory)
            async with probe.app.router.lifespan_context(probe.app):
                await probe.pool.start()
                try:
                    if label == "RAM" and args.only != "streams":
                        report["pages"] = await pages(probe, args.requests)
                    if args.only != "pages":
                        report[f"streams from {label}"] = await streams(
                            probe, args.viewers, args.blocks
                        )
                finally:
                    await probe.runtime.preloads.close()
                    await probe.pool.stop()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", choices=("pages", "streams"))
    parser.add_argument("--requests", type=int, default=2500)
    parser.add_argument("--viewers", type=int, default=16)
    parser.add_argument("--blocks", type=int, default=1024)
    parser.add_argument("--dir", help="folder for the synthetic cache files")
    # The server uses the same event loop.
    print(json.dumps(uvloop.run(main(parser.parse_args())), indent=1))

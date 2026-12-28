"""The real rclone against the real application, with a synthetic Telegram account.

These tests need the ``rclone`` program and use the settings that the guide gives to
users. The two large ones also need ``scripts/with-test-mongo.sh``. Run them with
``-s`` to see how long each command takes.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import resource
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import new_store, register_test_backend
from tests.transfers.test_multipart_transfers import Ledger
from tests.web.test_webdav import StoredAccount
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient
from tgdrive.transfers.tasks import TransferRegistry
from tgdrive.transfers.uploads import CHUNK_SIZE, ResumableUploads
from tgdrive.web.app import create_app

RCLONE = shutil.which("rclone") or ""
GUIDE = Path(__file__).parents[2] / "docs/guides/webdav.md"
OLD, OLDER = 1_584_100_800, 1_500_000_000
SMALL_FILES, LARGE_FOLDER = 10_000, 20_000

pytestmark = pytest.mark.skipif(not RCLONE, reason="rclone is not installed")
needs_mongo = pytest.mark.skipif(
    os.environ.get("TGDRIVE_MONGO_TESTS") != "1",
    reason="The synthetic database is too slow for thousands of files",
)


class Drive:
    """The application on a local port, in its own thread and event loop."""

    def __init__(self, tmp_path: Path, monkeypatch: Any, options: dict) -> None:
        settings = make_settings(tmp_path)
        self.settings = settings.model_copy(
            update={"min_free_bytes": 0, "cookie_secure": False, **options}
        )
        self.tmp_path, self.monkeypatch = tmp_path, monkeypatch
        self.ledger: Ledger
        self.store: MongoStore
        self.manager: TransferManager
        self.keep_alive = 100
        self._loop: asyncio.AbstractEventLoop
        self._ready = threading.Event()
        self._failure: BaseException | None = None
        self._thread = threading.Thread(target=self._serve, daemon=True)

    # ------------------------------------------------------------ the server

    def start(self) -> None:
        self._thread.start()
        assert self._ready.wait(60), "The server did not start"
        if self._failure is not None:
            raise self._failure

    def stop(self) -> None:
        self.server.should_exit = True
        self._thread.join(60)
        assert not self._thread.is_alive()

    def _serve(self) -> None:
        try:
            asyncio.run(self._run())
        except BaseException as error:
            self._failure = error
            raise
        finally:
            self._ready.set()

    def _backend(self) -> Any:
        if os.environ.get("TGDRIVE_MONGO_TESTS") == "1":
            from tests.storage.test_mongodb import isolated_backend

            return isolated_backend(self.settings.resolved_data_dir)
        return nullcontext(None)

    async def _run(self) -> None:
        with self._backend() as backend:
            self.store = store = (
                new_store(self.tmp_path / "drive")
                if backend is None
                else MongoStore.create(
                    backend, storage_channel=self.settings.storage_channel
                )
            )
            runtime: Any = FakeRuntime(store)
            runtime.mongo = mongo = store.backend
            register_test_backend(self.monkeypatch, self.settings, mongo)
            self.ledger = Ledger()
            accounts = [StoredAccount(f"bot-{n}", self.ledger) for n in range(4)]
            runtime.pool = ClientPool(accounts)
            runtime.transfers = self.manager = TransferManager(
                settings=self.settings,
                pool=runtime.pool,
                store=store,
                registry=TransferRegistry(mongo=mongo.db.jobs, mongo_backend=mongo),
                remote=RemoteClient(),
            )
            self.manager.uploads = ResumableUploads(self.settings, self.manager)
            app = create_app(self.settings, runtime=runtime)
            await runtime.pool.start()
            self.server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=0,
                    access_log=False,
                    log_config=None,
                    timeout_keep_alive=self.keep_alive,
                    timeout_graceful_shutdown=5,
                )
            )
            serving = asyncio.create_task(self.server.serve())
            while not self.server.started and not serving.done():  # noqa: ASYNC110
                await asyncio.sleep(0.01)
            access = app.state.webdav
            await access.set_enabled(True)
            _, self.password = await access.create("rclone", read_only=False)
            self.port = self.server.servers[0].sockets[0].getsockname()[1]
            self._loop = asyncio.get_running_loop()
            self._ready.set()
            await serving
            await self.manager.close()
            await runtime.pool.stop()

    def run[T](self, work: Callable[[], Coroutine[Any, Any, T]]) -> T:
        return asyncio.run_coroutine_threadsafe(work(), self._loop).result(600)

    # ----------------------------------------------------------- the content

    def finish(self) -> None:
        """Wait until Telegram has everything."""

        async def finish() -> None:
            self.ledger.hold = False
            self.ledger.release.set()
            while tasks := [
                record.task
                for record in self.manager.registry.list()
                if record.task is not None and not record.task.done()
            ]:
                await asyncio.wait(tasks)

        self.run(finish)
        assert not self.unfinished()

    def unfinished(self) -> list[Any]:
        return [
            record.as_dict()
            for record in self.manager.registry.list()
            if str(record.status) != "completed"
        ]

    def sent(self) -> int:
        """How many files Telegram got so far."""
        return len(self.ledger.requests)

    def trash(self) -> list[str]:
        return sorted(row["name"] for row in self.store.list_trash().values())


class Rclone:
    def __init__(self, drive: Drive, home: Path) -> None:
        self.drive, self.home = drive, home
        home.mkdir()
        self.environment = {
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "RCLONE_CONFIG": str(home / "rclone.conf"),
        }
        # The command from the guide, so that users get what is tested here.
        guide = re.search(
            r"rclone config create tgdrive webdav(.*?)~~~", GUIDE.read_text(), re.S
        )
        assert guide is not None
        words = guide[1].replace("\\\n", " ").split()
        values = [
            word.replace("https://drive.example.com", self.address).replace(
                "APP_PASSWORD", drive.password
            )
            for word in words
        ]
        self("config", "create", "tg", "webdav", *values)

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.drive.port}"

    def __call__(
        self, *words: str | Path, status: int = 0, content: bytes | None = None
    ) -> str:
        """Run a command; its answer and its log."""
        command = [RCLONE, *map(str, words)]
        started = time.monotonic()
        done = subprocess.run(  # noqa: S603
            command,
            env=self.environment,
            input=content,
            capture_output=True,
            timeout=900,
            check=False,
        )
        text = (done.stdout + done.stderr).decode("utf-8", "replace")
        name = " ".join(str(word) for word in words if "APP" not in str(word))[:90]
        if words[0] != "config":
            print(f"{time.monotonic() - started:7.1f} s  rclone {name}")
        assert done.returncode == status, f"{done.returncode}: {text[-4000:]}"
        return text

    def sync(self, source: Path, target: str = "tg:Box", *flags: str) -> str:
        return self("sync", source, target, "-v", "--stats", "0", *flags)

    def equal(self, source: Path, target: str = "tg:Box", *flags: str) -> None:
        assert "0 differences found" in self("check", source, target, *flags)


@pytest.fixture
def options() -> dict[str, Any]:
    return {}


@pytest.fixture
def drive(tmp_path: Path, monkeypatch, options) -> Iterator[Drive]:
    keep_alive = options.pop("keep_alive", 100)
    drive = Drive(tmp_path, monkeypatch, options)
    drive.keep_alive = keep_alive
    drive.start()
    try:
        yield drive
    finally:
        drive.stop()


@pytest.fixture
def rclone(drive: Drive, tmp_path: Path) -> Rclone:
    return Rclone(drive, tmp_path / "home")


def write(path: Path, content: bytes = b"content", modified: int = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (modified, modified))
    return path


NAMES = [
    "Grüße ÄÖÜ ß.txt",
    "हिन्दी फ़ाइल.txt",
    "🎉 party 👩‍👩‍👧.txt",
    "100% + 50% #1 & more?.txt",
    "percent %20 %2F %zz.txt",
    "a+b c;d=e,f.txt",
    "'single' \"double\" `back`.txt",
    "[brackets] {braces} (1).txt",
    "ends with dots...",
    "..starts with dots",
    " starts with a space",
    "ends with a space ",
    "back\\slash.txt",
    "colon: star* pipe| <less>.txt",
    "tab\there.txt",
    "文件 日本語 한국어.txt",
    "no extension",
    "~tilde$",
    "x" * 200 + ".txt",
]


@pytest.fixture
def source(tmp_path: Path) -> Path:
    root = tmp_path / "source"
    for index, name in enumerate(NAMES):
        write(root / name, name.encode(), OLD + index)
    write(root / "empty.txt", b"")
    write(root / "Fotos & Söhne #1/deep/er/one.bin", b"\0")
    write(root / "large.bin", os.urandom(2 * CHUNK_SIZE + 12345), OLDER)
    (root / "empty folder/inside").mkdir(parents=True)
    return root


# ------------------------------------------------------------------- copy, sync


def test_a_copy_is_equal_and_a_second_one_sends_nothing(
    drive: Drive, rclone: Rclone, source: Path, tmp_path: Path
) -> None:
    drive.run(lambda: _hold(drive))
    rclone.sync(source, "tg:Box", "--create-empty-src-dirs", "--transfers", "8")
    for state in ("on its way to Telegram", "stored"):
        rclone.equal(source)  # By checksum.
        rclone.equal(source, "tg:Box", "--download")
        for flags in ([], ["--checksum"], ["--size-only"], ["--update"]):
            log = rclone.sync(source, "tg:Box", "--create-empty-src-dirs", *flags)
            assert "There was nothing to transfer" in log, (state, flags, log)
            assert "Updated modification time" not in log, (state, flags, log)
        drive.finish()
    back = tmp_path / "back"
    rclone("sync", "tg:Box", back, "--create-empty-src-dirs")
    listing = {
        path.relative_to(source).as_posix(): path.stat().st_mtime
        for path in source.rglob("*")
        if path.is_file()
    }
    assert {
        path.relative_to(back).as_posix(): path.stat().st_mtime
        for path in back.rglob("*")
        if path.is_file()
    } == listing
    assert (back / "empty folder/inside").is_dir()
    assert drive.trash() == []


async def _hold(drive: Drive) -> None:
    drive.ledger.hold = True
    drive.ledger.release = asyncio.Event()


@pytest.mark.parametrize("flags", [[], ["--checksum"], ["--update"]])
def test_sync_sends_exactly_what_changed(
    drive: Drive, rclone: Rclone, tmp_path: Path, flags: list[str]
) -> None:
    root = tmp_path / "source"
    for name in ("same", "changed", "dated", "deleted", "folder/x", "folder/y"):
        write(root / name, b"abcdef")
    rclone.sync(root)
    drive.finish()
    sent = drive.sent()

    write(root / "changed", b"ABCDEF", OLD + 60)  # The size stays the same.
    write(root / "dated", b"abcdef", OLD + 60)
    (root / "deleted").unlink()
    shutil.rmtree(root / "folder")
    log = rclone.sync(root, "tg:Box", *flags)
    drive.finish()
    assert drive.sent() == sent + 1
    rclone.equal(root)
    assert ("dated: Updated modification time" in log) == (
        not flags or flags == ["--update"]
    )
    assert "There was nothing to transfer" in rclone.sync(root, "tg:Box", *flags)
    assert "folder" not in rclone("lsf", "tg:Box")
    # Everything that sync removed or replaced is still in Trash.
    assert {"changed", "deleted", "folder"} <= set(drive.trash())


def test_renamed_files_are_not_sent_again(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    root = tmp_path / "source"
    for index in range(20):
        write(root / f"old/{index}.txt", b"text %d" % index, OLD + index)
    rclone.sync(root)
    drive.finish()
    sent = drive.sent()
    (root / "old").rename(root / "new name")
    log = rclone.sync(root, "tg:Box", "--track-renames")
    drive.finish()
    assert drive.sent() == sent and log.count("Renamed from") == 20
    rclone.equal(root)
    assert "There was nothing to transfer" in rclone.sync(root)


def test_backup_directory_and_moves_keep_dates(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    root = tmp_path / "source"
    write(root / "a.txt", b"one")
    write(root / "b.txt", b"two")
    rclone.sync(root)
    write(root / "a.txt", b"ONE", OLD + 60)
    (root / "b.txt").unlink()
    rclone.sync(root, "tg:Box", "--backup-dir", "tg:Older/today")
    assert rclone("cat", "tg:Older/today/a.txt") == "one"
    assert "2020-03-13 12:00:00" in rclone("lsl", "tg:Older/today/b.txt")
    rclone("moveto", "tg:Older/today", "tg:Archive/2020/03")
    rclone("moveto", "tg:Archive/2020/03/b.txt", "tg:Archive/ü #1.txt")
    assert "2020-03-13 12:00:00" in rclone("lsl", "tg:Archive/ü #1.txt")
    assert rclone("lsf", "-R", "--files-only", "tg:Archive").split("\n")[:2] == [
        "ü #1.txt",
        "2020/03/a.txt",
    ]
    assert drive.trash() == []
    drive.finish()
    rclone("purge", "tg:Archive")
    assert rclone("lsf", "tg:") == "Box/\nOlder/\n" and drive.trash() == ["Archive"]


def test_copies_inside_the_drive_send_nothing(
    drive: Drive, rclone: Rclone, source: Path
) -> None:
    rclone.sync(source)
    drive.finish()
    sent = drive.sent()
    log = rclone("copy", "tg:Box", "tg:Archive/Box", "-v", "--stats", "0")
    assert "server-side copy" in log
    rclone.equal(source, "tg:Archive/Box")
    log = rclone.sync(source, "tg:Archive/Box")
    assert "There was nothing to transfer" in log
    drive.finish()
    assert drive.sent() == sent


def test_both_sides_change(drive: Drive, rclone: Rclone, tmp_path: Path) -> None:
    root = tmp_path / "source"
    for name in ("a.txt", "b.txt", "c.txt", "Söhne/d.txt", "empty.txt"):
        write(root / name, b"" if name == "empty.txt" else name.encode())
    rclone("mkdir", "tg:Box")
    bisync = ("bisync", root, "tg:Box", "-v", "--workdir", tmp_path / "state")
    rclone(*bisync, "--resync")
    drive.finish()
    write(root / "a.txt", b"A.TXT", OLD + 60)
    write(root / "new here.txt", b"here")
    rclone("rcat", "tg:Box/new there.txt", content=b"there")
    rclone("deletefile", "tg:Box/b.txt")
    rclone("moveto", "tg:Box/c.txt", "tg:Box/Söhne/c.txt")
    rclone(*bisync)
    rclone.equal(root)
    names = {path.relative_to(root).as_posix() for path in root.rglob("*.txt")}
    assert names == {
        "a.txt",
        "empty.txt",
        "new here.txt",
        "new there.txt",
        "Söhne/c.txt",
        "Söhne/d.txt",
    }
    assert "No changes found" in rclone(*bisync)


def test_files_from_before_checksums_get_their_dates(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    root = tmp_path / "source"
    folder = drive.store.create_folder("/", "Box")
    for index in range(5):
        write(root / f"{index}.txt", b"12345")
        drive.store.add_file("/" + folder["id"], f"{index}.txt", 9000 + index, 5)
    log = rclone.sync(root, "tg:Box", "--refresh-times")
    assert log.count("Updated modification time") == 5 and drive.sent() == 0
    assert "There was nothing to transfer" in rclone.sync(root)
    # Without checksums rclone compares sizes and says so.
    assert "5 hashes could not be checked" in rclone("check", root, "tg:Box")


# -------------------------------------------------------------- other commands


@pytest.mark.parametrize("size", [0, 5, 200_000, 3 * CHUNK_SIZE + 7])
def test_streams_without_a_size(drive: Drive, rclone: Rclone, size: int) -> None:
    content = os.urandom(size)
    rclone("rcat", "tg:New/stream.bin", content=content)
    assert json.loads(rclone("lsjson", "tg:New"))[0]["Size"] == size
    drive.finish()
    local = drive.tmp_path / "copy.bin"
    rclone("copyto", "tg:New/stream.bin", local)
    assert local.read_bytes() == content


def test_about_touch_and_partial_reads(drive: Drive, rclone: Rclone) -> None:
    rclone("rcat", "tg:a.bin", content=bytes(range(200)))
    drive.finish()
    usage = json.loads(rclone("about", "tg:", "--json"))
    assert usage == {"total": 2**50 + 200, "used": 200, "free": 2**50}
    read = subprocess.run(  # noqa: S603
        [RCLONE, "cat", "tg:a.bin", "--offset", "10", "--count", "5"],
        env=rclone.environment,
        capture_output=True,
        check=True,
    )
    assert read.stdout == bytes(range(10, 15))
    rclone("touch", "tg:a.bin", "-t", "2001-02-03T04:05:06")
    rclone("touch", "tg:new.txt", "-t", "2001-02-03T04:05:06")
    for line in rclone("lsl", "tg:").strip().split("\n"):
        assert "2001-02-03 04:05:06" in line
    sums = rclone("md5sum", "tg:"), rclone("sha1sum", "tg:")
    assert "d41d8cd98f00b204e9800998ecf8427e  new.txt" in sums[0]
    assert "da39a3ee5e6b4b0d3255bfef95601890afd80709  new.txt" in sums[1]


def test_encrypted_remote(
    drive: Drive, rclone: Rclone, source: Path, tmp_path: Path
) -> None:
    values = ("remote=tg:Secret", "password=abc", "--obscure")
    rclone("config", "create", "secret", "crypt", *values)
    (source / ("x" * 200 + ".txt")).unlink()  # Encrypted names are longer.
    rclone.sync(source, "secret:")
    drive.finish()
    assert "There was nothing to transfer" in rclone.sync(source, "secret:")
    assert "0 differences found" in rclone("cryptcheck", source, "secret:")


# ------------------------------------------------------------- when things fail


@pytest.mark.parametrize("options", [{"max_file_size": 1000}])
def test_an_upload_that_fails_keeps_the_earlier_file(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    root = tmp_path / "source"
    write(root / "a.txt", b"old")
    rclone.sync(root)
    drive.finish()
    write(root / "a.txt", b"x" * 1001, OLD + 60)
    log = rclone("sync", root, "tg:Box", "--retries", "1", status=1)
    assert "larger than the limit" in log
    assert rclone("cat", "tg:Box/a.txt") == "old" and drive.trash() == []


def test_names_that_differ_only_in_capital_letters(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    root = tmp_path / "source"
    write(root / "Report.txt", b"first")
    rclone.sync(root)
    drive.finish()
    write(root / "report.txt", b"second")
    log = rclone("copy", root, "tg:Box", "--retries", "1", status=1)
    assert "capital letters" in log
    assert rclone("cat", "tg:Box/Report.txt") == "first" and drive.trash() == []


def test_more_files_than_the_queue_takes(
    drive: Drive, rclone: Rclone, tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(drive.manager.registry, "_max_entries", 20)
    drive.ledger.rpc_delay = 0.05
    root = tmp_path / "source"
    for index in range(150):
        write(root / f"{index % 7}/{index}.txt", b"text %d" % index)
    log = rclone.sync(root, "tg:Box", "--transfers", "16", "--retries", "1")
    assert "ERROR" not in log and log.count("Copied (new)") == 150
    drive.finish()
    rclone.equal(root)


@pytest.mark.parametrize("options", [{"staging_budget_bytes": 3 * CHUNK_SIZE}])
def test_more_bytes_than_the_upload_space(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    drive.ledger.rpc_delay = 0.2
    root = tmp_path / "source"
    for index in range(12):
        write(root / f"{index}.bin", os.urandom(CHUNK_SIZE + index))
    log = rclone.sync(root, "tg:Box", "--transfers", "4", "--retries", "1")
    assert "ERROR" not in log
    drive.finish()
    rclone.equal(root)


@pytest.mark.parametrize("options", [{"keep_alive": 0}])
def test_connections_that_end_after_each_answer(
    drive: Drive, rclone: Rclone, tmp_path: Path
) -> None:
    root = tmp_path / "source"
    for index in range(100):
        write(root / f"{index}.txt", b"text %d" % index)
    log = rclone.sync(root, "tg:Box", "--transfers", "8", "--retries", "1")
    assert log.count("Copied (new)") == 100
    drive.finish()
    rclone.equal(root)


# ------------------------------------------------------------------ large drives


@needs_mongo
def test_ten_thousand_small_files(drive: Drive, rclone: Rclone, tmp_path: Path) -> None:
    root = tmp_path / "source"
    for index in range(SMALL_FILES):
        write(root / f"{index % 100:02}/file {index}.txt", b"text %d" % index)
    fast = ("--transfers", "16", "--checkers", "16")
    started = time.monotonic()
    log = rclone.sync(root, "tg:Box", *fast, "--retries", "1")
    elapsed = time.monotonic() - started
    print(f"{SMALL_FILES / elapsed:7.0f} files each second")
    assert "ERROR" not in log
    drive.finish()
    assert "There was nothing to transfer" in rclone.sync(root, "tg:Box", *fast)
    rclone.equal(root, "tg:Box", *fast)
    for path in root.rglob("*.txt"):
        os.utime(path, (OLD + 60, OLD + 60))
    log = rclone.sync(root, "tg:Box", *fast)
    assert log.count("Updated modification time") == SMALL_FILES
    assert drive.sent() == SMALL_FILES
    shutil.rmtree(root)
    root.mkdir()
    rclone.sync(root, "tg:Box", *fast)
    assert rclone("lsf", "-R", "tg:Box") == ""


@needs_mongo
def test_a_folder_with_twenty_thousand_files(drive: Drive, rclone: Rclone) -> None:
    folder = drive.store.create_folder("/", "Large")
    facts = {
        "modified_at": "2020-03-13T12:00:00Z",
        "checksums": {"md5": "a" * 32, "sha1": "b" * 40},
    }
    first = drive.store.add_file("/" + folder["id"], "0.txt", 1, 1, **facts)
    [row] = drive.store.db.nodes.find({"_id": first["id"]})
    from tgdrive.storage.portable_catalog import PortableCatalog

    drive.store.db.nodes.insert_many(
        [
            row
            | {"_id": f"file-{index}", "message_id": index + 1}
            | PortableCatalog.name_fields(f"Grüße {index}.txt", "file")
            for index in range(1, LARGE_FOLDER)
        ]
    )
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    lines = rclone("lsf", "--format", "ptsh", "--hash", "SHA1", "tg:Large")
    grown = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
    print(f"{grown / 1024:7.0f} MB more memory at the most")
    assert lines.count("\n") == LARGE_FOLDER and lines.count("b" * 40) == LARGE_FOLDER
    assert grown < 64 * 1024

    assert "19999" in rclone("lsjson", "tg:Large/Grüße 19999.txt")

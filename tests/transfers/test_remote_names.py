"""A URL import shows the file's real name while it is still downloading."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from tests.transfers.test_multipart_transfers import dispose, manager_for, registry_for
from tests.transfers.test_multipart_transfers import mongo_backend as mongo_backend
from tests.transfers.test_remote import (
    PUBLIC_DNS,
    FakeResolver,
    FakeResponse,
    FakeSession,
)
from tgdrive.transfers.manager import TransferManager
from tgdrive.transfers.remote import RemoteClient, clean_filename
from tgdrive.transfers.tasks import TransferRecord, TransferStatus


@pytest.fixture
async def manager(tmp_path) -> AsyncIterator[TransferManager]:
    manager, _ = await manager_for(tmp_path)
    try:
        yield manager
    finally:
        await dispose(manager)


def source(*responses: FakeResponse, max_bytes: int = 100) -> RemoteClient:
    return RemoteClient(
        max_bytes=max_bytes,
        session=FakeSession(list(responses)),
        resolver=FakeResolver(PUBLIC_DNS),
    )


def held(headers: dict[str, str]) -> tuple[FakeResponse, asyncio.Event, asyncio.Event]:
    """A response whose first byte waits until the test releases it."""
    entered, release = asyncio.Event(), asyncio.Event()
    response = FakeResponse(200, headers=headers, chunks=[b"one"])
    read = response.content.read

    async def blocked(size: int = -1) -> bytes:
        entered.set()
        await release.wait()
        return await read(size)

    response.content.read = blocked
    return response, entered, release


async def finished(record: TransferRecord) -> TransferRecord:
    assert record.task is not None
    await record.task
    return record


def saved_name(tmp_path, record: TransferRecord) -> str | None:
    return registry_for(tmp_path).get(record.id).lifecycle.name


async def test_name_from_the_header_is_shown_and_saved_during_the_download(
    manager, tmp_path
):
    response, entered, release = held(
        {"Content-Length": "3", "Content-Disposition": 'attachment; filename="A.mkv"'}
    )
    manager.remote = source(response)
    record = await manager.start_remote(
        url="https://files.example/download?id=7", destination="/", filename=None
    )
    # Before the source answers, the link gives a first name.
    assert record.lifecycle.name == "download"
    await asyncio.wait_for(entered.wait(), 2)
    assert (record.phase, record.current) == ("downloading", 0)
    assert record.committed.lifecycle.name == "A.mkv"
    assert saved_name(tmp_path, record) == "A.mkv"
    release.set()
    await finished(record)
    assert record.status is TransferStatus.COMPLETED, record.error
    (item,) = manager.store.list_directory("/").values()
    assert item["name"] == "A.mkv"


async def test_name_after_a_redirect_survives_a_cancellation(manager, tmp_path):
    response, entered, _release = held({"Content-Length": "3"})
    manager.remote = source(
        FakeResponse(302, headers={"Location": "/files/Real%20name.iso"}), response
    )
    record = await manager.start_remote(
        url="https://files.example/get", destination="/", filename=None
    )
    await asyncio.wait_for(entered.wait(), 2)
    await manager.cancel_job(record.id)
    await finished(record)
    assert record.status is TransferStatus.CANCELLED
    assert saved_name(tmp_path, record) == "Real name.iso"


@pytest.mark.parametrize(
    ("response", "name"),
    [
        # The source never answered with a file, so the link names the import.
        (FakeResponse(404), "movie.mkv"),
        (
            FakeResponse(
                200,
                headers={
                    "Content-Length": "101",
                    "Content-Disposition": 'attachment; filename="../../big?.mkv"',
                },
            ),
            "big_.mkv",
        ),
    ],
    ids=["refused", "too-large-with-a-hostile-name"],
)
async def test_failed_imports_keep_a_safe_name(manager, tmp_path, response, name):
    manager.remote = source(response)
    record = await manager.start_remote(
        url="https://files.example/movie.mkv", destination="/", filename=None
    )
    await finished(record)
    assert record.status is TransferStatus.ERROR
    assert saved_name(tmp_path, record) == name


async def test_a_retry_asks_the_source_for_its_name_again(manager):
    manager.remote = source(FakeResponse(404))
    record = await finished(
        await manager.start_remote(
            url="https://files.example/get", destination="/", filename=None
        )
    )
    assert record.lifecycle.name == "get"
    manager.remote = source(
        FakeResponse(
            200,
            headers={
                "Content-Length": "3",
                "Content-Disposition": 'attachment; filename="Report.pdf"',
            },
            chunks=[b"one"],
        )
    )
    await finished(await manager.retry_job(record.id))
    assert record.status is TransferStatus.COMPLETED, record.error
    assert record.lifecycle.name == "Report.pdf"


async def test_a_chosen_name_is_kept_as_typed(manager):
    manager.remote = source(FakeResponse(404))
    record = await finished(
        await manager.start_remote(
            url="https://files.example/get",
            destination="/",
            filename="Report #1 100%25.pdf",
        )
    )
    manager.remote = source(
        FakeResponse(
            200,
            headers={
                "Content-Length": "3",
                "Content-Disposition": 'attachment; filename="other.bin"',
            },
            chunks=[b"one"],
        )
    )
    await finished(await manager.retry_job(record.id))
    (item,) = manager.store.list_directory("/").values()
    assert item["name"] == record.lifecycle.name == "Report #1 100%25.pdf"


async def test_a_link_without_a_name_is_called_a_url_import(manager):
    manager.remote = source(FakeResponse(404))
    record = await manager.start_remote(
        url="https://files.example/", destination="/", filename=None
    )
    assert record.lifecycle.name == "URL import"
    await finished(record)


def test_chosen_names_follow_the_same_safety_rules():
    assert clean_filename("..\\..\\CON.txt") == "_CON.txt"
    assert clean_filename("a/b:c\x00.txt ") == "b_c_.txt"
    assert clean_filename("..", "application/pdf") == "download.pdf"

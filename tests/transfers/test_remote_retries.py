"""Offline recovery for incomplete HTTP bodies, backoff and admission fairness."""

from __future__ import annotations

import asyncio
from typing import cast
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp.client_reqrep import ConnectionKey

from tests.transfers.test_remote import (
    PUBLIC_DNS,
    FakeResolver,
    FakeResponse,
    FakeSession,
)
from tests.transfers.test_remote_ranges import RangeSource, client_for
from tgdrive.transfers.remote import (
    RemoteCancelled,
    RemoteClient,
    RemoteHTTPError,
    RemoteRetriesExhausted,
    RemoteTimeout,
    UnsafeRemoteURL,
    source_retryable,
)


def client_for_responses(responses, monkeypatch, **kwargs):
    session = FakeSession(responses)
    client = RemoteClient(session=session, resolver=FakeResolver(PUBLIC_DNS), **kwargs)
    wait = AsyncMock()
    monkeypatch.setattr(client, "_wait_for_retry", wait)
    return client, session, wait


def broken_body():
    response = FakeResponse(200, headers={"Content-Length": "6"}, chunks=[b"old"])
    original = response.content.read
    calls = 0

    async def read(size):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise aiohttp.ClientPayloadError("body interrupted with a private URL")
        return await original(size)

    response.content.read = read
    return response


async def test_payload_failure_restarts_cleanly_and_publishes_only_complete_bytes(
    tmp_path, monkeypatch
):
    first = broken_body()
    second = FakeResponse(200, headers={"Content-Length": "6"}, chunks=[b"newnew"])
    client, session, wait = client_for_responses([first, second], monkeypatch)
    scheduled = []

    async def on_retry(attempt, delay, error, kept):
        assert kept == 0
        assert not list(tmp_path.iterdir())
        assert client.scheduler._tickets == []
        assert first.released
        scheduled.append((attempt, delay, type(error).__name__))

    result = await client.download(
        "https://files.example/book.epub", tmp_path, retry=on_retry
    )
    assert result.path.read_bytes() == b"newnew"
    assert scheduled == [(2, 2, "ClientPayloadError")]
    assert len(session.calls) == 2
    wait.assert_awaited_once()
    assert not list(tmp_path.glob("*.part"))


async def test_short_declared_body_also_recovers_without_a_payload_exception(
    tmp_path, monkeypatch
):
    client, _, _ = client_for_responses(
        [
            FakeResponse(200, headers={"Content-Length": "6"}, chunks=[b"old"]),
            FakeResponse(200, headers={"Content-Length": "6"}, chunks=[b"abcdef"]),
        ],
        monkeypatch,
    )
    result = await client.download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == b"abcdef"


async def test_retry_budget_exhausts_after_four_attempts_with_bounded_backoff(
    tmp_path, monkeypatch
):
    client, session, wait = client_for_responses(
        [broken_body() for _ in range(4)], monkeypatch
    )
    with pytest.raises(RemoteRetriesExhausted, match="after 4 attempts") as error:
        await client.download("https://files.example/a", tmp_path)
    assert isinstance(error.value.__cause__, aiohttp.ClientPayloadError)
    assert len(session.calls) == 4
    assert [call.args[0] for call in wait.await_args_list] == [2, 4, 8]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_temporary_http_errors_retry_and_respect_retry_after(
    tmp_path, monkeypatch, status
):
    client, session, wait = client_for_responses(
        [
            FakeResponse(status, headers={"Retry-After": "120"}),
            FakeResponse(200, headers={"Content-Length": "1"}, chunks=[b"x"]),
        ],
        monkeypatch,
    )
    result = await client.download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == b"x"
    assert len(session.calls) == 2
    assert wait.await_args is not None
    assert wait.await_args.args[0] == 120


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 501])
async def test_permanent_http_errors_do_not_retry(tmp_path, monkeypatch, status):
    client, session, wait = client_for_responses([FakeResponse(status)], monkeypatch)
    with pytest.raises(RemoteHTTPError):
        await client.download("https://files.example/a", tmp_path)
    assert len(session.calls) == 1
    wait.assert_not_awaited()


async def test_cancellation_during_backoff_stops_without_another_request(tmp_path):
    session = FakeSession([broken_body()])
    client = RemoteClient(session=session, resolver=FakeResolver(PUBLIC_DNS))
    cancel = asyncio.Event()
    scheduled = asyncio.Event()

    def on_retry(*_args):
        scheduled.set()

    task = asyncio.create_task(
        client.download(
            "https://files.example/a", tmp_path, cancel_event=cancel, retry=on_retry
        )
    )
    await asyncio.wait_for(scheduled.wait(), 3)
    cancel.set()
    with pytest.raises(RemoteCancelled):
        await asyncio.wait_for(task, 3)
    assert len(session.calls) == 1
    assert client.scheduler._tickets == []


async def test_total_timeout_includes_backoff_and_does_not_start_a_fresh_budget(
    tmp_path,
):
    from tgdrive.transfers.remote import RemoteTimeouts

    client = RemoteClient(
        session=FakeSession([broken_body()]),
        resolver=FakeResolver(PUBLIC_DNS),
        timeouts=RemoteTimeouts(total=0.1),
    )
    with pytest.raises(RemoteTimeout):
        await client.download("https://files.example/a", tmp_path)
    assert client.scheduler._tickets == []
    assert not list(tmp_path.iterdir())


async def test_broken_initial_response_is_completed_by_the_other_ranges(tmp_path):
    source = RangeSource()
    original = source.request

    async def request(*args, **kwargs):
        response = await original(*args, **kwargs)
        if "Range" not in kwargs["headers"] and source.full_requests == 1:

            async def broken_read(size):
                raise aiohttp.ClientPayloadError("initial range stream interrupted")

            response.content.read = broken_read
        return response

    source.request = request
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert source.full_requests == 1
    assert all(response.released for response in source.responses)
    assert not list(tmp_path.glob("*.part"))


class DroppingSource(RangeSource):
    """Serve ``data`` in one stream, ending every response after ``limit`` bytes."""

    def __init__(self, limit, *, failure=None):
        super().__init__(failure=failure)
        self.limit = limit

    async def request(self, method, url, **kwargs):
        response = await super().request(method, url, **kwargs)
        chunks = response.content.chunks
        if chunks:
            chunks.append(chunks.pop()[: self.limit])
        return response


def ranges_of(source):
    return [headers.get("Range") for _, headers in source.calls]


async def test_interrupted_single_stream_continues_from_the_received_bytes(
    tmp_path, monkeypatch
):
    source = DroppingSource(50)
    client = client_for(source)
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    kept, progress = [], []

    def on_retry(attempt, delay, error, bytes_kept):
        assert client.scheduler._tickets == []
        assert len(list(tmp_path.glob(".*.part"))) == 1
        kept.append((attempt, delay, bytes_kept))

    result = await client.download(
        "https://files.example/a",
        tmp_path,
        single_threaded=True,
        retry=on_retry,
        progress=lambda current, _total: progress.append(current),
    )
    assert result.path.read_bytes() == source.data
    assert ranges_of(source) == [None, "bytes=50-127", "bytes=100-127"]
    assert kept == [(2, 2, 50), (3, 4, 100)]
    assert progress == sorted(progress)
    assert [path.name for path in tmp_path.iterdir()] == ["a"]


@pytest.mark.parametrize("reply", ["new_version", "ignored", "other_size"])
async def test_changed_source_starts_again_instead_of_continuing(
    tmp_path, monkeypatch, reply
):
    def change(response):
        source.limit = 128
        source.data = b"n" * 128
        if reply == "new_version":
            response.headers["ETag"] = '"version-2"'
        elif reply == "ignored":
            response.status = 200
        else:
            response.headers["Content-Range"] = "bytes 50-127/129"

    source = DroppingSource(50, failure=change)
    client = client_for(source)
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    kept = []
    result = await client.download(
        "https://files.example/a",
        tmp_path,
        single_threaded=True,
        retry=lambda attempt, _delay, _error, count: kept.append((attempt, count)),
    )
    assert result.path.read_bytes() == b"n" * 128
    assert ranges_of(source) == [None, "bytes=50-127", None]
    # The restart that ranges caused is not one of the four attempts.
    assert kept == [(2, 50), (2, 0)]


async def test_new_data_starts_a_new_count_of_attempts(tmp_path, monkeypatch):
    monkeypatch.setattr("tgdrive.transfers.remote.RETRY_PROGRESS_BYTES", 10)
    source = DroppingSource(10)
    client = client_for(source)
    wait = AsyncMock()
    monkeypatch.setattr(client, "_wait_for_retry", wait)
    result = await client.download(
        "https://files.example/a", tmp_path, single_threaded=True
    )
    assert result.path.read_bytes() == source.data
    assert len(source.calls) == 13
    assert {call.args[0] for call in wait.await_args_list} == {2}


async def test_attempts_run_out_when_a_kept_file_gets_no_new_data(
    tmp_path, monkeypatch
):
    def unavailable(response):
        response.status = 503

    source = DroppingSource(50, failure=unavailable)
    client = client_for(source)
    wait = AsyncMock()
    monkeypatch.setattr(client, "_wait_for_retry", wait)
    with pytest.raises(RemoteRetriesExhausted):
        await client.download("https://files.example/a", tmp_path, single_threaded=True)
    assert [call.args[0] for call in wait.await_args_list] == [2, 4, 8]
    assert len(source.calls) == 4
    assert not list(tmp_path.iterdir())


async def test_long_wait_gives_up_the_received_bytes(tmp_path, monkeypatch):
    def throttled(response):
        if len(source.calls) == 2:
            response.status = 429
            response.headers["Retry-After"] = "3600"
            source.limit = 128

    source = DroppingSource(50, failure=throttled)
    client = client_for(source)
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    kept = []

    def on_retry(_attempt, delay, _error, count):
        kept.append((delay, count, len(list(tmp_path.iterdir()))))

    result = await client.download(
        "https://files.example/a", tmp_path, single_threaded=True, retry=on_retry
    )
    assert result.path.read_bytes() == source.data
    assert kept == [(2, 50, 1), (3600, 0, 0)]


@pytest.mark.parametrize("same_file", [True, False])
async def test_expired_link_is_renewed_from_the_owners_url(
    tmp_path, monkeypatch, same_file
):
    source = DroppingSource(50)
    served = source.request
    links = iter(["/file?key=1", "/file?key=2" if same_file else "/other?key=2"])
    requested = []

    async def request(method, url, **kwargs):
        ranged = "Range" in kwargs["headers"]
        requested.append((url.removeprefix("https://files.example"), ranged))
        if url.endswith("/start"):
            link = next(links, "/other?key=3")
            return FakeResponse(302, headers={"Location": link})
        if ranged and url.endswith("key=1"):
            source.limit = 128
            return FakeResponse(403)
        return await served(method, url, **kwargs)

    source.request = request
    client = client_for(source)
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    result = await client.download(
        "https://files.example/start", tmp_path, single_threaded=True
    )
    assert result.path.read_bytes() == source.data
    assert requested[:2] == [("/start", False), ("/file?key=1", False)]
    assert requested[2] == ("/file?key=1", True)
    if same_file:
        assert requested[3:] == [("/start", True), ("/file?key=2", True)]
    else:
        # Another path may be another file, even with the same version text.
        assert requested[3:5] == [("/start", True), ("/other?key=2", True)]
        assert requested[-1] == ("/other?key=3", False)


def test_unsafe_destinations_and_tls_failures_are_never_retryable():
    assert not source_retryable(UnsafeRemoteURL("blocked"))
    assert not source_retryable(
        aiohttp.ClientSSLError(cast(ConnectionKey, None), OSError("TLS error"))
    )


async def test_pipeline_publishes_retry_status_releases_staging_and_uploads_once(
    tmp_path, monkeypatch
):
    from tests.transfers.test_transfers import make_manager
    from tgdrive.transfers.background import BackgroundAdmission
    from tgdrive.transfers.tasks import TransferStatus

    manager, store, _transport, pool = await make_manager(tmp_path, max_size=100)
    admission = BackgroundAdmission()
    pool.background = admission
    client, session, _ = client_for_responses(
        [
            broken_body(),
            FakeResponse(200, headers={"Content-Length": "6"}, chunks=[b"abcdef"]),
        ],
        monkeypatch,
    )
    manager.remote = client
    observed = []

    async def waiting(delay, cancel_event):
        snapshot = record.as_dict()
        assert snapshot["phase"] == "source_retry_wait"
        assert snapshot["status"] == "running"
        assert snapshot["source_attempt"] == 2
        assert snapshot["source_max_attempts"] == 4
        assert snapshot["retry_at"] is not None
        assert snapshot["eta_seconds"] is None
        assert snapshot["error"] is None
        assert record.context["staging_size"] == record.context["staging_written"] == 0
        assert admission.active == 0
        assert client.scheduler._tickets == []
        observed.append(delay)

    monkeypatch.setattr(client, "_wait_for_retry", waiting)
    record = await manager.start_remote(
        url="https://files.example/book.epub", destination="/", filename="book.epub"
    )
    try:
        assert record.task is not None
        await record.task
        assert record.status == TransferStatus.COMPLETED, record.error
        assert observed == [2]
        assert len(session.calls) == 2
        assert len(store.list_directory("/")) == 1
        assert "source_retry_at" not in record.context
    finally:
        await manager.close()
        await pool.stop()
        store.close()


async def test_explicit_saved_retry_deadline_is_waited_before_contacting_source(
    tmp_path, monkeypatch
):
    import time

    client, session, _wait = client_for_responses(
        [FakeResponse(200, headers={"Content-Length": "1"}, chunks=[b"x"])], monkeypatch
    )

    async def delayed(delay, cancel_event):
        assert 118 <= delay <= 120
        assert session.calls == []

    monkeypatch.setattr(client, "_wait_for_retry", delayed)
    await client.download(
        "https://files.example/a", tmp_path, retry_not_before=time.time() + 120
    )
    assert len(session.calls) == 1

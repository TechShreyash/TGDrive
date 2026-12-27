"""Synthetic HTTP range responses; no external downloads or speed claims."""

from __future__ import annotations

import asyncio
import re
import threading
from itertools import chain, count, pairwise, repeat
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.transfers.test_remote import PUBLIC_DNS, FakeResolver, FakeResponse
from tgdrive.transfers.remote import RemoteCancelled, RemoteClient, UnsafeRemoteURL
from tgdrive.transfers.remote_partial import PartialFile
from tgdrive.transfers.remote_ranges import RangeConcurrency, RangePolicy, _retry_after


class RangeSource:
    def __init__(self, *, failure=None):
        self.data = bytes(range(128))
        self.calls = []
        self.responses = []
        self.failure = failure
        self.full_requests = 0

    async def request(self, method, url, **kwargs):
        headers = kwargs["headers"]
        self.calls.append((url, headers))
        if "Range" not in headers:
            self.full_requests += 1
            response = FakeResponse(
                200,
                headers={"Content-Length": str(len(self.data)), "ETag": '"version-1"'},
                chunks=[self.data],
            )
        else:
            assert headers["If-Range"] == '"version-1"'
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"])
            assert match is not None
            start, last = map(int, match.groups())
            response = FakeResponse(
                206,
                headers={
                    "Content-Range": f"bytes {start}-{last}/{len(self.data)}",
                    "Content-Length": str(last - start + 1),
                    "ETag": '"version-1"',
                },
                chunks=[self.data[start : last + 1]],
            )
            if self.failure is not None:
                self.failure(response)
        self.responses.append(response)
        return response

    async def close(self):
        pass


def client_for(source, **kwargs):
    return RemoteClient(
        session=source,
        resolver=FakeResolver(PUBLIC_DNS),
        range_policy=RangePolicy(minimum_size=16, block_size=8, max_connections=4),
        **kwargs,
    )


async def test_parallel_ranges_assemble_exact_original_and_monotonic_progress(tmp_path):
    source = RangeSource()
    client = client_for(source)
    progress = []
    result = await client.download(
        "https://files.example/movie.mov",
        tmp_path,
        progress=lambda current, total: progress.append((current, total)),
    )
    assert result.path.read_bytes() == source.data
    assert source.full_requests == 1
    ranges = [headers["Range"] for _, headers in source.calls if "Range" in headers]
    assert ranges
    intervals = sorted(tuple(map(int, re.findall(r"\d+", value))) for value in ranges)
    assert intervals[0][0] == 8
    assert intervals[-1][1] == len(source.data) - 1
    assert all(left[1] + 1 == right[0] for left, right in pairwise(intervals))
    assert progress[0] == (0, len(source.data))
    assert progress[-1] == (len(source.data), len(source.data))
    assert [row[0] for row in progress] == sorted(row[0] for row in progress)
    assert all(response.released for response in source.responses)
    assert not list(tmp_path.glob("*.part"))


async def test_parallel_workers_overlap_instead_of_serializing_range_requests(tmp_path):
    source = RangeSource()
    second_range = asyncio.Event()
    original_request = source.request
    range_count = 0

    async def request(method, url, **kwargs):
        nonlocal range_count
        response = await original_request(method, url, **kwargs)
        if "Range" in kwargs["headers"]:
            range_count += 1
            if range_count == 1:
                original_read = response.content.read

                async def wait_for_peer(size):
                    await second_range.wait()
                    return await original_read(size)

                response.content.read = wait_for_peer
            else:
                second_range.set()
        return response

    source.request = request
    result = await asyncio.wait_for(
        client_for(source).download("https://files.example/movie.mov", tmp_path), 3
    )
    assert second_range.is_set()
    assert result.path.read_bytes() == source.data


@pytest.mark.parametrize(
    "failure",
    [
        "ignored",
        "rejected",
        "wrong_range",
        "different_total",
        "changed_etag",
        "missing_etag",
        "compressed",
        "long",
    ],
)
async def test_unsuitable_ranges_fall_back_once_without_mixing_bytes(tmp_path, failure):
    def fail(response):
        if failure == "ignored":
            response.status = 200
        elif failure == "rejected":
            response.status = 416
        elif failure == "wrong_range":
            response.headers["Content-Range"] = "bytes 0-7/128"
        elif failure == "different_total":
            response.headers["Content-Range"] = response.headers[
                "Content-Range"
            ].replace("/128", "/129")
        elif failure == "changed_etag":
            response.headers["ETag"] = '"version-2"'
            source.data = b"n" * 128
        elif failure == "missing_etag":
            del response.headers["ETag"]
        elif failure == "compressed":
            response.headers["Content-Encoding"] = "gzip"
        elif failure == "long":
            response.content.chunks.append(b"extra")

    source = RangeSource(failure=fail)
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert source.full_requests == 2
    assert result.path.read_bytes() == source.data
    assert all(response.released for response in source.responses)
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.parametrize("etag", [None, 'W/"weak"'])
async def test_sources_without_strong_identity_keep_the_initial_full_stream(
    tmp_path, etag
):
    source = RangeSource()
    request = source.request

    async def without_validator(*args, **kwargs):
        response = await request(*args, **kwargs)
        if etag is None:
            response.headers.pop("ETag", None)
        else:
            response.headers["ETag"] = etag
        return response

    source.request = without_validator
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert len(source.calls) == 1


async def test_compatibility_mode_does_not_probe_ranges(tmp_path):
    source = RangeSource()
    result = await client_for(source).download(
        "https://files.example/a", tmp_path, single_threaded=True
    )
    assert result.path.read_bytes() == source.data
    assert len(source.calls) == 1


async def test_range_redirects_cannot_reach_private_networks(tmp_path):
    def redirect(response):
        response.status = 302
        response.headers["Location"] = "http://127.0.0.1/private"

    source = RangeSource(failure=redirect)
    with pytest.raises(UnsafeRemoteURL):
        await client_for(source).download("https://files.example/a", tmp_path)
    assert all("127.0.0.1" not in url for url, _ in source.calls)
    assert not list(tmp_path.iterdir())


async def test_retry_after_wait_is_cancellable_and_does_not_hammer_source(tmp_path):
    cancel = asyncio.Event()

    def throttle(response):
        response.status = 429
        response.headers["Retry-After"] = "3600"
        release = response.release

        def cancelled_release():
            release()
            cancel.set()

        response.release = cancelled_release

    source = RangeSource(failure=throttle)
    with pytest.raises(RemoteCancelled):
        await asyncio.wait_for(
            client_for(source).download(
                "https://files.example/a", tmp_path, cancel_event=cancel
            ),
            3,
        )
    assert source.full_requests == 1
    assert not list(tmp_path.iterdir())


async def test_cancellation_drains_disk_workers_before_closing_staging(
    tmp_path, monkeypatch
):
    source = RangeSource()
    client = client_for(source)
    entered, release = threading.Event(), threading.Event()
    original_write = client._write_chunk
    closed_early = []

    def blocked_write(output, *args):
        entered.set()
        release.wait(3)
        closed_early.append(output.closed)
        original_write(output, *args)

    monkeypatch.setattr(client, "_write_chunk", blocked_write)
    download = asyncio.create_task(client.download("https://files.example/a", tmp_path))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        download.cancel()
        await asyncio.sleep(0)
        assert not download.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await download
    assert closed_early and not any(closed_early)
    assert not list(tmp_path.iterdir())


async def test_failed_range_is_repeated_alone(tmp_path):
    failed = []

    def interrupt(response):
        if not failed:
            failed.append(response.headers["Content-Range"])
            response.content.chunks[0] = response.content.chunks[0][:3]

    source = RangeSource(failure=interrupt)
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert failed == ["bytes 8-15/128"]
    # Nothing before the break is requested again, and no full request starts over.
    assert source.full_requests == 1
    starts = [
        int(re.findall(r"\d+", headers["Range"])[0])
        for _, headers in source.calls
        if "Range" in headers
    ]
    assert starts.count(8) == 1


async def test_refused_connections_leave_the_running_ones_alone(tmp_path, monkeypatch):
    open_responses = refusals = 0

    def allow_two(response):
        nonlocal open_responses, refusals
        if open_responses >= 1:
            response.status = 429
            refusals += 1
            return
        open_responses += 1
        release = response.release

        def released():
            nonlocal open_responses
            if not response.released:
                open_responses -= 1
            release()

        response.release = released

    source = RangeSource(failure=allow_two)
    client = client_for(source)
    # Ask for four connections at once instead of probing for them.
    monkeypatch.setattr(
        "tgdrive.transfers.remote_ranges.RangeConcurrency",
        lambda maximum: SimpleNamespace(target=maximum, observe=lambda _rate: maximum),
    )
    progress = []
    result = await client.download(
        "https://files.example/a",
        tmp_path,
        progress=lambda current, _total: progress.append(current),
        retry=lambda *_args: pytest.fail("no restart is needed"),
    )
    assert result.path.read_bytes() == source.data
    assert 1 <= refusals <= 2
    assert source.full_requests == 1
    assert progress == sorted(progress)


@pytest.mark.parametrize("quick_answers", [0, 1, 2, 100])
async def test_forbidden_extra_connections_never_end_a_running_download(
    tmp_path, monkeypatch, quick_answers
):
    def forbid(response):
        response.status = 403

    class SlowRefusals(RangeSource):
        async def request(self, method, url, **kwargs):
            if len(self.calls) > quick_answers:
                # The full response reaches the end before this answer.
                await asyncio.sleep(0.05)
            return await super().request(method, url, **kwargs)

    source = SlowRefusals(failure=forbid)
    client = client_for(source, chunk_size=4)
    client.range_policy = RangePolicy(
        minimum_size=16, block_size=8, max_connections=4, sample_seconds=0.001
    )
    # Every look at the clock is minutes later, so a refused connection is soon
    # tried again while the first response still runs.
    clock = count(step=200)
    monkeypatch.setattr(
        "tgdrive.transfers.remote_ranges.time",
        SimpleNamespace(monotonic=lambda: next(clock)),
    )
    result = await client.download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert source.full_requests == 1
    assert len(source.calls) > 2


async def test_ranges_that_never_deliver_are_replaced_by_a_full_response(
    tmp_path, monkeypatch
):
    def empty(response):
        response.content.chunks.clear()

    source = RangeSource(failure=empty)
    request = source.request

    async def interrupt_first_full_response(*args, **kwargs):
        response = await request(*args, **kwargs)
        if source.full_requests == 1 and "Range" not in kwargs["headers"]:
            response.content.chunks[0] = response.content.chunks[0][:20]
        return response

    source.request = interrupt_first_full_response
    client = client_for(source)
    monkeypatch.setattr(client, "_wait_for_retry", AsyncMock())
    result = await client.download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert source.full_requests == 2
    assert all(response.released for response in source.responses)


class DatedSource(RangeSource):
    """Identify the file only by ``Last-Modified``, taken from ``modified``."""

    def __init__(self, modified):
        super().__init__()
        self.modified = modified
        self.conditions = []

    async def request(self, method, url, **kwargs):
        headers = dict(kwargs["headers"])
        self.conditions.append(headers.get("If-Range"))
        if "If-Range" in headers:
            headers["If-Range"] = '"version-1"'
        response = await super().request(method, url, headers=headers)
        del response.headers["ETag"]
        response.headers.update(
            {
                "Accept-Ranges": "bytes",
                "Date": "Sun, 01 Mar 2026 10:00:00 GMT",
                "Last-Modified": next(self.modified),
            }
        )
        return response


async def test_old_last_modified_date_allows_parallel_ranges(tmp_path):
    changed = "Sun, 01 Mar 2026 09:00:00 GMT"
    source = DatedSource(repeat(changed))
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert len(source.conditions) > 2
    assert source.conditions[0] is None and set(source.conditions[1:]) == {changed}


async def test_changed_last_modified_date_starts_again(tmp_path):
    first = "Sun, 01 Mar 2026 09:00:00 GMT"
    second = "Sun, 01 Mar 2026 09:30:00 GMT"
    source = DatedSource(chain([first], repeat(second)))
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert source.full_requests == 2


async def test_recent_last_modified_date_cannot_prove_a_version(tmp_path):
    source = DatedSource(repeat("Sun, 01 Mar 2026 09:59:30 GMT"))
    result = await client_for(source).download("https://files.example/a", tmp_path)
    assert result.path.read_bytes() == source.data
    assert len(source.calls) == 1


def test_partial_file_tracks_every_missing_byte(tmp_path):
    random = Random(7)
    partial = PartialFile(
        path=tmp_path / "a",
        file=None,
        name="a",
        url="https://files.example/a",
        size=1000,
        version=None,
        content_type=None,
    )
    received = bytearray(1000)
    takes = [partial.take, partial.take_last]
    while partial.missing:
        claims = [
            claim
            for _ in range(random.randint(1, 4))
            if (claim := random.choice(takes)(random.randint(1, 90))) is not None
        ]
        random.shuffle(claims)
        for start, end in claims:
            stop = random.randint(start, end)
            for index in range(start, stop):
                received[index] += 1
            partial.give_back(stop, end)
        assert partial.missing == sorted(partial.missing)
        assert all(left[1] < right[0] for left, right in pairwise(partial.missing))
    assert set(received) == {1}


def settle(controller, rate):
    """Feed enough samples for one decision."""
    for _ in range(4):
        controller.observe(rate)
    return controller.target


def test_adaptive_width_retains_only_useful_extra_connections():
    controller = RangeConcurrency(8)
    assert controller.target == 2
    assert settle(controller, 10) == 4
    assert settle(controller, 18) == 8
    assert settle(controller, 19) == 4
    for _ in range(4):
        controller.observe(18)
    assert controller.target == 4
    for _ in range(6):
        controller.observe(5)
    assert controller.target == 2


def test_one_slow_second_does_not_decide_the_width():
    controller = RangeConcurrency(8)
    settle(controller, 10)
    assert controller.target == 4
    for rate in (1, 20, 4, 20):
        controller.observe(rate)
    assert controller.target == 8


def test_settled_width_is_probed_again():
    controller = RangeConcurrency(8)
    settle(controller, 10)
    assert settle(controller, 10) == 2
    seconds = 0
    while controller.target == 2:
        controller.observe(10)
        seconds += 1
    assert 30 <= seconds <= 60
    assert settle(controller, 20) == 8


def test_adaptive_width_and_retry_after_are_bounded_and_validated():
    controller = RangeConcurrency(8)
    assert settle(controller, 10) == 4
    assert settle(controller, 20) == 8
    assert settle(controller, 40) == 8
    assert _retry_after("120") == 120
    with pytest.raises(ValueError):
        RangePolicy(max_connections=0)
    with pytest.raises(ValueError):
        RangePolicy(block_size=0)


async def test_promoted_stream_keeps_its_prefix_when_switching_to_ranges(tmp_path):
    source = RangeSource()
    client = client_for(source, chunk_size=3)
    ready = False
    modes = []

    async def progress(current, _total):
        nonlocal ready
        if current >= 3:
            ready = True
            await client.scheduler.refresh()

    result = await client.download(
        "https://files.example/movie.mov",
        tmp_path,
        can_promote=lambda: ready,
        mode_changed=modes.append,
        progress=progress,
    )
    assert result.path.read_bytes() == source.data
    assert modes == ["queued", "warm", "full"]
    assert source.full_requests == 1
    intervals = [headers["Range"] for _, headers in source.calls if "Range" in headers]
    assert intervals[0].startswith("bytes=11-")

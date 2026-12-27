import asyncio
import time

import pytest
from starlette.responses import Response

from tgdrive.media.media_scheduler import media_priority
from tgdrive.observability.traffic import TrafficCounters, TrafficMiddleware
from tgdrive.transfers.bandwidth import FileBandwidth
from tgdrive.web.file_bandwidth import (
    DELIVERY_RECHECK_SECONDS,
    FILE_DELIVERY_CHECK,
    FileBandwidthMiddleware,
    PacedReceive,
)
from tgdrive.web.media_streaming import _LeasedStreamingResponse


def scope(path="/file", *, method="GET", spec="2.4"):
    return {
        "type": "http",
        "method": method,
        "path": path,
        "asgi": {"version": "3.0", "spec_version": spec},
        "headers": [],
        "query_string": b"",
        "extensions": {"http.response.pathsend": {}},
    }


@pytest.mark.asyncio
async def test_classified_playback_leaves_no_active_workload_after_paced_delivery():
    bandwidth = FileBandwidth()
    counters = TrafficCounters()
    incoming = asyncio.Queue()
    await incoming.put({"type": "http.request", "body": b"", "more_body": False})
    payload = b"partial video"

    async def video(request_scope, receive, send):
        counters.classify(request_scope, "playback_requests")
        assert counters.workload["playback_requests"] == 1
        await Response(payload, status_code=206)(request_scope, receive, send)

    async def send(_message):
        pass

    app = TrafficMiddleware(
        FileBandwidthMiddleware(video, bandwidth=bandwidth), counters
    )
    await app(scope(), incoming.get, send)
    assert counters.workload["playback_requests"] == 0
    assert counters.workload["unknown_file_requests"] == 0
    assert counters.active == 0
    assert counters.download_bytes == len(payload)


@pytest.mark.asyncio
async def test_receive_slices_preserve_multipart_bytes_flags_and_empty_final_body():
    limits = FileBandwidth()
    await limits.configure(None, 1024)
    payload = b"--boundary\r\nname=file\r\n\r\ncontent\r\n--boundary--\r\n" * 3
    upstream = asyncio.Queue()
    await upstream.put({"type": "http.request", "body": payload, "more_body": True})
    await upstream.put({"type": "http.request", "body": b"", "more_body": False})
    reader = PacedReceive(upstream.get, limits.download)
    parts = []
    while True:
        message = await reader()
        parts.append(message["body"])
        assert len(message["body"]) <= 102
        if not message["more_body"]:
            break
    assert b"".join(parts) == payload
    assert parts[-1] == b""
    assert limits.download.admitted_bytes == len(payload)


@pytest.mark.asyncio
async def test_cancelled_body_admission_does_not_deliver_partial_message():
    limits = FileBandwidth()
    await limits.configure(None, 1024)
    messages = asyncio.Queue()
    await messages.put({"type": "http.request", "body": b"x" * 1000, "more_body": True})
    reader = PacedReceive(messages.get, limits.download)
    task = asyncio.create_task(reader())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert reader.offset == 0
    assert limits.download.admitted_bytes == 0
    assert limits.download.snapshot()["waiting"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [200, 206])
async def test_cached_file_and_range_delivery_obey_finite_aggregate_cap(status):
    limits = FileBandwidth()
    await limits.configure(1024, None)
    payload = b"x" * 300
    response = Response(payload, status_code=status)
    received = asyncio.Queue()
    await received.put({"type": "http.request", "body": b"", "more_body": False})
    sent = []

    async def send(message):
        sent.append(message)

    started = time.monotonic()
    await asyncio.wait_for(
        FileBandwidthMiddleware(response, bandwidth=limits)(
            scope(), received.get, send
        ),
        5,
    )
    elapsed = time.monotonic() - started
    bodies = [
        message["body"] for message in sent if message["type"] == "http.response.body"
    ]
    assert b"".join(bodies) == payload
    assert max(map(len, bodies)) <= 102
    assert elapsed >= len(payload) / 1024 * 0.8
    assert limits.upload.admitted_bytes == len(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "delayed,keep_access,checks",
    [(False, True, 1), (True, True, 2), (True, False, 2)],
)
async def test_first_body_uses_current_access_after_slow_headers(
    delayed, keep_access, checks
):
    payload = b"preview"
    response = Response(payload)
    received = asyncio.Queue()
    sent = []
    allowed = True
    verified = 0

    async def authorize():
        nonlocal verified
        verified += 1
        if not allowed:
            raise PermissionError("File access ended")

    async def preview(scope, receive, send):
        scope[FILE_DELIVERY_CHECK] = authorize
        await authorize()
        await response(scope, receive, send)

    async def send(message):
        nonlocal allowed
        sent.append(message)
        if message["type"] == "http.response.start" and delayed:
            allowed = keep_access
            await asyncio.sleep(DELIVERY_RECHECK_SECONDS)

    delivery = FileBandwidthMiddleware(preview, bandwidth=FileBandwidth())(
        scope("/api/v1/books"), received.get, send
    )
    if keep_access:
        await delivery
    else:
        with pytest.raises(PermissionError, match="File access ended"):
            await delivery
    assert verified == checks
    assert b"".join(message.get("body", b"") for message in sent) == (
        payload if keep_access else b""
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("spec", ["2.0", "2.4"])
async def test_disconnect_releases_same_open_file_and_body_iterator(tmp_path, spec):
    path = tmp_path / "private.tgdb"
    path.write_bytes(b"x" * 1024)
    path.chmod(0o600)
    content = path.open("rb")
    limits = FileBandwidth()
    await limits.configure(1024, None)
    upstream = asyncio.Queue()
    await upstream.put({"type": "http.request", "body": b"", "more_body": False})
    closed = asyncio.Event()

    async def body():
        try:
            yield content.read()
        finally:
            closed.set()

    async def release():
        content.close()

    async def send(message):
        if message["type"] == "http.response.body":
            await upstream.put({"type": "http.disconnect"})

    response = _LeasedStreamingResponse(body(), release=release)
    await asyncio.wait_for(
        FileBandwidthMiddleware(response, bandwidth=limits)(
            scope("/api/v1/replica/file", spec=spec), upstream.get, send
        ),
        3,
    )
    assert closed.is_set()
    assert content.closed
    assert limits.upload.snapshot()["waiting"] == 0


@pytest.mark.asyncio
async def test_disconnect_before_response_returns_cleanly_without_error():
    bandwidth = FileBandwidth()
    counters = TrafficCounters()
    upstream = asyncio.Queue()
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def thumbnail(_request_scope, _receive, _send):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def send(_message):
        pass

    app = TrafficMiddleware(
        FileBandwidthMiddleware(thumbnail, bandwidth=bandwidth), counters
    )
    task = asyncio.create_task(app(scope("/api/v1/thumbnail"), upstream.get, send))
    await asyncio.wait_for(started.wait(), 3)
    await upstream.put({"type": "http.disconnect"})
    await asyncio.wait_for(task, 3)
    assert cancelled.is_set()
    assert counters.errors == 0
    assert counters.active == 0


@pytest.mark.asyncio
async def test_outer_cancellation_propagates_even_after_disconnect():
    bandwidth = FileBandwidth()
    upstream = asyncio.Queue()
    in_cleanup = asyncio.Event()
    release_cleanup = asyncio.Event()

    async def handler(_request_scope, _receive, _send):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            in_cleanup.set()
            await release_cleanup.wait()
            raise

    async def send(_message):
        pass

    task = asyncio.create_task(
        FileBandwidthMiddleware(handler, bandwidth=bandwidth)(
            scope("/api/v1/thumbnail"), upstream.get, send
        )
    )
    await asyncio.sleep(0)
    await upstream.put({"type": "http.disconnect"})
    await asyncio.wait_for(in_cleanup.wait(), 3)
    task.cancel()
    release_cleanup.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path,method,status",
    [
        ("/file", "HEAD", 200),
        ("/file", "GET", 304),
        ("/file", "GET", 401),
        ("/api/v1/performance", "GET", 200),
        ("/static/test.js", "GET", 200),
    ],
)
async def test_control_errors_static_head_and_not_modified_are_not_charged(
    path, method, status
):
    limits = FileBandwidth()
    await limits.configure(1024, None)
    response = Response(b"control", status_code=status)
    upstream = asyncio.Queue()
    sent = []

    async def send(message):
        sent.append(message)

    await FileBandwidthMiddleware(response, bandwidth=limits)(
        scope(path, method=method), upstream.get, send
    )
    assert limits.upload.admitted_bytes == 0


@pytest.mark.parametrize("name", ["thumbnail", "poster", "storyboard"])
async def test_every_preview_image_is_paced_and_has_preview_priority(name):
    limits = FileBandwidth()
    await limits.configure(1024**2, None)
    path, payload = "/api/v1/" + name, b"image"
    seen = []

    async def image(request_scope, receive, send):
        seen.append(media_priority.get())
        await Response(payload)(request_scope, receive, send)

    async def receive():
        await asyncio.Event().wait()

    async def send(_message):
        pass

    app = TrafficMiddleware(
        FileBandwidthMiddleware(image, bandwidth=limits), TrafficCounters()
    )
    await app(scope(path), receive, send)
    assert seen == ["playback"]
    assert limits.upload.admitted_bytes == len(payload)

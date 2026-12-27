from __future__ import annotations

import asyncio
import json
from tempfile import SpooledTemporaryFile
from typing import Any

import pytest
import starlette.formparsers as formparsers
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from tgdrive.core.security import SESSION_COOKIE, SessionManager
from tgdrive.web.http_guard import (
    ApiBodyGuardMiddleware,
    SecurityHeadersMiddleware,
    UploadGuardMiddleware,
)


@pytest.mark.parametrize("declared", [False, True])
@pytest.mark.parametrize("path", ["/api/checkPassword", "/api/getDirectory"])
async def test_authenticated_demo_json_is_bounded(path, declared):
    sessions = SessionManager(b"s" * 48, 3600)
    headers = [(b"cookie", f"{SESSION_COOKIE}={sessions.create()}".encode())]
    if declared:
        headers.append((b"content-length", b"33"))

    async def app(scope, receive, send):
        try:
            await Request(scope, receive).body()
        except HTTPException as error:
            await JSONResponse({}, status_code=error.status_code)(scope, receive, send)
        else:
            pytest.fail("Oversized authenticated JSON reached decoding")

    guard = ApiBodyGuardMiddleware(app, sessions=sessions, body_limit=32)

    async def selected_route(scope, receive, send):
        scope["path"] = path
        await guard(scope, receive, send)

    messages, reads = await invoke(
        selected_route, headers=headers, chunks=[b"x" * 16, b"x" * 17]
    )
    assert messages[0]["status"] == 413
    assert reads == (0 if declared else 2)


async def invoke(
    app: Any,
    *,
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
) -> tuple[list[dict[str, Any]], int]:
    sent: list[dict[str, Any]] = []
    reads = 0

    async def receive() -> dict[str, Any]:
        nonlocal reads
        if reads >= len(chunks):
            await asyncio.Event().wait()
        index = reads
        reads += 1
        return {
            "type": "http.request",
            "body": chunks[index],
            "more_body": index < len(chunks) - 1,
        }

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "method": "POST",
            "path": "/api/upload",
            "raw_path": b"/api/upload",
            "query_string": b"",
            "scheme": "https",
            "server": ("testserver", 443),
            "client": ("127.0.0.1", 1234),
            "headers": headers,
            "app": object(),
        },
        receive,
        send,
    )
    return sent, reads


def make_guard(app: Any, limit: int = 16) -> tuple[Any, list[tuple[bytes, bytes]]]:
    sessions = SessionManager(b"s" * 48, 3600)
    guard = UploadGuardMiddleware(
        app, sessions=sessions, upload_limit=lambda: limit, max_concurrent=lambda: 1
    )
    cookie = f"{SESSION_COOKIE}={sessions.create()}".encode()
    return guard, [(b"cookie", cookie)]


@pytest.mark.asyncio
async def test_paced_multipart_parser_preserves_a_boundary_crossing_slices():
    from tgdrive.transfers.bandwidth import FileBandwidth

    bandwidth = FileBandwidth()
    await bandwidth.configure(None, 1024)
    payload = b"example file bytes"
    encoded = (
        b'--test\r\nContent-Disposition: form-data; name="file"; '
        b'filename="sample.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
        + payload
        + b"\r\n--test--\r\n"
    )

    async def app(scope, receive, send):
        async with Request(scope, receive).form() as form:
            uploaded = form["file"]
            assert isinstance(uploaded, UploadFile)
            assert await uploaded.read() == payload
        await JSONResponse({"ok": True})(scope, receive, send)

    guard, headers = make_guard(app, limit=1024)
    guard.bandwidth = bandwidth
    headers.append((b"content-type", b"multipart/form-data; boundary=test"))
    messages, reads = await invoke(guard, headers=headers, chunks=[encoded])
    assert messages[0]["status"] == 200
    assert reads == 1
    assert bandwidth.download.admitted_bytes == len(encoded)


@pytest.mark.asyncio
async def test_unauthenticated_body_is_never_read_or_parsed() -> None:
    async def app(*_args: Any) -> None:
        pytest.fail("Unauthenticated requests must not enter multipart parsing")

    guard, _ = make_guard(app)
    messages, reads = await invoke(
        guard,
        headers=[(b"content-type", b"multipart/form-data; boundary=test")],
        chunks=[b"x" * (3 * 1024**2)],
    )
    assert messages[0]["status"] == 401
    assert reads == 0


@pytest.mark.asyncio
async def test_chunked_multipart_limit_closes_previously_spooled_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[Any] = []

    def tracked_spool(*args: Any, **kwargs: Any) -> Any:
        file = SpooledTemporaryFile(*args, **kwargs)  # noqa: SIM115 - parser owns it
        opened.append(file)
        return file

    monkeypatch.setattr(formparsers, "SpooledTemporaryFile", tracked_spool)

    async def app(scope: Any, receive: Any, send: Any) -> None:
        request = Request(scope, receive)
        try:
            async with request.form():
                pytest.fail("Oversized request reached the upload handler")
        except HTTPException as exc:
            await JSONResponse({"detail": str(exc)}, status_code=exc.status_code)(
                scope, receive, send
            )

    guard, headers = make_guard(app)
    headers.append((b"content-type", b"multipart/form-data; boundary=test"))
    start = (
        b'--test\r\nContent-Disposition: form-data; name="file"; '
        b'filename="large.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
    )
    messages, _ = await invoke(
        guard,
        headers=headers,
        chunks=[start + b"x" * 1024, b"x" * (1024**2), b"x" * (1024**2)],
    )
    assert messages[0]["status"] == 413
    assert json.loads(messages[1]["body"])["detail"] == "Upload body is too large"
    assert opened
    assert all(file.closed for file in opened)


@pytest.mark.asyncio
async def test_declared_oversize_body_is_rejected_before_receive() -> None:
    async def app(*_args: Any) -> None:
        pytest.fail("Oversized requests must not reach the handler")

    guard, headers = make_guard(app)
    headers.append((b"content-length", b"99999999"))
    messages, reads = await invoke(guard, headers=headers, chunks=[b"ignored"])
    assert messages[0]["status"] == 413
    assert reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [b"-1", b"not-a-number"])
async def test_invalid_body_framing_is_rejected(length: bytes) -> None:
    async def app(*_args: Any) -> None:
        pytest.fail("Invalid framing must not reach the handler")

    guard, headers = make_guard(app)
    headers.append((b"content-length", length))
    messages, reads = await invoke(guard, headers=headers, chunks=[b"ignored"])
    assert messages[0]["status"] == 400
    assert reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "status"),
    [("/", 200), ("/file", 206), ("/api/missing", 404), ("/api/failure", 500)],
)
@pytest.mark.parametrize("advertise", [False, True])
async def test_alt_svc_default_preserves_streaming_payload_and_file_headers(
    path, status, advertise
):
    messages = []
    payload = [b"first", b"second"]

    async def app(scope, receive, send):
        headers = [
            (b"content-length", b"11"),
            (b"content-range", b"bytes 5-15/50"),
            (b"accept-ranges", b"bytes"),
            (b"content-encoding", b"identity"),
        ]
        if advertise:
            headers.extend(
                [(b"alt-svc", b'h3=":443"; ma=86400'), (b"Alt-Svc", b'h3-29=":443"')]
            )
        await send(
            {"type": "http.response.start", "status": status, "headers": headers}
        )
        for index, chunk in enumerate(payload):
            await send(
                {"type": "http.response.body", "body": chunk, "more_body": index == 0}
            )
            assert messages[-1]["body"] is chunk  # passed through immediately

    middleware = SecurityHeadersMiddleware(app, secure=True)

    async def send(value):
        messages.append(value)

    async def receive():
        raise AssertionError("The response-only application must not receive")

    await middleware({"type": "http", "path": path}, receive, send)
    headers = dict(messages[0]["headers"])
    assert messages[0]["status"] == status
    assert headers[b"alt-svc"] == b"clear"
    assert sum(name.lower() == b"alt-svc" for name, _ in messages[0]["headers"]) == 1
    assert headers[b"content-length"] == b"11"
    assert headers[b"content-range"] == b"bytes 5-15/50"
    assert headers[b"accept-ranges"] == b"bytes"
    assert headers[b"content-encoding"] == b"identity"
    assert headers[b"x-content-type-options"] == b"nosniff"
    assert (
        headers[b"strict-transport-security"] == b"max-age=31536000; includeSubDomains"
    )
    assert b"default-src 'self'" in headers[b"content-security-policy"]
    assert b"".join(value["body"] for value in messages[1:]) == b"firstsecond"


@pytest.mark.asyncio
async def test_alt_svc_policy_passes_non_http_scope_and_messages_unchanged():
    scope = {"type": "websocket", "path": "/"}
    accept = {"type": "websocket.accept", "headers": [(b"alt-svc", b"unchanged")]}
    sent = []

    async def app(actual_scope, receive, send):
        assert actual_scope is scope
        await send(accept)

    async def send(message):
        sent.append(message)

    async def receive():
        raise AssertionError("The response-only application must not receive")

    await SecurityHeadersMiddleware(app, secure=True)(scope, receive, send)
    assert sent == [accept] and sent[0] is accept


@pytest.mark.asyncio
async def test_upload_limit_follows_the_setting_while_running():
    limit = 1
    active, release = 0, asyncio.Event()
    two = asyncio.Event()

    async def app(scope, receive, send):
        nonlocal active
        active += 1
        if active == 2:
            two.set()
        await release.wait()
        await JSONResponse({"ok": True})(scope, receive, send)

    guard, headers = make_guard(app)
    guard.max_concurrent = lambda: limit
    uploads = [
        asyncio.create_task(invoke(guard, headers=headers, chunks=[b"x"]))
        for _ in range(2)
    ]
    try:
        for _ in range(20):
            await asyncio.sleep(0)
        assert active == 1
        limit = 2
        uploads.append(
            asyncio.create_task(invoke(guard, headers=headers, chunks=[b"x"]))
        )
        await asyncio.wait_for(two.wait(), 2)
        for _ in range(20):
            await asyncio.sleep(0)
        assert active == 2
    finally:
        release.set()
    results = await asyncio.wait_for(asyncio.gather(*uploads), 5)
    assert [messages[0]["status"] for messages, _ in results] == [200] * 3

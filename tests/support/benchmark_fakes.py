"""A tiny drive over real HTTP for the benchmark suite; it keeps bytes in memory."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

PASSWORD = "synthetic-benchmark-password"
CHUNK = 64 * 1024


class FakeDrive:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.uploads: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []
        self.cleared: list[str] = []
        #: Cached copies by their own ID, like the server's list.
        self.cached: dict[str, dict[str, Any]] = {}
        #: Copies that stay although they are cleared.
        self.sticky = False
        self.bytes: dict[str, bytes] = {}
        #: Answers that the next requests get instead: (path start, status) pairs.
        self.refuse: list[tuple[str, int]] = []
        #: Names that are lost, saved twice, or damaged after they were accepted.
        self.lose: set[str] = set()
        self.double: set[str] = set()
        self.damage: set[str] = set()
        self.received = self.sent = 0
        #: Names whose next answer ends in the middle.
        self.cut: set[str] = set()
        self.keep_open = True
        #: How often Telegram asked for patience, and accounts that are not connected.
        self.waits = self.waits_per_file = self.unusable = 0
        self._number = 0

    async def __aenter__(self) -> FakeDrive:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        return self

    async def __aexit__(self, *_error: object) -> None:
        self._server.close()

    def _identity(self, kind: str) -> str:
        self._number += 1
        return f"{kind}{self._number}"

    def add(self, name: str, parent: str, kind: str, content: bytes = b"") -> str:
        identity = self._identity(kind)
        self.items[identity] = {
            "id": identity,
            "name": name,
            "type": kind,
            "parent": parent.rsplit("/", 1)[-1],
            "size": len(content),
        }
        self.bytes[identity] = content
        return identity

    async def _serve(self, reader, writer) -> None:
        try:
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode()
                line, *rows = head.strip().split("\r\n")
                method, path, _ = line.split(" ")
                headers = {
                    name.lower(): value.strip()
                    for name, _, value in (row.partition(":") for row in rows)
                }
                body = await reader.readexactly(int(headers.get("content-length", 0)))
                status, extra, content = self._answer(method, path, headers, body)
                fields = {"Content-Length": str(len(content)), **extra}
                if cut := self._cut(path):
                    content = content[: len(content) // 2]
                if not self.keep_open:
                    fields["Connection"] = "close"
                writer.write(
                    f"HTTP/1.1 {status} Synthetic\r\n".encode()
                    + b"".join(f"{k}: {v}\r\n".encode() for k, v in fields.items())
                    + b"\r\n"
                    + (b"" if status == 204 else content)
                )
                await writer.drain()
                if cut or not self.keep_open:
                    return
        except asyncio.IncompleteReadError, ConnectionError:
            return
        finally:
            writer.close()

    def _cut(self, path: str) -> bool:
        parts = urlsplit(path)
        item = self.items.get(parts.query.rsplit("/", 1)[-1], {})
        if parts.path != "/file" or item.get("name") not in self.cut:
            return False
        self.cut.discard(item["name"])
        return True

    def _answer(self, method, path, headers, body):
        self.requests.append((method, path))
        route = urlsplit(path).path
        query = {
            name: values[0] for name, values in parse_qs(urlsplit(path).query).items()
        }
        for number, (start, status) in enumerate(self.refuse):
            if route.startswith(start):
                del self.refuse[number]
                return status, {}, b"{}"
        if route == "/api/checkPassword":
            if json.loads(body) != {"pass": PASSWORD}:
                return 401, {}, b"{}"
            return 200, {"Set-Cookie": "session=synthetic; Path=/"}, b"{}"
        if route.startswith("/health/"):
            return 200, {}, b"{}"
        if headers.get("cookie") != "session=synthetic":
            return 401, {}, b"{}"
        if route == "/file":
            return self._file(query, headers)
        if route.startswith("/api/v1/uploads"):
            return self._upload(method, route, headers, body)
        payload = json.loads(body) if body else {}
        return self._catalog(route, query, payload)

    def _file(self, query, headers):
        identity = query["path"].rsplit("/", 1)[-1]
        content = self.bytes[identity]
        self.sent += len(content)
        self.cached[f"copy-{identity}"] = {
            "id": f"copy-{identity}",
            "name": self.items[identity]["name"],
            "size": len(content),
            "ready_bytes": len(content),
        }
        if "range" not in headers:
            return 200, {}, content
        first, last = headers["range"].removeprefix("bytes=").split("-")
        return 206, {}, content[int(first) : int(last) + 1 if last else None]

    def _upload(self, method, route, headers, body):
        identity, _, step = (
            route.removeprefix("/api/v1/uploads").strip("/").partition("/")
        )
        if not identity:
            identity = self._identity("upload")
            self.uploads[identity] = json.loads(body) | {"bytes": b""}
            answer = {"id": identity, "chunk_size": CHUNK}
            return 201, {}, json.dumps(answer).encode()
        upload = self.uploads[identity]
        if method == "PATCH":
            if int(headers["upload-offset"]) != len(upload["bytes"]):
                return 409, {}, b"{}"
            upload["bytes"] += body
            return 204, {}, b""
        assert step == "complete" and len(upload["bytes"]) == upload["total_size"]
        self.waits += self.waits_per_file
        self.received += upload["total_size"]
        name = upload["name"]
        content = b"damaged" if name in self.damage else upload["bytes"]
        for _ in range(0 if name in self.lose else 2 if name in self.double else 1):
            self.add(name, upload["parent_id"], "file", content)
        return 202, {}, json.dumps({"id": "job-" + identity}).encode()

    def _catalog(self, route, query, payload):
        answer: dict[str, Any] = {"status": "ok"}
        if route == "/api/v1/nodes":
            parent = query.get("parent_id", "/").rsplit("/", 1)[-1]
            found = [item for item in self.items.values() if item["parent"] == parent]
            start = int(query.get("cursor", 0))
            end = start + int(query["limit"])
            answer = {"items": found[start:end], "total": len(found)}
            answer["next_cursor"] = str(end) if end < len(found) else None
        elif route == "/api/v1/folders/tree":
            root = self.add(payload["root_name"], payload["destination"], "folder")
            for [name] in payload["folders"]:
                self.add(name, "/" + root, "folder")
        elif route == "/api/v1/folders":
            answer = {"id": self.add(payload["name"], payload["path"], "folder")}
        elif route == "/api/v1/nodes/bulk":
            for path in payload["paths"]:
                if payload["action"] == "delete":
                    self._remove(path.rsplit("/", 1)[-1])
            answer = {"results": []}
        elif route.startswith("/api/v1/jobs/"):
            answer = {"status": "completed"}
        elif route == "/api/v1/preloads/clear":
            self.cleared.append(payload["file_id"])
            if not self.sticky:
                # Like the server: an ID that is not in the list clears nothing.
                self.cached.pop(payload["file_id"], None)
        elif route == "/api/v1/preloads":
            answer = {"cache": {"files": list(self.cached.values())}}
        elif route == "/api/v1/performance":
            answer = {
                "server": {"cpu": {"percent": 41.5}},
                "resource_summary": {
                    "cpu": {"capacity_cores": 2.0},
                    "memory": {"limit_bytes": 4 * 1024**3, "used_bytes": 300 * 1024**2},
                },
                "telegram": {
                    "accounts": [
                        {
                            "name": "secret-bot",
                            "connected": True,
                            "requests": {
                                "floods": self.waits,
                                "upload_bytes": self.received,
                                "download_bytes": self.sent,
                            },
                        },
                        *[{"name": "secret-bot", "connected": False}] * self.unusable,
                    ]
                },
                "drive": {"files": 7, "folders": 3},
            }
        elif route == "/api/v1/settings/performance":
            answer = {
                "max_concurrent_transfers": None,
                "auto_resource_limits": {"max_concurrent_transfers": 2},
            }
        return 200, {}, json.dumps(answer).encode()

    def _remove(self, identity: str) -> None:
        for child in [
            i for i, item in self.items.items() if item["parent"] == identity
        ]:
            self._remove(child)
        self.items.pop(identity, None)

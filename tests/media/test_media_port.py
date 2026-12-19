"""Seam tests for TelegramMediaPort and unidirectional media boundaries."""

from __future__ import annotations

import ast
import pathlib

from tgdrive.media.port import (
    MEDIA_BLOCK_BYTES,
    MediaConflictError,
    MediaError,
    MediaErrorInfo,
    MediaInvalidError,
    MediaQueueFull,
    MediaUnavailableError,
    MediaUnsupportedError,
    classify_media_error,
    extract_media,
    is_retryable_media_error,
)


def _imports_in(package: str) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for path in sorted(pathlib.Path(package).glob("*.py")):
        tree = ast.parse(path.read_text())
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name)
        result[path.name] = modules
    return result


def test_media_package_has_no_telegram_telethon_or_web_imports():
    offenders: list[str] = []
    for name, modules in _imports_in("tgdrive/media").items():
        for mod in modules:
            if mod.startswith(("tgdrive.telegram", "telethon", "fastapi", "starlette")):
                offenders.append(f"{name}: {mod}")
    assert not offenders, f"Forbidden imports in tgdrive/media: {offenders}"


def test_media_domain_exceptions_and_error_classification():
    assert MEDIA_BLOCK_BYTES == 1024 * 1024
    queue_full = MediaQueueFull(retry_after=0)
    assert queue_full.code == "TELEGRAM_QUEUE_FULL"
    assert queue_full.retry_after == 1
    assert isinstance(queue_full, MediaError)
    assert issubclass(MediaConflictError, MediaError)
    assert issubclass(MediaUnsupportedError, MediaError)
    assert issubclass(MediaInvalidError, MediaError)
    assert issubclass(MediaUnavailableError, MediaError)

    class FakePort:
        def classify_error(self, error: BaseException) -> MediaErrorInfo | None:
            if isinstance(error, ValueError):
                return MediaErrorInfo("rpc")
            return None

    assert classify_media_error(FakePort(), ValueError("rpc")) == MediaErrorInfo("rpc")
    assert classify_media_error(FakePort(), OSError("io")) is None
    assert classify_media_error(None, OSError("io")) is None
    assert is_retryable_media_error(None, OSError("io")) is True
    assert is_retryable_media_error(None, ValueError("bug")) is False
    assert is_retryable_media_error(FakePort(), ValueError("rpc")) is True


def test_extract_media_finds_first_present_media_attribute():
    class Msg:
        document = None
        photo = object()

    msg = Msg()
    assert extract_media(msg) is msg.photo
    assert extract_media(object()) is None

"""Only a process of the app's own user can prove that it runs on the server."""

from __future__ import annotations

import os
import time

import pytest

from tgdrive.speedcheck.local_access import (
    TOKEN_FILE,
    TOKEN_SECONDS,
    is_direct,
    is_loopback,
    local_token,
    token_matches,
)


def test_a_token_is_private_works_once_published_and_is_removed(tmp_path):
    with local_token(tmp_path) as token:
        assert (tmp_path / TOKEN_FILE).stat().st_mode & 0o777 == 0o600
        assert token_matches(tmp_path, token)
        assert not token_matches(tmp_path, token[:-1] + "x")
        assert not token_matches(tmp_path, "")
        assert not token_matches(tmp_path, "é" * 64)
    assert not (tmp_path / TOKEN_FILE).exists()
    assert not token_matches(tmp_path, token)


def test_a_command_replaces_the_token_of_a_killed_one(tmp_path):
    (tmp_path / TOKEN_FILE).write_text("0" * 64)
    with local_token(tmp_path) as token:
        assert token_matches(tmp_path, token)
        assert not token_matches(tmp_path, "0" * 64)


def test_an_old_readable_empty_or_linked_token_file_is_refused(tmp_path):
    path = tmp_path / TOKEN_FILE
    with local_token(tmp_path) as token:
        old = time.time() - TOKEN_SECONDS - 10
        os.utime(path, (old, old))
        assert not token_matches(tmp_path, token)
        os.utime(path)
        path.chmod(0o644)
        assert not token_matches(tmp_path, token)
        path.chmod(0o600)
        assert token_matches(tmp_path, token)
        path.rename(tmp_path / "elsewhere")
        path.symlink_to(tmp_path / "elsewhere")
        assert not token_matches(tmp_path, token)
    path.touch(mode=0o600)
    assert not token_matches(tmp_path, "")


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("10.0.0.5", False),
        ("testclient", False),
        (None, False),
    ],
)
def test_loopback(host, local):
    assert is_loopback(host) is local


@pytest.mark.parametrize(
    ("headers", "direct"),
    [
        ({"host": "127.0.0.1:8000"}, True),
        ({"host": "[::1]:8000"}, True),
        ({"host": "drive.example"}, False),
        ({"host": "127.0.0.1:8000", "x-forwarded-for": "127.0.0.1"}, False),
        ({"host": "127.0.0.1:8000", "cf-connecting-ip": "203.0.113.9"}, False),
        ({"host": "[broken"}, False),
        ({}, False),
    ],
)
def test_a_proxy_on_the_same_server_is_not_a_local_command(headers, direct):
    assert is_direct(headers) is direct

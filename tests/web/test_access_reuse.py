"""Skipping a repeated catalog lookup must never outlive the access it proved."""

import asyncio
import dataclasses
import time
from contextlib import contextmanager
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import ClientDisconnect

import tgdrive.web.app as app_module
from tests.media.test_pooled_media import account
from tests.media.test_stream_delivery import request
from tests.media.test_streaming import response_body
from tests.support.app_fixtures import FakeRuntime, make_settings
from tests.support.mongo_fixtures import new_store
from tgdrive.core import sizing
from tgdrive.core.security import SESSION_COOKIE
from tgdrive.media.media_reader import BLOCK, media_cache_for
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.telegram.client_pool import ClientPool
from tgdrive.web import file_delivery
from tgdrive.web.media_streaming import stream_telegram_file
from tgdrive.web.share_links import (
    create_unlock,
    share_password_hasher,
    unlock_cookie_name,
)

BLOCKS = 6
MESSAGE = 77


class Drive:
    """A cached file in a shared folder, served through the real application."""

    def __init__(self, settings, store, pool, runtime, app, payload):
        self.settings, self.store, self.pool = settings, store, pool
        self.runtime, self.app, self.payload = runtime, app, payload
        self.folder = "/" + store.create_folder("/", "Shared")["id"]
        self.other = "/" + store.create_folder("/", "Private")["id"]
        self.outer = "/" + store.create_folder("/", "Outer")["id"]
        self.file_id = store.add_file(self.folder, "film.mkv", MESSAGE, len(payload))[
            "id"
        ]
        self.lookups = 0
        get_file = store.get_file

        def counted(*args, **kwargs):
            self.lookups += 1
            return get_file(*args, **kwargs)

        store.get_file = counted

    @property
    def file(self):
        return f"{self.folder}/{self.file_id}"

    def share(self, password=None):
        password_hash = share_password_hasher.hash(password) if password else None
        token = self.store.create_share(self.folder, password_hash=password_hash)
        cookies = {}
        if password_hash:
            cookies[unlock_cookie_name(token)] = create_unlock(
                self.settings, token, password_hash
            )
        return token, cookies

    def share_id(self):
        return self.store.list_shares()[0]["id"]

    async def get(self, *, auth=None, cookies=None, after_first_block=None):
        """Return (status, body); a response that stops early ends its body."""
        params = {"path": "/" + self.file_id}
        if auth is not None:
            params["auth"] = auth
        cookie = "; ".join(f"{name}={value}" for name, value in (cookies or {}).items())
        sent = []

        async def send(message):
            first = message.get("body") and not any(row.get("body") for row in sent)
            sent.append(message)
            if first and after_first_block is not None:
                after_first_block()

        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/file",
            "raw_path": b"/file",
            "query_string": urlencode(params).encode(),
            "headers": [(b"host", b"testserver"), (b"cookie", cookie.encode())],
            "server": ("testserver", 443),
            "client": ("test", 123),
            "asgi": {"version": "3.0", "spec_version": "2.4"},
        }
        try:
            await self.app(scope, asyncio.Queue().get, send)
        except ClientDisconnect:
            pass  # Starlette's name for a permission error after the headers.
        except RuntimeError as error:
            assert "response already started" in str(error)
        return sent[0]["status"], b"".join(row.get("body", b"") for row in sent)


@pytest.fixture
async def drive(tmp_path):
    payload = b"".join(bytes([index]) * BLOCK for index in range(BLOCKS))
    settings = make_settings(tmp_path)
    pool = ClientPool([account("bot", payload)], media_cache_dir=tmp_path / "media")
    await pool.start()
    store = new_store()
    runtime = FakeRuntime(store)
    runtime.pool = pool
    app = app_module.create_app(settings, runtime=runtime)
    warm = await stream_telegram_file(
        pool=pool,
        channel_id=settings.storage_channel,
        message_id=MESSAGE,
        file_name="film.mkv",
        expected_size=len(payload),
        request=request(),
    )
    assert await response_body(warm) == payload
    yield Drive(settings, store, pool, runtime, app, payload)
    assert all(row.active_leases == 0 for row in await pool.status())
    assert media_cache_for(pool).scratch.used == 0
    await media_cache_for(pool).close()
    await pool.stop()
    app.state.sessions.close()
    runtime.transfers.registry.close()
    store.close()


def delete_permanently(drive, path):
    drive.store.set_trashed(path, True)
    intent = drive.store.begin_deletion(path)
    drive.store.finish_deletion(intent["id"])


def replace_password(drive):
    drive.store.update_share(
        drive.share_id(), password_hash=share_password_hasher.hash("replacement")
    )


def expire_unlock_cookie(drive, monkeypatch):
    later = time.time() + 9 * 60 * 60
    monkeypatch.setattr(
        "tgdrive.web.share_links.time", SimpleNamespace(time=lambda: later)
    )


def pass_share_expiry(drive, monkeypatch):
    expiry = drive.store.list_shares()[0]["expires_at"]
    monkeypatch.setattr("tgdrive.storage.store._utc_now", lambda: expiry)


def expire_session(drive, monkeypatch):
    later = time.time() + 365 * 24 * 60 * 60
    monkeypatch.setattr(
        "tgdrive.core.security.time", SimpleNamespace(time=lambda: later)
    )


def pause_for_recovery(drive, _monkeypatch):
    drive.runtime.backup = SimpleNamespace(recovery_required=True)


SHARE_ENDS = {
    "revoke one link": lambda d, _: d.store.revoke_share(d.share_id()),
    "revoke by path": lambda d, _: d.store.revoke_share(d.folder),
    "replace link": lambda d, _: d.store.create_share(d.folder, replace_existing=True),
    "link expiry passes": pass_share_expiry,
    "password added": lambda d, _: replace_password(d),
    "trash file": lambda d, _: d.store.set_trashed(d.file, True),
    "trash many": lambda d, _: d.store.set_trashed_many([d.file], True),
    "trash shared folder": lambda d, _: d.store.set_trashed(d.folder, True),
    "trash and restore": lambda d, _: [
        d.store.set_trashed(d.folder, value) for value in (True, False)
    ],
    "move file out": lambda d, _: d.store.move(d.file, d.other),
    "move many out": lambda d, _: d.store.move_many([d.file], d.other),
    "permanently delete": lambda d, _: delete_permanently(d, d.folder),
    "recovery pause": pause_for_recovery,
}


@pytest.mark.parametrize("change", SHARE_ENDS)
async def test_share_viewer_loses_access_at_the_next_block(drive, monkeypatch, change):
    token, _ = drive.share()
    status, body = await drive.get(
        auth=token,
        after_first_block=lambda: SHARE_ENDS[change](drive, monkeypatch),
    )
    assert status == 200
    assert body == drive.payload[:BLOCK]
    status, body = await drive.get(auth=token)
    assert status in {403, 409}
    assert drive.payload[:16] not in body


@pytest.mark.parametrize(
    "change",
    [
        "revoke one link",
        "link expiry passes",
        "trash file",
        "trash shared folder",
        "permanently delete",
        "recovery pause",
    ],
)
async def test_download_link_loses_access_at_the_next_block(drive, monkeypatch, change):
    token = drive.store.create_share(drive.file, kind="download")
    assert await drive.get(auth=token) == (200, drive.payload)
    status, body = await drive.get(
        auth=token,
        after_first_block=lambda: SHARE_ENDS[change](drive, monkeypatch),
    )
    assert (status, body) == (200, drive.payload[:BLOCK])
    assert (await drive.get(auth=token))[0] in {403, 409}


async def test_extending_a_download_link_does_not_interrupt_a_download(drive):
    token = drive.store.create_share(drive.file, kind="download")
    result = await drive.get(
        auth=token,
        after_first_block=lambda: drive.store.update_share(
            drive.share_id(), expires_at=None
        ),
    )
    assert result == (200, drive.payload)


@pytest.mark.parametrize("change", ["password changed", "unlock cookie expires"])
async def test_password_share_viewer_loses_access_at_the_next_block(
    drive, monkeypatch, change
):
    token, cookies = drive.share("original")
    assert (await drive.get(auth=token, cookies=cookies)) == (200, drive.payload)

    def end_access():
        if change == "password changed":
            replace_password(drive)
        else:
            expire_unlock_cookie(drive, monkeypatch)

    status, body = await drive.get(
        auth=token, cookies=cookies, after_first_block=end_access
    )
    assert (status, body) == (200, drive.payload[:BLOCK])
    assert (await drive.get(auth=token, cookies=cookies))[0] == 403


async def test_an_unlocked_link_does_not_unlock_it_for_other_visitors(drive):
    token, cookies = drive.share("original")
    assert (await drive.get(auth=token, cookies=cookies))[0] == 200
    assert (await drive.get(auth=token))[0] == 403
    forged = {name: "9999999999." + "0" * 64 for name in cookies}
    assert (await drive.get(auth=token, cookies=forged))[0] == 403


OWNER_ENDS = {
    "sign out": lambda d, _, session: d.app.state.sessions.revoke(session),
    "session expires": lambda d, patch, _: expire_session(d, patch),
    "trash file": lambda d, _, __: d.store.set_trashed(d.file, True),
    "trash parent": lambda d, _, __: d.store.set_trashed(d.folder, True),
    "permanently delete": lambda d, _, __: delete_permanently(d, d.file),
    "recovery pause": lambda d, patch, _: pause_for_recovery(d, patch),
}


@pytest.mark.parametrize("change", OWNER_ENDS)
@pytest.mark.parametrize("demo", [False, True])
async def test_owner_or_demo_visitor_loses_access_at_the_next_block(
    drive, monkeypatch, change, demo
):
    drive.app.state.settings.demo_mode = demo
    session = drive.app.state.sessions.create()
    cookies = {SESSION_COOKIE: session}
    assert await drive.get(cookies=cookies) == (200, drive.payload)
    status, body = await drive.get(
        cookies=cookies,
        after_first_block=lambda: OWNER_ENDS[change](drive, monkeypatch, session),
    )
    assert (status, body) == (200, drive.payload[:BLOCK])
    assert (await drive.get(cookies=cookies))[0] in {403, 404, 409}


async def test_signed_out_visitor_cannot_reuse_the_owners_lookup(drive):
    cookies = {SESSION_COOKIE: drive.app.state.sessions.create()}
    assert (await drive.get(cookies=cookies))[0] == 200
    assert (await drive.get())[0] == 403
    assert (await drive.get(auth=""))[0] == 403
    # A link stays limited to its own scope even with the owner's cookie.
    other = drive.store.create_share(drive.other)
    assert (await drive.get(auth=other, cookies=cookies))[0] == 403


async def test_moving_the_shared_folder_keeps_its_viewers(drive):
    token, _ = drive.share()
    result = await drive.get(
        auth=token,
        after_first_block=lambda: drive.store.move(drive.folder, drive.outer),
    )
    assert result == (200, drive.payload)


async def test_unchanged_catalog_needs_one_lookup_until_it_ages(drive, monkeypatch):
    token, _ = drive.share()
    drive.lookups = 0
    assert (await drive.get(auth=token)) == (200, drive.payload)
    assert drive.lookups == 1
    assert (await drive.get(auth=token)) == (200, drive.payload)
    assert drive.lookups == 1
    monkeypatch.setattr(file_delivery, "ACCESS_LOOKUP_SECONDS", 0)
    assert (await drive.get(auth=token)) == (200, drive.payload)
    assert drive.lookups > BLOCKS


async def test_an_aged_lookup_notices_a_change_made_outside_this_process(
    drive, monkeypatch
):
    token, _ = drive.share()

    def edit_database():
        drive.store.db.shares.delete_many({})
        monkeypatch.setattr(file_delivery, "ACCESS_LOOKUP_SECONDS", 0)

    status, body = await drive.get(auth=token, after_first_block=edit_database)
    assert (status, body) == (200, drive.payload[:BLOCK])


async def test_lost_database_ownership_restores_a_lookup_per_block(drive, monkeypatch):
    token, _ = drive.share()

    def lose_ownership():
        def unavailable():
            raise DatabaseUnavailable("ownership is unavailable")

        monkeypatch.setattr(drive.store.backend, "check_owner", unavailable)
        # Another process now owns the catalog and removes the link.
        drive.store.db.shares.delete_many({})

    status, body = await drive.get(auth=token, after_first_block=lose_ownership)
    assert (status, body) == (200, drive.payload[:BLOCK])


async def test_a_commit_without_a_reply_still_ends_access(drive, monkeypatch):
    token, _ = drive.share()
    transaction = drive.store.backend.session_transaction

    @contextmanager
    def reply_lost():
        with transaction() as session:
            yield session
        raise DatabaseUnavailable("MongoDB could not confirm a transaction.")

    def revoke():
        monkeypatch.setattr(drive.store.backend, "session_transaction", reply_lost)
        with pytest.raises(DatabaseUnavailable):
            drive.store.revoke_share(drive.share_id())

    status, body = await drive.get(auth=token, after_first_block=revoke)
    assert (status, body) == (200, drive.payload[:BLOCK])


async def test_a_change_during_the_lookup_is_not_missed(drive, monkeypatch):
    token, _ = drive.share()
    original = drive.store.get_file

    def revoked_before_the_reply(*args, **kwargs):
        data = original(*args, **kwargs)
        drive.store.revoke_share(drive.folder)
        return data

    monkeypatch.setattr(drive.store, "get_file", revoked_before_the_reply)
    status, body = await drive.get(auth=token)
    assert status == 403
    assert drive.payload[:16] not in body


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.store.create_share(d.folder),
        lambda d: d.store.update_share(d.share_id(), expires_at=None),
        lambda d: d.store.revoke_share(d.share_id()),
        lambda d: d.store.set_trashed(d.file, True),
        lambda d: d.store.move(d.file, d.other),
        lambda d: d.store.rename(d.file, "renamed.mkv"),
        lambda d: d.store.delete(d.outer),
        lambda d: delete_permanently(d, d.file),
        lambda d: d.store.set_file_previews(
            d.file, preview_failures={"thumbnail": "no_artwork"}
        ),
    ],
)
async def test_every_change_to_a_file_or_link_moves_the_change_token(drive, change):
    drive.share()
    before = drive.store.change_token
    change(drive)
    assert drive.store.change_token != before


async def test_remembered_lookups_stay_bounded(drive, monkeypatch):
    small = dataclasses.replace(sizing.current(), access_grants=2)
    monkeypatch.setattr(sizing, "_sizes", small)
    first, *others = [drive.store.create_share(drive.folder) for _ in range(3)]
    for token in (first, *others):
        assert (await drive.get(auth=token))[0] == 200
    drive.lookups = 0
    for token in others:
        assert (await drive.get(auth=token))[0] == 200
    assert drive.lookups == 0
    assert (await drive.get(auth=first))[0] == 200
    assert drive.lookups == 1

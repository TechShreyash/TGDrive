"""Deterministic tests for Ticket #128 Storyboard generation, schema, and API."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

import tests.support.app_fixtures as fixtures
from tgdrive.core.errors import ValidationError
from tgdrive.media import generated_thumbnails as covers
from tgdrive.media.thumbnail_worker import render_storyboard, storyboard_layout
from tgdrive.replication.replica_state import parts_in, remap_catalog
from tgdrive.storage.deletion_batches import node_messages
from tgdrive.storage.file_parts import (
    MAX_STORYBOARD_BYTES,
    validate_poster,
    validate_storyboard,
    validate_thumbnail,
)
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.storage.store import _FileNode, _parse_one
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.multipart_transfer import _validate_plan
from tgdrive.transfers.tasks import upload_effects

app_client = fixtures.app_client

_SHA_A = "a" * 64
_SHA_B = "b" * 64
_SHA_C = "c" * 64
_SHA_D = "d" * 64
_STORYBOARD_JPEG = b"\xff\xd8\xff\xe0" + b"sb" * 200 + b"\xff\xd9"


def _storyboard_doc(
    *,
    message_id: int = 30,
    size: int = len(_STORYBOARD_JPEG),
    sha256: str = "",
) -> dict[str, object]:
    return {
        "message_id": message_id,
        "size": size,
        "sha256": sha256 or hashlib.sha256(_STORYBOARD_JPEG).hexdigest(),
        "cols": 4,
        "rows": 1,
        "count": 4,
        "interval_sec": 5.0,
        "tile_w": 160,
        "tile_h": 90,
    }


def test_storyboard_layout_math() -> None:
    assert storyboard_layout(15.0) == {
        "cols": 3,
        "rows": 1,
        "count": 3,
        "interval_sec": 5.0,
        "tile_w": 160,
        "tile_h": 90,
    }
    assert storyboard_layout(500.0) == {
        "cols": 10,
        "rows": 10,
        "count": 100,
        "interval_sec": 5.0,
        "tile_w": 160,
        "tile_h": 90,
    }
    assert storyboard_layout(2000.0) == {
        "cols": 10,
        "rows": 10,
        "count": 100,
        "interval_sec": 20.0,
        "tile_w": 160,
        "tile_h": 90,
    }


def test_validate_storyboard_and_cross_sidecar_isolation() -> None:
    poster = {"message_id": 20, "size": 1024, "sha256": _SHA_A}
    thumbnail = {"message_id": 21, "size": 512, "sha256": _SHA_B}
    storyboard = _storyboard_doc(message_id=30, sha256=_SHA_C)

    assert (
        validate_storyboard(
            storyboard, message_id=10, parts=None, poster=poster, thumbnail=thumbnail
        )
        == storyboard
    )
    assert validate_storyboard(None, message_id=10) is None
    assert validate_poster(poster, message_id=10, storyboard=storyboard) == poster
    assert (
        validate_thumbnail(thumbnail, message_id=10, storyboard=storyboard) == thumbnail
    )

    with pytest.raises(ValidationError, match="original file message"):
        validate_storyboard({**storyboard, "message_id": 10}, message_id=10)
    with pytest.raises(ValidationError, match="another preview message"):
        validate_storyboard(
            {**storyboard, "message_id": 20}, message_id=10, poster=poster
        )
    with pytest.raises(ValidationError, match="another preview message"):
        validate_storyboard(
            {**storyboard, "message_id": 21}, message_id=10, thumbnail=thumbnail
        )
    with pytest.raises(ValidationError, match="512 KiB"):
        validate_storyboard(
            {**storyboard, "size": MAX_STORYBOARD_BYTES + 1}, message_id=10
        )
    with pytest.raises(ValidationError, match="grid metadata"):
        validate_storyboard({**storyboard, "cols": 11}, message_id=10)
    with pytest.raises(ValidationError, match="grid metadata"):
        validate_storyboard({**storyboard, "count": 5}, message_id=10)
    with pytest.raises(ValidationError, match="grid metadata"):
        validate_storyboard({**storyboard, "interval_sec": 0}, message_id=10)
    with pytest.raises(ValidationError, match="missing or unknown"):
        bad = dict(storyboard)
        bad.pop("tile_w")
        validate_storyboard(bad, message_id=10)


def test_catalog_schema_v5_replica_and_deletion_include_storyboard() -> None:
    storyboard = _storyboard_doc(message_id=30, sha256=_SHA_C)
    file_node = {
        "id": "vid1",
        "name": "movie.mp4",
        "type": "file",
        "message_id": 10,
        "size": 1000,
        "upload_date": "2026-12-21T00:00:00+00:00",
        "trashed": False,
        "share_hashes": [],
        "storyboard": storyboard,
    }
    parsed, _ = _parse_one(file_node)
    assert isinstance(parsed, _FileNode)
    assert parsed.storyboard == storyboard

    # Backward-compatible: omitting storyboard still parses in schema v5.
    legacy = {k: v for k, v in file_node.items() if k != "storyboard"}
    parsed_legacy, _ = _parse_one(legacy)
    assert isinstance(parsed_legacy, _FileNode)
    assert parsed_legacy.storyboard is None

    # Replication helpers include and remap storyboard message IDs.
    assert parts_in(file_node) == [
        {"message_id": 10, "size": 1000},
        storyboard,
    ]
    catalog = {
        "schema_version": 5,
        "drive_id": "drive1",
        "revision": 1,
        "backed_up_revision": 1,
        "root": {
            "id": "root",
            "name": "/",
            "type": "folder",
            "upload_date": "2026-12-21T00:00:00+00:00",
            "trashed": False,
            "share_hashes": [],
            "children": {"vid1": file_node},
        },
        "shares": [],
        "operations": [],
        "deletions": [],
    }
    remapped = remap_catalog(catalog, -100, {"10": 110, "30": 130})
    assert remapped["root"]["children"]["vid1"]["storyboard"]["message_id"] == 130

    # PortableCatalog round-trips storyboard.
    mongo_rows = PortableCatalog.mongo_nodes(catalog)
    video_row = next(row for row in mongo_rows if row["_id"] == "vid1")
    assert video_row["storyboard"] == storyboard
    assert PortableCatalog.portable_node(video_row)["storyboard"] == storyboard

    # Deletion batching includes storyboard message id.
    assert node_messages(video_row) == {10, 30}


def test_multipart_plan_validates_storyboard_and_includes_in_upload_effects() -> None:
    plan = {
        "version": 1,
        "kind": "bot",
        "parts": [
            {
                "index": 0,
                "offset": 0,
                "size": 10,
                "sha256": _SHA_A,
                "random_id": 1,
                "sender": None,
                "send_started": False,
                "message_id": None,
                "confirmed": False,
            }
        ],
        "storyboard": {
            "index": -3,
            "offset": 0,
            "size": 512,
            "sha256": _SHA_D,
            "cols": 3,
            "rows": 1,
            "count": 3,
            "interval_sec": 5.0,
            "tile_w": 160,
            "tile_h": 90,
            "random_id": 3,
            "sender": None,
            "send_started": False,
            "message_id": None,
            "confirmed": False,
        },
    }
    _validate_plan(plan, 10, _SHA_A)
    assert [e["random_id"] for e in upload_effects(plan)] == [1, 3]

    with pytest.raises(TransferError, match="storyboard journal"):
        _validate_plan(
            {**plan, "storyboard": {**plan["storyboard"], "index": -1}}, 10, _SHA_A
        )
    with pytest.raises(TransferError, match="storyboard journal"):
        _validate_plan(
            {**plan, "storyboard": {**plan["storyboard"], "cols": 0}}, 10, _SHA_A
        )


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="ffmpeg/ffprobe unavailable",
)
def test_ffmpeg_storyboard_generates_for_long_video_and_skips_short(
    tmp_path: Path,
) -> None:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None

    def make_clip(name: str, seconds: int) -> Path:
        target = tmp_path / name
        subprocess.run(  # noqa: S603
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=size=320x180:rate=1:duration={seconds}",
                "-c:v",
                "mpeg4",
                "-g",
                "5",
                str(target),
            ],
            check=True,
        )
        return target

    long_video = make_clip("long.mp4", 18)
    status, data, meta = render_storyboard(long_video, ".mp4")
    assert status == "ok"
    assert 0 < len(data) <= MAX_STORYBOARD_BYTES
    assert data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    assert meta == {
        "cols": 3,
        "rows": 1,
        "count": 3,
        "interval_sec": 5.0,
        "tile_w": 160,
        "tile_h": 90,
    }

    short_video = make_clip("short.mp4", 10)
    short_status, short_data, short_meta = render_storyboard(short_video, ".mp4")
    assert (short_status, short_data, short_meta) == ("skipped", b"", None)


def test_storyboard_endpoint_serves_cached_jpeg_and_grid_metadata(
    app_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, store, _, settings = app_client
    storyboard = _storyboard_doc(message_id=301)
    item = store.add_file("/", "clip.mp4", 101, 50_000_000, storyboard=storyboard)
    path = "/" + item["id"]

    # Seed unified 512 MiB disk LRU cache; endpoint must serve without hitting Telegram.
    covers.save(
        covers.preview_cache_dir(settings.resolved_cache_dir),
        settings.storage_channel,
        301,
        _STORYBOARD_JPEG,
        maximum=MAX_STORYBOARD_BYTES,
    )

    async def forbidden(*args, **kwargs):
        raise AssertionError("Serving cached storyboard must not hit Telegram")

    monkeypatch.setattr("tgdrive.media.file_range.read_range", forbidden)
    fixtures.login(client)

    res = client.get("/api/v1/storyboard", params={"path": path})
    assert res.status_code == 200
    assert res.content == _STORYBOARD_JPEG
    assert res.headers["content-type"] == "image/jpeg"
    assert res.headers["x-storyboard-cols"] == "4"
    assert res.headers["x-storyboard-rows"] == "1"
    assert res.headers["x-storyboard-count"] == "4"
    assert res.headers["x-storyboard-interval-sec"] == "5.0"
    assert res.headers["x-storyboard-tile-w"] == "160"
    assert res.headers["x-storyboard-tile-h"] == "90"

    not_mod = client.get(
        "/api/v1/storyboard",
        params={"path": path},
        headers={"If-None-Match": res.headers["etag"]},
    )
    assert not_mod.status_code == 304
    assert not_mod.headers["x-storyboard-cols"] == "4"

    assert (
        client.get(
            "/api/v1/storyboard", params={"path": path, "auth": "invalid"}
        ).status_code
        == 403
    )

    # File without storyboard returns 204 cleanly.
    plain = store.add_file("/", "short.mp4", 102, 10_000)
    assert (
        client.get("/api/v1/storyboard", params={"path": "/" + plain["id"]}).status_code
        == 204
    )

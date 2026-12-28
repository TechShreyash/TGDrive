"""Deterministic tests for Ticket #125 preview storage, LRU cache, and decoders."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tgdrive.core import encryption
from tgdrive.core.errors import ValidationError
from tgdrive.media import generated_thumbnails as covers
from tgdrive.media.thumbnail_worker import render
from tgdrive.storage.file_parts import (
    MAX_POSTER_BYTES,
    MAX_THUMBNAIL_BYTES,
    validate_poster,
    validate_preview_failures,
    validate_thumbnail,
)
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.multipart_transfer import _validate_plan
from tgdrive.transfers.tasks import upload_effects

_SHA_A = "a" * 64
_SHA_B = "b" * 64


def _jpeg(payload: bytes) -> bytes:
    return b"\xff\xd8\xff\xe0" + payload + b"\xff\xd9"


def test_unified_disk_cache_follows_the_disk_and_evicts_least_recently_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = covers.preview_cache_dir(tmp_path)
    assert cache_dir == tmp_path / "previews"
    for disk_total, limit in ((20 << 30, 512 << 20), (200 << 30, 2 << 30)):
        usage = SimpleNamespace(total=disk_total)
        with monkeypatch.context() as patch:
            patch.setattr(covers.shutil, "disk_usage", lambda _path, u=usage: u)
            assert covers.disk_limit(tmp_path) == limit
    assert covers.disk_limit(tmp_path / "missing") == 512 * 1024**2

    first = _jpeg(b"1" * 400)
    second = _jpeg(b"2" * 400)
    third = _jpeg(b"3" * 400)
    # Room for two entries plus headroom, so the third forces exactly one eviction.
    monkeypatch.setattr(covers, "disk_limit", lambda _path: len(first) * 5 // 2)

    covers.save(cache_dir, -100, 1, first)
    covers.save(cache_dir, -100, 2, second)
    # Reading entry 1 refreshes its recency, so entry 2 becomes the LRU victim.
    assert covers.read(cache_dir, -100, 1) == first

    covers.save(cache_dir, -100, 3, third)

    assert covers.read(cache_dir, -100, 1) == first
    assert covers.read(cache_dir, -100, 2) is None
    assert covers.read(cache_dir, -100, 3) == third


def test_cache_folder_is_not_listed_on_every_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = covers.preview_cache_dir(tmp_path)
    image = _jpeg(b"1" * 400)
    monkeypatch.setattr(encryption, "_key", b"k" * 32)
    limit = (len(image) + covers.SEAL_BYTES) * 100
    monkeypatch.setattr(covers, "disk_limit", lambda _path: limit)
    listings = []
    glob = Path.glob

    def counted(self, pattern, **options):
        listings.append(pattern)
        return glob(self, pattern, **options)

    monkeypatch.setattr(Path, "glob", counted)
    for message in range(1, 101):
        covers.save(cache_dir, -100, message, image)
    assert len(listings) == 1
    # Passing the limit lists once and frees room for the next saves.
    covers.save(cache_dir, -100, 101, image)
    assert len(listings) == 2
    assert len(list(cache_dir.iterdir())) == 95
    assert covers.read(cache_dir, -100, 1) is None
    assert covers.read(cache_dir, -100, 101) == image
    covers.save(cache_dir, -100, 102, image)
    assert len(listings) == 2


async def test_startup_moves_old_caches_into_the_shared_cache(tmp_path: Path) -> None:
    cache_dir = covers.preview_cache_dir(tmp_path)
    old_thumbnails, old_posters = tmp_path / "thumbnails", tmp_path / "posters"
    old, current, poster = _jpeg(b"old"), _jpeg(b"current"), _jpeg(b"poster")
    covers.save(old_thumbnails, -100, 1, old)
    covers.save(old_thumbnails, -100, 2, old)
    covers.save(old_posters, -100, 3, poster)
    covers.save(cache_dir, -100, 2, current)
    (old_posters / "notes.txt").write_text("not ours")

    await covers.CachedThumbnailRepair(cache_dir).start()

    assert covers.read(cache_dir, -100, 1) == old
    assert covers.read(cache_dir, -100, 2) == current
    assert covers.read(cache_dir, -100, 3) == poster
    assert not old_thumbnails.exists()
    # A folder holding anything else is kept, with that file untouched.
    assert [path.name for path in old_posters.iterdir()] == ["notes.txt"]


def test_catalog_preview_descriptor_and_failure_validation() -> None:
    poster = {
        "message_id": 20,
        "size": MAX_POSTER_BYTES,
        "sha256": _SHA_A,
    }
    thumbnail = {
        "message_id": 21,
        "size": MAX_THUMBNAIL_BYTES,
        "sha256": _SHA_B,
    }
    assert (
        validate_thumbnail(thumbnail, message_id=10, parts=None, poster=poster)
        == thumbnail
    )
    assert (
        validate_poster(poster, message_id=10, parts=None, thumbnail=thumbnail)
        == poster
    )

    with pytest.raises(ValidationError, match="original file message"):
        validate_thumbnail({**thumbnail, "message_id": 10}, message_id=10)
    with pytest.raises(ValidationError, match="another preview message"):
        validate_thumbnail(
            {**thumbnail, "message_id": 20}, message_id=10, poster=poster
        )
    with pytest.raises(ValidationError, match="64 KiB"):
        validate_thumbnail(
            {**thumbnail, "size": MAX_THUMBNAIL_BYTES + 1}, message_id=10
        )

    failures = validate_preview_failures(
        {"thumbnail": "generation_failed", "poster": "upload_failed"}
    )
    assert failures == {"thumbnail": "generation_failed", "poster": "upload_failed"}
    assert validate_preview_failures({"storyboard": "timeout"}) == {
        "storyboard": "timeout"
    }
    assert validate_preview_failures(None) is None
    with pytest.raises(ValidationError):
        validate_preview_failures({})
    with pytest.raises(ValidationError):
        validate_preview_failures({"cover": "nope"})
    with pytest.raises(ValidationError):
        validate_preview_failures({"thumbnail": "   "})


def test_multipart_plan_validates_thumbnail_and_includes_in_upload_effects() -> None:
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
        "thumbnail": {
            "index": -2,
            "offset": 0,
            "size": 128,
            "sha256": _SHA_B,
            "random_id": 2,
            "sender": None,
            "send_started": False,
            "message_id": None,
            "confirmed": False,
        },
        "preview_failures": {"poster": "generation_failed"},
    }
    _validate_plan(plan, 10, _SHA_A)
    assert [e["random_id"] for e in upload_effects(plan)] == [1, 2]

    bad = {**plan, "thumbnail": {**plan["thumbnail"], "index": -1}}
    with pytest.raises(TransferError, match="thumbnail journal"):
        _validate_plan(bad, 10, _SHA_A)


def test_local_decoders_smoke_heic_svg_pdf_and_mkv(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("pdftoppm"):
        pytest.skip("ffmpeg or pdftoppm unavailable")

    svg = tmp_path / "sample.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">'
        '<rect width="200" height="200" fill="#ff5500"/></svg>',
        encoding="utf-8",
    )
    svg_out = render(svg, ".svg")
    assert svg_out.startswith(b"\xff\xd8\xff") and svg_out.endswith(b"\xff\xd9")

    heic = tmp_path / "sample.heic"
    subprocess.run(  # noqa: S603
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=128x128:d=0.04",
            "-c:v",
            "libx265",
            "-frames:v",
            "1",
            "-f",
            "mov",
            str(heic),
        ],
        check=True,
    )
    heic_out = render(heic, ".heic")
    assert heic_out.startswith(b"\xff\xd8\xff") and heic_out.endswith(b"\xff\xd9")

    mkv = tmp_path / "sample.mkv"
    subprocess.run(  # noqa: S603
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=160x120:d=0.5",
            "-c:v",
            "libx264",
            str(mkv),
        ],
        check=True,
    )
    mkv_out = render(mkv, ".mkv")
    assert mkv_out.startswith(b"\xff\xd8\xff") and mkv_out.endswith(b"\xff\xd9")

    pdf = tmp_path / "sample.pdf"
    pdf.write_bytes(
        b"%PDF-1.4\n"
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>endobj\n"
        b"trailer<< /Root 1 0 R >>\n%%EOF\n"
    )
    pdf_out = render(pdf, ".pdf")
    assert pdf_out.startswith(b"\xff\xd8\xff") and pdf_out.endswith(b"\xff\xd9")


def test_thumbnail_route_verifies_thumb_doc_before_legacy_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from fastapi.testclient import TestClient

    from tests.support.app_fixtures import FakeRuntime, login, make_settings
    from tests.support.mongo_fixtures import new_store, register_test_backend
    from tgdrive.media.thumbnails import Thumbnail
    from tgdrive.web.app import create_app

    valid = _jpeg(b"valid-thumb")
    tampered = _jpeg(b"tampered-bytes")
    legacy = _jpeg(b"legacy-cover")
    thumb_doc = {
        "message_id": 77,
        "size": len(valid),
        "sha256": hashlib.sha256(valid).hexdigest(),
        "document_id": 770,
        "nonce": "a" * 32,
    }
    settings = make_settings(tmp_path)
    store = new_store(tmp_path / "store.json")
    item = store.add_file("/", "clip.mp4", 10, 1000, thumbnail=thumb_doc)
    cache_dir = covers.preview_cache_dir(settings.resolved_cache_dir)
    # Plant tampered bytes under thumb_doc message_id and valid bytes under legacy keys.
    covers.save(cache_dir, settings.storage_channel, 77, tampered)
    covers.save(cache_dir, settings.storage_channel, 10, legacy)
    covers.save(
        settings.resolved_cache_dir / "thumbnails",
        settings.storage_channel,
        10,
        legacy,
    )

    calls: list[str] = []

    async def fake_read_range(pool, channel_id, source, start, length, authorize, **kw):
        calls.append(f"range:{source['message_id']}")
        assert source["message_id"] == 77
        return valid

    async def fake_load_native(**kwargs):
        calls.append("native")
        return Thumbnail(legacy, "image/jpeg")

    monkeypatch.setattr("tgdrive.media.file_range.read_range", fake_read_range)
    monkeypatch.setattr("tgdrive.web.app.load_thumbnail", fake_load_native)
    runtime = FakeRuntime(store)
    register_test_backend(monkeypatch, settings, runtime.mongo)
    app = create_app(settings, runtime=runtime)
    with TestClient(app, base_url="https://testserver") as client:
        login(client)
        res = client.get("/api/v1/thumbnail", params={"path": "/" + item["id"]})
        assert res.status_code == 200
        assert res.content == valid
        assert calls == ["range:77"]
    store.close()


@pytest.fixture
def encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(encryption, "_key", b"k" * 32)


@pytest.mark.usefixtures("encryption_key")
async def test_cached_preview_images_are_encrypted_on_disk(tmp_path: Path) -> None:
    cache_dir = covers.preview_cache_dir(tmp_path)
    largest = _jpeg(b"private photo" * 5000)[: covers.MAX_BYTES - 2] + b"\xff\xd9"
    covers.save(cache_dir, -100, 1, largest)
    path = covers.location(cache_dir, -100, 1)
    stored = path.read_bytes()
    assert b"private photo" not in stored and not stored.startswith(b"\xff\xd8")
    assert covers.read(cache_dir, -100, 1) == largest
    # A damaged file or another key gives no image, never garbage.
    path.write_bytes(stored[:10])
    assert covers.read(cache_dir, -100, 1) is None
    path.write_bytes(stored)
    encryption.configure("ab" * 32)
    assert covers.read(cache_dir, -100, 1) is None


async def test_startup_encrypts_images_cached_by_an_earlier_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(encryption, "_key", None)
    cache_dir = covers.preview_cache_dir(tmp_path)
    image, moved = _jpeg(b"earlier"), _jpeg(b"moved")
    covers.save(cache_dir, -100, 1, image)
    covers.save(tmp_path / "thumbnails", -100, 2, moved)
    os.utime(covers.location(cache_dir, -100, 1), ns=(5, 5))
    monkeypatch.setattr(encryption, "_key", b"k" * 32)
    # A read before the conversion still works.
    assert covers.read(cache_dir, -100, 1) == image
    os.utime(covers.location(cache_dir, -100, 1), ns=(5, 5))

    await covers.CachedThumbnailRepair(cache_dir).start()

    files = [covers.location(cache_dir, -100, number) for number in (1, 2)]
    assert files[0].stat().st_mtime_ns == 5  # Still first in line for eviction.
    sealed = [path.read_bytes() for path in files]
    assert not any(data.startswith(b"\xff\xd8\xff") for data in sealed)
    assert covers.read(cache_dir, -100, 1) == image
    assert covers.read(cache_dir, -100, 2) == moved
    # The next start leaves them alone.
    await covers.CachedThumbnailRepair(cache_dir).start()
    assert [path.read_bytes() for path in files] == sealed

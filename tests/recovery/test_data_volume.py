"""The owner learns that DATA_DIR vanishes with the container."""

from __future__ import annotations

from pathlib import Path

import pytest

from tgdrive.recovery import data_volume

ROOT = "1 0 0:50 / / rw,relatime - overlay overlay rw,lowerdir=/var/lib\n"


def mountinfo(tmp_path, text):
    path = tmp_path / "mountinfo"
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def fresh_answers(monkeypatch):
    data_volume.data_directory_warning.cache_clear()
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    yield
    data_volume.data_directory_warning.cache_clear()


@pytest.mark.parametrize(
    ("mounts", "warns"),
    [
        ("", True),
        ("2 1 0:60 / /app/data rw - ext4 /dev/sda1 rw\n", False),
        ("2 1 8:1 / /app rw - ext4 /dev/sda1 rw\n", False),
        ("2 1 0:60 / /app/data rw - tmpfs tmpfs rw\n", True),
        ("2 1 0:60 / /app/database rw - ext4 /dev/sda1 rw\n", True),
    ],
    ids=["no-volume", "volume", "parent-volume", "memory", "similar-name"],
)
def test_container_without_a_persistent_mount_is_reported(tmp_path, mounts, warns):
    warning = data_volume.data_directory_warning(
        Path("/app/data"), mountinfo(tmp_path, ROOT + mounts)
    )
    assert bool(warning) is warns
    if warning:
        assert "/app/data" in warning


def test_server_without_a_container_and_unreadable_mounts_give_no_warning(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(data_volume, "_in_container", lambda _mounts: False)
    root = mountinfo(tmp_path, ROOT)
    assert data_volume.data_directory_warning(Path("/srv/data"), root) is None
    monkeypatch.setattr(data_volume, "_in_container", lambda _mounts: True)
    missing = tmp_path / "missing"
    assert data_volume.data_directory_warning(Path("/srv/data"), missing) is None


def test_mount_paths_with_spaces_are_matched(tmp_path):
    source = mountinfo(
        tmp_path, ROOT + "2 1 0:60 / /srv/my\\040data rw - ext4 /dev/sda1 rw\n"
    )
    assert data_volume.data_directory_warning(Path("/srv/my data"), source) is None

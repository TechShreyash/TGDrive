"""A container without a volume loses its data directory with every update."""

from __future__ import annotations

from pathlib import Path

import pytest

from tgdrive.core.container_storage import temporary_storage

OVERLAY = "600 500 0:50 / / rw,relatime - overlay overlay rw,lowerdir=/a"
DISK = "600 500 8:1 / / rw,relatime shared:1 - ext4 /dev/sda1 rw"
VOLUME = "610 600 8:1 /volumes/x/_data {} rw,relatime master:1 - ext4 /dev/sda1 rw"


def prepared(root: Path, *lines: str, marker: str | None = None) -> Path:
    (root / "proc/self").mkdir(parents=True)
    (root / "proc/self/mountinfo").write_text("\n".join(lines) + "\n")
    if marker is not None:
        (root / marker).parent.mkdir(parents=True, exist_ok=True)
        (root / marker).touch()
    return root


@pytest.mark.parametrize(
    ("lines", "marker", "temporary"),
    [
        ([OVERLAY], None, True),
        ([DISK], ".dockerenv", True),
        ([DISK], "run/.containerenv", True),
        # A normal server keeps its files.
        ([DISK], None, False),
        ([OVERLAY, VOLUME.format("/srv/drive/data")], None, False),
        ([OVERLAY, VOLUME.format("/srv/drive")], None, False),
        # Another directory's volume, or one with a similar name, does not count.
        ([OVERLAY, VOLUME.format("/srv/cache")], None, True),
        ([OVERLAY, VOLUME.format("/srv/drive/data-old")], None, True),
        (
            [OVERLAY, "611 600 0:51 / /srv/drive/data rw,nosuid - tmpfs tmpfs rw"],
            None,
            True,
        ),
        ([OVERLAY, "not a mount line"], None, True),
    ],
)
def test_data_directory_needs_a_volume_in_a_container(
    tmp_path, lines, marker, temporary
):
    root = prepared(tmp_path, *lines, marker=marker)
    assert temporary_storage(Path("/srv/drive/data"), root=root) is temporary


def test_mount_points_with_spaces_and_other_systems(tmp_path):
    root = prepared(tmp_path / "a", OVERLAY, VOLUME.format("/srv/my\\040drive"))
    assert temporary_storage(Path("/srv/my drive/data"), root=root) is False
    assert temporary_storage(Path("/srv/drive/data"), root=tmp_path / "none") is False

"""Lost Telegram documents are found in groups and listed by file name."""

from __future__ import annotations

import pytest

from tgdrive.recovery.missing_files import FILES_KEPT, MissingFiles, lost_documents
from tgdrive.recovery.staged_snapshot import missing_stand_in


@pytest.mark.asyncio
async def test_documents_are_checked_in_groups_and_known_losses_are_not_asked_again():
    groups = []

    async def check(group):
        groups.append(group)
        return {message: "missing" for message, _ in group if message % 100 == 7}

    documents = [(index, 5, "node", "name", True) for index in range(1, 251)]
    documents.append((missing_stand_in(0), 5, "node", "name", True))
    lost = await lost_documents(check, documents)
    assert [len(group) for group in groups] == [100, 100, 50]
    assert set(lost) == {7, 107, 207, missing_stand_in(0)}


def test_each_file_is_counted_once_and_a_missing_preview_is_not_a_missing_file():
    found = MissingFiles()
    page = [
        (1, 5, "a", "movie.mkv", True),
        (2, 5, "a", "movie.mkv", True),
        (3, 5, "a", "movie.mkv", False),
        (4, 5, "b", "photo.jpg", True),
        (5, 5, "b", "photo.jpg", False),
    ]
    found.add(page, {1: "missing", 2: "changed", 5: "missing"})
    assert found.value() == {
        "count": 1,
        "files": [{"id": "a", "name": "movie.mkv", "reason": "missing"}],
        "checked": 5,
    }
    # A stopped check continues from the saved value.
    resumed = MissingFiles(found.value())
    resumed.add([(6, 5, "c", "notes.txt", True)], {6: "missing"})
    assert resumed.value()["count"] == 2
    assert [row["name"] for row in resumed.files] == ["movie.mkv", "notes.txt"]


def test_count_stays_exact_when_there_are_too_many_names_to_keep():
    found = MissingFiles()
    page = [(index, 1, str(index), "x", True) for index in range(1, FILES_KEPT + 50)]
    found.add(page, {row[0]: "missing" for row in page})
    assert found.count == FILES_KEPT + 49
    assert len(found.files) == FILES_KEPT

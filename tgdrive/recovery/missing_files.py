"""Find files whose stored Telegram documents are gone, and list them by name."""

from __future__ import annotations

from itertools import batched

from tgdrive.recovery.staged_snapshot import is_missing_message

# Telegram returns at most this many messages for one request.
READ_BATCH = 100
# Names kept for the owner; the count is always exact.
FILES_KEPT = 1000


async def lost_documents(check, documents) -> dict[int, str]:
    """Return the reason for each document that Telegram no longer has.

    ``check`` receives up to 100 (message, size) pairs. A document that an
    earlier restore already listed as missing is not asked for again.
    """
    lost = {}
    wanted = {}
    for message, size, *_ in documents:
        if is_missing_message(message):
            lost[message] = "missing"
        else:
            wanted[message] = size
    for group in batched(wanted.items(), READ_BATCH, strict=False):
        lost |= await check(list(group))
    return lost


class MissingFiles:
    """Collect lost files page by page, so a check can stop and continue."""

    def __init__(self, saved=None):
        saved = saved or {}
        self.count = saved.get("count", 0)
        self.files = list(saved.get("files", []))
        self.checked = saved.get("checked", 0)

    def add(self, documents, lost) -> None:
        """Take one page of (message, size, node, name, is a file part) rows.

        A page always holds all documents of its files. A missing preview is not
        counted, because TGDrive draws a new one.
        """
        self.checked += len(documents)
        found = {}
        for message, _, node, name, required in documents:
            if required and message in lost:
                found.setdefault(node, {"id": node, "name": name})
                found[node].setdefault("reason", lost[message])
        self.count += len(found)
        self.files.extend(list(found.values())[: FILES_KEPT - len(self.files)])

    def value(self):
        return {"count": self.count, "files": self.files, "checked": self.checked}

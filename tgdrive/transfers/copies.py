"""Copy files and folders inside the drive.

A copy only adds catalog items, which list the Telegram messages of the originals.
Nothing is sent, so a selection of ordinary size is copied while the request waits. A
larger one becomes a job, which works through its folders page by page. The IDs of the
copies follow from the job, so after a restart it goes on without adding any twice.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from tgdrive.core.concurrency import owned_worker, owned_write
from tgdrive.core.errors import DriveError
from tgdrive.settings.managed_settings import SettingsProblem
from tgdrive.storage import pacing
from tgdrive.storage.catalog_copies import copy_id
from tgdrive.transfers.manager import TransferError
from tgdrive.transfers.tasks import TransferRecord, TransferStatus

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager

# More items than this become a job with progress in Transfers.
ITEMS_AT_ONCE = 1000


class CopyError(TransferError):
    """The copy cannot go on. The message says why."""


class Copy(NamedTuple):
    """The new items, or the job that adds them."""

    id: str
    items: list[dict[str, Any]]
    job: TransferRecord | None = None


async def copy_items(
    manager: TransferManager,
    paths: Sequence[str],
    destination: str,
    *,
    name: str | None = None,
    replace: bool = False,
    request_id: str | None = None,
    allow_job: bool = True,
    webdav: dict[str, Any] | None = None,
) -> Copy:
    """Copy visible items into a folder. A taken name gets a number.

    ``name`` is for a single item. With ``replace`` the item that has it goes to
    Trash as soon as the copy is complete. Without ``allow_job`` a copy of more items
    than one request adds is refused.
    """
    store, registry = manager.store, manager.registry
    nodes, folder = await asyncio.to_thread(store.check_copy, paths, destination)
    items = [node["_id"] for node in nodes]
    context = {
        "kind": "copy",
        "name": nodes[0]["name"] if len(nodes) == 1 else f"{len(nodes)} items",
        "destination": folder["path"],
        "destination_id": folder["id"],
        "copy_items": items,
        "copy_name": name,
        "copy_replace": replace,
    }
    if webdav is not None:
        context["webdav"] = dict(webdav)
    identity = secrets.token_urlsafe(16)
    if request_id is not None:
        # Repeating a request whose answer was lost gives the same result.
        selection = "\n".join((request_id, folder["id"], *items))
        identity = copy_id("request", selection)
    known = {record.id for record in registry.list()} if request_id else set()
    if identity not in known:
        added = await owned_write(
            store.add_copies,
            identity,
            items,
            folder["id"],
            name,
            replace=replace,
            limit=ITEMS_AT_ONCE,
        )
        if added is not None:
            return Copy(identity, added)
        if not allow_job:
            raise SettingsProblem(
                f"This demo copies at most {ITEMS_AT_ONCE:,} items at once.",
                code="DEMO_MODE_READ_ONLY",
                status=403,
            )
    record = await registry.create("queued", transfer_id=identity, context=context)
    if not record.terminal:
        spawn_copy(manager, record)
    return Copy(identity, [], record)


def spawn_copy(manager: TransferManager, record: TransferRecord) -> None:
    manager.registry.spawn(record.id, lambda item: _run(manager, item))


async def _run(manager: TransferManager, record: TransferRecord) -> None:
    try:
        await _copy(manager, record)
    except DriveError as error:
        raise CopyError(str(error)) from error


async def _copy(manager: TransferManager, record: TransferRecord) -> None:
    store, registry, context = manager.store, manager.registry, record.context
    roots, parent, name = (
        context["copy_items"],
        context["destination_id"],
        context.get("copy_name"),
    )
    if manager._ensure_catalog is not None:
        await manager._ensure_catalog()
    await registry.update(
        record.id, status=TransferStatus.RUNNING, phase="copying", save=False
    )
    total = await asyncio.to_thread(store.copy_files, roots)
    replace = bool(context.get("copy_replace"))
    # What this copy replaces keeps its name until the copy is complete.
    added = await owned_worker(store.add_copies, record.id, roots, parent, name)
    assert added is not None  # Only a limit can refuse.
    folders = [
        source
        for source, item in zip(roots, added, strict=True)
        if item["type"] == "folder"
    ]
    copied = len(roots) - len(folders)
    while folders:
        source, after = folders.pop(), None
        while True:
            await pacing.background.wait()
            if record.cancel_event.is_set():
                return  # What was copied until now stays.
            page = await owned_worker(
                store.add_copied_page, record.id, source, after, roots
            )
            folders += page.folders
            copied += page.files
            # Items can be added to the original meanwhile.
            await registry.update(
                record.id, current=copied, total=max(total, copied), save=False
            )
            after = page.after
            if after is None:
                break
    if replace:
        [root] = roots
        await owned_worker(store.finish_copy, record.id, root, parent, name)
    await registry.update(
        record.id,
        status=TransferStatus.COMPLETED,
        phase="completed",
        current=copied,
        total=copied,
    )

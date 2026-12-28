"""Imports from several links that the owner pasted together."""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Literal

from tgdrive.core.concurrency import journalled, owned_worker
from tgdrive.transfers.remote_pipeline import spawn_url_import, url_import_context
from tgdrive.transfers.torrent_pipeline import (
    require_engine,
    spawn_torrent,
    torrent_context,
)

if TYPE_CHECKING:
    from tgdrive.transfers.manager import TransferManager
    from tgdrive.transfers.tasks import TransferRecord

type LinkKind = Literal["url", "torrent"]
MAX_LINKS = 100


def check_link(manager: TransferManager, kind: LinkKind, source: str) -> None:
    """Refuse a link that can never work. Its job checks the rest."""
    from tgdrive.transfers.torrent import validate_source

    if kind == "torrent":
        validate_source(source)
        if source[:7].lower() == "magnet:":
            return
    manager.remote.check_url(source)


@journalled
async def start_links(
    manager: TransferManager,
    kind: LinkKind,
    sources: list[str],
    destination: str,
    *,
    single_threaded: bool = False,
    select_files: bool = False,
) -> list[TransferRecord]:
    """Save one job for each checked link in one transaction, then start them.

    Links at the end get no job while too many transfers are unfinished.
    """
    if kind == "torrent":
        require_engine()
    if manager._check_upload_allowed is not None:
        await owned_worker(manager._check_upload_allowed)
    binding = await owned_worker(manager.store.upload_destination, destination)
    phase = "torrent_metadata" if kind == "torrent" else "checking_source"
    records = await manager.registry.create_group(
        phase,
        [
            (
                secrets.token_urlsafe(18),
                0,
                torrent_context(binding, source, select_files=select_files)
                if kind == "torrent"
                else url_import_context(
                    binding, source, single_threaded=single_threaded
                ),
            )
            for source in sources
        ],
    )
    for record in records:
        if record.terminal:
            continue  # Cancelled while the others were saved.
        if kind == "torrent":
            spawn_torrent(manager, record)
        else:
            spawn_url_import(manager, record)
    return records

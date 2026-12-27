"""Turn a finished transfer into one event for the owner's Logs."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any, NamedTuple

# Files deleted within the same ten minutes are shown as one event.
_TRASH_SECONDS = 600


class TransferFacts(NamedTuple):
    details: dict[str, object]
    group: str | None


def _files(context: Mapping[str, Any]) -> int | None:
    """How many files a torrent or an extraction holds."""
    manifest = context.get("torrent_manifest")
    if isinstance(manifest, dict) and manifest.get("is_folder"):
        chosen = context.get("torrent_selection") or manifest.get("files")
        return len(chosen) if isinstance(chosen, list) and chosen else None
    plan = context.get("archive_plan")
    files = plan.get("files") if isinstance(plan, dict) else None
    return len(files) if isinstance(files, list) and files else None


def _destination_id(context: Mapping[str, Any]) -> str | None:
    identity, path = context.get("destination_id"), context.get("destination")
    if isinstance(identity, str):
        return identity
    return path.rstrip("/").rpartition("/")[2] if isinstance(path, str) else None


def transfer_facts(
    record: Any,
    *,
    error_type: str | None,
    folder_name: Any = None,
) -> TransferFacts:
    """Read what is already in memory. Nothing here may wait or ask the database."""
    context: Mapping[str, Any] = record.context
    deleting = context.get("kind") == "delete"
    began = record.started_at or record.created_at
    details: dict[str, object] = {
        "job": record.id,
        "error": error_type,
        "account": context.get("sender"),
    }
    # A job that TGDrive stopped also spent the time while TGDrive was off.
    if not record.requires_new_upload and record.finished_at is not None:
        details["seconds"] = max(0.0, record.finished_at - began)
    retries = context.get("retry_attempt") or context.get("source_attempt")
    if type(retries) is int and retries > 0:
        details["attempt"] = retries + 1
    parent = record.workspace_parent_id
    if deleting:
        window = int(time.time() // _TRASH_SECONDS)
        return TransferFacts(details, f"trash-{window}")
    details["size"] = record.total or context.get("size")
    details["items"] = _files(context)
    if parent is not None:
        return TransferFacts(details, f"job-{parent}")

    folder = context.get("folder_upload")
    if isinstance(folder, dict) and isinstance(folder.get("id"), str):
        details["destination"] = folder.get("name")
        return TransferFacts(details, f"folder-{folder['id'][:64]}")
    label = context.get("bot_folder_label")
    if label is None and folder_name is not None:
        identity = _destination_id(context)
        label = folder_name(identity) if identity else None
    details["destination"] = label
    return TransferFacts(details, None)

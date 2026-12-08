"""Shared projection for live and archived transfer-history members."""

from __future__ import annotations

import unicodedata

FOLDER_KINDS = ("upload", "receiving")
_RANK = {
    status: rank
    for rank, status in enumerate(
        ("completed", "cancelled", "error", "queued", "cancelling", "running")
    )
}
STATUS_RANKS = {
    **{status: (rank,) for status, rank in _RANK.items() if status != "cancelling"},
    "all": tuple(_RANK.values()),
    "finished": (_RANK["completed"], _RANK["cancelled"], _RANK["error"]),
    "running": (_RANK["cancelling"], _RANK["running"]),
}


def folder_identity(kind, folder):
    if (
        kind in FOLDER_KINDS
        and isinstance(folder, dict)
        and isinstance(folder.get("id"), str)
        and folder["id"]
    ):
        return folder["id"]
    return None


def task_identity(row):
    folder_id = folder_identity(row.get("kind"), row.get("folder_upload"))
    return "folder:" + folder_id if folder_id else "job:" + row["id"]


def fold_name(name):
    return unicodedata.normalize("NFC", str(name)).casefold()


def task_member(row):
    folder = row.get("folder_upload") or {}
    folder_id = folder_identity(row.get("kind"), folder)
    return {
        "task_id": task_identity(row),
        "created_at": folder.get("created_at", row["created_at"])
        if folder_id
        else row["created_at"],
        "folder_id": folder_id,
        "status_rank": _RANK[row["status"]],
        "name": fold_name(row.get("name", "")),
        "folder_name": fold_name(folder.get("name", "")) if folder_id else "",
    }


def observe_task(tasks, row, query, excluded, *, archived=False):
    if row.get("kind") == "delete":
        return
    member = task_member(row)
    identity = member["task_id"]
    if identity in excluded:
        return
    task = tasks.setdefault(
        identity,
        {
            "task_id": identity,
            "created_at": member["created_at"],
            "status_rank": member["status_rank"],
            "matches": False,
            "archived": False,
        },
    )
    task["created_at"] = min(task["created_at"], member["created_at"])
    task["status_rank"] = max(task["status_rank"], member["status_rank"])
    task["matches"] |= query in member["name"] or query in member["folder_name"]
    task["archived"] |= archived


def task_key(task):
    return task["created_at"], task["task_id"]


def cursor_anchor(before):
    if before is None:
        return None
    at, identity = before
    return at, identity if identity.startswith("folder:") else "job:" + identity


def cursor_page(jobs, anchor, has_more):
    at, identity = anchor if has_more else (None, None)
    return {
        "jobs": jobs,
        "has_more": has_more,
        "next_before": at,
        "next_before_id": identity.removeprefix("job:") if identity else None,
    }


def ordered_members(selected, archived, live):
    order = {identity: index for index, identity in enumerate(selected)}
    members = {row["id"]: row for row in archived if task_identity(row) in order}
    members.update((row["id"], row) for row in live if task_identity(row) in order)
    return sorted(
        members.values(),
        key=lambda row: (order[task_identity(row)], row["created_at"], row["id"]),
    )

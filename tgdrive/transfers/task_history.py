"""Shared projection for live and archived transfer-history members."""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

type HistoryCursor = tuple[float, str]
type HistoryJob = dict[str, Any]


class HistoryContinuation(TypedDict):
    jobs: list[HistoryJob]
    has_more: Literal[True]
    next_before: float
    next_before_id: str


class HistoryLastPage(TypedDict):
    jobs: list[HistoryJob]
    has_more: Literal[False]
    next_before: None
    next_before_id: None


type CursorHistoryPage = HistoryContinuation | HistoryLastPage


class NumberedHistoryPage(TypedDict):
    jobs: list[HistoryJob]
    page: int
    page_size: int
    total_tasks: int
    total_pages: int
    has_more: bool
    offset: int
    next_offset: int


type HistoryPage = CursorHistoryPage | NumberedHistoryPage


@dataclass(frozen=True, slots=True)
class HistoryQuery:
    status: str = "all"
    limit: int = 20
    query: str = ""
    page: int = 1
    offset: int | None = None
    exclude_folders: tuple[str, ...] = ()
    cursor: bool = False
    before: HistoryCursor | None = None


class TaskPosition(TypedDict):
    task_id: str
    created_at: float


class TaskMember(TaskPosition):
    folder_id: str | None
    status_rank: int
    name: str
    folder_name: str
    source_text: str


class ProjectedTask(TaskPosition):
    status_rank: int
    matches: bool
    archived: bool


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


def legacy_statuses(status: str) -> tuple[str, ...]:
    return tuple(name for name, rank in _RANK.items() if rank in STATUS_RANKS[status])


def folder_identity(kind: object, folder: object) -> str | None:
    if (
        kind in FOLDER_KINDS
        and isinstance(folder, dict)
        and isinstance(folder.get("id"), str)
        and folder["id"]
    ):
        return folder["id"]
    return None


def task_identity(row: HistoryJob) -> str:
    folder_id = folder_identity(row.get("kind"), row.get("folder_upload"))
    return "folder:" + folder_id if folder_id else "job:" + row["id"]


def _same_file(row: HistoryJob) -> tuple[object, ...]:
    destination = str(row.get("destination") or "/").rstrip("/").rsplit("/", 1)[-1]
    folder = folder_identity(row.get("kind"), row.get("folder_upload"))
    # The last part of a path is the folder's own ID, so it survives a move.
    return row.get("name"), row.get("total"), destination, folder


def can_be_replaced(row: HistoryJob, by: HistoryJob) -> bool:
    """Whether ``by`` sends the same file again that a restart cut off in ``row``."""
    return (
        row["status"] == "error"
        and row.get("interrupted_upload_recovery") == "start_again"
        and row.get("kind") == by.get("kind") == "upload"
        and row["id"] != by["id"]
        and _same_file(row) == _same_file(by)
    )


def fold_name(name: object) -> str:
    return unicodedata.normalize("NFC", str(name)).casefold()


def source_search_text(row: HistoryJob) -> str:
    webdav = row.get("webdav")
    if isinstance(webdav, dict):
        password_name = webdav.get("password_name")
        extra = password_name if isinstance(password_name, str) else ""
        return fold_name("webdav " + extra)
    return ""


def task_member(row: HistoryJob) -> TaskMember:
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
        "source_text": source_search_text(row),
    }


def observe_task(
    tasks: dict[str, ProjectedTask],
    row: HistoryJob,
    query: str,
    excluded: set[str],
    *,
    archived: bool = False,
) -> None:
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
    task["matches"] |= (
        query in member["name"]
        or query in member["folder_name"]
        or query in member["source_text"]
    )
    task["archived"] |= archived


def task_key(task: TaskPosition) -> HistoryCursor:
    return task["created_at"], task["task_id"]


def job_key(job: HistoryJob) -> HistoryCursor:
    return job["created_at"], job["id"]


def cursor_page(
    jobs: list[HistoryJob], anchor: HistoryCursor | None
) -> CursorHistoryPage:
    if anchor is None:
        return {
            "jobs": jobs,
            "has_more": False,
            "next_before": None,
            "next_before_id": None,
        }
    at, identity = anchor
    return {
        "jobs": jobs,
        "has_more": True,
        "next_before": at,
        "next_before_id": identity,
    }


def ordered_members(
    selected: Iterable[str], archived: Iterable[HistoryJob], live: Iterable[HistoryJob]
) -> list[HistoryJob]:
    order = {identity: index for index, identity in enumerate(selected)}
    members = {row["id"]: row for row in archived if task_identity(row) in order}
    members.update((row["id"], row) for row in live if task_identity(row) in order)
    return sorted(
        members.values(),
        key=lambda row: (order[task_identity(row)], *job_key(row)),
    )

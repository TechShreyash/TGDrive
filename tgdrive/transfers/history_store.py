"""Transfer history store: indexed reads, pagination, backfill, and atomic clearing."""

from __future__ import annotations

import asyncio
import copy
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from pymongo import DeleteOne, ReplaceOne
from pymongo.client_session import ClientSession
from pymongo.collection import Collection
from pymongo.errors import PyMongoError

from tgdrive.core.concurrency import owned_worker
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.transfers.lifecycle import bot_cleanup_pending_for
from tgdrive.transfers.task_history import (
    FOLDER_KINDS,
    STATUS_RANKS,
    CursorHistoryPage,
    HistoryCursor,
    HistoryJob,
    HistoryPage,
    HistoryQuery,
    NumberedHistoryPage,
    ProjectedTask,
    cursor_page,
    fold_name,
    folder_identity,
    job_key,
    legacy_statuses,
    observe_task,
    ordered_members,
    source_search_text,
    task_identity,
    task_key,
)
from tgdrive.transfers.task_history_index import TaskHistoryIndex

if TYPE_CHECKING:
    from tgdrive.transfers.tasks import TransferRecord

logger = logging.getLogger(__name__)
_TERMINAL_STATUS_VALUES = ("completed", "error", "cancelled")
# Every database backup contains the finished history, so it has an end. Entries
# expire after this many days.
HISTORY_DAYS = 90
# With more entries than this, the oldest ones go after a shorter time.
HISTORY_ROWS = 20_000
CROWDED_HISTORY_DAYS = 7
# Other changes run between two steps of the cleanup.
_EXPIRY_PAUSE_SECONDS = 0.2


def webdav_summary(record: TransferRecord) -> dict[str, str | None] | None:
    """Public WebDAV attribution without internal replace/trash fields."""
    raw = record.committed.lifecycle.extra.get("webdav")
    if not isinstance(raw, dict):
        return None
    name = raw.get("password_name")
    return {"password_name": name if isinstance(name, str) and name else None}


class TransferHistoryStore:
    """Own archived history storage, read-model indexing, paging, and atomic clear."""

    def __init__(
        self,
        *,
        mongo: Any = None,
        mongo_backend: Any = None,
        max_entries: int = 1000,
        write: Callable[..., Awaitable[Any]],
    ) -> None:
        self._mongo = mongo
        self._mongo_backend = mongo_backend
        self._max_entries = max_entries
        self._write = write
        self._history: dict[str, dict[str, Any]] = {}
        self._index: TaskHistoryIndex | None = (
            TaskHistoryIndex(mongo_backend, mongo)
            if isinstance(mongo, Collection) and mongo_backend is not None
            else None
        )
        self._builder: asyncio.Task[None] | None = None
        self._retry_at = 0.0
        self._shutting_down = False

    @staticmethod
    def snapshot(record: TransferRecord, *, retained: bool = True) -> dict[str, Any]:
        """Public summary without source URLs, credentials or payload context."""
        committed = record.committed
        lifecycle = committed.lifecycle
        summary = committed.as_dict() | {
            "name": lifecycle.name or "Transfer",
            "kind": committed.history_kind,
            "destination": lifecycle.destination or "/",
            "retained": retained,
        }
        webdav = webdav_summary(committed)
        if webdav is not None:
            summary["webdav"] = webdav
        if not retained and not committed.requires_new_upload:
            summary["error"] = (
                "Transfer failed" if committed.status.value == "error" else None
            )
        return summary

    @staticmethod
    def archive_document(record: TransferRecord) -> dict[str, Any]:
        committed = record.committed
        summary = TransferHistoryStore.snapshot(committed, retained=False)
        return {
            "_id": committed.id,
            "archived": True,
            "created_at": committed.created_at,
            "status": committed.status.value,
            "search_name": fold_name(summary["name"]),
            "summary": summary,
        }

    async def save_new_live(self, document: dict[str, Any]) -> None:
        if self._index is not None:
            await owned_worker(self._index.save_new_live, document)
        else:
            await self._write(
                "replace_one", {"_id": document["_id"]}, document, upsert=True
            )

    async def save_new_group(self, documents: list[dict[str, Any]]) -> None:
        if self._index is not None and await owned_worker(
            self._index.save_new_group, documents
        ):
            return
        for document in documents:
            await self.save_new_live(document)

    async def mark_replaced(self, identity: str, by: HistoryJob) -> bool:
        """Show an archived upload as sent again, if ``by`` sends the same file."""
        if self._index is None:
            return False
        return await owned_worker(self._index.mark_replaced, identity, by)

    async def remove_records(self, records: list[TransferRecord]) -> None:
        """Replace finished live rows with their history rows, all or none."""
        archives = [
            self.archive_document(record)
            for record in records
            if record.terminal and record.history_visible
        ]
        kept = {archive["_id"] for archive in archives}
        hidden = [record.id for record in records if record.id not in kept]
        if self._index is not None:
            await owned_worker(self._index.archive, archives, hidden)
        elif self._mongo is not None:
            await self._write(
                "bulk_write",
                [
                    *(ReplaceOne({"_id": row["_id"]}, row) for row in archives),
                    *(DeleteOne({"_id": identity}) for identity in hidden),
                ],
            )
        else:
            # Nonpersistent test runtimes stay bounded; MongoDB archives are paged.
            self._history.update((row["_id"], row["summary"]) for row in archives)
            excess = max(0, len(self._history) - self._max_entries)
            for key in sorted(
                self._history, key=lambda key: self._history[key]["created_at"]
            )[:excess]:
                del self._history[key]

    async def history(
        self,
        live_records: Iterable[TransferRecord],
        *,
        status: str = "all",
        before: HistoryCursor | None = None,
        limit: int = 50,
        query: str = "",
    ) -> CursorHistoryPage:
        result = await self._read_history(
            live_records,
            HistoryQuery(
                status=status, limit=limit, query=query, cursor=True, before=before
            ),
        )
        return cast(CursorHistoryPage, result)

    async def task_history(
        self,
        live_records: Iterable[TransferRecord],
        *,
        status: str = "all",
        page: int = 1,
        limit: int = 20,
        query: str = "",
        offset: int | None = None,
        exclude_folders: Iterable[str] = (),
    ) -> NumberedHistoryPage:
        result = await self._read_history(
            live_records,
            HistoryQuery(
                status=status,
                page=page,
                limit=limit,
                query=query,
                offset=offset,
                exclude_folders=tuple(exclude_folders),
            ),
        )
        return cast(NumberedHistoryPage, result)

    async def _read_history(
        self, live_records: Iterable[TransferRecord], options: HistoryQuery
    ) -> HistoryPage:
        if (
            options.status not in STATUS_RANKS
            or type(options.page) is not int
            or options.page < 1
            or type(options.limit) is not int
            or not 1 <= options.limit <= 200
            or not isinstance(options.query, str)
            or len(options.query) > 255
            or (
                options.offset is not None
                and (type(options.offset) is not int or options.offset < 0)
            )
        ):
            raise ValueError("Invalid transfer history page")
        # Progress and recovery lifecycles belong to the event loop. The worker
        # sees copied public snapshots and streams archived summaries in batches.
        live = [
            self.snapshot(record) for record in live_records if record.history_visible
        ]
        options = replace(options, query=fold_name(options.query.strip()))
        before = options.before
        if before is not None and not before[1].startswith(("job:", "folder:")):
            return await asyncio.to_thread(self._legacy_history, live, options, before)
        if self._index is not None:
            result = await asyncio.to_thread(self._index.numbered, live, options)
            if result is not None:
                return result
            self._start_builder()
        return await asyncio.to_thread(self._numbered_history, live, options)

    def _legacy_history(
        self, live: list[HistoryJob], options: HistoryQuery, before: HistoryCursor
    ) -> CursorHistoryPage:
        """Continue an in-flight traversal using the original ungrouped cursor."""
        statuses = legacy_statuses(options.status)

        def matches(row: HistoryJob) -> bool:
            return (
                row.get("kind") != "delete"
                and row["status"] in statuses
                and job_key(row) < before
                and (
                    options.query in fold_name(row.get("name", ""))
                    or options.query in source_search_text(row)
                )
            )

        if self._mongo is None:
            archived = (
                copy.deepcopy(row)
                for row in list(self._history.values())
                if matches(row)
            )
        else:
            at, identity = before
            archive_filter: dict[str, Any] = {
                "archived": True,
                "status": {"$in": list(statuses)},
            }
            cursor_clause = {
                "$or": [
                    {"created_at": {"$lt": at}},
                    {"created_at": at, "_id": {"$lt": identity}},
                ]
            }
            if options.query:
                literal = {"$regex": re.escape(options.query)}
                archive_filter["$and"] = [
                    cursor_clause,
                    {
                        "$or": [
                            {"search_name": literal},
                            {"archive_source_text": literal},
                        ]
                    },
                ]
            else:
                archive_filter.update(cursor_clause)
            cursor = (
                self._mongo.find(archive_filter)
                .sort([("created_at", -1), ("_id", -1)])
                .limit(options.limit + 1)
            )
            try:
                archived = iter([row["summary"] for row in cursor])
            finally:
                cursor.close()
        members = {row["id"]: row for row in archived}
        members.update((row["id"], row) for row in live if matches(row))
        ordered = sorted(members.values(), key=job_key, reverse=True)
        jobs = ordered[: options.limit]
        anchor = job_key(jobs[-1]) if len(ordered) > options.limit else None
        return cursor_page(jobs, anchor)

    def _task_archive_rows(
        self, selected: set[str] | None = None, *, session: ClientSession | None = None
    ) -> Iterator[HistoryJob]:
        """Only read full summaries for selected tasks."""
        if self._mongo is not None:
            query: dict[str, Any] = {"archived": True}
            if selected is not None:
                query["$or"] = [
                    {
                        "summary.folder_upload.id": {
                            "$in": [
                                key[7:] for key in selected if key.startswith("folder:")
                            ]
                        }
                    },
                    {
                        "_id": {
                            "$in": [
                                key[4:] for key in selected if key.startswith("job:")
                            ]
                        }
                    },
                ]
            projection = (
                {"summary": 1}
                if selected is not None
                else {
                    "summary.id": 1,
                    "summary.kind": 1,
                    "summary.name": 1,
                    "summary.status": 1,
                    "summary.created_at": 1,
                    "summary.folder_upload.id": 1,
                    "summary.folder_upload.name": 1,
                    "summary.folder_upload.created_at": 1,
                }
            )
            cursor = (
                self._mongo.find(query, projection, session=session)
                if session is not None
                else self._mongo.find(query, projection)
            )
            try:
                for document in cursor.batch_size(200):
                    yield document["summary"]
            finally:
                cursor.close()
            return
        for row in list(self._history.values()):
            if selected is None or task_identity(row) in selected:
                yield copy.deepcopy(row)

    def _numbered_history(
        self, live: list[HistoryJob], options: HistoryQuery
    ) -> HistoryPage:
        live_ids = {row["id"] for row in live}
        tasks: dict[str, ProjectedTask] = {}
        excluded = {"folder:" + identity for identity in options.exclude_folders}
        status, query, limit = options.status, options.query, options.limit
        page, offset, before = options.page, options.offset, options.before

        # Read task summaries and selected members from the same MongoDB view
        # while the index is rebuilding.
        backend = self._mongo_backend
        snapshot = (
            backend.client.start_session(snapshot=True)
            if self._index is not None and backend is not None
            else nullcontext()
        )
        with snapshot as session:
            for row in self._task_archive_rows(session=session):
                if row["id"] not in live_ids:
                    observe_task(tasks, row, query, excluded, archived=True)
            for row in live:
                observe_task(tasks, row, query, excluded)
            matching = sorted(
                (
                    task
                    for task in tasks.values()
                    if task["matches"]
                    and task["status_rank"] in STATUS_RANKS[status]
                    and (before is None or task_key(task) < before)
                ),
                key=task_key,
                reverse=True,
            )
            total = len(matching)
            pages = max(1, (total + limit - 1) // limit)
            if offset is None:
                page = min(page, pages)
                offset = (page - 1) * limit
            selected = [task["task_id"] for task in matching[offset : offset + limit]]
            archived_ids = {
                identity for identity in selected if tasks[identity]["archived"]
            }
            archived = (
                (
                    row
                    for row in self._task_archive_rows(archived_ids, session=session)
                    if row["id"] not in live_ids
                )
                if archived_ids
                else ()
            )
            jobs = ordered_members(selected, archived, live)
        has_more = offset + limit < total
        if options.cursor:
            return cursor_page(
                jobs, task_key(tasks[selected[-1]]) if has_more else None
            )
        return {
            "jobs": jobs,
            "page": page,
            "page_size": limit,
            "total_tasks": total,
            "total_pages": pages,
            "has_more": has_more,
            "offset": offset,
            "next_offset": min(total, offset + limit),
        }

    def _start_builder(self) -> None:
        if (
            not self._shutting_down
            and self._builder is None
            and time.monotonic() >= self._retry_at
        ):
            self._builder = asyncio.create_task(
                self._rebuild_index(), name="transfer-history-index"
            )

    async def expire(self, live: Callable[[], Iterable[TransferRecord]]) -> int:
        """Delete old finished history in small steps; returns the number of rows.

        Only archived summaries go, never a job that can still run, be retried or
        needs a cleanup. A folder stays while one of its files is such a job.
        """
        index = self._index
        if index is None:
            return 0  # Without MongoDB the history has a fixed size already.
        if not await asyncio.to_thread(index.ready):
            self._start_builder()
            if self._builder is not None:
                await asyncio.shield(self._builder)
            if not await asyncio.to_thread(index.ready):
                return 0
        found = rows = await asyncio.to_thread(index.count_rows)
        now = time.time()
        for days, limit in ((HISTORY_DAYS, 0), (CROWDED_HISTORY_DAYS, HISTORY_ROWS)):
            keep: set[str] = set()
            while rows > limit:
                keep.update(
                    "folder:" + folder
                    for record in live()
                    if (folder := record.history_folder) is not None
                )
                tasks = await asyncio.to_thread(
                    index.expired_tasks, now - days * 86400, keep
                )
                if not tasks:
                    break
                tasks = tasks[: rows - limit]  # Each has at least one row.
                done = False
                while not done:
                    removed, done = await owned_worker(index.expire_step, tasks)
                    rows -= removed
                    await asyncio.sleep(_EXPIRY_PAUSE_SECONDS)
        return found - rows

    async def _rebuild_index(self) -> None:
        index = self._index
        if index is None:
            return
        try:
            await owned_worker(index.ensure_indexes)
            for step in (index.rebuild_step, index.clean_step):
                while not await owned_worker(step):
                    pass
        except (DatabaseUnavailable, PyMongoError, ValueError, KeyError) as error:
            self._retry_at = time.monotonic() + 30
            logger.warning(
                "Could not rebuild transfer history index (%s)", type(error).__name__
            )
        finally:
            self._builder = None

    async def clear(
        self,
        live_records: Iterable[TransferRecord],
        durable: dict[str, dict[str, Any]],
        *,
        exclude_folders: Iterable[str] = (),
    ) -> int:
        """Forget finished display history without discarding recovery state."""
        visible = [record for record in live_records if record.history_visible]
        active_folders = set(exclude_folders) | {
            folder
            for record in visible
            if not record.terminal and (folder := record.history_folder) is not None
        }
        live = [
            record
            for record in visible
            if record.terminal
            and record.history_folder not in active_folders
            and not bot_cleanup_pending_for(record.lifecycle)
            and not bot_cleanup_pending_for(record.committed.lifecycle)
        ]

        if self._mongo is not None:
            live_ids = [record.id for record in live]
            marker = {"$set": {"data.lifecycle.history_cleared": True}}
            query: dict[str, Any] = {
                "archived": True,
                "status": {"$in": list(_TERMINAL_STATUS_VALUES)},
                "$or": [
                    {"summary.kind": {"$nin": list(FOLDER_KINDS)}},
                    {"summary.folder_upload.id": {"$nin": sorted(active_folders)}},
                ],
            }
            if self._index is not None:
                cleared = await owned_worker(
                    self._index.clear,
                    query,
                    active_folders,
                    live_ids,
                    marker,
                )
            elif self._mongo_backend is not None and callable(
                getattr(self._mongo_backend, "transaction", None)
            ):

                def commit_clear(session: ClientSession) -> int:
                    self._mongo_backend.fence(session)
                    removed = self._mongo.delete_many(
                        query, session=session
                    ).deleted_count
                    if live_ids:
                        self._mongo.update_many(
                            {"_id": {"$in": live_ids}}, marker, session=session
                        )
                    return removed

                cleared = await owned_worker(
                    self._mongo_backend.transaction, commit_clear
                )
            else:
                result = await self._write("delete_many", query)
                cleared = result.deleted_count
                if live_ids:
                    await self._write("update_many", {"_id": {"$in": live_ids}}, marker)
        else:
            removed = [
                identity
                for identity, row in self._history.items()
                if folder_identity(row.get("kind"), row.get("folder_upload"))
                not in active_folders
            ]
            for identity in removed:
                del self._history[identity]
            cleared = len(removed)

        # Workers can prepare recovery changes between journal commits. A
        # history clear commits only the display marker, never that lifecycle.
        for record in live:
            record.context["history_cleared"] = True
            saved = durable.get(record.id)
            if saved is not None:
                saved.setdefault("lifecycle", {})["history_cleared"] = True
        return cleared + len(live)

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self._builder is not None:
            self._builder.cancel()
            await asyncio.gather(self._builder, return_exceptions=True)

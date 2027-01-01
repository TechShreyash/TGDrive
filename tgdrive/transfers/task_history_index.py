"""Rebuildable MongoDB read model for transfer history."""

from __future__ import annotations

import re
import secrets
import time
from typing import Any

import pymongo
from pymongo import DeleteOne, ReplaceOne, UpdateOne
from pymongo.client_session import ClientSession

from tgdrive.transfers.task_history import (
    STATUS_RANKS,
    HistoryJob,
    HistoryPage,
    HistoryQuery,
    ProjectedTask,
    TaskPosition,
    can_be_replaced,
    cursor_page,
    observe_task,
    ordered_members,
    task_key,
    task_member,
)

HISTORY_INDEX = "transfer_history_index"
_BATCH = 256
_SCAN_SECONDS = 60
_SEARCH_WINDOW_LIMIT = 512
_ORDER = [("created_at", -1), ("task_id", -1)]


def _page_window(offset, limit, extra):
    # Each live task can move the archived page boundary back by one.
    return max(0, offset - len(extra)), limit + len(extra)


def _search_window(skip, size):
    stages = [{"$sort": dict(_ORDER)}]
    if skip:
        stages.append({"$skip": skip})
    return [*stages, {"$limit": size}]


class TaskHistoryIndex:
    def __init__(self, backend, jobs):
        self.backend = backend
        self.jobs = jobs
        self.state = backend.db.runtime
        self.tasks = backend.db.transfer_tasks

    def ensure_indexes(self):
        self.tasks.create_index([("generation", 1), *_ORDER])
        self.tasks.create_index([("generation", 1), ("status_rank", 1), *_ORDER])
        self.jobs.create_index(
            [("archive_task", 1)], partialFilterExpression={"archived": True}
        )

    def _header(self, session):
        return self.state.find_one({"_id": HISTORY_INDEX}, session=session)

    def _index_entry(self, archive, generation):
        item = task_member(archive["summary"])
        identity = item["task_id"]
        updates = {
            "archive_task": identity,
            "search_name": item["name"],
            "archive_folder_name": item["folder_name"],
            "archive_source_text": item["source_text"],
        }
        task_update = UpdateOne(
            {"_id": f"{generation}:{identity}"},
            {
                "$setOnInsert": {
                    "generation": generation,
                    "task_id": identity,
                    "folder_id": item["folder_id"],
                },
                "$min": {"created_at": item["created_at"]},
                "$max": {"status_rank": item["status_rank"]},
            },
            upsert=True,
        )
        return updates, task_update

    def rebuild_step(self):
        """Advance one bounded, fenced batch. Replaying each update is safe."""

        def step(session):
            self.backend.fence(session)
            header = self._header(session)
            if header is None:
                header = {
                    "_id": HISTORY_INDEX,
                    "generation": secrets.token_hex(12),
                    "after": None,
                    "ready": False,
                    "total_tasks": 0,
                }
                self.state.insert_one(header, session=session)
            generation = header["generation"]
            if "total_tasks" not in header:
                # A generation built by an earlier version already has rows.
                count = self.tasks.count_documents(
                    {"generation": generation}, session=session
                )
                self.state.update_one(
                    {"_id": HISTORY_INDEX},
                    {"$set": {"total_tasks": count}},
                    session=session,
                )
            if header["ready"]:
                return True
            query: dict[str, Any] = {"archived": True}
            if header["after"] is not None:
                query["_id"] = {"$gt": header["after"]}
            with (
                self.jobs.find(
                    query,
                    {
                        "summary.id": 1,
                        "summary.kind": 1,
                        "summary.name": 1,
                        "summary.status": 1,
                        "summary.created_at": 1,
                        "summary.folder_upload": 1,
                        "summary.webdav": 1,
                    },
                    session=session,
                )
                .sort("_id", 1)
                .limit(_BATCH) as cursor
            ):
                rows = list(cursor)
            members, tasks = [], []
            for archive in rows:
                if archive["summary"].get("kind") == "delete":
                    continue
                updates, task_update = self._index_entry(archive, generation)
                members.append(UpdateOne({"_id": archive["_id"]}, {"$set": updates}))
                tasks.append(task_update)
            added = 0
            if tasks:
                self.jobs.bulk_write(members, ordered=False, session=session)
                added = self.tasks.bulk_write(
                    tasks, ordered=False, session=session
                ).upserted_count
            # An archive inserted behind the cursor is indexed by archive().
            done = len(rows) < _BATCH
            self.state.update_one(
                {"_id": HISTORY_INDEX},
                {
                    "$set": {
                        "after": rows[-1]["_id"] if rows else header["after"],
                        "ready": done,
                    },
                    "$inc": {"total_tasks": added},
                },
                session=session,
            )
            return done

        return self.backend.transaction(step)

    def clean_step(self):
        """Reclaim a bounded batch from generations invalidated by restore."""

        def step(session):
            self.backend.fence(session)
            header = self._header(session)
            if header is None or not header["ready"]:
                return True
            with self.tasks.find(
                {"generation": {"$ne": header["generation"]}},
                {"_id": 1},
                session=session,
            ).limit(_BATCH) as cursor:
                identities = [row["_id"] for row in cursor]
            if identities:
                self.tasks.delete_many({"_id": {"$in": identities}}, session=session)
            return len(identities) < _BATCH

        return self.backend.transaction(step)

    def _adjust_total(self, session, header, change):
        if change and "total_tasks" in header:
            self.state.update_one(
                {"_id": HISTORY_INDEX},
                {"$inc": {"total_tasks": change}},
                session=session,
            )

    def archive(self, archives, hidden=()):
        """Move finished jobs to history and drop hidden ones in one transaction."""

        def commit(session):
            self.backend.fence(session)
            header = self._header(session)
            changes, tasks = [], []
            for archive in archives:
                document = archive
                if header is not None:
                    updates, task_update = self._index_entry(
                        archive, header["generation"]
                    )
                    document = archive | updates
                    tasks.append(task_update)
                changes.append(ReplaceOne({"_id": archive["_id"]}, document))
            changes.extend(DeleteOne({"_id": identity}) for identity in hidden)
            if tasks:
                added = self.tasks.bulk_write(tasks, session=session)
                self._adjust_total(session, header, added.upserted_count)
            self.jobs.bulk_write(changes, ordered=False, session=session)

        self.backend.transaction(commit)

    def save_new_group(self, documents):
        """Insert related new jobs together. False means an ID is already stored."""

        def commit(session):
            self.backend.fence(session)
            identities = [document["_id"] for document in documents]
            if self.jobs.find_one(
                {"_id": {"$in": identities}}, {"_id": 1}, session=session
            ):
                return False
            self.jobs.insert_many(documents, session=session)
            return True

        return self.backend.transaction(commit)

    def save_new_live(self, document):
        """Reusing a caller-supplied ID can retire an already archived member."""
        query = {"_id": document["_id"]}
        archived = self.jobs.find_one(query, {"archive_task": 1})
        if not (archived and archived.get("archive_task")):
            # A new ID changes one row. Jobs are created one at a time, so no
            # history row can take this ID between the read and the write.
            self.backend.write(self.jobs, "replace_one", query, document, upsert=True)
            return

        def commit(session):
            self.backend.fence(session)
            previous = self.jobs.find_one(query, {"archive_task": 1}, session=session)
            self.jobs.replace_one(query, document, upsert=True, session=session)
            if previous and previous.get("archive_task"):
                self._rebuild_task(session, previous["archive_task"])

        self.backend.transaction(commit)

    def _rebuild_task(self, session, identity):
        """Read one task again after one of its archived members changed."""
        head = self._header(session)
        if head is None:
            return
        generation = head["generation"]
        removed = self.tasks.delete_one(
            {"_id": f"{generation}:{identity}"}, session=session
        ).deleted_count
        added = 0
        with self.jobs.find(
            {"archived": True, "archive_task": identity},
            {"summary": 1},
            session=session,
        ) as members:
            updates = []
            for member in members:
                _, task_update = self._index_entry(member, generation)
                updates.append(task_update)
                if len(updates) == _BATCH:
                    added += self.tasks.bulk_write(
                        updates, ordered=False, session=session
                    ).upserted_count
                    updates.clear()
            if updates:
                added += self.tasks.bulk_write(
                    updates, ordered=False, session=session
                ).upserted_count
        self._adjust_total(session, head, added - removed)

    def mark_replaced(self, identity: str, by: HistoryJob) -> bool:
        """Show an archived upload as sent again, if it is the same file."""

        def commit(session):
            self.backend.fence(session)
            query = {"_id": identity, "archived": True}
            row = self.jobs.find_one(query, session=session)
            if row is None or not can_be_replaced(row["summary"], by):
                return False
            if row["summary"].get("folder_upload"):
                # The folder shows the new upload of this file instead.
                self.jobs.delete_one(query, session=session)
            else:
                summary = row["summary"] | {
                    "status": "cancelled",
                    "phase": "replaced",
                    "stage_state": "cancelled",
                    "stage_phase": "replaced",
                    "error": None,
                    "updated_at": time.time(),
                    "replaced_by": by["id"],
                }
                del summary["interrupted_upload_recovery"]
                self.jobs.update_one(
                    query,
                    {"$set": {"status": "cancelled", "summary": summary}},
                    session=session,
                )
            if row.get("archive_task"):
                self._rebuild_task(session, row["archive_task"])
            return True

        return self.backend.transaction(commit)

    def ready(self) -> bool:
        header = self.state.find_one({"_id": HISTORY_INDEX})
        return bool(header and header["ready"] and "total_tasks" in header)

    def count_rows(self) -> int:
        return self.jobs.count_documents({"archived": True})

    def expired_tasks(self, before: float, keep: set[str]) -> list[str]:
        """The oldest tasks without a change since ``before``, a bounded number.

        ``keep`` names tasks that stay. Tasks with a newer change are added to it.
        """
        header = self.state.find_one({"_id": HISTORY_INDEX})
        if header is None or not header["ready"]:
            return []
        while True:
            with (
                self.tasks.find(
                    {
                        "generation": header["generation"],
                        "created_at": {"$lt": before},
                        "task_id": {"$nin": sorted(keep)},
                    },
                    {"_id": 0, "created_at": 1, "task_id": 1},
                )
                .sort([("created_at", 1), ("task_id", 1)])
                .limit(_BATCH) as cursor
            ):
                identities = [row["task_id"] for row in cursor]
            # Usually this many single files, or everything up to one folder.
            for count, identity in enumerate(identities, 1):
                if identity.startswith("folder:"):
                    identities = identities[:count]
                    break
            if not identities:
                return []
            # Reads every file of a folder, but of each folder only once.
            with (
                pymongo.timeout(_SCAN_SECONDS),
                self.jobs.find(
                    {
                        "archived": True,
                        "archive_task": {"$in": identities},
                        "summary.updated_at": {"$gte": before},
                    },
                    {"archive_task": 1},
                ).limit(_BATCH) as cursor,
            ):
                recent = {row["archive_task"] for row in cursor}
            if not recent:
                return identities
            keep |= recent

    def expire_step(self, identities: list[str]) -> tuple[int, bool]:
        """Delete some rows of these tasks: how many, and whether all are gone.

        A task stays listed until its last row is gone, so a stop in between
        leaves nothing that the next pass cannot find.
        """

        def step(session):
            self.backend.fence(session)
            header = self._header(session)
            if header is None or not header["ready"]:
                return 0, True
            with self.jobs.find(
                {"archived": True, "archive_task": {"$in": identities}},
                {"_id": 1},
                session=session,
            ).limit(_BATCH + 1) as cursor:
                rows = [row["_id"] for row in cursor]
            done = len(rows) <= _BATCH
            rows = rows[:_BATCH]
            if rows:
                self.jobs.delete_many({"_id": {"$in": rows}}, session=session)
            if done:
                generation = header["generation"]
                removed = self.tasks.delete_many(
                    {"_id": {"$in": [f"{generation}:{key}" for key in identities]}},
                    session=session,
                ).deleted_count
                self._adjust_total(session, header, -removed)
            return len(rows), done

        return self.backend.transaction(step)

    def clear(self, query, keep_folders, live_ids, marker):
        def commit(session):
            self.backend.fence(session)
            header = self._header(session)
            if header is not None:
                removed = self.tasks.delete_many(
                    {
                        "generation": header["generation"],
                        "task_id": {
                            "$nin": sorted("folder:" + key for key in keep_folders)
                        },
                    },
                    session=session,
                ).deleted_count
                self._adjust_total(session, header, -removed)
            removed = self.jobs.delete_many(query, session=session).deleted_count
            if live_ids:
                self.jobs.update_many(
                    {"_id": {"$in": live_ids}}, marker, session=session
                )
            return removed

        return self.backend.transaction(commit)

    @staticmethod
    def _search(term):
        literal = {"$regex": re.escape(term)}
        return {
            "$or": [
                {"search_name": literal},
                {"archive_folder_name": literal},
                {"archive_source_text": literal},
            ]
        }

    def _search_tasks(self, filters, term, generation):
        return [
            {"$match": {"archived": True, **self._search(term)}},
            {"$group": {"_id": "$archive_task"}},
            {"$project": {"key": {"$concat": [generation, ":", "$_id"]}}},
            {
                "$lookup": {
                    "from": self.tasks.name,
                    "localField": "key",
                    "foreignField": "_id",
                    "as": "task",
                }
            },
            {"$unwind": "$task"},
            {"$replaceWith": "$task"},
            {"$match": filters},
        ]

    def _count_search(self, session, search, skip, size):
        if skip + size <= _SEARCH_WINDOW_LIMIT:
            # Share the scan and join while keeping the facet's sort and result small.
            stages = [
                *search,
                {"$project": {"_id": 0, "created_at": 1, "task_id": 1}},
                {
                    "$facet": {
                        "counts": [{"$count": "total"}],
                        "rows": _search_window(skip, size),
                    }
                },
            ]
            with self.jobs.aggregate(stages, session=session) as cursor:
                result = next(cursor, {})
            count = next(iter(result.get("counts", [])), {}).get("total", 0)
            return count, result.get("rows", [])
        with self.jobs.aggregate(
            [*search, {"$count": "total"}], session=session
        ) as cursor:
            return next(cursor, {}).get("total", 0), None

    def numbered(
        self, live: list[HistoryJob], options: HistoryQuery
    ) -> HistoryPage | None:
        with self.backend.client.start_session(snapshot=True) as session:
            head = self._header(session)
            if head is None or not head["ready"] or "total_tasks" not in head:
                return None
            return self._numbered(
                session, head["generation"], live, options, head["total_tasks"]
            )

    def _numbered(
        self,
        session: ClientSession,
        generation: str,
        live: list[HistoryJob],
        options: HistoryQuery,
        archived_total: int,
    ) -> HistoryPage:
        status, query, limit = options.status, options.query, options.limit
        page, offset, before = options.page, options.offset, options.before
        excluded = {"folder:" + identity for identity in options.exclude_folders}
        overlays: dict[str, ProjectedTask] = {}
        for row in live:
            observe_task(overlays, row, query, excluded)

        archived_overlaps = 0
        if overlays:
            with self.tasks.find(
                {"_id": {"$in": [f"{generation}:{identity}" for identity in overlays]}},
                session=session,
            ) as archived_tasks:
                for archived in archived_tasks:
                    archived_overlaps += 1
                    current = overlays[archived["task_id"]]
                    current["created_at"] = min(
                        current["created_at"], archived["created_at"]
                    )
                    current["status_rank"] = max(
                        current["status_rank"], archived["status_rank"]
                    )
            if query:
                with self.jobs.aggregate(
                    [
                        {
                            "$match": {
                                "archived": True,
                                "archive_task": {"$in": list(overlays)},
                                **self._search(query),
                            }
                        },
                        {"$group": {"_id": "$archive_task"}},
                    ],
                    session=session,
                ) as matching_members:
                    for row in matching_members:
                        overlays[row["_id"]]["matches"] = True

        extra = [
            row
            for row in overlays.values()
            if row["matches"]
            and row["status_rank"] in STATUS_RANKS[status]
            and (before is None or task_key(row) < before)
        ]
        filters: dict[str, Any] = {"generation": generation}
        if excluded or overlays:
            filters["task_id"] = {"$nin": sorted(excluded | set(overlays))}
        if status != "all":
            ranks = STATUS_RANKS[status]
            filters["status_rank"] = (
                ranks[0] if len(ranks) == 1 else {"$in": list(ranks)}
            )
        if before is not None:
            at, identity = before
            filters["$or"] = [
                {"created_at": {"$lt": at}},
                {"created_at": at, "task_id": {"$lt": identity}},
            ]
        search = self._search_tasks(filters, query, generation) if query else None
        if options.cursor:
            window = self._page(session, filters, search, extra, 0, limit + 1)
            selected = [row["task_id"] for row in window[:limit]]
            jobs = self._members(session, selected, live)
            return cursor_page(
                jobs,
                task_key(window[limit - 1]) if len(window) > limit else None,
            )
        requested_offset = (page - 1) * limit if offset is None else offset
        search_rows = None
        if search is not None:
            skip, size = _page_window(requested_offset, limit, extra)
            count, search_rows = self._count_search(session, search, skip, size)
        elif status in {"all", "finished"}:
            # Everything in the archive has finished, so its saved total is enough.
            count = archived_total - archived_overlaps
            if excluded:
                count -= self.tasks.count_documents(
                    {"_id": {"$in": [f"{generation}:{key}" for key in excluded]}},
                    session=session,
                )
        else:
            count = self.tasks.count_documents(filters, session=session)
        total = count + len(extra)
        pages = max(1, (total + limit - 1) // limit)
        if offset is None:
            page = min(page, pages)
            offset = (page - 1) * limit
        selected = []
        if offset < total:
            window = self._page(
                session,
                filters,
                search,
                extra,
                offset,
                limit,
                rows=search_rows if offset == requested_offset else None,
            )
            selected = [row["task_id"] for row in window]
        return {
            "jobs": self._members(session, selected, live),
            "page": page,
            "page_size": limit,
            "total_tasks": total,
            "total_pages": pages,
            "has_more": offset + limit < total,
            "offset": offset,
            "next_offset": min(total, offset + limit),
        }

    def _members(
        self, session: ClientSession, selected: list[str], live: list[HistoryJob]
    ) -> list[HistoryJob]:
        if not selected:
            return []
        with self.jobs.find(
            {"archived": True, "archive_task": {"$in": selected}},
            {"summary": 1},
            session=session,
        ) as cursor:
            return ordered_members(selected, (row["summary"] for row in cursor), live)

    def _page(
        self,
        session: ClientSession,
        filters: dict[str, Any],
        search: list[dict[str, Any]] | None,
        extra: list[ProjectedTask],
        offset: int,
        limit: int,
        *,
        rows: list[TaskPosition] | None = None,
    ) -> list[TaskPosition]:
        skip, size = _page_window(offset, limit, extra)
        if rows is None:
            if search is not None:
                cursor = self.jobs.aggregate(
                    [*search, *_search_window(skip, size)], session=session
                )
            else:
                cursor = (
                    self.tasks.find(filters, session=session)
                    .sort(_ORDER)
                    .skip(skip)
                    .limit(size)
                )
            with cursor:
                rows = list(cursor)

        if skip and rows:
            # Live entries before this anchor have already passed the cut.
            anchor = task_key(rows[0])
            earlier = [row for row in extra if task_key(row) > anchor]
            skip += len(earlier)
            extra = [row for row in extra if task_key(row) <= anchor]
        start = offset - skip
        rows.extend(extra)
        rows.sort(key=task_key, reverse=True)
        return rows[start : start + limit]

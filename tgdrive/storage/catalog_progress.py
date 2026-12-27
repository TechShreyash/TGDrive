"""Unified video and PDF reader progress sessions and summaries in MongoStore."""

from __future__ import annotations

import copy
import hashlib
import secrets
import time
from typing import Any

from tgdrive.core.errors import NotFileError, ValidationError
from tgdrive.storage.catalog_common import CatalogGraph, ensure_visible, is_hidden
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.reader_progress import (
    MAX_SUMMARY_FILES,
    SAVE_INTERVAL_SECONDS,
    ReaderKind,
    ReaderProgressError,
    check_interval,
    check_writer,
    reader_spec,
    validate_progress_state,
)
from tgdrive.storage.store import _validate_id


class CatalogProgressDomain:
    """Fenced reader-session handoffs, saves, and visibility-filtered summaries."""

    def __init__(self, session: CatalogSession, graph: CatalogGraph):
        self._session = session
        self._graph = graph

    def _progress_node(
        self, item_id: str, *, kind: ReaderKind, write: bool = False
    ) -> dict[str, Any]:
        _validate_id(item_id)
        # Reading positions change without a catalog revision, so read them now.
        node, _path, chain = self._graph.resolve("/" + item_id, fresh=True)
        if node["kind"] != "file":
            raise NotFileError("Not a file")
        ensure_visible(chain)
        if write:
            self._graph.ensure_mutable(chain)
        validate_progress_state(node, kind=kind)
        return node

    @staticmethod
    def _writer_generation(writer: dict[str, Any] | None) -> str | None:
        return (
            hashlib.sha256(writer["id"].encode("ascii")).hexdigest() if writer else None
        )

    def reader_progress(
        self, item_id: str, kind: str = "video"
    ) -> dict[str, Any] | None:
        spec = reader_spec(kind)
        with self._session.transaction(snapshot=True):
            return copy.deepcopy(
                self._progress_node(item_id, kind=spec.kind).get(spec.field)
            )

    def reader_progress_summaries(
        self, item_ids: list[str], kind: str = "video"
    ) -> dict[str, dict[str, Any]]:
        spec = reader_spec(kind)
        if not isinstance(item_ids, list) or len(item_ids) > MAX_SUMMARY_FILES:
            raise ValidationError(
                f"Request at most {MAX_SUMMARY_FILES} {spec.label} progress summaries"
            )
        for identity in item_ids:
            _validate_id(identity, allow_root=True)
        if not item_ids:
            return {}
        with self._session.transaction(snapshot=True):
            nodes = [
                row
                for row in self._session.find(
                    "nodes",
                    {
                        "_id": {"$in": sorted(set(item_ids))},
                        "kind": "file",
                        spec.field: {"$exists": True},
                    },
                    {
                        "_id": 1,
                        "kind": 1,
                        "name": 1,
                        "parent_id": 1,
                        "trashed": 1,
                        spec.field: 1,
                    },
                ).batch_size(MAX_SUMMARY_FILES)
                if spec.matches_name(row["name"])
            ]
            chains = self._graph.chains({row["parent_id"] for row in nodes})
            result: dict[str, dict[str, Any]] = {}
            for node in nodes:
                chain = chains.get(node["parent_id"])
                if chain is None or is_hidden([*chain, node]):
                    continue
                validate_progress_state(node, kind=spec.kind)
                result[node["_id"]] = copy.deepcopy(node[spec.field])
            return result

    def generation(self, item_id: str, kind: str = "video") -> str | None:
        spec = reader_spec(kind)
        with self._session.transaction(snapshot=True):
            node = self._progress_node(item_id, kind=spec.kind)
            return self._writer_generation(node.get(spec.session_field))

    def begin(
        self,
        item_id: str,
        expected_generation: str | None,
        *,
        kind: str = "video",
        now=time.time,
    ) -> dict[str, Any]:
        spec = reader_spec(kind)

        def change() -> dict[str, Any]:
            node = self._progress_node(item_id, kind=spec.kind, write=True)
            previous = node.get(spec.session_field)
            if self._writer_generation(previous) != expected_generation:
                raise ReaderProgressError(
                    f"Another {spec.label} reader took over progress. "
                    "Reopen this file.",
                    code=f"{spec.code_prefix}_SESSION_CHANGED",
                )
            writer = {
                "id": secrets.token_urlsafe(24),
                "sequence": 0,
                "started_at": now(),
                "saved_at": None,
                "closed": False,
            }
            validate_progress_state(node | {spec.session_field: writer}, kind=spec.kind)
            result = self._save(
                {"_id": item_id, "kind": "file"},
                {"$set": {spec.session_field: writer}},
            )
            if result.matched_count != 1:
                raise ReaderProgressError(
                    f"The {spec.label} file changed; reopen it.",
                    code=f"{spec.code_prefix}_SESSION_CHANGED",
                )
            return {
                "session_id": writer["id"],
                "generation": self._writer_generation(writer),
                "progress": copy.deepcopy(node.get(spec.field)),
            }

        return self._session.run(change)

    def _save(self, query: dict[str, Any], update: dict[str, Any]) -> Any:
        # Reading positions are never remembered and never change the revision.
        return self._session.change(
            "nodes", "update_one", query, update, nodes=(), listed=False
        )

    def save(
        self,
        item_id: str,
        session_id: str,
        sequence: int,
        values: tuple[Any, Any],
        *,
        kind: str = "video",
        final: bool = False,
        now=time.time,
    ) -> dict[str, Any]:
        spec = reader_spec(kind)
        check_writer(session_id, sequence, final, label=spec.label)

        def change() -> dict[str, Any]:
            node = self._progress_node(item_id, kind=spec.kind, write=True)
            writer = node.get(spec.session_field)
            if writer is None or writer["id"] != session_id:
                raise ReaderProgressError(
                    f"Another {spec.activity} session is now the writer.",
                    code=f"{spec.code_prefix}_SESSION_CHANGED",
                )
            current_time = now()
            progress = spec.build_record(values[0], values[1], current_time)
            previous = node.get(spec.field)
            if sequence <= writer["sequence"]:
                if (
                    sequence == writer["sequence"]
                    and previous is not None
                    and all(
                        previous[key] == value
                        for key, value in progress.items()
                        if key != "updated_at"
                    )
                    and writer["closed"] == final
                ):
                    return copy.deepcopy(previous)
                raise ReaderProgressError(
                    f"A newer {spec.label} position is already saved.",
                    code=f"{spec.code_prefix}_SEQUENCE_STALE",
                )
            if writer["closed"]:
                raise ReaderProgressError(
                    f"This {spec.activity} writer is closed; start a new session.",
                    code=f"{spec.code_prefix}_SESSION_CHANGED",
                )
            if not final:
                check_interval(
                    writer["saved_at"],
                    current_time,
                    SAVE_INTERVAL_SECONDS,
                    code_prefix=spec.code_prefix,
                    label=spec.label,
                )
            result = self._save(
                {
                    "_id": item_id,
                    "kind": "file",
                    spec.session_field + ".id": session_id,
                    spec.session_field + ".sequence": writer["sequence"],
                },
                {
                    "$set": {
                        spec.field: progress,
                        spec.session_field: writer
                        | {
                            "sequence": sequence,
                            "saved_at": current_time,
                            "closed": final,
                        },
                    }
                },
            )
            if result.matched_count != 1:
                raise ReaderProgressError(
                    f"Another {spec.activity} session is now the writer.",
                    code=f"{spec.code_prefix}_SESSION_CHANGED",
                )
            return progress

        return self._session.run(change)

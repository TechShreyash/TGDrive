"""Video and PDF reader progress sessions and summaries in MongoStore."""

from __future__ import annotations

import copy
import hashlib
import mimetypes
import secrets
import time
from typing import Any

from tgdrive.core.errors import NotFileError, ValidationError
from tgdrive.storage.catalog_common import CatalogGraph, ensure_visible, is_hidden
from tgdrive.storage.catalog_session import CatalogSession
from tgdrive.storage.store import _validate_id


class CatalogProgressDomain:
    """Fenced reader-session handoffs, saves, and visibility-filtered summaries."""

    def __init__(self, session: CatalogSession, graph: CatalogGraph):
        self._session = session
        self._graph = graph

    def _progress_node(
        self, item_id: str, *, pdf: bool = False, write: bool = False
    ) -> dict[str, Any]:
        from tgdrive.storage.pdf_progress import validate_pdf_state
        from tgdrive.storage.video_progress import validate_video_state

        _validate_id(item_id)
        node, _path, chain = self._graph.resolve("/" + item_id)
        if node["kind"] != "file":
            raise NotFileError("Not a file")
        ensure_visible(chain)
        if write:
            self._graph.ensure_mutable(chain)
        (validate_pdf_state if pdf else validate_video_state)(node)
        return node

    @staticmethod
    def _writer_generation(writer: dict[str, Any] | None) -> str | None:
        return (
            hashlib.sha256(writer["id"].encode("ascii")).hexdigest() if writer else None
        )

    def video_progress(self, item_id: str) -> dict[str, Any] | None:
        with self._session.transaction(snapshot=True):
            return copy.deepcopy(self._progress_node(item_id).get("video_progress"))

    def pdf_progress(self, item_id: str) -> dict[str, Any] | None:
        with self._session.transaction(snapshot=True):
            return copy.deepcopy(
                self._progress_node(item_id, pdf=True).get("pdf_progress")
            )

    def video_progress_summaries(
        self, item_ids: list[str]
    ) -> dict[str, dict[str, Any]]:
        from tgdrive.storage.video_progress import (
            MAX_SUMMARY_FILES,
            validate_video_state,
        )

        if not isinstance(item_ids, list) or len(item_ids) > MAX_SUMMARY_FILES:
            raise ValidationError("Request at most 128 video progress summaries")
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
                        "video_progress": {"$exists": True},
                    },
                    {"_id": 1, "kind": 1, "name": 1, "video_progress": 1},
                ).batch_size(MAX_SUMMARY_FILES)
                if (mimetypes.guess_type(row["name"])[0] or "").startswith("video/")
            ]
            chains = self._graph.chains({row["_id"] for row in nodes})
            result: dict[str, dict[str, Any]] = {}
            for node in nodes:
                chain = chains.get(node["_id"])
                if chain is None or is_hidden(chain):
                    continue
                validate_video_state(node)
                result[node["_id"]] = copy.deepcopy(node["video_progress"])
            return result

    def generation(self, item_id: str, *, pdf: bool = False) -> str | None:
        field = "pdf_progress_session" if pdf else "video_progress_session"
        with self._session.transaction(snapshot=True):
            node = self._progress_node(item_id, pdf=pdf)
            return self._writer_generation(node.get(field))

    def begin(
        self,
        item_id: str,
        expected_generation: str | None,
        *,
        pdf: bool = False,
        now=time.time,
    ) -> dict[str, Any]:
        from tgdrive.storage.pdf_progress import PdfProgressError, validate_pdf_state
        from tgdrive.storage.video_progress import (
            VideoProgressError,
            validate_video_state,
        )

        field = "pdf_progress" if pdf else "video_progress"
        session_field = field + "_session"
        label = "PDF" if pdf else "video"
        error_type = PdfProgressError if pdf else VideoProgressError
        with self._session.transaction(write=True):
            node = self._progress_node(item_id, pdf=pdf, write=True)
            previous = node.get(session_field)
            if self._writer_generation(previous) != expected_generation:
                raise error_type(
                    f"Another {label} reader took over progress. Reopen this file.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            writer = {
                "id": secrets.token_urlsafe(24),
                "sequence": 0,
                "started_at": now(),
                "saved_at": None,
                "closed": False,
            }
            (validate_pdf_state if pdf else validate_video_state)(
                node | {session_field: writer}
            )
            result = self._session.db.nodes.update_one(
                {"_id": item_id, "kind": "file"},
                {"$set": {session_field: writer}},
                session=self._session.session,
            )
            if result.matched_count != 1:
                raise error_type(
                    f"The {label} file changed; reopen it.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            return {
                "session_id": writer["id"],
                "generation": self._writer_generation(writer),
                "progress": copy.deepcopy(node.get(field)),
            }

    def save(
        self,
        item_id: str,
        session_id: str,
        sequence: int,
        values: tuple[Any, Any],
        *,
        pdf: bool = False,
        final: bool = False,
        now=time.time,
    ) -> dict[str, Any]:
        from tgdrive.storage.pdf_progress import PdfProgressError, page_record
        from tgdrive.storage.video_progress import (
            SAVE_INTERVAL_SECONDS,
            VideoProgressError,
            check_interval,
            check_writer,
            position_record,
        )

        field = "pdf_progress" if pdf else "video_progress"
        session_field = field + "_session"
        label = "PDF" if pdf else "video"
        activity = "reading" if pdf else "playback"
        error_type = PdfProgressError if pdf else VideoProgressError
        check_writer(session_id, sequence, final, label=label)
        with self._session.transaction(write=True):
            node = self._progress_node(item_id, pdf=pdf, write=True)
            writer = node.get(session_field)
            if writer is None or writer["id"] != session_id:
                raise error_type(
                    f"Another {activity} session is now the writer.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            current_time = now()
            progress = (page_record if pdf else position_record)(
                values[0], values[1], current_time
            )
            previous = node.get(field)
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
                raise error_type(
                    f"A newer {label} position is already saved.",
                    code=f"{label.upper()}_PROGRESS_SEQUENCE_STALE",
                )
            if writer["closed"]:
                raise error_type(
                    f"This {activity} writer is closed; start a new session.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            if not final:
                check_interval(
                    writer["saved_at"],
                    current_time,
                    SAVE_INTERVAL_SECONDS,
                    error_type=error_type,
                    label=label,
                )
            result = self._session.db.nodes.update_one(
                {
                    "_id": item_id,
                    "kind": "file",
                    session_field + ".id": session_id,
                    session_field + ".sequence": writer["sequence"],
                },
                {
                    "$set": {
                        field: progress,
                        session_field: writer
                        | {
                            "sequence": sequence,
                            "saved_at": current_time,
                            "closed": final,
                        },
                    }
                },
                session=self._session.session,
            )
            if result.matched_count != 1:
                raise error_type(
                    f"Another {activity} session is now the writer.",
                    code=f"{label.upper()}_PROGRESS_SESSION_CHANGED",
                )
            return progress

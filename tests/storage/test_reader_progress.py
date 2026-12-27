from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest
from bson import Int64

from tests.support.mongo_fixtures import new_store
from tgdrive.core.errors import NotFoundError, TrashedItemError, ValidationError
from tgdrive.storage.mongo import DatabaseUnavailable
from tgdrive.storage.mongo_store import MongoStore
from tgdrive.storage.reader_progress import (
    ReaderProgressError,
    page_record,
    position_record,
    validate_progress_state,
)


@pytest.fixture(params=["video", "pdf"])
def reader(request, tmp_path, monkeypatch):
    kind = request.param
    clock = [1000.0]
    monkeypatch.setattr(
        "tgdrive.storage.mongo_store.time", SimpleNamespace(time=lambda: clock[0])
    )
    store = new_store(tmp_path / "drive")
    name = "movie.mp4" if kind == "video" else "reading.pdf"
    item = store.add_file("/", name, 7, 3)
    try:
        yield store, item["id"], kind, clock
    finally:
        store.close()


def _sample_values(kind: str, step: int = 1):
    if kind == "video":
        return [(40, 200), (41, 200), (80, 200), (10, 200)][step - 1]
    return [(2, 3), (3, 3), (1, 3), (2, 4)][step - 1]


def test_unified_reader_progress_lifecycle_preserves_mongo_fields(reader, monkeypatch):
    store, identity, kind, clock = reader
    revision = store.revision
    first_values = _sample_values(kind, 1)
    second_values = _sample_values(kind, 2)
    third_values = _sample_values(kind, 3)
    field = "video_progress" if kind == "video" else "pdf_progress"
    session_field = field + "_session"

    assert store.reader_progress(identity, kind) is None
    first = store.begin_reader_progress(
        identity, store.reader_progress_generation(identity, kind), kind=kind
    )
    assert first["progress"] is None

    saves = []
    update = store.db.nodes.update_one

    def observe(*args, **kwargs):
        saves.append(args)
        return update(*args, **kwargs)

    monkeypatch.setattr(store.db.nodes, "update_one", observe)
    saved = store.save_reader_progress(
        identity, first["session_id"], 1, first_values, kind=kind
    )
    node = store.db.nodes.find_one({"_id": identity})
    assert node is not None
    assert node[field] == saved
    assert session_field in node

    with pytest.raises(ReaderProgressError) as limited:
        store.save_reader_progress(
            identity, first["session_id"], 2, second_values, kind=kind
        )
    assert (limited.value.status, limited.value.retry_after) == (429, 5)
    assert limited.value.code == f"{kind.upper()}_PROGRESS_RATE_LIMITED"
    assert store.reader_progress(identity, kind) == saved and len(saves) == 1

    closed = store.save_reader_progress(
        identity, first["session_id"], 2, second_values, kind=kind, final=True
    )
    assert len(saves) == 2
    clock[0] += 10
    assert (
        store.save_reader_progress(
            identity, first["session_id"], 2, second_values, kind=kind, final=True
        )
        == closed
    )
    assert len(saves) == 2

    with pytest.raises(ReaderProgressError) as stale:
        store.save_reader_progress(
            identity, first["session_id"], 1, first_values, kind=kind
        )
    assert stale.value.code == f"{kind.upper()}_PROGRESS_SEQUENCE_STALE"

    with pytest.raises(ReaderProgressError) as ended:
        store.save_reader_progress(
            identity, first["session_id"], 3, second_values, kind=kind
        )
    assert ended.value.code == f"{kind.upper()}_PROGRESS_SESSION_CHANGED"

    second = store.begin_reader_progress(
        identity, store.reader_progress_generation(identity, kind), kind=kind
    )
    assert second["progress"] == closed and second["session_id"] != first["session_id"]
    with pytest.raises(ReaderProgressError) as replaced:
        store.save_reader_progress(
            identity, first["session_id"], 99, first_values, kind=kind, final=True
        )
    assert replaced.value.code == f"{kind.upper()}_PROGRESS_SESSION_CHANGED"
    updated = store.save_reader_progress(
        identity, second["session_id"], 1, third_values, kind=kind
    )
    assert store.reader_progress(identity, kind) == updated
    assert store.revision == revision


def test_immediate_handoff_across_stores_fences_old_close_before_new_save(reader):
    store, identity, kind, _clock = reader
    first_values = _sample_values(kind, 1)
    second_values = _sample_values(kind, 3)
    first = store.begin_reader_progress(
        identity, store.reader_progress_generation(identity, kind), kind=kind
    )
    saved = store.save_reader_progress(
        identity, first["session_id"], 1, first_values, kind=kind
    )
    assert store.reader_progress(identity, kind) == saved
    reopened = MongoStore(store.backend)
    try:
        second = reopened.begin_reader_progress(
            identity, reopened.reader_progress_generation(identity, kind), kind=kind
        )
        assert second["progress"] == saved
        with pytest.raises(ReaderProgressError) as stale:
            store.save_reader_progress(
                identity, first["session_id"], 2, second_values, kind=kind, final=True
            )
        assert stale.value.code == f"{kind.upper()}_PROGRESS_SESSION_CHANGED"
        assert store.reader_progress(identity, kind) == saved
        expected = reopened.save_reader_progress(
            identity, second["session_id"], 1, second_values, kind=kind
        )
        assert store.reader_progress(identity, kind) == expected
    finally:
        reopened.close()


def test_progress_survives_move_and_trash_restore_and_dies_with_node(reader):
    store, identity, kind, _clock = reader
    values = _sample_values(kind, 1)
    token = store.begin_reader_progress(
        identity, store.reader_progress_generation(identity, kind), kind=kind
    )["session_id"]
    saved = store.save_reader_progress(identity, token, 1, values, kind=kind)
    folder = store.create_folder("/", "Folder")
    store.move("/" + identity, "/" + folder["id"])
    assert store.reader_progress(identity, kind) == saved
    store.set_trashed("/" + folder["id"], True)
    with pytest.raises(TrashedItemError):
        store.reader_progress(identity, kind)
    store.set_trashed("/" + folder["id"], False)
    assert store.reader_progress(identity, kind) == saved
    store.set_trashed("/" + identity, True)
    intent = store.begin_deletion("/" + identity, channel_id=-1001234567890)
    store.finish_deletion(intent["id"])
    assert store.db.nodes.find_one({"_id": identity}) is None
    with pytest.raises(NotFoundError):
        store.begin_reader_progress(
            identity, store.reader_progress_generation(identity, kind), kind=kind
        )


def test_save_cannot_outlive_ownership_or_create_an_orphan(reader, monkeypatch):
    store, identity, kind, _clock = reader
    values = _sample_values(kind, 1)
    token = store.begin_reader_progress(
        identity, store.reader_progress_generation(identity, kind), kind=kind
    )["session_id"]
    before = copy.deepcopy(store.db.nodes.find_one({"_id": identity}))

    def lost(_session):
        raise DatabaseUnavailable("Owner changed")

    with monkeypatch.context() as changes:
        changes.setattr(store.backend, "fence", lost)
        with pytest.raises(DatabaseUnavailable):
            store.save_reader_progress(identity, token, 1, values, kind=kind)
    assert store.db.nodes.find_one({"_id": identity}) == before
    with pytest.raises(NotFoundError):
        store.begin_reader_progress(
            "missing-file",
            store.reader_progress_generation("missing-file", kind),
            kind=kind,
        )
    assert store.db.nodes.find_one({"_id": "missing-file"}) is None


@pytest.mark.parametrize(
    "position,duration",
    [
        (float("nan"), 200),
        (float("inf"), 200),
        (-1, 200),
        (20, 0),
        (201, 200),
        (True, 200),
        (20, 10**400),
    ],
)
def test_invalid_video_seconds_never_replace_progress(tmp_path, position, duration):
    store = new_store(tmp_path / "drive")
    try:
        identity = store.add_file("/", "movie.mp4", 7, 3)["id"]
        token = store.begin_reader_progress(
            identity,
            store.reader_progress_generation(identity, "video"),
            kind="video",
        )["session_id"]
        with pytest.raises(ValidationError):
            store.save_reader_progress(
                identity, token, 1, (position, duration), kind="video"
            )
        assert store.reader_progress(identity, "video") is None
    finally:
        store.close()


@pytest.mark.parametrize("page,count", [(1, 1), (10_000, 10_000), (Int64(2), Int64(3))])
def test_pdf_page_record_accepts_bounded_integer_pages(page, count):
    assert page_record(page, count, 1000) == {
        "page_number": page,
        "page_count": count,
        "updated_at": 1000,
    }


@pytest.mark.parametrize(
    "page,count,updated",
    [
        (0, 1, 0),
        (2, 1, 0),
        (1, 10_001, 0),
        (True, 2, 0),
        (1, True, 0),
        (1.0, 2, 0),
        (1, 2.0, 0),
        (1, 2, float("nan")),
        (1, 2, float("inf")),
        (1, 2, -1),
        (1, 2, True),
    ],
)
def test_pdf_page_record_rejects_invalid_metadata(page, count, updated):
    with pytest.raises(ValidationError):
        page_record(page, count, updated)


def _sample_node(kind: str) -> dict:
    if kind == "video":
        return {
            "kind": "file",
            "video_progress": position_record(20, 200, 1000),
            "video_progress_session": {
                "id": "a" * 32,
                "sequence": 1,
                "started_at": 999,
                "saved_at": 1000,
                "closed": False,
            },
        }
    return {
        "kind": "file",
        "pdf_progress": page_record(2, 3, 1000),
        "pdf_progress_session": {
            "id": "a" * 32,
            "sequence": 1,
            "started_at": 999,
            "saved_at": 1000,
            "closed": False,
        },
    }


@pytest.mark.parametrize("kind", ["video", "pdf"])
@pytest.mark.parametrize(
    "change", ["folder", "extra", "missing", "writer", "orphan", "sequence", "unused"]
)
def test_reader_state_rejects_invalid_raw_recovery_fields(kind, change):
    field = "video_progress" if kind == "video" else "pdf_progress"
    session_field = field + "_session"
    node = copy.deepcopy(_sample_node(kind))
    if change == "folder":
        node["kind"] = "folder"
    elif change == "extra":
        node[field]["token"] = "private"
    elif change == "missing":
        del node[field]["duration_seconds" if kind == "video" else "page_count"]
    elif change == "writer":
        node[session_field]["id"] = "bad"
    elif change == "orphan":
        del node[field]
    elif change == "sequence":
        node[session_field]["sequence"] = True
    else:
        node[session_field]["sequence"] = 0
    with pytest.raises(ValidationError):
        validate_progress_state(node)


@pytest.mark.parametrize("kind", ["video", "pdf"])
def test_reader_state_accepts_optional_progress_and_unused_writer(kind):
    field = "video_progress" if kind == "video" else "pdf_progress"
    session_field = field + "_session"
    validate_progress_state({"kind": "folder"})
    node = _sample_node(kind)
    validate_progress_state(node)
    del node[field]
    node[session_field].update(sequence=0, saved_at=None)
    validate_progress_state(node)


def test_zero_and_bson_integer_sequences_are_readable(tmp_path):
    store = new_store(tmp_path / "drive")
    try:
        identity = store.add_file("/", "movie.mp4", 7, 3)["id"]
        token = store.begin_reader_progress(
            identity,
            store.reader_progress_generation(identity, "video"),
            kind="video",
        )["session_id"]
        result = store.save_reader_progress(
            identity, token, Int64(2**32), (0, 200), kind="video", final=True
        )
        assert result["position_seconds"] == 0
        raw_node = store.db.nodes.find_one({"_id": identity})
        assert raw_node is not None
        validate_progress_state(raw_node)
    finally:
        store.close()


@pytest.mark.parametrize(
    "kind,filename,values",
    [
        ("video", "movie.mp4", (20, 200)),
        ("pdf", "reading.pdf", (2, 3)),
    ],
)
def test_progress_summaries_use_one_snapshot_batch_and_follow_visibility(
    tmp_path, monkeypatch, kind, filename, values
):
    store = new_store(tmp_path / "drive")
    try:
        identity = store.add_file("/", filename, 7, 3)["id"]
        writer = store.begin_reader_progress(
            identity, store.reader_progress_generation(identity, kind), kind=kind
        )["session_id"]
        saved = store.save_reader_progress(identity, writer, 1, values, kind=kind)
        text = store.add_file("/", "source.txt", 8, 3)["id"]
        text_writer = store.begin_reader_progress(
            text, store.reader_progress_generation(text, kind), kind=kind
        )["session_id"]
        store.save_reader_progress(text, text_writer, 1, values, kind=kind)
        folder = store.create_folder("/", "Moved")
        store.move("/" + identity, "/" + folder["id"])
        calls = []
        find, aggregate = store._catalog_session.find, store.db.nodes.aggregate

        def observed_find(collection, query, projection=None):
            assert store._session is not None
            calls.append((collection, query, projection))
            return find(collection, query, projection)

        def observed_ancestors(*args, **kwargs):
            assert kwargs["session"] is store._session is not None
            calls.append("ancestors")
            return aggregate(*args, **kwargs)

        monkeypatch.setattr(store._catalog_session, "find", observed_find)
        monkeypatch.setattr(store.db.nodes, "aggregate", observed_ancestors)
        assert store.reader_progress_summaries([], kind=kind) == {} and calls == []
        assert store.reader_progress_summaries(
            [identity, identity, text, folder["id"], "missing"], kind=kind
        ) == {identity: saved}
        assert len(calls) == 1  # The parent folder is remembered from the move.
        assert calls[0][0] == "nodes"
        expected_field = "video_progress" if kind == "video" else "pdf_progress"
        assert set(calls[0][2]) == {
            "_id",
            "name",
            "kind",
            "parent_id",
            "trashed",
            expected_field,
        }
        monkeypatch.setattr(store._catalog_session, "find", find)
        monkeypatch.setattr(store.db.nodes, "aggregate", aggregate)
        store.set_trashed("/" + folder["id"], True)
        assert store.reader_progress_summaries([identity], kind=kind) == {}
        with pytest.raises(ValidationError):
            store.reader_progress_summaries([identity] * 129, kind=kind)
    finally:
        store.close()

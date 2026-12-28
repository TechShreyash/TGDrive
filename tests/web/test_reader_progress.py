from __future__ import annotations

import asyncio
import json
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tests.support.app_fixtures import app_client as app_client
from tests.support.app_fixtures import login
from tests.web.test_demo_admin_auth import ADMIN, VISITOR, auth_client, sign_in
from tgdrive.core.concurrency import owned_worker

ORIGIN = {"Origin": "https://testserver"}


def begin_session(client, url, kind):
    observed = client.get(url, params={"kind": kind})
    generation = observed.json().get("generation") if observed.is_success else None
    return client.post(
        url,
        params={"kind": kind},
        json={"expected_generation": generation},
        headers=ORIGIN,
    )


def progress_url(identity):
    return "/api/v1/files/" + identity + "/progress"


def sample_body(kind, session, sequence=1, step=1, **extra):
    if kind == "video":
        positions = {1: (20, 200), 2: (80, 200), 3: (0, 200), 4: (30, 200)}
        position, duration = positions[step]
        return {
            "session_id": session,
            "sequence": sequence,
            "position_seconds": position,
            "duration_seconds": duration,
            **extra,
        }
    pages = {1: (2, 3), 2: (3, 3), 3: (1, 3), 4: (3, 3)}
    page, count = pages[step]
    return {
        "session_id": session,
        "sequence": sequence,
        "page_number": page,
        "page_count": count,
        **extra,
    }


@pytest.fixture(params=["video", "pdf"])
def reader_http(request, app_client, monkeypatch):
    kind = request.param
    client, store, _runtime, _settings = app_client
    clock = [1000.0]
    monkeypatch.setattr(
        "tgdrive.storage.mongo_store.time", SimpleNamespace(time=lambda: clock[0])
    )
    name = "movie.mp4" if kind == "video" else "reading.pdf"
    item = store.add_file("/", name, 7, 3)
    return client, store, item["id"], kind, clock


def test_unified_progress_routes_cross_context_and_remove_legacy_urls(reader_http):
    client, _store, identity, kind, _clock = reader_http
    url = progress_url(identity)
    assert client.get(url, params={"kind": kind}).status_code == 401
    login(client)

    for legacy in (
        f"/api/v1/files/{identity}/video-progress",
        f"/api/v1/files/{identity}/pdf-progress",
        f"/api/v1/files/{identity}/video-progress/session",
        f"/api/v1/files/{identity}/pdf-progress/session",
    ):
        assert client.get(legacy).status_code == 404
    assert (
        client.post(
            "/api/v1/video-progress/summaries",
            json={"file_ids": []},
            headers=ORIGIN,
        ).status_code
        == 404
    )
    assert client.get(url).status_code == 422
    assert client.get(url, params={"kind": "audio"}).status_code == 422

    # Entering a TestClient would start and stop the services of the open app.
    with closing(TestClient(client.app, base_url="https://testserver")) as second:
        login(second)
        assert client.get(url, params={"kind": kind}).json() == {"progress": None}
        first = begin_session(client, url + "/session", kind).json()
        assert first["save_interval_seconds"] == 5 and first["progress"] is None
        response = client.put(
            url,
            params={"kind": kind},
            json=sample_body(kind, first["session_id"]),
            headers=ORIGIN,
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert second.get(url, params={"kind": kind}).json() == response.json()

        writer = begin_session(second, url + "/session", kind).json()
        assert writer["progress"] == response.json()["progress"]
        stale = client.put(
            url,
            params={"kind": kind},
            json=sample_body(kind, first["session_id"], 100, step=3, final=True),
            headers=ORIGIN,
        )
        assert stale.status_code == 409
        assert stale.json()["code"] == f"{kind.upper()}_PROGRESS_SESSION_CHANGED"
        assert (
            second.put(
                url,
                params={"kind": kind},
                json=sample_body(kind, writer["session_id"], 2, step=2),
                headers=ORIGIN,
            ).status_code
            == 200
        )
        older = second.put(
            url,
            params={"kind": kind},
            json=sample_body(kind, writer["session_id"], 1, step=1),
            headers=ORIGIN,
        )
        assert (
            older.status_code == 409
            and older.json()["code"] == f"{kind.upper()}_PROGRESS_SEQUENCE_STALE"
        )
        final = second.put(
            url,
            params={"kind": kind},
            json=sample_body(kind, writer["session_id"], 3, step=3, final=True),
            headers=ORIGIN,
        )
        assert final.status_code == 200
        assert "session_id" not in client.get(url, params={"kind": kind}).text


def test_pacing_errors_do_not_consume_sequence_and_final_retry_is_idempotent(
    reader_http,
):
    client, _store, identity, kind, _clock = reader_http
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", kind).json()["session_id"]
    assert (
        client.put(
            url, params={"kind": kind}, json=sample_body(kind, writer), headers=ORIGIN
        ).status_code
        == 200
    )
    limited = client.put(
        url,
        params={"kind": kind},
        json=sample_body(kind, writer, 2, step=4),
        headers=ORIGIN,
    )
    assert limited.status_code == 429 and limited.headers["retry-after"] == "5"
    assert limited.json()["retry_after"] == 5
    assert limited.json()["code"] == f"{kind.upper()}_PROGRESS_RATE_LIMITED"
    final = client.put(
        url,
        params={"kind": kind},
        json=sample_body(kind, writer, 2, step=4, final=True),
        headers=ORIGIN,
    )
    assert final.status_code == 200
    duplicate = client.put(
        url,
        params={"kind": kind},
        json=sample_body(kind, writer, 2, step=4, final=True),
        headers=ORIGIN,
    )
    assert duplicate.json() == final.json()
    assert (
        client.put(
            url,
            params={"kind": kind},
            json=sample_body(kind, writer, 3, step=4),
            headers=ORIGIN,
        ).status_code
        == 409
    )


def test_stale_activation_cannot_replace_a_new_writer(reader_http):
    client, _store, identity, kind, _clock = reader_http
    login(client)
    url = progress_url(identity) + "/session"
    first = client.get(url, params={"kind": kind})
    assert first.status_code == 200
    assert first.json() == {"generation": None}
    outdated = client.post(url, params={"kind": kind}, json={}, headers=ORIGIN)
    assert outdated.status_code == 409
    assert outdated.json()["code"] == f"{kind.upper()}_PROGRESS_REOPEN_REQUIRED"
    assert client.get(url, params={"kind": kind}).json() == {"generation": None}
    request = {"expected_generation": first.json()["generation"]}
    started = client.post(url, params={"kind": kind}, json=request, headers=ORIGIN)
    assert started.status_code == 200
    rejected = client.post(url, params={"kind": kind}, json=request, headers=ORIGIN)
    assert rejected.status_code == 409
    assert rejected.json()["code"] == f"{kind.upper()}_PROGRESS_SESSION_CHANGED"


@pytest.mark.parametrize(
    "change",
    [
        {"position_seconds": -1},
        {"position_seconds": 201},
        {"duration_seconds": 0},
        {"sequence": True},
        {"position_seconds": True},
        {"final": 1},
        {"auth": "share-token"},
    ],
)
def test_invalid_video_progress_body_does_not_write(app_client, change):
    client, store, _runtime, _settings = app_client
    identity = store.add_file("/", "movie.mp4", 7, 3)["id"]
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", "video").json()["session_id"]
    response = client.put(
        url,
        params={"kind": "video"},
        json=sample_body("video", writer) | change,
        headers=ORIGIN,
    )
    assert response.status_code == 422, response.text
    assert store.reader_progress(identity, "video") is None


@pytest.mark.parametrize(
    "change",
    [
        {"page_number": 0},
        {"page_number": 4},
        {"page_count": 10_001},
        {"page_number": True},
        {"page_count": 3.0},
        {"sequence": True},
        {"final": 1},
        {"auth": "token"},
    ],
)
def test_invalid_pdf_progress_body_does_not_write(app_client, change):
    client, store, _runtime, _settings = app_client
    identity = store.add_file("/", "reading.pdf", 7, 3)["id"]
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", "pdf").json()["session_id"]
    response = client.put(
        url,
        params={"kind": "pdf"},
        json=sample_body("pdf", writer) | change,
        headers=ORIGIN,
    )
    assert response.status_code == 422, response.text
    assert store.reader_progress(identity, "pdf") is None


def test_mismatched_kind_and_payload_is_rejected(reader_http):
    client, store, identity, kind, _clock = reader_http
    other_kind = "pdf" if kind == "video" else "video"
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", kind).json()["session_id"]
    response = client.put(
        url,
        params={"kind": kind},
        json=sample_body(other_kind, writer),
        headers=ORIGIN,
    )
    assert response.status_code == 422
    assert store.reader_progress(identity, kind) is None


@pytest.mark.parametrize("number", ["NaN", "Infinity", "1e999"])
def test_nonfinite_json_seconds_are_rejected_without_echo(app_client, number):
    client, store, _runtime, _settings = app_client
    identity = store.add_file("/", "movie.mp4", 7, 3)["id"]
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", "video").json()["session_id"]
    raw = json.dumps(sample_body("video", writer)).replace(
        '"position_seconds": 20', '"position_seconds": ' + number
    )
    response = client.put(
        url,
        params={"kind": "video"},
        content=raw,
        headers=ORIGIN | {"Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text
    assert store.reader_progress(identity, "video") is None


def test_share_authority_never_grants_progress_or_discloses_node_metadata(reader_http):
    client, store, identity, kind, _clock = reader_http
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", kind).json()["session_id"]
    client.put(
        url, params={"kind": kind}, json=sample_body(kind, writer), headers=ORIGIN
    )
    folder = store.create_folder("/", "Shared")
    store.move("/" + identity, "/" + folder["id"])
    share = client.post(
        "/api/getFolderShareAuth", json={"path": "/" + folder["id"]}, headers=ORIGIN
    ).json()["auth"]
    denied = client.get(url, params={"kind": kind, "auth": share})
    assert (
        denied.status_code == 403
        and denied.json()["code"] == f"{kind.upper()}_PROGRESS_OWNER_ONLY"
    )
    client.post("/api/logout", headers=ORIGIN)
    assert client.get(url, params={"kind": kind, "auth": share}).status_code == 401
    assert begin_session(client, url + "/session", kind).status_code == 401
    listing = client.post(
        "/api/getDirectory",
        json={"path": "/share_" + folder["id"], "auth": share},
        headers=ORIGIN,
    )
    assert listing.status_code == 200, listing.text
    field = "video_progress" if kind == "video" else "pdf_progress"
    assert field not in listing.text and writer not in listing.text


@pytest.mark.parametrize("kind", ["video", "pdf"])
def test_summary_batch_is_bounded_private_and_omits_unavailable_files(app_client, kind):
    client, store, _runtime, _settings = app_client
    name = "movie.mp4" if kind == "video" else "reading.pdf"
    empty_name = "unwatched.mp4" if kind == "video" else "unread.pdf"
    identity = store.add_file("/", name, 7, 3)["id"]
    route = "/api/v1/progress/summaries"
    payload = {"kind": kind, "file_ids": [identity]}
    assert client.post(route, json=payload, headers=ORIGIN).status_code == 401
    login(client)
    writer = begin_session(client, progress_url(identity) + "/session", kind).json()[
        "session_id"
    ]
    saved = client.put(
        progress_url(identity),
        params={"kind": kind},
        json=sample_body(kind, writer),
        headers=ORIGIN,
    ).json()["progress"]
    empty = store.add_file("/", empty_name, 8, 3)["id"]
    text = store.add_file("/", "source.txt", 9, 3)["id"]
    folder = store.create_folder("/", "Folder")["id"]
    response = client.post(
        route,
        json={
            "kind": kind,
            "file_ids": [identity, identity, empty, text, folder, "root", "missing"],
        },
        headers=ORIGIN,
    )
    assert (
        response.status_code == 200 and response.headers["cache-control"] == "no-store"
    )
    assert response.json() == {"progress": {identity: saved}}
    assert writer not in response.text and "session" not in response.text
    assert client.post(route, json={"file_ids": []}, headers=ORIGIN).json() == {
        "progress": {}
    }
    for invalid in [[identity] * 129, ["invalid/id"], [True], [1]]:
        assert (
            client.post(
                route, json={"kind": kind, "file_ids": invalid}, headers=ORIGIN
            ).status_code
            == 422
        )
    denied = client.post(route + "?auth=share", json=payload, headers=ORIGIN)
    assert denied.status_code == 403
    assert denied.json()["code"] == f"{kind.upper()}_PROGRESS_OWNER_ONLY"
    store.set_trashed("/" + identity, True)
    assert client.post(route, json=payload, headers=ORIGIN).json() == {"progress": {}}


@pytest.mark.parametrize("kind", ["video", "pdf"])
@pytest.mark.parametrize("password,allowed", [(VISITOR, False), (ADMIN, True)])
def test_public_demo_cannot_read_or_write_owner_progress(
    tmp_path, kind, password, allowed
):
    with auth_client(tmp_path) as (client, _settings, runtime):
        name = "movie.mp4" if kind == "video" else "reading.pdf"
        identity = runtime.store.add_file("/", name, 7, 3)["id"]
        assert sign_in(client, password).status_code == 200
        url = progress_url(identity)
        read = client.get(url, params={"kind": kind})
        begin = begin_session(client, url + "/session", kind)
        summaries = client.post(
            "/api/v1/progress/summaries",
            json={"kind": kind, "file_ids": [identity]},
            headers=ORIGIN,
        )
        assert (
            read.status_code
            == begin.status_code
            == summaries.status_code
            == (200 if allowed else 403)
        )
        if not allowed:
            assert (
                read.json()["code"]
                == begin.json()["code"]
                == summaries.json()["code"]
                == f"{kind.upper()}_PROGRESS_OWNER_ONLY"
            )
            node = runtime.store.db.nodes.find_one({"_id": identity})
            assert node is not None
            session_field = (
                "video_progress_session" if kind == "video" else "pdf_progress_session"
            )
            assert node.get(session_field) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["video", "pdf"])
async def test_cancelled_progress_commit_is_drained_before_return(
    tmp_path, monkeypatch, kind
):
    from tests.support.mongo_fixtures import new_store

    store = new_store(tmp_path / "drive")
    identity = store.add_file(
        "/", "movie.mp4" if kind == "video" else "reading.pdf", 7, 3
    )["id"]
    generation = store.reader_progress_generation(identity, kind)
    writer = store.begin_reader_progress(identity, generation, kind=kind)["session_id"]
    entered, release = threading.Event(), threading.Event()
    update = store.db.nodes.update_one

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(2)
        return update(*args, **kwargs)

    monkeypatch.setattr(store.db.nodes, "update_one", delayed)
    values = (20, 200) if kind == "video" else (2, 3)
    task = asyncio.create_task(
        owned_worker(
            store.save_reader_progress,
            identity,
            writer,
            1,
            values,
            kind=kind,
            final=True,
        )
    )
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        progress = store.reader_progress(identity, kind)
        assert progress is not None
        assert (
            progress["position_seconds" if kind == "video" else "page_number"]
            == values[0]
        )
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        store.close()


def test_shared_browser_fixture_exposes_production_progress_routes():
    from tests.support import browser_transfer_app as fixture

    with TestClient(fixture.app, base_url="https://testserver") as client:
        assert (
            client.post(
                "/api/checkPassword", json={"pass": fixture.PASSWORD}
            ).status_code
            == 200
        )
        seed = client.get(
            "/__test__/state", headers={"x-fixture-control": fixture.CONTROL_HEADER}
        ).json()["seed"]
        identity = seed["video"].rsplit("/", 1)[-1]
        url = progress_url(identity)
        writer = begin_session(client, url + "/session", "video")
        assert writer.status_code == 200, writer.text
        session = writer.json()["session_id"]
        assert (
            client.put(
                url,
                params={"kind": "video"},
                json=sample_body("video", session, final=True)
                | {"position_seconds": 2, "duration_seconds": 8},
                headers=ORIGIN,
            ).status_code
            == 200
        )
        assert (
            client.get(url, params={"kind": "video"}).json()["progress"][
                "position_seconds"
            ]
            == 2
        )


def test_audio_shares_the_video_position_record_without_a_listing_summary(app_client):
    client, store, _runtime, _settings = app_client
    identity = store.add_file("/", "talk.mp3", 7, 3)["id"]
    login(client)
    url = progress_url(identity)
    writer = begin_session(client, url + "/session", "video").json()
    saved = client.put(
        url,
        params={"kind": "video"},
        json=sample_body("video", writer["session_id"], final=True),
        headers=ORIGIN,
    )
    assert saved.status_code == 200, saved.text
    read = client.get(url, params={"kind": "video"}).json()
    assert read == saved.json() and read["progress"]["position_seconds"] == 20
    # Rows show how much of a video was watched, and nothing for a song.
    summaries = client.post(
        "/api/v1/progress/summaries",
        json={"kind": "video", "file_ids": [identity]},
        headers=ORIGIN,
    )
    assert summaries.json() == {"progress": {}}

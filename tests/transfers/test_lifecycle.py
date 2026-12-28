"""Unit tests for typed transfer lifecycle records and legacy deserialization."""

from __future__ import annotations

import time
from dataclasses import FrozenInstanceError

import pytest

from tests.support.mongo_fixtures import FakeMongoBackend
from tgdrive.transfers.lifecycle import (
    BotIntake,
    DeletionIntent,
    DeviceUpload,
    UrlImport,
    WorkspaceJob,
    lifecycle_from_dict,
    lifecycle_from_persisted,
    lifecycle_to_dict,
)
from tgdrive.transfers.tasks import TransferRecord, TransferRegistry, TransferStatus


def test_classify_legacy_contexts_into_typed_lifecycles() -> None:
    upload = lifecycle_from_dict(
        {
            "kind": "upload",
            "name": "photo.jpg",
            "destination": "/Photos",
            "destination_id": "d1",
            "local_path": "/cache/u1",
            "size": 42,
            "folder_upload": {
                "id": "f1",
                "name": "Trip",
                "root_path": "/Photos/Trip",
                "created_at": 100.0,
            },
            "multipart_plan": {"parts": [{"index": 0, "confirmed": False}]},
            "custom_legacy_flag": "keep-me",
        }
    )
    assert isinstance(upload, DeviceUpload)
    assert upload.name == "photo.jpg"
    assert upload.folder_upload is not None and upload.folder_upload["id"] == "f1"
    assert upload.extra == {"custom_legacy_flag": "keep-me"}

    workspace = lifecycle_from_dict(
        {
            "kind": "extract",
            "source_kind": "extract",
            "name": "bundle.zip",
            "archive_password_required": True,
            "archive_completed": [0, 1],
            "staging_directory": "/cache/archives/abc",
        }
    )
    assert isinstance(workspace, WorkspaceJob)
    assert workspace.workspace_kind == "extract"
    assert workspace.archive_password_required is True
    assert workspace.archive_completed == [0, 1]

    child = lifecycle_from_dict(
        {
            "kind": "upload",
            "torrent_parent_id": "parent123",
            "torrent_file_index": 2,
            "name": "movie.mkv",
        }
    )
    assert isinstance(child, WorkspaceJob)
    assert child.workspace_kind == "torrent"
    assert child.parent_id == "parent123"
    assert child.file_index == 2

    remote = lifecycle_from_dict(
        {
            "kind": "remote",
            "source_kind": "remote",
            "url": "https://example.com/file.bin",
            "download_mode": "warm",
            "source_attempt": 2,
            "source_retry_at": 500.0,
        }
    )
    assert isinstance(remote, UrlImport)
    assert remote.url == "https://example.com/file.bin"
    assert remote.download_mode == "warm"
    assert remote.source_attempt == 2

    bot = lifecycle_from_dict(
        {
            "kind": "receiving",
            "source_kind": "telegram",
            "bot_source": {"account": "main", "chat_id": 1, "message_id": 2},
            "bot_encrypt": True,
            "bot_intake": {"dispatched": True, "random_id": 99},
        }
    )
    assert isinstance(bot, BotIntake)
    assert bot.bot_encrypt is True
    assert bot.bot_intake == {"dispatched": True, "random_id": 99}

    deletion = lifecycle_from_dict(
        {
            "kind": "delete",
            "deletion_id": "del1",
            "deletion_cleanup_started": True,
            "name": "Old Folder",
        }
    )
    assert isinstance(deletion, DeletionIntent)
    assert deletion.deletion_id == "del1"
    assert deletion.deletion_cleanup_started is True


def test_lifecycle_records_are_frozen_and_round_trip_losslessly() -> None:
    original = WorkspaceJob(
        kind="torrent",
        source_kind="torrent",
        workspace_kind="torrent",
        name="Ubuntu.iso",
        source="magnet:?xt=urn:btih:" + "a" * 40,
        select_files=True,
        torrent_manifest={"name": "Ubuntu", "files": [{"path": "a.iso", "size": 10}]},
        torrent_selection=[0],
        torrent_completed=[],
        staging_directory="/cache/torrents/abc",
        staging_size=10,
        extra={"legacy_note": 123},
    )
    with pytest.raises(FrozenInstanceError):
        original.name = "changed"  # type: ignore[misc]

    dumped = lifecycle_to_dict(original)
    assert dumped["lifecycle_type"] == "workspace_job"
    assert dumped["workspace_kind"] == "torrent"
    assert dumped["legacy_note"] == 123

    restored = lifecycle_from_persisted({"lifecycle": dumped})
    assert isinstance(restored, WorkspaceJob)
    assert restored == original


def test_from_persisted_overlays_history_cleared_on_legacy_context() -> None:
    restored = lifecycle_from_persisted(
        {
            "context": {"kind": "upload", "name": "legacy.bin"},
            "lifecycle": {"history_cleared": True},
        }
    )
    assert isinstance(restored, DeviceUpload)
    assert restored.name == "legacy.bin"
    assert restored.history_cleared is True


async def test_registry_loads_legacy_and_typed_records_and_persists_typed() -> None:
    backend = FakeMongoBackend()
    now = time.time()
    backend.db.jobs.insert_one(
        {
            "_id": "legacy-job",
            "data": {
                "id": "legacy-job",
                "phase": "completed",
                "status": "completed",
                "current": 5,
                "total": 5,
                "error": None,
                "created_at": now,
                "updated_at": now,
                "started_at": now,
                "finished_at": now,
                "progress_updated_at": None,
                "context": {"kind": "upload", "name": "legacy.txt", "size": 5},
            },
        }
    )
    backend.db.jobs.insert_one(
        {
            "_id": "typed-job",
            "data": {
                "id": "typed-job",
                "phase": "downloading",
                "status": "running",
                "current": 2,
                "total": 10,
                "error": None,
                "created_at": now,
                "updated_at": now,
                "started_at": now,
                "finished_at": None,
                "progress_updated_at": None,
                "lifecycle": lifecycle_to_dict(
                    UrlImport(
                        name="remote.bin",
                        url="https://example.com/remote.bin",
                        download_mode="full",
                    )
                ),
            },
        }
    )

    registry = TransferRegistry(mongo=backend.db.jobs, mongo_backend=backend)
    try:
        legacy = registry.get("legacy-job")
        assert isinstance(legacy.lifecycle, DeviceUpload)
        assert legacy.lifecycle.name == "legacy.txt"

        typed = registry.get("typed-job")
        assert isinstance(typed.lifecycle, UrlImport)
        assert typed.lifecycle.url == "https://example.com/remote.bin"

        created = await registry.create(
            "queued",
            total=100,
            context={"kind": "upload", "name": "new.bin", "size": 100},
        )
        raw = backend.db.jobs.find_one({"_id": created.id})["data"]
        assert "lifecycle" in raw
        assert raw["lifecycle"]["lifecycle_type"] == "device_upload"
        assert "context" not in raw
    finally:
        registry.close()


def test_structural_stage_fields_cover_waiting_active_terminal_and_workspace() -> None:
    waiting = TransferRecord(
        id="w1",
        phase="waiting_for_telegram",
        status=TransferStatus.RUNNING,
        context={"kind": "upload", "name": "a.bin"},
    ).as_dict()
    assert waiting["stage_kind"] == "upload"
    assert waiting["stage_state"] == "waiting"
    assert waiting["stage_phase"] == "waiting_for_telegram"
    assert waiting["wait_reason"] == "telegram_reconnect"
    assert waiting["is_waiting"] is True
    assert waiting["is_byte_transfer"] is False
    assert waiting["is_terminal"] is False

    no_memory = TransferRecord(
        id="m1",
        phase="waiting_for_memory",
        status=TransferStatus.RUNNING,
        context={"kind": "extract", "name": "a.zip"},
    ).as_dict()
    assert no_memory["stage_state"] == "waiting"
    assert no_memory["wait_reason"] == "server_memory"
    assert no_memory["is_waiting"] is True

    queued_source = TransferRecord(
        id="r1",
        phase="checking_source",
        status=TransferStatus.RUNNING,
        context={"kind": "remote", "source_kind": "remote", "download_mode": "queued"},
    ).as_dict()
    assert queued_source["stage_kind"] == "url_import"
    assert queued_source["stage_state"] == "waiting"
    assert queued_source["wait_reason"] == "source_queue"
    assert queued_source["is_waiting"] is True

    active_torrent = TransferRecord(
        id="t1",
        phase="torrent_uploading",
        status=TransferStatus.RUNNING,
        current=10,
        total=100,
        context={"kind": "torrent", "source_kind": "torrent", "name": "iso"},
    ).as_dict()
    assert active_torrent["stage_kind"] == "workspace"
    assert active_torrent["workspace_kind"] == "torrent"
    assert active_torrent["stage_state"] == "active"
    assert active_torrent["is_waiting"] is False
    assert active_torrent["is_byte_transfer"] is True

    interrupted = TransferRecord(
        id="i1",
        phase="interrupted",
        status=TransferStatus.ERROR,
        context={"kind": "upload", "interrupted_upload_recovery": "start_again"},
    ).as_dict()
    assert interrupted["stage_state"] == "interrupted"
    assert interrupted["is_terminal"] is True
    assert interrupted["is_retryable"] is False

    retryable_error = TransferRecord(
        id="e1",
        phase="uploading",
        status=TransferStatus.ERROR,
        context={"kind": "upload"},
    ).as_dict()
    assert retryable_error["stage_state"] == "failed"
    assert retryable_error["is_terminal"] is True
    assert retryable_error["is_retryable"] is True


def test_persisted_rejects_partial_lifecycle_without_type() -> None:
    with pytest.raises(ValueError, match="invalid job lifecycle"):
        lifecycle_from_persisted({"lifecycle": {"history_cleared": True}})


def test_cleanup_pending_alias_preserved_regardless_of_key_order() -> None:
    lc = lifecycle_from_dict(
        {
            "kind": "remote",
            "interrupted_import_cleanup_pending": True,
            "interrupted_workspace_cleanup_pending": False,
        }
    )
    assert isinstance(lc, UrlImport)
    assert lc.interrupted_workspace_cleanup_pending is True


def test_workspace_parent_takes_precedence_over_bot_source() -> None:
    lc = lifecycle_from_dict(
        {
            "kind": "upload",
            "torrent_parent_id": "parent-1",
            "bot_source": {"account": "main", "chat_id": 1, "message_id": 2},
        }
    )
    assert isinstance(lc, WorkspaceJob)
    assert lc.workspace_kind == "torrent"
    assert lc.parent_id == "parent-1"


def test_structural_stage_covers_bot_cleanup_password_and_retryability() -> None:
    review_bot = TransferRecord(
        id="b1",
        phase="error",
        status=TransferStatus.ERROR,
        context={
            "source_kind": "telegram",
            "bot_intake": {"dispatched": True, "review_required": True},
        },
    ).as_dict()
    assert review_bot["stage_state"] == "cleanup_pending"
    assert review_bot["wait_reason"] == "intake_review"
    assert review_bot["is_waiting"] is True
    assert review_bot["is_retryable"] is False

    cleanup_bot = TransferRecord(
        id="b2",
        phase="error",
        status=TransferStatus.ERROR,
        context={
            "source_kind": "telegram",
            "bot_intake": {"dispatched": True, "message_id": 10},
        },
    ).as_dict()
    assert cleanup_bot["stage_state"] == "cleanup_pending"
    assert cleanup_bot["wait_reason"] == "intake_cleanup"
    assert cleanup_bot["is_waiting"] is True

    stopped_extract = TransferRecord(
        id="x1",
        phase="extracting",
        status=TransferStatus.ERROR,
        context={
            "kind": "extract",
            "source_kind": "extract",
            "archive_password_required": True,
        },
    ).as_dict()
    assert stopped_extract["wait_reason"] == "password_required"

    running_zip = TransferRecord(
        id="z1",
        phase="archiving",
        status=TransferStatus.RUNNING,
        context={
            "kind": "archive",
            "source_kind": "archive",
            "archive_password_required": True,
        },
    ).as_dict()
    assert running_zip["wait_reason"] is None

    for recovery in ("start_again", "original_required", "restore_staging"):
        snap = TransferRecord(
            id=f"u-{recovery}",
            phase="interrupted",
            status=TransferStatus.ERROR,
            context={"kind": "upload", "interrupted_upload_recovery": recovery},
        ).as_dict()
        assert snap["is_retryable"] is False

    torrent_select = TransferRecord(
        id="ts1",
        phase="torrent_select",
        status=TransferStatus.QUEUED,
        context={"kind": "torrent", "source_kind": "torrent"},
    ).as_dict()
    assert torrent_select["stage_state"] == "waiting"
    assert torrent_select["wait_reason"] == "file_selection"
    assert torrent_select["is_retryable"] is False


def test_unset_workspace_flags_are_not_stored() -> None:
    lifecycle = lifecycle_from_dict({"kind": "torrent", "source_kind": "torrent"})
    assert not [
        key for key, value in lifecycle_to_dict(lifecycle).items() if value is False
    ]


SENT = {"dispatched": True, "marker": "tag"}
RESEND = "Send the file again in Telegram."


@pytest.mark.parametrize(
    "context, phase, refusal",
    [
        ({"bot_encrypt": True}, "error", None),
        # A known copy is removed in the background and does not block a retry.
        ({"bot_intake": SENT | {"message_id": 10}}, "error", None),
        ({"bot_encrypt": False, "bot_copy_message_id": 9}, "error", None),
        ({"bot_resend": True}, "error", RESEND),
        ({"bot_encrypt": False, "bot_copy_deleted": True}, "error", RESEND),
        (
            {"bot_encrypt": False, "send_started": True},
            "error",
            "Check My Files before sending the file again in Telegram.",
        ),
        ({"bot_intake": SENT}, "error", "Choose Review temporary copy first."),
        (
            {"bot_intake": SENT | {"reviewed_at": 5.0}},
            "bot_intake_reviewed",
            RESEND,
        ),
        ({"interrupted_upload_recovery": "start_again"}, "interrupted", RESEND),
    ],
)
def test_one_rule_decides_whether_a_bot_import_can_be_retried(
    context, phase, refusal
) -> None:
    record = TransferRecord(
        id="b",
        phase=phase,
        status=TransferStatus.ERROR,
        error="The import stopped.",
        context={"kind": "receiving", "source_kind": "telegram"} | context,
    )
    view = record.as_dict()
    assert record.retry_refusal == refusal
    assert view["is_retryable"] is record.retryable is (refusal is None)
    # The review action and restart errors already say what to do.
    explained = (
        refusal is None or view["wait_reason"] == "intake_review"
    ) or record.requires_new_upload
    assert view.get("retry_help") == (None if explained else refusal)
    record.error = f"Stopped. {refusal}"
    assert "retry_help" not in record.as_dict()


def test_retry_guidance_survives_a_restart() -> None:
    saved = lifecycle_to_dict(
        lifecycle_from_dict({"source_kind": "telegram", "bot_resend": True})
    )
    restored = lifecycle_from_persisted({"lifecycle": saved})
    assert isinstance(restored, BotIntake) and restored.bot_resend is True

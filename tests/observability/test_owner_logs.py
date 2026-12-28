"""Owner Logs age out safely and evict the oldest records when storage fills."""

import asyncio

from tgdrive.observability import owner_logs


async def test_owner_logs_discard_oldest_at_the_disk_limit_and_expire(
    tmp_path, monkeypatch
):
    current = 1_800_000_000
    monkeypatch.setattr(owner_logs, "time", lambda: current)
    monkeypatch.setattr(owner_logs, "MAX_BYTES", 600)
    logs = owner_logs.OwnerLogs(tmp_path)
    for index in range(12):
        current += 1
        logs.record(area="Uploads", outcome="Completed", name=f"file-{index}.bin")

    await logs.flush()
    reopened = owner_logs.OwnerLogs(tmp_path)
    result = reopened.read()
    names = [event.filename for event in result["events"]]
    assert names[0] == "file-11.bin"
    assert "file-0.bin" not in names
    assert 1 < len(names) < 12
    assert result["oldest_at"] == result["events"][-1].at
    assert reopened.path.stat().st_size <= 600
    assert reopened.path.stat().st_mode & 0o777 == 0o600

    current += 30 * 24 * 3600
    assert reopened.read() == {"events": [], "oldest_at": None}
    assert reopened.path.stat().st_size > 0
    checked = asyncio.Event()
    loop = asyncio.get_running_loop()
    read = reopened.read

    def observe_read(**options):
        snapshot = read(**options)
        loop.call_soon_threadsafe(checked.set)
        return snapshot

    monkeypatch.setattr(reopened, "read", observe_read)
    reopened.start()
    try:
        await asyncio.wait_for(checked.wait(), timeout=2)
        assert reopened.path.read_bytes() == b""
        assert read() == {"events": [], "oldest_at": None}
    finally:
        await reopened.close()

    reopened.path.unlink()
    abandoned = reopened.path.with_suffix(".tmp")
    abandoned.write_bytes(b"interrupted initial replacement")
    checked.clear()
    reopened.start()
    try:
        await asyncio.wait_for(checked.wait(), timeout=2)
        assert not abandoned.exists()
        assert not reopened.path.exists()
    finally:
        await reopened.close()


async def test_support_details_use_known_phrases_instead_of_private_event_fields(
    tmp_path,
):
    logs = owner_logs.OwnerLogs(tmp_path)
    logs.record(
        area="Uploads",
        outcome="Failed",
        name="private-notes.txt",
        diagnostic=("PRIVATE_IDENTIFIER", "Visit https://private.invalid/private-path"),
    )
    await logs.flush()
    event = logs.read()["events"][0]
    support = event.format_support_details()
    assert support.splitlines()[0].startswith("Time: 20")
    assert "Event: The upload failed." in support
    assert "Next step: Check the transfer in Transfers." in support
    assert "private" not in support.lower()


async def test_identical_events_keep_distinct_ids_when_the_log_is_read_again(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(owner_logs, "time", lambda: 1_800_000_000)
    logs = owner_logs.OwnerLogs(tmp_path)
    # Older installations already have rows without IDs, including tied timestamps.
    legacy = (
        '{"at":1800000000,"area":"Uploads","outcome":"Completed",'
        '"filename":"movie.mkv"}'
    )
    logs.path.write_text((legacy + "\n") * 2)
    legacy_ids = [event.event_id for event in logs.read()["events"]]
    assert len(set(legacy_ids)) == 2
    for _ in range(2):
        logs.record(area="Uploads", outcome="Completed", name="movie.mkv")
    await logs.flush()
    reopened = owner_logs.OwnerLogs(tmp_path)
    events = reopened.read()["events"]
    assert len({event.event_id for event in events}) == 4
    assert [event.event_id for event in events[-2:]] == legacy_ids
    for event in events:
        assert event.event_id is not None
        assert event.event_id not in event.format_support_details()


async def test_files_of_one_folder_become_one_event(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(owner_logs, "time", lambda: now)
    logs = owner_logs.OwnerLogs(tmp_path)

    def finished(name, outcome: owner_logs.Outcome = "Completed", group="folder-1"):
        logs.record(
            area="Uploads",
            outcome=outcome,
            name=name,
            diagnostic=("EMPTY_FILE", None) if outcome == "Failed" else None,
            details={"size": 1024, "seconds": 2, "destination": "Holiday"},
            group=group,
        )

    finished("a.jpg")
    first = logs._pending[0].event_id
    await logs.flush()
    for index in range(4):
        now += 10
        finished(f"{index}.jpg")
        if index == 1:
            await logs.flush()
            finished("broken.jpg", "Failed")
    finished("other.jpg", group="folder-2")
    await logs.flush()
    joined, other, failed = sorted(
        owner_logs.OwnerLogs(tmp_path).read()["events"],
        key=lambda event: (event.outcome, event.group),
    )
    assert joined.event_id == first
    assert joined.describe() == ("5 files were uploaded.", None)
    assert joined.filename is None
    assert joined.details is not None
    assert joined.details.count == 5
    assert joined.details.size == 5 * 1024
    assert joined.details.destination == "Holiday"
    # From the start of the first file to the end of the last one.
    assert joined.details.seconds == 42
    assert other.filename == "other.jpg"
    assert failed.filename == "broken.jpg"
    assert failed.describe()[0].startswith("The upload failed. The file is empty")


async def test_failed_files_of_a_folder_keep_three_names(tmp_path):
    logs = owner_logs.OwnerLogs(tmp_path)
    for index in range(5):
        logs.record(
            area="Uploads",
            outcome="Failed",
            name=f"{index}.bin",
            diagnostic=("STAGING_FULL", None),
            group="folder-1",
        )
    await logs.flush()
    [event] = logs.read()["events"]
    assert event.describe()[0] == (
        "5 files could not be uploaded. There was not enough temporary storage."
    )
    assert event.details is not None
    assert event.details.examples == ["0.bin", "1.bin", "2.bin"]
    assert "0.bin" not in event.format_support_details()


async def test_many_uploads_do_not_push_out_a_failure(tmp_path, monkeypatch):
    now = 1_800_000_000.0
    monkeypatch.setattr(owner_logs, "time", lambda: now)
    monkeypatch.setattr(owner_logs, "MAX_BYTES", 2000)
    logs = owner_logs.OwnerLogs(tmp_path)
    logs.record(area="Uploads", outcome="Failed", name="failed.bin")
    logs.record_system(owner_logs.SystemOperation.DATABASE_CONNECTION, "Failed")
    for index in range(100):
        now += 1
        logs.record(area="Uploads", outcome="Completed", name=f"{index}.bin")
    await logs.flush()
    events = logs.read()["events"]
    assert events[0].filename == "99.bin"
    assert [event.outcome for event in events[-2:]] == ["Failed", "Failed"]
    assert logs.path.stat().st_size <= 2000


async def test_a_busy_drive_writes_the_file_once_per_pause(tmp_path, monkeypatch):
    logs = owner_logs.OwnerLogs(tmp_path)
    writes = []
    write = logs._write_events

    def count(events):
        writes.append(len(events))
        write(events)

    monkeypatch.setattr(logs, "_write_events", count)
    for index in range(20):
        logs.record(area="Uploads", outcome="Completed", name=f"{index}.bin")
        await asyncio.sleep(0.005)
    assert len(writes) <= 1
    # Opening the page shows everything at once.
    await asyncio.wait_for(logs.flush(), 1)
    assert len(logs.read()["events"]) == 20
    assert len(writes) <= 2


async def test_events_from_older_and_newer_versions_still_show(tmp_path):
    from time import time

    logs = owner_logs.OwnerLogs(tmp_path)
    now = time()
    logs.path.write_text(
        # Written before events had details.
        f'{{"at":{now - 3},"area":"Uploads","outcome":"Failed","filename":"a.bin",'
        '"code":"TRANSPORT_INTERRUPTED","next_step":"restore the connection and '
        'retry the transfer"}\n'
        f'{{"at":{now - 2},"area":"Sharing","outcome":"Completed",'
        '"code":"SHARE_CREATE","next_step":"Manage the link in Shared Links."}\n'
        # Written by a version that stores more.
        f'{{"at":{now - 1},"area":"Uploads","outcome":"Completed","filename":"b.bin",'
        '"later":1,"details":{"size":5,"later":true}}\n'
    )
    texts = [event.describe() for event in logs.read()["events"]]
    assert texts == [
        ("The file was uploaded.", None),
        ("A share link was created.", "Manage the link in Shared Links."),
        (
            "The upload failed. The connection was interrupted.",
            "Restore the connection and retry the transfer.",
        ),
    ]


async def test_support_details_hold_measurements_but_no_names_or_identifiers(
    tmp_path,
):
    logs = owner_logs.OwnerLogs(tmp_path)
    logs.record(
        area="URL imports",
        outcome="Failed",
        name="private-film.mkv",
        diagnostic=("REMOTE_HTTP_403", None),
        details={
            "size": 5 * 1024**2,
            "seconds": 75,
            "destination": "Private folder",
            "job": "private-job",
            "account": "Private bot",
            "attempt": 3,
            "error": "RemoteHTTPError",
        },
    )
    await logs.flush()
    event = logs.read()["events"][0]
    assert event.details is not None and event.details.account == "Private bot"
    support = event.format_support_details()
    assert "private" not in support.lower()
    for line in (
        "Event: The import failed. The source returned HTTP 403.",
        "Code: REMOTE_HTTP_403",
        "Error type: RemoteHTTPError",
        "Size: 5.0 MB",
        "Duration: 1 min 15 s",
        "Attempt: 3",
    ):
        assert line in support.splitlines()


async def test_secret_or_invalid_details_do_not_lose_the_event(tmp_path):
    logs = owner_logs.OwnerLogs(tmp_path)
    secret = "123456789:" + "A" * 35
    logs.record(
        area="Uploads",
        outcome="Completed",
        name="a.bin",
        details={"destination": secret, "account": secret, "size": 1},
    )
    logs.record(area="Uploads", outcome="Completed", name="b.bin", details={"size": -1})
    await logs.flush()
    second, first = logs.read()["events"]
    assert (second.filename, second.details) == ("b.bin", None)
    assert first.details is not None
    assert (first.details.size, first.details.destination) == (1, None)
    assert "A" * 35 not in logs.path.read_text()


def test_every_operation_has_a_complete_sentence_for_each_outcome():
    from tgdrive.observability.log_descriptions import (
        SYSTEM_OPERATIONS,
        TRANSFER_DIAGNOSTICS,
        TRANSFER_TEXTS,
        SystemOperation,
    )

    assert set(SYSTEM_OPERATIONS) == {row.value for row in SystemOperation}
    for area in {*TRANSFER_TEXTS, *(row.area for row in SYSTEM_OPERATIONS.values())}:
        for code in (None, *TRANSFER_DIAGNOSTICS, *SYSTEM_OPERATIONS):
            for outcome in ("Completed", "Failed", "Warning", "Cancelled"):
                for count in (1, 3):
                    event = owner_logs.LogEvent.model_validate(
                        {
                            "at": 1,
                            "area": area,
                            "outcome": outcome,
                            "code": code,
                            "details": {"count": count, "version": "2.3.0"},
                        }
                    )
                    summary, _ = event.describe()
                    assert summary[0].isupper() or summary[0].isdigit()
                    assert summary.endswith(".") and "{" not in summary

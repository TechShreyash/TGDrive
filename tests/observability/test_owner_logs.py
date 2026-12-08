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
    assert "Event: The transfer failed." in support
    assert "Next step: Check the transfer in Transfers." in support
    assert "private" not in support.lower()

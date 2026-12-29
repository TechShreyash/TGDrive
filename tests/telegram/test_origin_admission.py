"""One decision about who is next serves every waiter until the queue changes."""

from types import SimpleNamespace
from typing import Any

import pytest

from tgdrive.telegram import origin_admission
from tgdrive.telegram.origin_admission import UPLOAD_AGE_SECONDS, OriginAdmissionQueue


def account(name: str = "bot") -> Any:
    return SimpleNamespace(kind="bot", name=name, cooldown_until=0, media_active=0)


def enqueue(
    queue, ticket, *, priority="demand", download=True, name=None, position=None
):
    return queue.enqueue(
        ticket=ticket,
        kind=None,
        name=name,
        priority=priority,
        download=download,
        request_id=None if position is None else "file",
        fair_group=None,
        position=position,
    )


def first(queue, tickets, candidate=None):
    """The tickets that may go now. Every waiter asks for itself."""
    candidate = candidate or account()
    return [
        ticket
        for ticket in tickets
        if not queue.turn_checker(
            ticket, 1, uploads_per_bot=1, channel_cooldown_until=0
        )(candidate)
    ]


@pytest.fixture
def ranked(monkeypatch):
    calls = []
    rank = OriginAdmissionQueue._rank
    monkeypatch.setattr(
        OriginAdmissionQueue,
        "_rank",
        lambda self, row: calls.append(row) or rank(self, row),
    )
    return calls


def test_many_waiters_share_one_decision(ranked):
    queue = OriginAdmissionQueue()
    tickets = [f"t{index}" for index in range(200)]
    for index, ticket in enumerate(tickets):
        enqueue(queue, ticket, name=f"bot-{index % 5}")
    for name in range(5):
        # Everyone who needs this account asks; its first waiter goes.
        mine = tickets[name::5]
        assert first(queue, mine, account(f"bot-{name}")) == mine[:1]
    assert len(ranked) == len(tickets)


def test_every_change_of_the_queue_is_noticed():
    queue = OriginAdmissionQueue()
    tickets = ["a", "b", "c"]
    rows = {ticket: enqueue(queue, ticket) for ticket in tickets}
    assert first(queue, tickets) == ["a"]
    queue.promote(rows["c"], "playback")
    assert first(queue, tickets) == ["c"]
    queue.admitted("c", client_name="bot", priority="playback", download=True)
    queue.remove("c")
    assert first(queue, ["a", "b"]) == ["a"]
    enqueue(queue, "d", priority="playback")
    assert first(queue, ["a", "b", "d"]) == ["d"]
    queue.remove("d")
    queue.released("c", 0.1)
    assert first(queue, ["a", "b"]) == ["a"]


def test_an_upload_that_grows_old_gets_its_turn_without_another_change(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(
        origin_admission, "time", SimpleNamespace(monotonic=lambda: now, time=lambda: 0)
    )
    queue = OriginAdmissionQueue()
    enqueue(queue, "upload", priority="preload", download=False)
    enqueue(queue, "read", priority="ahead")
    assert first(queue, ["upload", "read"]) == ["read"]
    now += UPLOAD_AGE_SECONDS
    assert first(queue, ["upload", "read"]) == ["upload"]


def test_waiting_blocks_of_a_file_go_in_the_order_of_the_file():
    """The disk cache answers in any order, and a late block may be asked again."""
    queue = OriginAdmissionQueue()
    enqueue(queue, "other file", priority="ahead")
    for position in (7, 9, 1, 8, 0):
        enqueue(queue, position, priority="ahead", position=position)
    enqueue(queue, "needed now", position=20)
    order = [row["ticket"] for row in queue.ordered()]
    assert order == ["needed now", "other file", 0, 1, 7, 8, 9]

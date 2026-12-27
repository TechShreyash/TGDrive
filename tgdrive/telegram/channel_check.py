"""Verify the storage channel through every healthy bot at once."""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from typing import Any

from tgdrive.telegram.connection_errors import (
    TelegramConnectionError,
    channel_access_error,
    connection_problem,
)

logger = logging.getLogger(__name__)

# Longest check, and how long slower bots get once one bot verified the channel.
CHECK_SECONDS = 15.0
CHECK_GRACE_SECONDS = 2.0

type Problem = tuple[str, str]


@dataclass(slots=True)
class ChannelCheck:
    verified: bool = False
    # At least one bot was asked, whether or not it answered.
    attempted: bool = False
    problem: Problem | None = None
    blocked: list[tuple[Any, TelegramConnectionError]] = field(default_factory=list)


async def probe_channel(client: Any, *, channel: int) -> Problem | None:
    """Ask one account; None means it can use the channel."""
    pending = client.storage_channel_problem(channel, require_pin=False)
    if not inspect.isawaitable(pending):
        raise TypeError("Channel probe must be asynchronous")
    return await pending


async def check_storage_channel(pool: Any, channel: int) -> ChannelCheck:
    """One working bot proves the channel; each bot answers for its own access.

    A setting that endangers stored files stops writes, whichever bot reports it.
    A bot that lost its access or rights is set aside only while another bot
    works, so a drive with one bot keeps reading its files.
    """
    check = ChannelCheck()
    rights: Problem | None = None

    async def ask(name: str) -> tuple[Any, Problem | Exception | None] | None:
        async with pool.lease(client_name=name) as client:
            if not callable(getattr(client, "storage_channel_problem", None)):
                return None
            check.attempted = True
            try:
                return client, await probe_channel(client, channel=channel)
            except Exception as error:
                # Raising here would make the pool set the only bot aside.
                return client, error

    names = {
        asyncio.create_task(ask(row.name)): row.name
        for row in await pool.status()
        if row.kind == "bot" and row.healthy
    }
    pending = set(names)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CHECK_SECONDS
    try:
        while pending and check.problem is None:
            done, pending = await asyncio.wait(
                pending,
                timeout=max(0, deadline - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                break
            for task in done:
                name = names[task]
                if task.exception() is not None:
                    continue  # The account stopped being available.
                answer = task.result()
                if answer is None:
                    continue
                client, outcome = answer
                if outcome is None:
                    check.verified = True
                    deadline = min(deadline, loop.time() + CHECK_GRACE_SECONDS)
                elif isinstance(outcome, Exception):
                    error = connection_problem(outcome, "bot", client_name=name)
                    if error is None and isinstance(outcome, ValueError):
                        # Telethon cannot find a channel the bot is not in.
                        error = channel_access_error("bot", client_name=name)
                    if error is not None:
                        check.blocked.append((client, error))
                elif outcome[0] == "CHANNEL_RIGHTS":
                    rights = outcome
                    check.blocked.append(
                        (client, channel_access_error("bot", client_name=name))
                    )
                else:
                    check.problem = outcome
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*names, return_exceptions=True)
    if check.problem is None and not check.verified:
        check.problem = rights
    if check.verified and check.problem is None:
        for client, error in check.blocked:
            await pool.mark_unhealthy(client, error)
            logger.warning(
                "Storage bot %s cannot use the storage channel (%s); the other "
                "bots continue. Open Connections.",
                error.client_name,
                error.code,
            )
    return check

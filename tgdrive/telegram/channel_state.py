"""Read-only checks for a private, durable Telegram storage channel."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from telethon import functions, utils


async def fetch_channel_state(
    client: Any,
    channel: int,
    *,
    get_peer: Callable[[int], Awaitable[Any]] | None = None,
    call: Callable[[Any], Awaitable[Any]] | None = None,
) -> tuple[Any, Any]:
    """Fetch full channel details once and return the matching chat and full_chat."""
    peer = await (
        get_peer(channel) if get_peer is not None else client.get_input_entity(channel)
    )
    input_channel = utils.get_input_channel(peer)
    if input_channel is None:
        raise ValueError("Resolved Telegram peer is not a channel.")
    request = functions.channels.GetFullChannelRequest(input_channel)
    result = await (call(request) if call is not None else client(request))
    chat = next(
        (
            item
            for item in getattr(result, "chats", ())
            if utils.get_peer_id(item) == channel
        ),
        None,
    )
    return chat, getattr(result, "full_chat", None)


def storage_channel_problem(
    chat: Any,
    full_chat: Any,
    *,
    check_forwarding: bool = False,
    check_membership: bool = False,
) -> tuple[str, str] | None:
    """Return safe setup guidance without exposing channel identifiers."""
    if not getattr(chat, "broadcast", False):
        return (
            "CHANNEL_TYPE",
            "Use a dedicated Telegram channel, rather than a group.",
        )
    usernames = getattr(chat, "usernames", None) or ()
    if getattr(chat, "username", None) or any(
        getattr(username, "active", False) for username in usernames
    ):
        return (
            "CHANNEL_PUBLIC",
            "The storage channel is public. In Telegram, change Channel Type "
            "to Private and remove active public usernames before continuing.",
        )
    if getattr(full_chat, "ttl_period", None):
        return (
            "CHANNEL_AUTO_DELETE",
            "Telegram auto-delete is enabled for the storage channel. Turn "
            "auto-delete off before continuing so stored files are retained.",
        )
    if check_forwarding and (
        getattr(chat, "restricted", False)
        or getattr(chat, "noforwards", False)
        or getattr(full_chat, "noforwards", False)
    ):
        return (
            "CHANNEL_PROTECTED",
            "This channel restricts saving or copying content.",
        )
    if check_membership and getattr(chat, "left", False):
        return (
            "CHANNEL_LEFT",
            "The account no longer belongs to this channel.",
        )
    return None


def storage_bot_rights_problem(
    chat: Any,
    *,
    require_pin: bool,
    required_rights: tuple[str, ...] | None = None,
) -> tuple[str, str] | None:
    """Every storage bot can publish and clean up any pooled bot's messages."""
    if getattr(chat, "creator", False):
        return None
    rights = getattr(chat, "admin_rights", None)
    required = (
        required_rights
        if required_rights is not None
        else (
            ("post_messages", "delete_messages", "edit_messages")
            if require_pin
            else ("post_messages", "delete_messages")
        )
    )
    if rights is None or not all(getattr(rights, key, False) for key in required):
        return (
            "CHANNEL_RIGHTS",
            "Every storage bot must be a channel administrator with Post Messages "
            "and Delete Messages enabled."
            + (
                " Also enable Edit Messages so TGDrive can pin its recovery "
                "checkpoints."
                if require_pin
                else ""
            ),
        )
    return None

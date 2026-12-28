"""What the version before this one (commit 434ac44) accepts as deletion records.

A frozen copy: an updated drive must still open, and make backups, in that version.
Never adapt these rules to new code. ``check_previous_version`` applies them.
"""

from __future__ import annotations

import copy
from typing import Any

from tgdrive.core.errors import ValidationError
from tgdrive.storage.store import (
    ROOT_ID,
    _strict_int,
    _validate_id,
    _validate_path,
    _validate_timestamp,
)

BUCKET_SIZE = 512


def node_messages(row):
    if row["kind"] != "file":
        return set()
    messages = {row["message_id"]}
    messages.update(part["message_id"] for part in row.get("parts") or ())
    if row.get("poster"):
        messages.add(row["poster"]["message_id"])
    if row.get("thumbnail"):
        messages.add(row["thumbnail"]["message_id"])
    if row.get("storyboard"):
        messages.add(row["storyboard"]["message_id"])
    return messages


def batch_id(intent_id, bucket):
    return f"{intent_id}:{bucket}"


def validate_batch(row):
    if set(row) != {"_id", "intent_id", "bucket", "message_ids", "pending_message_ids"}:
        raise ValidationError("Invalid deletion batch")
    intent_id = _validate_id(row["intent_id"])
    bucket = _strict_int(row["bucket"], "deletion bucket")
    if row["_id"] != batch_id(intent_id, bucket):
        raise ValidationError("Invalid deletion batch identity")
    messages, pending = row["message_ids"], row["pending_message_ids"]
    if (
        not isinstance(messages, list)
        or not isinstance(pending, list)
        or not 1 <= len(messages) <= BUCKET_SIZE
        or len(pending) > len(messages)
    ):
        raise ValidationError("Invalid deletion batch size")
    known = {_strict_int(value, "message_id", 1) for value in messages}
    remaining = {_strict_int(value, "message_id", 1) for value in pending}
    if (
        len(known) != len(messages)
        or len(remaining) != len(pending)
        or not remaining <= known
        or any((value - 1) // BUCKET_SIZE != bucket for value in known)
    ):
        raise ValidationError("Invalid deletion batch messages")
    return row


def batched_count(header):
    if "message_count" not in header:
        return None
    count = _strict_int(header["message_count"], "deletion message count", 1)
    if (
        header["state"] == "completed"
        or header["message_ids"] != []
        or header["pending_message_ids"] != []
    ):
        raise ValidationError("Invalid batched deletion header")
    return count


class PortableCatalog:
    @staticmethod
    def strip_deletion(row: dict[str, Any]) -> dict[str, Any]:
        return copy.deepcopy(
            {k: v for k, v in row.items() if k not in {"_id", "expire_at"}}
        )

    @classmethod
    def portable_deletions(cls, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        headers: dict[str, dict[str, Any]] = {}
        batches: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            if "intent_id" in row:
                batch = validate_batch(row)
                batches.setdefault(batch["intent_id"], []).append(batch)
            else:
                identity = row["id"]
                if row["_id"] != identity or identity in headers:
                    raise ValidationError("Invalid deletion identity")
                headers[identity] = cls.strip_deletion(row)
        for identity, header in headers.items():
            count = batched_count(header)
            if count is None:
                continue
            del header["message_count"]
            parts = batches.pop(identity, [])
            for field in ("message_ids", "pending_message_ids"):
                header[field] = sorted(value for part in parts for value in part[field])
            if len(header["message_ids"]) != count:
                raise ValidationError("Deletion batch count does not match")
        if batches:
            raise ValidationError("Deletion batch has no matching intent")
        return list(headers.values())

    @staticmethod
    def validate_deletion_record(intent: object) -> dict[str, Any]:
        keys = {
            "id",
            "root_id",
            "path",
            "channel_id",
            "state",
            "created_at",
            "error",
            "message_ids",
            "pending_message_ids",
        }
        if not isinstance(intent, dict) or set(intent) != keys:
            raise ValidationError("invalid deletion intent")
        _validate_id(intent["id"])
        _validate_id(intent["root_id"])
        _validate_path(intent["path"])
        created = _validate_timestamp(intent["created_at"])
        if intent["state"] not in {"pending", "failed", "completed"}:
            raise ValidationError("invalid deletion state")
        if intent["channel_id"] is not None and (
            type(intent["channel_id"]) is not int or intent["channel_id"] == 0
        ):
            raise ValidationError("invalid deletion channel")
        if intent["error"] is not None and (
            not isinstance(intent["error"], str) or len(intent["error"]) > 500
        ):
            raise ValidationError("invalid deletion error")
        if not isinstance(intent["message_ids"], list) or not isinstance(
            intent["pending_message_ids"], list
        ):
            raise ValidationError("invalid deletion message list")
        messages = {
            _strict_int(value, "message_id", 1) for value in intent["message_ids"]
        }
        pending = {
            _strict_int(value, "message_id", 1)
            for value in intent["pending_message_ids"]
        }
        if not pending <= messages or len(messages) != len(intent["message_ids"]):
            raise ValidationError("invalid deletion confirmations")
        if intent["state"] == "completed" and pending:
            raise ValidationError("completed deletion has pending messages")
        return dict(intent, created_at=created)


def check_previous_version(database: dict[str, list[dict[str, Any]]]) -> list[dict]:
    """Raise if that version could not start a backup; return its unfinished work."""
    nodes = {row["_id"]: row for row in database["nodes"]}
    children: dict[str, list[dict[str, Any]]] = {}
    for row in nodes.values():
        children.setdefault(row["parent_id"], []).append(row)
    active = []
    for raw in PortableCatalog.portable_deletions(database["deletions"]):
        intent = PortableCatalog.validate_deletion_record(raw)
        target = nodes.get(intent["root_id"])
        if intent["state"] == "completed":
            if target is not None:
                raise ValidationError("completed deletion still has a live root")
            continue
        if target is None or not target["trashed"]:
            raise ValidationError("invalid active deletion root")
        ancestry, parent = [target["_id"]], target["parent_id"]
        while parent != ROOT_ID:
            if nodes[parent]["trashed"]:
                raise ValidationError("deletion root has invalid ancestry")
            ancestry.append(parent)
            parent = nodes[parent]["parent_id"]
        if "/" + "/".join(reversed(ancestry)) != intent["path"]:
            raise ValidationError("deletion root has invalid ancestry")
        messages: set[int] = set()
        pending = [target]
        while pending:
            current = pending.pop()
            pending.extend(children.get(current["_id"], ()))
            messages |= node_messages(current)
        if messages != set(intent["message_ids"]):
            raise ValidationError("deletion references do not match retained subtree")
        active.append(intent)
    return active

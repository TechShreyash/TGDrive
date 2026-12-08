"""Build catalog manifests for synthetic Telegram media."""

import hashlib
from collections.abc import Iterable
from typing import Any


def build_parts(
    contents: Iterable[bytes], *, identities: bool = True
) -> list[dict[str, Any]]:
    result = []
    offset = 0
    for index, content in enumerate(contents):
        part = {
            "index": index,
            "offset": offset,
            "size": len(content),
            "message_id": index + 101,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        if identities:
            part["document_id"] = index + 9001
        result.append(part)
        offset += len(content)
    return result

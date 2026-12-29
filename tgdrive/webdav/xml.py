"""Read the small XML requests of WebDAV clients and write the answers."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import format_datetime
from html import escape

# Entities can only be declared in a document type, which stops the parser below.
from xml.parsers import expat  # nosec B407

from tgdrive.storage.client_facts import client_time

HEADER = '<?xml version="1.0" encoding="utf-8"?>\n'
CONTENT_TYPE = 'application/xml; charset="utf-8"'
MAX_REQUEST_BYTES = 64 * 1024
DAV = "DAV:"
# Windows sends file times and attributes with these names after every upload.
WINDOWS = "urn:schemas-microsoft-com:"
# rclone, ownCloud and Nextcloud programs read and send checksums with this name.
OWNCLOUD = "http://owncloud.org/ns"

type Name = tuple[str, str]  # Namespace and local name.

CHECKSUMS: Name = (OWNCLOUD, "checksums")
QUOTA_USED: Name = (DAV, "quota-used-bytes")
QUOTA_AVAILABLE: Name = (DAV, "quota-available-bytes")
# The names under which programs set the date of a file.
_FILE_TIMES = {
    (DAV, "lastmodified"),
    (DAV, "getlastmodified"),
    (WINDOWS, "Win32LastModifiedTime"),
}

_NOT_IN_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]|[\ud800-\udfff]")
_LOCK_ENTRY = "".join(
    f"<D:lockentry><D:lockscope><D:{scope}/></D:lockscope>"
    "<D:locktype><D:write/></D:locktype></D:lockentry>"
    for scope in ("exclusive", "shared")
)
# Every listing repeats who has a lock.
_MAX_OWNER = 200


class BadXml(ValueError):
    """The request is not XML that a WebDAV client would send."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One file or folder, wherever its bytes are at the moment."""

    id: str
    parent_id: str | None
    name: str
    folder: bool
    size: int
    modified: datetime
    content_type: str
    checksums: Mapping[str, str] | None = field(default=None, kw_only=True)

    @property
    def etag(self) -> str:
        # The bytes behind an ID never change; an overwritten file gets a new one.
        return f'"{self.id}"'

    @property
    def last_modified(self) -> str:
        return format_datetime(self.modified, usegmt=True)


def text(value: str) -> str:
    """Escape text, also for attributes, without characters that XML forbids."""
    return escape(_NOT_IN_XML.sub("\ufffd", value))


def read_elements(body: bytes) -> list[tuple[Name, ...]]:
    """Every element of a request as its path from the root, in order."""
    return [path for path, _ in _read(body)]


def _read(body: bytes) -> list[tuple[tuple[Name, ...], list[str]]]:
    """Every element as its path from the root and the pieces of its text."""
    found: list[tuple[tuple[Name, ...], list[str]]] = []
    path: list[Name] = []
    texts: list[list[str]] = []

    def start(name: str, _attributes: object) -> None:
        namespace, _, local = name.rpartition(" ")
        path.append((namespace, local))
        if len(path) > 16:
            raise BadXml("The XML is nested too deeply")
        texts.append([])
        found.append((tuple(path), texts[-1]))

    def end(_name: str) -> None:
        path.pop()
        texts.pop()

    def content(value: str) -> None:
        texts[-1].append(value)

    def refuse(*_declaration: object) -> None:
        raise BadXml("Document types are not allowed")

    # Clients send UTF-8. A declared encoding would select any Python codec.
    parser = expat.ParserCreate("utf-8", namespace_separator=" ")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = content
    parser.StartDoctypeDeclHandler = refuse
    try:
        parser.Parse(body, True)
    except expat.ExpatError, ValueError:
        raise BadXml("The request body is not valid XML") from None
    return found


@dataclass(frozen=True, slots=True)
class PropertyRequest:
    """Which properties a client asks for; ``None`` means all that there are."""

    names: tuple[Name, ...] | None = None
    only_names: bool = False


def read_propfind(body: bytes) -> PropertyRequest:
    if not body.strip():
        return PropertyRequest()
    elements = read_elements(body)
    root = (DAV, "propfind")
    if elements[0] != (root,):
        raise BadXml("Expected a propfind request")
    if (root, (DAV, "propname")) in elements:
        return PropertyRequest(only_names=True)
    if (root, (DAV, "prop")) in elements:
        asked = [
            path[2]
            for path in elements
            if len(path) == 3 and path[:2] == (root, (DAV, "prop"))
        ]
        return PropertyRequest(tuple(dict.fromkeys(asked)))
    return PropertyRequest()


@dataclass(frozen=True, slots=True)
class PropertyChange:
    """What a client wants to set: every property, and the date among them."""

    names: tuple[Name, ...]
    modified_at: str | None = None


def read_proppatch(body: bytes) -> PropertyChange:
    elements = _read(body)
    if elements[0][0] != ((DAV, "propertyupdate"),):
        raise BadXml("Expected a propertyupdate request")
    names: dict[Name, None] = {}
    modified_at = None
    for path, content in elements:
        if len(path) != 4 or path[2] != (DAV, "prop"):
            continue
        if path[1] not in {(DAV, "set"), (DAV, "remove")}:
            continue
        names[path[3]] = None
        if path[1] == (DAV, "set") and path[3] in _FILE_TIMES:
            modified_at = client_time("".join(content)) or modified_at
    return PropertyChange(tuple(names), modified_at)


@dataclass(frozen=True, slots=True)
class LockRequest:
    exclusive: bool
    # Who wants the lock, as the client calls it. Others can read it.
    owner: str = ""
    owner_is_address: bool = False


def read_lockinfo(body: bytes) -> LockRequest:
    elements = _read(body)
    root = (DAV, "lockinfo")
    paths = {path for path, _ in elements}
    exclusive = (root, (DAV, "lockscope"), (DAV, "exclusive")) in paths
    shared = (root, (DAV, "lockscope"), (DAV, "shared")) in paths
    if exclusive == shared or (root, (DAV, "locktype"), (DAV, "write")) not in paths:
        raise BadXml("Expected a request for an exclusive or shared write lock")
    owner = [
        (path, "".join(content).strip())
        for path, content in elements
        if path[:2] == (root, (DAV, "owner"))
    ]
    found, value = next((item for item in owner if item[1]), ((), ""))
    return LockRequest(exclusive, value[:_MAX_OWNER], found[2:] == ((DAV, "href"),))


def _properties(entry: Entry, *, locks: str | None) -> dict[str, str]:
    """The XML inside each property. Everything here is in the ``DAV:`` namespace."""
    values = {
        "displayname": text(entry.name),
        "resourcetype": "<D:collection/>" if entry.folder else "",
        "getlastmodified": entry.last_modified,
        "creationdate": entry.modified.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if not entry.folder:
        values |= {
            "getcontentlength": str(entry.size),
            "getcontenttype": text(entry.content_type),
            "getetag": text(entry.etag),
        }
    if locks is not None:
        values |= {"supportedlock": _LOCK_ENTRY, "lockdiscovery": locks}
    return values


def _element(name: Name, content: str = "") -> str:
    namespace, local = name
    if namespace == DAV:
        return f"<D:{local}>{content}</D:{local}>" if content else f"<D:{local}/>"
    start = f'<{local} xmlns="{text(namespace)}"'
    return f"{start}>{content}</{local}>" if content else start + "/>"


def _checksums(entry: Entry) -> str:
    """All of them in one element, in the form of ownCloud: ``SHA1:… MD5:…``."""
    assert entry.checksums is not None
    values = (f"{kind.upper()}:{entry.checksums[kind]}" for kind in entry.checksums)
    return f"<checksum>{text(' '.join(values))}</checksum>"


def propstat(elements: list[str], status: str) -> str:
    return (
        f"<D:propstat><D:prop>{''.join(elements)}</D:prop>"
        f"<D:status>HTTP/1.1 {status}</D:status></D:propstat>"
    )


def response(address: str, content: str) -> str:
    return f"<D:response><D:href>{text(address)}</D:href>{content}</D:response>\n"


def describe(
    entry: Entry,
    address: str,
    request: PropertyRequest,
    *,
    locks: str | None,
    more: Mapping[Name, str] | None = None,
) -> str:
    """The answer for one item. ``locks`` has the present ones, or is None for clients
    that only read and cannot lock.

    ``more`` has properties that only a request that names them gets.
    """
    values = _properties(entry, locks=locks)
    if request.only_names:
        return response(
            address, propstat([_element((DAV, name)) for name in values], "200 OK")
        )
    if request.names is None:
        wanted: tuple[Name, ...] = tuple((DAV, name) for name in values)
    else:
        wanted = request.names
    known, unknown = [], []
    for name in wanted:
        if name[0] == DAV and name[1] in values:
            known.append(_element(name, values[name[1]]))
        elif name == CHECKSUMS and entry.checksums:
            known.append(_element(name, _checksums(entry)))
        elif more is not None and name in more:
            known.append(_element(name, more[name]))
        else:
            unknown.append(_element(name))
    content = propstat(known, "200 OK") if known or not unknown else ""
    if unknown:
        content += propstat(unknown, "404 Not Found")
    return response(address, content)


def refused_properties(change: PropertyChange, *, folder: bool) -> list[Name]:
    """What TGDrive cannot keep, so that no client believes that it was saved.

    The other times and the attributes from Windows are accepted without keeping
    them, or else Windows reports a failed copy. So are checksums: rclone repeats
    the ones that it read here.
    """
    dated = change.modified_at is not None and not folder
    return [
        name
        for name in change.names
        if name[0] != WINDOWS
        and name != CHECKSUMS
        and not (dated and name in _FILE_TIMES)
    ]


def patched(address: str, names: Sequence[Name], refused: Sequence[Name]) -> str:
    if not refused:
        content = propstat([_element(name) for name in names], "200 OK")
    else:
        content = propstat([_element(name) for name in refused], "403 Forbidden")
        others = [_element(name) for name in names if name not in refused]
        if others:
            # A change of properties succeeds completely or not at all.
            content += propstat(others, "424 Failed Dependency")
    return multistatus(response(address, content))


def multistatus(content: str) -> str:
    return HEADER + MULTISTATUS_START + content + MULTISTATUS_END


MULTISTATUS_START = '<D:multistatus xmlns:D="DAV:">\n'
MULTISTATUS_END = "</D:multistatus>\n"


def active_lock(
    *,
    token: str,
    address: str,
    exclusive: bool,
    deep: bool,
    owner: str,
    owner_is_address: bool,
    seconds: int,
) -> str:
    who = f"<D:href>{text(owner)}</D:href>" if owner_is_address else text(owner)
    return (
        "<D:activelock><D:locktype><D:write/></D:locktype>"
        f"<D:lockscope><D:{'exclusive' if exclusive else 'shared'}/></D:lockscope>"
        f"<D:depth>{'infinity' if deep else '0'}</D:depth>"
        + (f"<D:owner>{who}</D:owner>" if owner else "")
        + f"<D:timeout>Second-{seconds}</D:timeout>"
        + (f"<D:locktoken><D:href>{token}</D:href></D:locktoken>" if token else "")
        + f"<D:lockroot><D:href>{text(address)}</D:href></D:lockroot>"
        "</D:activelock>"
    )


def lock_answer(lock: str) -> str:
    return (
        f'{HEADER}<D:prop xmlns:D="DAV:"><D:lockdiscovery>{lock}'
        "</D:lockdiscovery></D:prop>\n"
    )


def error(message: str, condition: str = "", address: str = "") -> str:
    """An error text in the form that rclone and other clients can show.

    ``condition`` is one of RFC 4918, and ``address`` the item that is the reason.
    """
    reason = f"<D:href>{text(address)}</D:href>" if address else ""
    inside = _element((DAV, condition), reason) if condition else ""
    return (
        f'{HEADER}<D:error xmlns:D="DAV:" xmlns:s="http://sabredav.org/ns">{inside}'
        f"<s:message>{text(message)}</s:message></D:error>\n"
    )

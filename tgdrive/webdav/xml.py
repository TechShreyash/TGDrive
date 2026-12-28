"""Read the small XML requests of WebDAV clients and write the answers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from email.utils import format_datetime
from html import escape

# Entities can only be declared in a document type, which stops the parser below.
from xml.parsers import expat  # nosec B407

HEADER = '<?xml version="1.0" encoding="utf-8"?>\n'
CONTENT_TYPE = 'application/xml; charset="utf-8"'
MAX_REQUEST_BYTES = 64 * 1024
DAV = "DAV:"
# Windows sends file times and attributes with these names after every upload.
WINDOWS = "urn:schemas-microsoft-com:"

type Name = tuple[str, str]  # Namespace and local name.

_NOT_IN_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]|[\ud800-\udfff]")
_LOCK_ENTRY = (
    "<D:lockentry><D:lockscope><D:exclusive/></D:lockscope>"
    "<D:locktype><D:write/></D:locktype></D:lockentry>"
)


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
    found: list[tuple[Name, ...]] = []
    path: list[Name] = []

    def start(name: str, _attributes: object) -> None:
        namespace, _, local = name.rpartition(" ")
        path.append((namespace, local))
        if len(path) > 16:
            raise BadXml("The XML is nested too deeply")
        found.append(tuple(path))

    def end(_name: str) -> None:
        path.pop()

    def refuse(*_declaration: object) -> None:
        raise BadXml("Document types are not allowed")

    # Clients send UTF-8. A declared encoding would select any Python codec.
    parser = expat.ParserCreate("utf-8", namespace_separator=" ")
    parser.StartElementHandler = start
    parser.EndElementHandler = end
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


def read_proppatch(body: bytes) -> list[Name]:
    elements = read_elements(body)
    if elements[0] != ((DAV, "propertyupdate"),):
        raise BadXml("Expected a propertyupdate request")
    return list(
        dict.fromkeys(
            path[3]
            for path in elements
            if len(path) == 4
            and path[1] in {(DAV, "set"), (DAV, "remove")}
            and path[2] == (DAV, "prop")
        )
    )


def _properties(entry: Entry, *, locks: bool) -> dict[str, str]:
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
    if locks:
        values |= {"supportedlock": _LOCK_ENTRY, "lockdiscovery": ""}
    return values


def _element(name: Name, content: str = "") -> str:
    namespace, local = name
    if namespace == DAV:
        return f"<D:{local}>{content}</D:{local}>" if content else f"<D:{local}/>"
    return f'<{local} xmlns="{text(namespace)}"/>'


def propstat(elements: list[str], status: str) -> str:
    return (
        f"<D:propstat><D:prop>{''.join(elements)}</D:prop>"
        f"<D:status>HTTP/1.1 {status}</D:status></D:propstat>"
    )


def response(address: str, content: str) -> str:
    return f"<D:response><D:href>{text(address)}</D:href>{content}</D:response>\n"


def describe(
    entry: Entry, address: str, request: PropertyRequest, *, locks: bool
) -> str:
    """The answer for one item. ``locks`` offers locking to clients that write."""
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
        else:
            unknown.append(_element(name))
    content = propstat(known, "200 OK") if known or not unknown else ""
    if unknown:
        content += propstat(unknown, "404 Not Found")
    return response(address, content)


def patched(address: str, names: list[Name]) -> str:
    """Accept the times and attributes from Windows without keeping them.

    Without this answer Windows reports a failed copy. Anything else is refused,
    so that no client believes its own properties were saved.
    """
    refused = [name for name in names if name[0] != WINDOWS]
    if not refused:
        content = propstat([_element(name) for name in names], "200 OK")
    else:
        content = propstat([_element(name) for name in refused], "403 Forbidden")
        others = [_element(name) for name in names if name[0] == WINDOWS]
        if others:
            # A change of properties succeeds completely or not at all.
            content += propstat(others, "424 Failed Dependency")
    return multistatus(response(address, content))


def multistatus(content: str) -> str:
    return HEADER + MULTISTATUS_START + content + MULTISTATUS_END


MULTISTATUS_START = '<D:multistatus xmlns:D="DAV:">\n'
MULTISTATUS_END = "</D:multistatus>\n"


def lock_answer(token: str, address: str, seconds: int) -> str:
    return (
        f'{HEADER}<D:prop xmlns:D="DAV:"><D:lockdiscovery><D:activelock>'
        "<D:locktype><D:write/></D:locktype>"
        "<D:lockscope><D:exclusive/></D:lockscope><D:depth>0</D:depth>"
        f"<D:timeout>Second-{seconds}</D:timeout>"
        f"<D:locktoken><D:href>{text(token)}</D:href></D:locktoken>"
        f"<D:lockroot><D:href>{text(address)}</D:href></D:lockroot>"
        "</D:activelock></D:lockdiscovery></D:prop>\n"
    )


def error(message: str, condition: str = "") -> str:
    """An error text in the form that rclone and other clients can show."""
    inside = f"<D:{condition}/>" if condition else ""
    return (
        f'{HEADER}<D:error xmlns:D="DAV:" xmlns:s="http://sabredav.org/ns">{inside}'
        f"<s:message>{text(message)}</s:message></D:error>\n"
    )

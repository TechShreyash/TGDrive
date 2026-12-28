"""The date and the checksums that programs know of a file."""

from __future__ import annotations

import hashlib
import json

import pytest

from tests.support.mongo_fixtures import new_store, reopen_store
from tgdrive.core.errors import NotFileError, TrashedItemError, ValidationError
from tgdrive.replication.replica_activation import _database_nodes
from tgdrive.storage.client_facts import (
    EMPTY_CHECKSUMS,
    ContentDigests,
    client_facts,
    client_time,
)
from tgdrive.storage.demo_files import DEMO_FILES_ID, DemoFilesReadOnly, write_policy
from tgdrive.storage.portable_catalog import PortableCatalog
from tgdrive.transfers.lifecycle import lifecycle_from_dict, lifecycle_to_context_dict

MARCH = "2020-03-13T12:00:00Z"
CHECKSUMS = {"md5": "a" * 32, "sha1": "b" * 40}


@pytest.mark.parametrize(
    "value",
    [
        1584100800,
        1584100800.9,
        "1584100800",
        " 1584100800.123 ",
        "Fri, 13 Mar 2020 12:00:00 GMT",
        "Fri, 13 Mar 2020 14:00:00 +0200",
        MARCH,
        "2020-03-13T12:00:00.500Z",
        "2020-03-13T07:00:00-05:00",
    ],
)
def test_dates_of_every_client_have_one_form(value) -> None:
    assert client_time(value) == MARCH


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        [],
        -1,
        "-1",
        float("nan"),
        float("inf"),
        10**400,
        "1e999",
        4102444800,  # The year 2100.
        "Fri, 13 Mar 9999 12:00:00 GMT",
        "Fri, 13 Mar 1950 12:00:00 GMT",
        "Fri, 99 Mar 2020 12:00:00 GMT",
        "0001-01-01T00:00:00+14:00",
        "yesterday",
        "\N{ARABIC-INDIC DIGIT ONE}",
        "",
        "1" * 65,
    ],
)
def test_dates_that_cannot_be_true_are_dropped(value) -> None:
    assert client_time(value) is None


def test_the_first_second_of_1970_is_a_date() -> None:
    assert client_time("0") == "1970-01-01T00:00:00Z"


def test_only_valid_facts_of_a_record_are_kept() -> None:
    row = {"modified_at": MARCH, "checksums": CHECKSUMS | {"crc": "1"}, "size": 1}
    assert client_facts(row) == {"modified_at": MARCH, "checksums": CHECKSUMS}
    broken = {"modified_at": "x", "checksums": {"md5": "A" * 32, "sha1": 5}}
    assert client_facts(broken) == client_facts({"checksums": []}) == {}


def test_digests_while_bytes_arrive() -> None:
    digests = ContentDigests()
    for part in (b"abc", bytearray(b"def")):
        digests.update(part)
    assert digests.size == 6
    assert digests.result() == {
        "md5": hashlib.md5(b"abcdef", usedforsecurity=False).hexdigest(),
        "sha1": hashlib.sha1(b"abcdef", usedforsecurity=False).hexdigest(),
    }
    assert EMPTY_CHECKSUMS["md5"] == "d41d8cd98f00b204e9800998ecf8427e"


def test_a_file_keeps_its_facts_when_it_moves(tmp_path) -> None:
    store = new_store(tmp_path)
    file = store.add_file("/", "a.txt", 1, 3, modified_at=MARCH, checksums=CHECKSUMS)
    plain = store.add_file("/", "b.txt", 2, 3)
    folder = store.create_folder("/", "Docs")
    assert file["modified_at"] == MARCH and "modified_at" not in plain
    path = "/" + file["id"]
    store.rename(path, "c.txt")
    store.move(path, "/" + folder["id"])
    store.set_trashed(path, True)
    store.set_trashed(path, False)
    for opened in (store, reopen_store(tmp_path)):
        for _ in ("from the database", "remembered"):
            assert opened.get_file(path)["modified_at"] == MARCH
        found = opened.find_named(["Docs", "c.txt"]).item
        assert found is not None and found["checksums"] == CHECKSUMS
        [listed] = opened.list_page("/" + folder["id"])["items"]
        assert listed["modified_at"] == MARCH and "checksums" not in listed
        [listed] = opened.list_page("/" + folder["id"], checksums=True)["items"]
        assert listed["checksums"] == CHECKSUMS
        assert opened.search_page("c.txt")["items"][0]["modified_at"] == MARCH


def test_changing_only_the_date(tmp_path) -> None:
    store = new_store(tmp_path)
    folder = store.create_folder("/", "Docs")
    file = store.add_file("/" + folder["id"], "a.txt", 1, 3, checksums=CHECKSUMS)
    path = "/" + file["id"]
    assert "modified_at" not in store.get_file(path)
    revision = store.revision
    store.set_modified(path, MARCH)
    changed = store.get_file(path)
    assert changed["modified_at"] == MARCH
    assert changed["upload_date"] == file["upload_date"]
    # A backup must notice the change, but not a repetition.
    assert store.revision > revision
    revision = store.revision
    store.set_modified(path, MARCH)
    assert store.revision == revision

    with pytest.raises(ValidationError):
        store.set_modified(path, "never")
    with pytest.raises(NotFileError):
        store.set_modified("/" + folder["id"], MARCH)
    store.set_trashed("/" + folder["id"], True)
    with pytest.raises(TrashedItemError):
        store.set_modified(path, MARCH)


def test_visitors_of_a_link_do_not_see_the_date(tmp_path) -> None:
    store = new_store(tmp_path)
    folder = store.create_folder("/", "Docs")
    path = "/" + folder["id"]
    store.add_file(path, "a.txt", 1, 3, modified_at=MARCH)
    token = store.create_share(path)
    [item] = store.list_page(path, share_token=token)["items"]
    assert "modified_at" not in item


def test_demo_visitors_cannot_date_the_demo_files(tmp_path) -> None:
    store = new_store(tmp_path)
    store.ensure_demo_files()
    file = store.add_file("/" + DEMO_FILES_ID, "a.txt", 1, 3)
    own = store.add_file("/", "b.txt", 2, 3)
    with write_policy(restricted=True):
        with pytest.raises(DemoFilesReadOnly):
            store.set_modified("/" + file["id"], MARCH)
        store.set_modified("/" + own["id"], MARCH)


def test_an_unfinished_job_with_facts_survives_an_older_version() -> None:
    facts = {"modified_at": MARCH, "checksums": CHECKSUMS}
    # Every version keeps job details that it does not know and hands them on.
    job = lifecycle_from_dict({"kind": "upload", "name": "a.txt", **facts})
    assert job.extra.items() >= facts.items()
    assert lifecycle_to_context_dict(job).items() >= facts.items()


def test_other_versions_can_read_a_drive_and_a_backup_with_facts(tmp_path) -> None:
    store = new_store(tmp_path)
    store.add_file("/", "a.txt", 1, 3, modified_at=MARCH, checksums=CHECKSUMS)
    # Released versions refuse unknown fields in this form of the catalog.
    exported = json.dumps(store.export())
    assert "modified_at" not in exported and "md5" not in exported
    PortableCatalog.validate_payload(json.loads(exported))

    rows = store.db.nodes.find({})
    [restored] = [row for row in _database_nodes(rows) if row["kind"] == "file"]
    assert client_facts(restored) == {"modified_at": MARCH, "checksums": CHECKSUMS}
    # A backup of an older version has no facts, and damaged ones are not kept.
    for change in ({"modified_at": None, "checksums": None}, {"modified_at": -5}):
        rows = [row | change for row in store.db.nodes.find({})]
        for row in rows:
            row.pop("checksums", None)
        for row in _database_nodes(rows):
            assert "modified_at" not in row and "checksums" not in row

"""What readings mean for the owner: the arithmetic, its units, and what is left out."""

from __future__ import annotations

import pytest

from tgdrive.speedcheck.answers import (
    LARGE_FILE_BYTES,
    about_time,
    answers,
    file_seconds,
)
from tgdrive.speedcheck.report import measured


def telegram(part, file, *, accounts=11, connected=11):
    """A part whose own value says nothing about a file."""
    found = {"value": file, "accounts": accounts, "connected": connected}
    return measured(part, 1) | {"file": found}


def by_id(*stages):
    return {found["id"]: found for found in answers(stages)}


def test_one_gb_is_what_the_website_calls_one_gb():
    # formatBytes() of the website divides by 1024 for each unit.
    assert LARGE_FILE_BYTES == 1_073_741_824
    # 100 Mbps are 12.5 million bytes each second.
    assert file_seconds(LARGE_FILE_BYTES, 100) == pytest.approx(85.9, abs=0.1)


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (0.4, "under 1 second"),
        (1.2, "about 1 second"),
        (7.6, "about 8 seconds"),
        (43, "about 45 seconds"),
        (57, "about 55 seconds"),
        (59, "about 1 minute"),
        (100, "about 2 minutes"),
        (50 * 60, "about 50 minutes"),
        (3500, "about 1 hour"),
        (5400, "about 1.5 hours"),
        (36 * 3600, "about 36 hours"),
    ],
)
def test_times_are_rounded(seconds, text):
    assert about_time(seconds) == text


def test_an_upload_goes_to_the_server_and_then_to_telegram():
    found = by_id(
        measured("browser_upload", 50), telegram("telegram_upload", 300, accounts=4)
    )
    # 172 s, and 34 s with the last step at Telegram.
    assert found["upload"]["result"] == "about 3 minutes"
    assert found["upload"]["reason"] == (
        "3 min to the server, 35 s to Telegram with 4 of your 11 accounts"
    )


@pytest.mark.parametrize(
    ("file", "accounts", "seconds"),
    [
        # As measured with 1 GiB: 64 s with one bot, and 19 to 20 s with four.
        (158, 1, "1 min"),
        (660, 4, "20 s"),
        # A slow line never gets a pause from Telegram.
        (50, 4, "3 min"),
    ],
)
def test_a_long_transfer_is_slower_than_a_short_test(file, accounts, seconds):
    found = by_id(
        measured("browser_upload", 1e6),
        telegram("telegram_upload", file, accounts=accounts, connected=accounts),
    )
    assert f"{seconds} to Telegram" in found["upload"]["reason"]


def test_no_speed_of_single_accounts_is_an_answer_about_a_file():
    # As in a report of an older version, or when no file could be measured.
    assert not by_id(
        measured("browser_upload", 50),
        measured("browser_download", 50),
        measured("telegram_upload", 500),
        measured("telegram_download", 500),
    )


@pytest.mark.parametrize(
    ("browser", "quality", "reason"),
    [
        (90, "4K", "Needs 25 Mbps, you have 90 Mbps"),
        (25, "4K", "Needs 25 Mbps, you have 25 Mbps"),
        (24.9, "Full HD", "Needs 8 Mbps, you have 25 Mbps"),
        (4, "HD", "Needs 4 Mbps, you have 4 Mbps"),
        (2.5, "Less than HD", "HD needs 4 Mbps, you have 2.5 Mbps"),
        (900, "4K", "Needs 25 Mbps, you have 300 Mbps"),
    ],
)
def test_the_slower_way_decides_about_video(browser, quality, reason):
    found = by_id(
        measured("browser_download", browser), telegram("telegram_download", 300)
    )
    assert found["video"]["result"] == quality
    assert found["video"]["reason"] == reason


def test_a_download_names_the_slower_way():
    found = by_id(measured("browser_download", 86), telegram("telegram_download", 300))
    assert found["download"]["result"] == "about 2 minutes"
    assert found["download"]["reason"] == ("Server to your browser: 86 Mbps")


@pytest.mark.parametrize(
    ("mbps", "count"),
    [(6, "none"), (40, "about 5"), (312, "about 35"), (2000, "about 250")],
)
def test_viewers_share_the_speed_of_all_accounts(mbps, count):
    found = by_id(telegram("telegram_download", mbps, accounts=30, connected=30))
    assert found["viewers"]["result"] == count
    assert "upload line" in found["viewers"]["reason"]


def test_a_start_needs_telegram_and_the_way_to_the_browser():
    found = by_id(measured("telegram_first_block", 640), measured("browser_answer", 38))
    assert found["start"]["result"] == "under 1 second"
    assert found["start"]["reason"] == "640 ms from Telegram, 38 ms to you"


@pytest.mark.parametrize(
    ("mbps", "text"), [(9000, "1 s"), (143, "1 min"), (2.4, "1 h"), (1, "2.4 h")]
)
def test_the_reason_has_short_times(mbps, text):
    stage = telegram("telegram_upload", 9000, accounts=99, connected=99)
    found = by_id(measured("browser_upload", mbps), stage)
    assert found["upload"]["reason"].startswith(f"{text} to the server, 6 s to ")


def test_an_answer_without_its_readings_is_left_out():
    assert answers([]) == []
    assert not by_id(measured("browser_upload", 50), measured("processor", 400))
    assert not by_id(measured("telegram_first_block", 500))
    assert set(by_id(telegram("telegram_download", 40), measured("memory", 1))) == {
        "viewers"
    }

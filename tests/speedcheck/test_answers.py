"""What readings mean for the owner: the arithmetic, its units, and what is left out."""

from __future__ import annotations

import pytest

from tgdrive.speedcheck.answers import (
    LARGE_FILE_BYTES,
    about_time,
    answers,
    file_seconds,
    large_file_mbps,
)
from tgdrive.speedcheck.report import measured


def telegram(part, one=None, several=None, *, accounts=11, parts=4):
    speeds = [
        {"label": "", "accounts": count, "value": value, "result": ""}
        for count, value in ((1, one), (accounts, several))
        if value is not None
    ]
    value = max(value for value in (one, several) if value is not None)
    return measured(part, value, speeds=speeds, large_file_accounts=parts)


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


@pytest.mark.parametrize(
    ("one", "several", "accounts", "parts", "expected"),
    [
        (40, 300, 11, 4, 160),  # Four accounts work on the file, not eleven.
        (40, 100, 11, 4, 100),  # The line of the server is the limit.
        (40, 75, 2, 2, 75),
        (40, None, 11, 1, 40),
        (40, 30, 11, 4, 40),
        (None, 110, 11, 4, 40),
        (None, 110, 2, 4, 110),
    ],
)
def test_a_large_file_gets_a_few_accounts(one, several, accounts, parts, expected):
    stage = telegram("telegram_upload", one, several, accounts=accounts, parts=parts)
    # A whole file is slower than the short test.
    assert large_file_mbps(stage) == pytest.approx(0.6 * expected)


def test_an_upload_goes_to_the_server_and_then_to_telegram():
    found = by_id(
        measured("browser_upload", 50), telegram("telegram_upload", 43.8, 312)
    )
    # 172 s and, with 60 % of 4 x 43.8 Mbps, 82 s.
    assert found["upload"]["result"] == "about 4 minutes"
    assert found["upload"]["reason"] == "3 min to the server, 1 min to Telegram"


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
        measured("browser_download", browser), telegram("telegram_download", 40, 300)
    )
    assert found["video"]["result"] == quality
    assert found["video"]["reason"] == reason


def test_a_download_names_the_slower_way():
    found = by_id(
        measured("browser_download", 86), telegram("telegram_download", 40, 300)
    )
    assert found["download"]["result"] == "about 2 minutes"
    assert found["download"]["reason"] == ("Server to your browser: 86 Mbps")


@pytest.mark.parametrize(
    ("mbps", "count"),
    [(6, "none"), (40, "about 5"), (312, "about 35"), (2000, "about 250")],
)
def test_viewers_share_the_speed_of_all_accounts(mbps, count):
    found = by_id(telegram("telegram_download", 5, mbps))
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
    found = by_id(measured("browser_upload", mbps), telegram("telegram_upload", 9000))
    assert found["upload"]["reason"] == f"{text} to the server, 2 s to Telegram"


def test_an_answer_without_its_readings_is_left_out():
    assert answers([]) == []
    assert not by_id(measured("browser_upload", 50), measured("processor", 400))
    assert not by_id(measured("telegram_first_block", 500))
    assert set(by_id(telegram("telegram_download", 40), measured("memory", 1))) == {
        "viewers"
    }

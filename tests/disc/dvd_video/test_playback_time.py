# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from fractions import Fraction

import pytest

from disc_badger.disc.dvd_video.playback_time import parse_playback_time

DESCRIPTION = "PGC 2's playback time"


@pytest.mark.parametrize(
    ("time_bytes", "seconds"),
    [
        (bytes([0x01, 0x02, 0x03, 0x52]), Fraction(372348, 100)),
        (bytes([0x00, 0x00, 0x10, 0xD5]), 10 + Fraction(15 * 1001, 30000)),
        (bytes([0x99, 0x59, 0x59, 0x64]), 359999 + Fraction(24, 25)),
        (bytes([0x00, 0x00, 0x00, 0xE9]), Fraction(29 * 1001, 30000)),
    ],
    ids=["25 fps", "29.97 fps", "the longest", "the last frame"],
)
def test_playback_time_gives_seconds_exactly(
    time_bytes: bytes,
    seconds: Fraction,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert (
            parse_playback_time(
                time_bytes=time_bytes,
                description=DESCRIPTION,
            )
            == seconds
        )
    assert caplog.messages == []


def test_playback_time_logs_a_time_of_all_0_at_info(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO):
        assert (
            parse_playback_time(
                time_bytes=bytes(4),
                description=DESCRIPTION,
            )
            == 0
        )
    assert [(record.levelno, record.message) for record in caplog.records] == [
        (logging.INFO, f"{DESCRIPTION} is 0 seconds (its 4 bytes are all 0)"),
    ]


@pytest.mark.parametrize(
    ("time_bytes", "frame_rate_code", "frame_rate", "seconds"),
    [
        (bytes([0x00, 0x00, 0x01, 0x15]), 0, "25", 1 + Fraction(15, 25)),
        (
            bytes([0x00, 0x00, 0x01, 0x95]),
            2,
            "30000/1001",
            1 + Fraction(15 * 1001, 30000),
        ),
        (bytes([0x00, 0x00, 0x00, 0x80]), 2, "30000/1001", Fraction(0)),
    ],
    ids=["code 0", "code 2", "code 2 at 0 seconds"],
)
def test_playback_time_takes_an_unknown_frame_rate_from_its_high_bit(
    time_bytes: bytes,
    frame_rate_code: int,
    frame_rate: str,
    seconds: Fraction,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert (
            parse_playback_time(
                time_bytes=time_bytes,
                description=DESCRIPTION,
            )
            == seconds
        )
    assert caplog.messages == [
        (
            f"{DESCRIPTION} is taken at {frame_rate} frames a second (its "
            f"bytes, {time_bytes.hex()}, give frame rate code "
            f"{frame_rate_code}, an unknown one)"
        ),
    ]


@pytest.mark.parametrize(
    ("time_bytes", "seconds", "messages"),
    [
        (
            bytes([0xA0, 0, 0, 0x40]),
            100 * 3600,
            [
                (
                    f"the hour of {DESCRIPTION} is counted as 100 "
                    "(its BCD digits, 0xA0, include one above 9)"
                ),
            ],
        ),
        (
            bytes([0, 0x0A, 0, 0x40]),
            10 * 60,
            [
                (
                    f"the minute of {DESCRIPTION} is counted as 10 "
                    "(its BCD digits, 0x0A, include one above 9)"
                ),
            ],
        ),
        (
            bytes([0, 0xA7, 0, 0x40]),
            107 * 60,
            [
                (
                    f"the minute of {DESCRIPTION} is counted as 107 "
                    "(its BCD digits, 0xA7, include one above 9)"
                ),
                (
                    f"the minute of {DESCRIPTION} is counted as 107 (at most "
                    "59 allowed)"
                ),
            ],
        ),
        (
            bytes([0, 0, 0x1F, 0x40]),
            25,
            [
                (
                    f"the second of {DESCRIPTION} is counted as 25 "
                    "(its BCD digits, 0x1F, include one above 9)"
                ),
            ],
        ),
        (
            bytes([0, 0, 0, 0x4A]),
            Fraction(10, 25),
            [
                (
                    f"the frame of {DESCRIPTION} is counted as 10 "
                    "(its BCD digits, 0x0A, include one above 9)"
                ),
            ],
        ),
        (
            bytes([0, 0x60, 0, 0x40]),
            60 * 60,
            [
                (
                    f"the minute of {DESCRIPTION} is counted as 60 (at most 59 "
                    "allowed)"
                ),
            ],
        ),
        (
            bytes([0, 0, 0x60, 0x40]),
            60,
            [
                (
                    f"the second of {DESCRIPTION} is counted as 60 (at most 59 "
                    "allowed)"
                ),
            ],
        ),
        (
            bytes([0, 0, 0, 0x65]),
            1,
            [
                (
                    f"the frame of {DESCRIPTION} is counted as 25 (at most 24 "
                    "allowed at 25 frames a second)"
                ),
            ],
        ),
        (
            bytes([0, 0, 0, 0xF0]),
            Fraction(30 * 1001, 30000),
            [
                (
                    f"the frame of {DESCRIPTION} is counted as 30 (at most 29 "
                    "allowed at 30000/1001 frames a second)"
                ),
            ],
        ),
        (
            bytes([0, 0, 0, 0x30]),
            Fraction(30, 25),
            [
                (
                    f"the frame of {DESCRIPTION} is counted as 30 (at most 24 "
                    "allowed at 25 frames a second)"
                ),
                (
                    f"{DESCRIPTION} is taken at 25 frames a second (its bytes, "
                    "00000030, give frame rate code 0, an unknown one)"
                ),
            ],
        ),
    ],
    ids=[
        "hour",
        "minute",
        "minute with a digit above 9, past 59",
        "second",
        "frame",
        "minute past 59",
        "second past 59",
        "frame past 24 at 25 fps",
        "frame past 29 at 29.97 fps",
        "frame past 24 at an unknown frame rate",
    ],
)
def test_playback_time_counts_a_time_that_isnt_valid_as_players_do(
    time_bytes: bytes,
    seconds: Fraction,
    messages: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert (
            parse_playback_time(
                time_bytes=time_bytes,
                description=DESCRIPTION,
            )
            == seconds
        )
    assert caplog.messages == messages

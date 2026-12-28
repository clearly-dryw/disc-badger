# SPDX-License-Identifier: GPL-3.0-or-later
"""`parse_playback_time`: how long a stretch of DVD video plays."""

# A playback time is 4 bytes, from libdvdread's `src/dvdread/ifo_types.h`,
# `dvd_time_t`, and its `src/ifo_print.c`, `ifo_print_time`, which prints them,
# and libdvdnav's `src/dvdnav.c`, `dvdnav_convert_time`, which counts them. Each
# number is in BCD (binary-coded decimal): each 4 bits hold one decimal digit,
# so the byte 0x59 means 59::
#
#     byte 0  hour: 2 BCD digits
#     byte 1  minute: 2 BCD digits
#     byte 2  second: 2 BCD digits
#     byte 3  frame_u:
#             bits 7-6  the frame rate's code, whose rates `_FRAME_RATES` gives
#             bits 5-0  the frame within the second, as 2 BCD digits

import logging
import math
from dataclasses import dataclass
from fractions import Fraction


@dataclass(frozen=True)
class _FrameRate:
    """A frame rate a playback time's code gives.

    Attributes:
        frames_per_s: How many frames a second it is.
        is_known: Whether the code is one libdvdread names.
    """

    frames_per_s: Fraction
    is_known: bool


# The frame rates by their codes, one for each value the code's 2 bits can hold.
# libdvdread names only codes 1 and 3, the known ones, and prints any other as a
# bug. libdvdnav, which players use, takes the rate from the code's high bit
# alone, so 0 plays at 25 frames a second and 2 at 30.
#
# Disc Badger counts libdvdnav's 30 as libdvdread names it, 30000/1001 (about
# 29.97): the exact rate of NTSC video, the TV standard of North America and
# Japan, which libdvdnav's 30 rounds off. A time's frames make up under a
# second, so the two rates give times under 1 ms apart.
_FRAME_RATES = {
    0: _FrameRate(frames_per_s=Fraction(25), is_known=False),
    1: _FrameRate(frames_per_s=Fraction(25), is_known=True),
    2: _FrameRate(frames_per_s=Fraction(30000, 1001), is_known=False),
    3: _FrameRate(frames_per_s=Fraction(30000, 1001), is_known=True),
}

_LOGGER = logging.getLogger(__name__)

# The frame rate's code, and the frame, in the frame_u byte.
_FRAME_RATE_CODE_SHIFT = 6
_FRAME_MASK = 0x3F

# A BCD byte's two digits.
_BCD_DIGIT_BITS = 4
_BCD_DIGIT_MASK = 0x0F
_BCD_DIGIT_MAX = 9
_DECIMAL_BASE = 10

_MINUTE_MAX = 59
_SECOND_MAX = 59
_SECONDS_PER_MINUTE = 60
_SECONDS_PER_HOUR = 3600


def _parse_bcd(
    bcd: int,
    field: str,
    description: str,
) -> int:
    """Return the number a byte holds as 2 BCD digits.

    A digit above 9 is counted as it is, as libdvdnav counts it, and logged.

    Args:
        bcd: The byte.
        field: The field it is, as a message names it, such as "hour".
        description: The playback time, as a message names it.

    Returns:
        The tens digit times 10, plus the ones digit.
    """
    tens = bcd >> _BCD_DIGIT_BITS
    ones = bcd & _BCD_DIGIT_MASK
    number = tens * _DECIMAL_BASE + ones
    if tens > _BCD_DIGIT_MAX or ones > _BCD_DIGIT_MAX:
        _LOGGER.warning(
            "the %s of %s is counted as %d (its BCD digits, 0x%02X, include "
            "one above 9)",
            field,
            description,
            number,
            bcd,
        )
    return number


def _log_if_above(
    number: int,
    maximum: int,
    field: str,
    description: str,
) -> None:
    """Log a warning if a number in a playback time is above its maximum.

    Args:
        number: The number.
        maximum: The most it may be.
        field: The field it is, as a message names it, such as "minute".
        description: The playback time, as a message names it.
    """
    if number > maximum:
        _LOGGER.warning(
            "the %s of %s is counted as %d (at most %d allowed)",
            field,
            description,
            number,
            maximum,
        )


def parse_playback_time(
    time_bytes: bytes,
    description: str,
) -> Fraction:
    """Return how long a playback time says something plays.

    A time that breaks the standard is counted as players count it, and logged:
    a digit above 9, minutes or seconds above 59, or a frame not below the frame
    rate is counted as it is, and a frame rate whose code isn't one of the two
    known is taken from the code's high bit. A time whose 4 bytes are all 0 is 0
    seconds, and logged at INFO.

    Args:
        time_bytes: The playback time's bytes. It must be 4 bytes long.
        description: The playback time, as a message names it, such as "program
            chain 1's playback time in the VTS_PGCIT of VTS_01_0".

    Returns:
        How long it plays, in seconds, exactly.

    Raises:
        ValueError: If `time_bytes` isn't 4 bytes long, a caller's bug.
    """
    hour_bcd, minute_bcd, second_bcd, frame_u = time_bytes

    # If all 4 bytes are 0, the time is 0 seconds: log it at INFO, not as a
    # warning, as libdvdread prints such a time as having no frame rate rather
    # than as a bug.
    if not any(time_bytes):
        _LOGGER.info("%s is 0 seconds (its 4 bytes are all 0)", description)
        return Fraction(0)

    # Parse each number, and log any out of range, but count it as it is:
    # libdvdnav, which players use, checks none of them.
    hours = _parse_bcd(bcd=hour_bcd, field="hour", description=description)
    minutes = _parse_bcd(
        bcd=minute_bcd,
        field="minute",
        description=description,
    )
    _log_if_above(
        number=minutes,
        maximum=_MINUTE_MAX,
        field="minute",
        description=description,
    )
    seconds = _parse_bcd(
        bcd=second_bcd,
        field="second",
        description=description,
    )
    _log_if_above(
        number=seconds,
        maximum=_SECOND_MAX,
        field="second",
        description=description,
    )
    frames = _parse_bcd(
        bcd=frame_u & _FRAME_MASK,
        field="frame",
        description=description,
    )

    # Find the frame rate from its code.
    frame_rate_code = frame_u >> _FRAME_RATE_CODE_SHIFT
    frame_rate = _FRAME_RATES[frame_rate_code]

    # If the frame isn't below the frame rate, log it, since frames count from 0
    # within a second, but count it as it is, as libdvdnav does.
    if frames >= frame_rate.frames_per_s:
        _LOGGER.warning(
            "the frame of %s is counted as %d (at most %d allowed at %s frames "
            "a second)",
            description,
            frames,
            math.ceil(frame_rate.frames_per_s) - 1,
            frame_rate.frames_per_s,
        )

    # If the frame rate's code isn't a known one, log it.
    if not frame_rate.is_known:
        _LOGGER.warning(
            "%s is taken at %s frames a second (its bytes, %s, give frame rate "
            "code %d, an unknown one)",
            description,
            frame_rate.frames_per_s,
            time_bytes.hex(),
            frame_rate_code,
        )

    return (
        hours * _SECONDS_PER_HOUR
        + minutes * _SECONDS_PER_MINUTE
        + seconds
        + Fraction(frames, frame_rate.frames_per_s)
    )

# SPDX-License-Identifier: GPL-3.0-or-later
"""The data in drives' answers to commands, read from untrusted bytes."""

import hashlib

import pytest

from disc_badger.drive.answers import CapacityDataError, parse_sector_count
from tests.fakes import CAPACITY_DATA, CAPACITY_SECTOR_COUNT

# MMC-5's layout, written out rather than read from the module, so a wrong value
# can't pass unnoticed: 8 bytes, the last sector's address in bytes 0-3 and the
# sector size, 2,048 bytes, in bytes 4-7.
SIZE_BYTES = 8
SECTOR_SIZE = bytes.fromhex("00 00 08 00")

FUZZ_CASES = 3000
MAX_FUZZ_SIZE_BYTES = 16  # twice what a drive sends


def _fuzz_answer(case: int) -> bytes:
    """Return the pseudo-random READ CAPACITY answer for one fuzzing case.

    Every other case has the right sector size, so the address is read too.
    """
    seed = case.to_bytes(length=4, byteorder="big")
    size_digest = hashlib.shake_256(b"size" + seed).digest(1)
    size_bytes = size_digest[0] % (MAX_FUZZ_SIZE_BYTES + 1)
    answer = hashlib.shake_256(b"data" + seed).digest(size_bytes)
    if case % 2 and size_bytes >= SIZE_BYTES:
        answer = answer[:4] + SECTOR_SIZE + answer[SIZE_BYTES:]
    return answer


def test_the_sectors_are_counted_from_the_last_address() -> None:
    assert parse_sector_count(CAPACITY_DATA) == CAPACITY_SECTOR_COUNT


@pytest.mark.parametrize(
    ("answer", "report"),
    [
        (b"", "READ CAPACITY data is 0 bytes: 8 bytes required"),
        (
            bytes.fromhex("00 1E 84 7F"),
            "READ CAPACITY data is 4 bytes: 8 bytes required",
        ),
        (  # a CD's audio sectors
            bytes.fromhex("00 1E 84 7F 00 00 09 30"),
            "READ CAPACITY sector size is 2352 bytes: 2048 bytes required",
        ),
        (
            bytes.fromhex("00 1E 84 7F 00 00 00 00"),
            "READ CAPACITY sector size is 0 bytes: 2048 bytes required",
        ),
    ],
    ids=["empty", "short", "CD sectors", "no sector size"],
)
def test_an_answer_that_cant_be_used_is_refused(
    answer: bytes,
    report: str,
) -> None:
    with pytest.raises(CapacityDataError) as error_info:
        # It raises, so there is no result to use.
        _ = parse_sector_count(answer)
    assert str(error_info.value) == report


def test_any_answer_is_counted_or_refused() -> None:
    for case in range(FUZZ_CASES):
        answer = _fuzz_answer(case)
        try:
            sector_count = parse_sector_count(answer)
        except CapacityDataError:
            assert len(answer) < SIZE_BYTES or answer[4:8] != SECTOR_SIZE
            continue
        except Exception as error:
            error.add_note(f"fuzzing case {case}: [{answer.hex(' ')}]")
            raise
        assert sector_count == int.from_bytes(answer[:4], byteorder="big") + 1

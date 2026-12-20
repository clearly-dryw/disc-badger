# SPDX-License-Identifier: GPL-3.0-or-later
"""UDF descriptor tags."""

import pytest

from disc_badger.disc.udf.descriptor_tag import Tag, TagIdentifier, parse_tag
from tests.fakes import (
    descriptor,
    terminating_descriptor,
    with_bad_checksum,
    with_bad_crc,
)

TERMINATING_LBA = 35
TERMINATING = terminating_descriptor(TERMINATING_LBA)


def test_parse_tag_reads_a_valid_tag() -> None:
    assert parse_tag(TERMINATING, tag_location=TERMINATING_LBA) == Tag(
        identifier=TagIdentifier.TERMINATING_DESCRIPTOR,
        bad_crc=False,
    )


def test_parse_tag_reads_a_tag_whose_location_isnt_checked() -> None:
    assert parse_tag(TERMINATING, tag_location=None) == Tag(
        identifier=TagIdentifier.TERMINATING_DESCRIPTOR,
        bad_crc=False,
    )


def test_parse_tag_uses_ecma_167s_crc() -> None:
    # ECMA-167's example (part 3 section 7.2.6): the CRC of the three bytes 70h
    # 6Ah 77h is 3299h. Restated here on purpose.
    body = bytes([0x70, 0x6A, 0x77])
    tag = descriptor(TagIdentifier.TERMINATING_DESCRIPTOR, 0, body)[:16]
    assert tag[8:10] == bytes([0x99, 0x32])
    assert parse_tag(tag + body, tag_location=0) == Tag(
        identifier=TagIdentifier.TERMINATING_DESCRIPTOR,
        bad_crc=False,
    )


@pytest.mark.parametrize(
    ("sector", "lba"),
    [
        (with_bad_checksum(TERMINATING), TERMINATING_LBA),
        (TERMINATING, TERMINATING_LBA + 1),
        (TERMINATING[:100], TERMINATING_LBA),
        (TERMINATING[:15], TERMINATING_LBA),
    ],
    ids=["bad checksum", "elsewhere", "CRC past the data", "short"],
)
def test_parse_tag_finds_no_tag_in_an_invalid_one(
    sector: bytes,
    lba: int,
) -> None:
    assert parse_tag(sector, tag_location=lba) is None


def test_parse_tag_reports_a_bad_crc() -> None:
    assert parse_tag(
        with_bad_crc(TERMINATING),
        tag_location=TERMINATING_LBA,
    ) == Tag(
        identifier=TagIdentifier.TERMINATING_DESCRIPTOR,
        bad_crc=True,
    )

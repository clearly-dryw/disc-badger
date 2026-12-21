# SPDX-License-Identifier: GPL-3.0-or-later

import logging

import pytest

from disc_badger.disc import DiscFormatError, UnreadError
from disc_badger.disc.udf.anchor import read_anchor
from disc_badger.disc.udf.extent import Extent
from tests.fakes import (
    ANCHOR_LBAS,
    MAIN_SEQUENCE_LBA,
    RESERVE_SEQUENCE_LBA,
    SEQUENCE_SECTOR_COUNT,
    SectorSourceFake,
    anchor,
    source_for,
    udf_sectors,
    with_bad_checksum,
    with_bad_crc,
)

# Where the anchor's copies are tried, in order, on a disc of UDF_SECTOR_COUNT:
# sector 256, the last sector, 256 before the last, then 512. Restated here on
# purpose, so a wrong one in the reader is caught.
ANCHOR_ORDER = [256, 1023, 767, 512]

EXPECTED_EXTENTS = [
    Extent(lba=MAIN_SEQUENCE_LBA, size_bytes=SEQUENCE_SECTOR_COUNT * 2048),
    Extent(lba=RESERVE_SEQUENCE_LBA, size_bytes=SEQUENCE_SECTOR_COUNT * 2048),
]


def test_read_anchor_reads_sector_256_first() -> None:
    source = source_for(udf_sectors())
    assert read_anchor(source) == EXPECTED_EXTENTS
    assert source.reads == [(256, 1)]


@pytest.mark.parametrize(
    "first_copy",
    ["unread", "bad checksum"],
)
def test_read_anchor_falls_back_to_the_last_sector(
    first_copy: str,
) -> None:
    sectors = udf_sectors()
    if first_copy == "bad checksum":
        sectors[256] = with_bad_checksum(sectors[256])
    source = source_for(
        sectors, unread=(256,) if first_copy == "unread" else ()
    )
    assert read_anchor(source) == EXPECTED_EXTENTS
    assert source.reads == [(256, 1), (1023, 1)]


def test_read_anchor_tries_every_copy_in_order() -> None:
    sectors = {512: anchor(512)}
    source = source_for(sectors)
    assert read_anchor(source) == EXPECTED_EXTENTS
    assert source.reads == [(lba, 1) for lba in ANCHOR_ORDER]


def test_read_anchor_prefers_a_copy_without_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = udf_sectors()
    sectors[256] = with_bad_crc(sectors[256])
    sectors[1023] = anchor(1023, reserve_lba=None)
    assert read_anchor(source_for(sectors)) == EXPECTED_EXTENTS[:1]
    assert not caplog.records


def test_read_anchor_uses_a_copy_with_a_bad_crc_rather_than_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = {lba: with_bad_crc(anchor(lba)) for lba in ANCHOR_LBAS}
    with caplog.at_level(logging.WARNING):
        assert read_anchor(source_for(sectors)) == EXPECTED_EXTENTS
    assert caplog.messages == [
        (
            "UDF ANCHOR_VOLUME_DESCRIPTOR_POINTER in sector 256 has a bad CRC; "
            "used anyway"
        ),
    ]


def test_read_anchor_raises_when_no_copy_is_valid() -> None:
    sectors = {lba: with_bad_checksum(anchor(lba)) for lba in ANCHOR_LBAS}
    with pytest.raises(
        DiscFormatError,
        match=(
            "no UDF ANCHOR_VOLUME_DESCRIPTOR_POINTER in sectors 256, 1023, "
            "767, 512"
        ),
    ):
        # It raises, so there is no result to use.
        _ = read_anchor(source_for(sectors))


def test_read_anchor_raises_unread_when_no_copy_was_read() -> None:
    source = source_for({}, unread=tuple(ANCHOR_ORDER))
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_anchor(source)
    assert error_info.value.lba == ANCHOR_ORDER[0]


def test_read_anchor_on_a_disc_too_small_for_its_copies() -> None:
    # Sector 256 is past the end, and the last sector is 99.
    source = SectorSourceFake(sector_count=100)
    with pytest.raises(DiscFormatError, match=r"in sectors 256, 99, 512$"):
        # It raises, so there is no result to use.
        _ = read_anchor(source)

# SPDX-License-Identifier: GPL-3.0-or-later

import logging

import pytest

from disc_badger.disc import DiscFormatError, UnreadError
from disc_badger.disc.udf.anchor import read_anchor
from disc_badger.disc.udf.extent import Extent
from tests.fakes import (
    ANCHOR_LBAS,
    ANCHOR_SEARCH_LBAS,
    MAIN_SEQUENCE_LBA,
    RESERVE_SEQUENCE_LBA,
    SEQUENCE_SECTOR_COUNT,
    SectorSourceFake,
    make_anchor,
    make_sector_source,
    make_udf_sectors,
    with_bad_checksum,
    with_bad_crc,
)

EXPECTED_EXTENTS = [
    Extent(lba=MAIN_SEQUENCE_LBA, size_bytes=SEQUENCE_SECTOR_COUNT * 2048),
    Extent(lba=RESERVE_SEQUENCE_LBA, size_bytes=SEQUENCE_SECTOR_COUNT * 2048),
]


def test_read_anchor_reads_sector_256_first() -> None:
    source = make_sector_source(make_udf_sectors())
    assert read_anchor(source) == EXPECTED_EXTENTS
    assert source.reads == [(256, 1)]


@pytest.mark.parametrize(
    "first_copy",
    ["unread", "bad checksum"],
)
def test_read_anchor_falls_back_to_the_last_sector(
    first_copy: str,
) -> None:
    sectors = make_udf_sectors()
    if first_copy == "bad checksum":
        sectors[256] = with_bad_checksum(sectors[256])
    source = make_sector_source(
        sectors=sectors,
        unread=(256,) if first_copy == "unread" else (),
    )
    assert read_anchor(source) == EXPECTED_EXTENTS
    assert source.reads == [(256, 1), (1023, 1)]


def test_read_anchor_tries_every_copy_in_order() -> None:
    sectors = {512: make_anchor(512)}
    source = make_sector_source(sectors)
    assert read_anchor(source) == EXPECTED_EXTENTS
    assert source.reads == [(lba, 1) for lba in ANCHOR_SEARCH_LBAS]


def test_read_anchor_prefers_a_copy_without_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = make_udf_sectors()
    sectors[256] = with_bad_crc(sectors[256])
    sectors[1023] = make_anchor(lba=1023, reserve_lba=None)
    assert read_anchor(make_sector_source(sectors)) == EXPECTED_EXTENTS[:1]
    assert not caplog.records


def test_read_anchor_uses_a_copy_with_a_bad_crc_rather_than_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = {lba: with_bad_crc(make_anchor(lba)) for lba in ANCHOR_LBAS}
    with caplog.at_level(logging.WARNING):
        assert read_anchor(make_sector_source(sectors)) == EXPECTED_EXTENTS
    assert caplog.messages == [
        (
            "UDF ANCHOR_VOLUME_DESCRIPTOR_POINTER in sector 256 has a bad CRC; "
            "used anyway"
        ),
    ]


def test_read_anchor_raises_when_no_copy_is_valid() -> None:
    sectors = {lba: with_bad_checksum(make_anchor(lba)) for lba in ANCHOR_LBAS}
    with pytest.raises(
        DiscFormatError,
        match=(
            "no UDF ANCHOR_VOLUME_DESCRIPTOR_POINTER in sectors 256, 1023, "
            "767, 512"
        ),
    ):
        # It raises, so there is no result to use.
        _ = read_anchor(make_sector_source(sectors))


def test_read_anchor_raises_unread_when_no_copy_was_read() -> None:
    source = make_sector_source(sectors={}, unread=ANCHOR_SEARCH_LBAS)
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_anchor(source)
    assert error_info.value.lba == ANCHOR_SEARCH_LBAS[0]


def test_read_anchor_on_a_disc_too_small_for_its_copies() -> None:
    # Sector 256 is past the end, and the last sector is 99.
    source = SectorSourceFake(sector_count=100)
    with pytest.raises(DiscFormatError, match=r"in sectors 256, 99, 512$"):
        # It raises, so there is no result to use.
        _ = read_anchor(source)

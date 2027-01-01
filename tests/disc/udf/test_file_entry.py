# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from disc_badger.disc import DiscFormatError, DiscUnsupportedError
from disc_badger.disc.sector_source import SectorRange
from disc_badger.disc.udf.allocation_descriptor import (
    UdfExtent,
    UdfExtentEmbedded,
    UdfExtentUnrecorded,
)
from disc_badger.disc.udf.file_entry import FileType, UdfFileEntry
from disc_badger.disc.udf.partition import BLOCK_SIZE_BYTES
from tests.fakes import (
    METADATA_PARTITION,
    PARTITION_FIRST_LBA,
    PARTITION_SECTOR_COUNT,
    make_recorded_extent,
)

# Blocks of the physical partition a file's data is in.
DATA_BLOCK = 20
OTHER_DATA_BLOCK = 30
DATA_LBA = PARTITION_FIRST_LBA + DATA_BLOCK
OTHER_DATA_LBA = PARTITION_FIRST_LBA + OTHER_DATA_BLOCK


def find_sectors(
    extents: tuple[UdfExtent, ...],
    size_bytes: int,
) -> tuple[SectorRange, ...]:
    """Return what `find_sectors` gives for a regular file.

    Args:
        extents: The file's extents.
        size_bytes: The file's size: its Information Length.
    """
    file_entry = UdfFileEntry(
        file_type=FileType.FILE,
        size_bytes=size_bytes,
        extents=extents,
    )
    return file_entry.find_sectors(description="the file 'A'")


def test_find_sectors_leaves_out_data_not_recorded() -> None:
    # A block of data, a block not recorded, then 1,000 bytes of data.
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(block=DATA_BLOCK, size_bytes=BLOCK_SIZE_BYTES),
            UdfExtentUnrecorded(size_bytes=BLOCK_SIZE_BYTES),
            make_recorded_extent(block=OTHER_DATA_BLOCK, size_bytes=1000),
        ),
        size_bytes=2 * BLOCK_SIZE_BYTES + 1000,
    )
    assert sector_ranges == (
        SectorRange(first_lba=DATA_LBA, sector_count=1),
        SectorRange(first_lba=OTHER_DATA_LBA, sector_count=1),
    )


def test_find_sectors_merges_extents_back_to_back() -> None:
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(block=DATA_BLOCK, size_bytes=BLOCK_SIZE_BYTES),
            make_recorded_extent(
                block=DATA_BLOCK + 1,
                size_bytes=2 * BLOCK_SIZE_BYTES,
            ),
        ),
        size_bytes=3 * BLOCK_SIZE_BYTES,
    )
    assert sector_ranges == (SectorRange(first_lba=DATA_LBA, sector_count=3),)


def test_find_sectors_merges_extents_around_data_not_recorded() -> None:
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(block=DATA_BLOCK, size_bytes=BLOCK_SIZE_BYTES),
            UdfExtentUnrecorded(size_bytes=BLOCK_SIZE_BYTES),
            make_recorded_extent(
                block=DATA_BLOCK + 1,
                size_bytes=BLOCK_SIZE_BYTES,
            ),
        ),
        size_bytes=3 * BLOCK_SIZE_BYTES,
    )
    assert sector_ranges == (SectorRange(first_lba=DATA_LBA, sector_count=2),)


def test_find_sectors_keeps_extents_in_the_files_order() -> None:
    # The second extent ends where the first starts, so they aren't merged.
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(
                block=DATA_BLOCK + 1,
                size_bytes=BLOCK_SIZE_BYTES,
            ),
            make_recorded_extent(block=DATA_BLOCK, size_bytes=BLOCK_SIZE_BYTES),
        ),
        size_bytes=2 * BLOCK_SIZE_BYTES,
    )
    assert sector_ranges == (
        SectorRange(first_lba=DATA_LBA + 1, sector_count=1),
        SectorRange(first_lba=DATA_LBA, sector_count=1),
    )


def test_find_sectors_stops_at_the_files_end() -> None:
    # The file ends 1 byte into the first extent's second block, so the second
    # extent holds none of it.
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(
                block=DATA_BLOCK,
                size_bytes=3 * BLOCK_SIZE_BYTES,
            ),
            make_recorded_extent(
                block=OTHER_DATA_BLOCK,
                size_bytes=BLOCK_SIZE_BYTES,
            ),
        ),
        size_bytes=BLOCK_SIZE_BYTES + 1,
    )
    assert sector_ranges == (SectorRange(first_lba=DATA_LBA, sector_count=2),)


def test_find_sectors_finds_none_for_embedded_data() -> None:
    sector_ranges = find_sectors(
        extents=(UdfExtentEmbedded(data=b"hello"),),
        size_bytes=5,
    )
    assert sector_ranges == ()


@pytest.mark.parametrize(
    "extent",
    [
        make_recorded_extent(block=DATA_BLOCK, size_bytes=100),
        UdfExtentUnrecorded(size_bytes=100),
    ],
    ids=["recorded", "not recorded"],
)
def test_find_sectors_refuses_an_extent_ending_partway_through_a_block(
    extent: UdfExtent,
) -> None:
    with pytest.raises(
        DiscFormatError,
        match=(
            r"^extent 1 of the file 'A' is 100 bytes \(a whole number of "
            r"2048-byte blocks required, as the file goes on after it\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = find_sectors(
            extents=(
                extent,
                make_recorded_extent(
                    block=OTHER_DATA_BLOCK,
                    size_bytes=BLOCK_SIZE_BYTES,
                ),
            ),
            size_bytes=100 + BLOCK_SIZE_BYTES,
        )


def test_find_sectors_takes_a_last_extent_partway_through_a_block() -> None:
    # The file ends where its first extent does, 100 bytes into a block, so the
    # extent after it holds none of the file.
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(block=DATA_BLOCK, size_bytes=100),
            make_recorded_extent(
                block=OTHER_DATA_BLOCK,
                size_bytes=BLOCK_SIZE_BYTES,
            ),
        ),
        size_bytes=100,
    )
    assert sector_ranges == (SectorRange(first_lba=DATA_LBA, sector_count=1),)


def test_find_sectors_refuses_a_block_outside_its_partition() -> None:
    with pytest.raises(
        DiscFormatError,
        match=r"^block 512 is outside partition 0$",
    ):
        # It raises, so there is no result to use.
        _ = find_sectors(
            extents=(
                make_recorded_extent(
                    block=PARTITION_SECTOR_COUNT - 1,
                    size_bytes=2 * BLOCK_SIZE_BYTES,
                ),
            ),
            size_bytes=2 * BLOCK_SIZE_BYTES,
        )


def test_find_sectors_refuses_data_in_a_metadata_partition() -> None:
    with pytest.raises(
        DiscUnsupportedError,
        match=(
            r"^the file 'A' has data in block 1 of the metadata partition "
            r"\(Disc Badger finds a file's sectors only in a physical "
            r"partition\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = find_sectors(
            extents=(
                make_recorded_extent(
                    block=1,
                    size_bytes=BLOCK_SIZE_BYTES,
                    partition=METADATA_PARTITION,
                ),
            ),
            size_bytes=BLOCK_SIZE_BYTES,
        )


def test_find_sectors_ignores_metadata_partition_data_past_the_end() -> None:
    sector_ranges = find_sectors(
        extents=(
            make_recorded_extent(block=DATA_BLOCK, size_bytes=BLOCK_SIZE_BYTES),
            make_recorded_extent(
                block=1,
                size_bytes=BLOCK_SIZE_BYTES,
                partition=METADATA_PARTITION,
            ),
        ),
        size_bytes=BLOCK_SIZE_BYTES,
    )
    assert sector_ranges == (SectorRange(first_lba=DATA_LBA, sector_count=1),)

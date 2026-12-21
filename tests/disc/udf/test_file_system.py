# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import traceback
from collections.abc import Callable

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.udf.allocation_descriptor import (
    UdfExtentEmbedded,
    UdfExtentRecorded,
    UdfExtentUnrecorded,
)
from disc_badger.disc.udf.directory import UdfDirectory, UdfDirectoryEntry
from disc_badger.disc.udf.file_entry import UdfFileEntry
from disc_badger.disc.udf.file_system import UdfFileSystem
from disc_badger.disc.udf.partition import (
    UdfBlockAddress,
    UdfPartition,
    UdfPartitionMetadata,
)
from tests.fakes import (
    DELETED_CHARACTERISTIC,
    DIRECTORY_CHARACTERISTIC,
    DIRECTORY_FILE_TYPE,
    EXPECTED_VOLUME,
    FILE_SET_BLOCK,
    MAIN_LOGICAL_LBA,
    METADATA_CHARACTERISTIC,
    METADATA_FILE_BLOCK,
    METADATA_FILE_EXTENTS,
    METADATA_FILE_TYPE,
    METADATA_MIRROR_FILE_TYPE,
    MIRROR_FILE_BLOCK,
    MIRROR_FILE_EXTENTS,
    PARENT_CHARACTERISTIC,
    PARTITION,
    PARTITION_FIRST_LBA,
    PARTITION_SECTOR_COUNT,
    RESERVE_LOGICAL_LBA,
    ROOT_BLOCK,
    SectorSourceFake,
    allocation_extent_descriptor,
    compressed_unicode,
    extended_file_entry,
    file_entry,
    file_identifier_descriptor,
    file_set_descriptor,
    long_ad,
    metadata_block_lbas,
    metadata_udf_sectors,
    short_ad,
    source_for,
    terminating_descriptor,
    udf_sectors,
    with_bad_checksum,
    with_bad_crc,
    with_bytes,
    with_other_location,
    zeroed,
)

################################################################################
# File entries
################################################################################

# A File Entry the tests read, at this block of the physical partition, and
# blocks of that partition its data is in.
ENTRY_BLOCK = 10
ENTRY_ADDRESS = UdfBlockAddress(partition=PARTITION, block=ENTRY_BLOCK)
DATA_BLOCK = 20
OTHER_DATA_BLOCK = 30
AED_BLOCK = 50
PLAIN_FILE_TYPE = 5  # ECMA-167 part 4 section 14.6.6, restated on purpose.


def read_file_system(
    sectors: dict[int, bytes],
    unread: tuple[int, ...] = (),
) -> UdfFileSystem:
    """Return the file system in `sectors`, as `source_for` holds them.

    Args:
        sectors: Each sector's data, by its address.
        unread: The addresses of the sectors that weren't read.
    """
    return UdfFileSystem(source_for(sectors, unread=unread))


def with_entry(
    entry: bytes,
    blocks: dict[int, bytes] | None = None,
) -> dict[int, bytes]:
    """Return a valid volume, with `entry` at ENTRY_BLOCK and `blocks` too.

    Args:
        entry: The block to put at ENTRY_BLOCK of the physical partition.
        blocks: Other blocks' data, by block of the physical partition, or None
            for none.
    """
    sectors = udf_sectors()
    sectors[PARTITION_FIRST_LBA + ENTRY_BLOCK] = entry
    for block, data in (blocks or {}).items():
        sectors[PARTITION_FIRST_LBA + block] = data
    return sectors


def recorded(
    block: int,
    size_bytes: int,
    partition: UdfPartition = PARTITION,
) -> UdfExtentRecorded:
    """Return an extent recorded at `block` of `partition`.

    Args:
        block: The extent's first block.
        size_bytes: How many bytes it holds.
        partition: The partition holding it.
    """
    return UdfExtentRecorded(
        address=UdfBlockAddress(partition=partition, block=block),
        size_bytes=size_bytes,
    )


def test_file_system_finds_the_root_directory() -> None:
    file_system = read_file_system(udf_sectors())
    assert file_system.volume == EXPECTED_VOLUME
    assert file_system.root_address == UdfBlockAddress(
        partition=PARTITION,
        block=ROOT_BLOCK,
    )
    root = file_system.read_file_entry(file_system.root_address)
    assert root.file_type == DIRECTORY_FILE_TYPE


def file_set_sectors(
    first_block: int,
    block_count: int,
    blocks: dict[int, bytes],
) -> dict[int, bytes]:
    """Return a valid volume whose File Set Descriptor's extent is these blocks.

    Args:
        first_block: The extent's first block in the physical partition.
        block_count: How many blocks the extent has.
        blocks: The blocks' data, by block of the physical partition.
    """
    sectors = udf_sectors()
    del sectors[PARTITION_FIRST_LBA + FILE_SET_BLOCK]
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = with_bytes(
            sectors[lba],
            offset=248,  # Logical Volume Contents Use
            data=long_ad(first_block, size_bytes=block_count * 2048),
        )
    for block, data in blocks.items():
        sectors[PARTITION_FIRST_LBA + block] = data
    return sectors


def test_file_system_skips_blocks_before_the_file_set_descriptor() -> None:
    # Block 5 has no descriptor, and block 6 a descriptor of another kind.
    sectors = file_set_sectors(
        first_block=5,
        block_count=3,
        blocks={6: file_entry(6), 7: file_set_descriptor(7)},
    )
    file_system = read_file_system(sectors)
    assert file_system.root_address.block == ROOT_BLOCK


def test_file_system_stops_at_a_terminating_descriptor() -> None:
    sectors = file_set_sectors(
        first_block=5,
        block_count=2,
        blocks={5: terminating_descriptor(5), 6: file_set_descriptor(6)},
    )
    with pytest.raises(DiscFormatError, match=r"^no FILE_SET_DESCRIPTOR$"):
        # It raises, so there is no result to use.
        _ = read_file_system(sectors)


def test_file_system_bounds_its_search_for_the_file_set() -> None:
    # An extent of 100 blocks with no File Set Descriptor: only the first 16 are
    # read. 16 is restated on purpose, so a wrong limit is caught.
    sectors = file_set_sectors(first_block=5, block_count=100, blocks={})
    source = source_for(sectors)
    with pytest.raises(DiscFormatError, match=r"^no FILE_SET_DESCRIPTOR$"):
        # It raises, so there is no result to use.
        _ = UdfFileSystem(source)
    first_lba = PARTITION_FIRST_LBA + 5
    file_set_reads = [read for read in source.reads if read[0] >= first_lba]
    assert file_set_reads == [
        (lba, 1) for lba in range(first_lba, first_lba + 16)
    ]


def test_file_system_needs_a_root_directory() -> None:
    sectors = udf_sectors()
    sectors[PARTITION_FIRST_LBA + FILE_SET_BLOCK] = file_set_descriptor(
        FILE_SET_BLOCK,
        root_location=long_ad(ROOT_BLOCK, size_bytes=0),
    )
    with pytest.raises(DiscFormatError, match=r"^no root directory$"):
        # It raises, so there is no result to use.
        _ = read_file_system(sectors)


def test_file_system_uses_a_file_set_descriptor_with_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = udf_sectors()
    lba = PARTITION_FIRST_LBA + FILE_SET_BLOCK
    sectors[lba] = with_bad_crc(sectors[lba])
    with caplog.at_level(logging.WARNING):
        assert read_file_system(sectors).root_address.block == ROOT_BLOCK
    assert caplog.messages == [
        (
            "UDF FILE_SET_DESCRIPTOR in block 0 of partition 0 has a bad CRC; "
            "used anyway"
        ),
    ]


def test_file_system_raises_unread_for_an_unread_file_set() -> None:
    lba = PARTITION_FIRST_LBA + FILE_SET_BLOCK
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_file_system(udf_sectors(), unread=(lba,))
    assert error_info.value.lba == lba


def test_read_file_entry_reads_short_ads() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=4096)
        + short_ad(OTHER_DATA_BLOCK, size_bytes=100),
        size_bytes=4196,
        file_type=PLAIN_FILE_TYPE,
    )
    file_system = read_file_system(with_entry(entry))
    assert file_system.read_file_entry(ENTRY_ADDRESS) == UdfFileEntry(
        file_type=PLAIN_FILE_TYPE,
        size_bytes=4196,
        extents=(
            recorded(DATA_BLOCK, size_bytes=4096),
            recorded(OTHER_DATA_BLOCK, size_bytes=100),
        ),
    )


def test_read_file_entry_reads_an_extended_file_entrys_long_ads() -> None:
    # The second extent is allocated but not recorded.
    entry = extended_file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=long_ad(DATA_BLOCK, size_bytes=2048)
        + long_ad(0, size_bytes=1000, extent_type=1),
        size_bytes=3048,
        allocation_type=1,
    )
    file_system = read_file_system(with_entry(entry))
    assert file_system.read_file_entry(ENTRY_ADDRESS).extents == (
        recorded(DATA_BLOCK, size_bytes=2048),
        UdfExtentUnrecorded(size_bytes=1000),
    )


def test_read_file_entry_reads_embedded_data() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=b"hello",
        size_bytes=5,
        allocation_type=3,
    )
    file_system = read_file_system(with_entry(entry))
    assert file_system.read_file_entry(ENTRY_ADDRESS).extents == (
        UdfExtentEmbedded(data=b"hello"),
    )


def test_read_file_entry_ends_the_list_at_a_length_of_0() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=2048)
        + short_ad(0, size_bytes=0)
        + short_ad(OTHER_DATA_BLOCK, size_bytes=2048),
        size_bytes=2048,
    )
    file_system = read_file_system(with_entry(entry))
    assert file_system.read_file_entry(ENTRY_ADDRESS).extents == (
        recorded(DATA_BLOCK, size_bytes=2048),
    )


@pytest.mark.parametrize(
    ("make_entry", "lengths_offset"),
    [(file_entry, 168), (extended_file_entry, 208)],
    ids=["File Entry", "Extended File Entry"],
)
def test_read_file_entry_skips_the_extended_attributes(
    make_entry: Callable[..., bytes],
    lengths_offset: int,
) -> None:
    # 8 bytes of extended attributes come before the allocation descriptors.
    # `lengths_offset` is where the entry's Length of Extended Attributes is,
    # then its Length of Allocation Descriptors.
    entry = make_entry(
        ENTRY_BLOCK,
        allocation_descriptors=bytes(8) + short_ad(DATA_BLOCK, size_bytes=2048),
        size_bytes=2048,
    )
    entry = with_bytes(
        entry,
        offset=lengths_offset,
        data=(8).to_bytes(length=4, byteorder="little") * 2,
    )
    file_system = read_file_system(with_entry(entry))
    assert file_system.read_file_entry(ENTRY_ADDRESS).extents == (
        recorded(DATA_BLOCK, size_bytes=2048),
    )


def test_read_file_entry_follows_allocation_extent_descriptors() -> None:
    # The list continues in one descriptor, which continues in another.
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=2048)
        + short_ad(AED_BLOCK, size_bytes=2048, extent_type=3),
        size_bytes=3 * 2048,
    )
    blocks = {
        AED_BLOCK: allocation_extent_descriptor(
            AED_BLOCK,
            allocation_descriptors=short_ad(DATA_BLOCK + 1, size_bytes=2048)
            + short_ad(AED_BLOCK + 1, size_bytes=2048, extent_type=3),
        ),
        AED_BLOCK + 1: allocation_extent_descriptor(
            AED_BLOCK + 1,
            allocation_descriptors=short_ad(DATA_BLOCK + 2, size_bytes=2048),
        ),
    }
    file_system = read_file_system(with_entry(entry, blocks=blocks))
    assert file_system.read_file_entry(ENTRY_ADDRESS).extents == (
        recorded(DATA_BLOCK, size_bytes=2048),
        recorded(DATA_BLOCK + 1, size_bytes=2048),
        recorded(DATA_BLOCK + 2, size_bytes=2048),
    )


def test_read_file_entry_uses_one_with_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = with_bad_crc(file_entry(ENTRY_BLOCK))
    file_system = read_file_system(with_entry(entry))
    with caplog.at_level(logging.WARNING):
        assert file_system.read_file_entry(ENTRY_ADDRESS).size_bytes == 0
    assert caplog.messages == [
        "UDF FILE_ENTRY in block 10 of partition 0 has a bad CRC; used anyway",
    ]


def test_read_file_entry_uses_an_allocation_extent_descriptor_with_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(
            AED_BLOCK,
            size_bytes=2048,
            extent_type=3,
        ),
        size_bytes=2048,
    )
    aed = allocation_extent_descriptor(
        AED_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=2048),
    )
    sectors = with_entry(entry, blocks={AED_BLOCK: with_bad_crc(aed)})
    file_system = read_file_system(sectors)
    with caplog.at_level(logging.WARNING):
        assert file_system.read_file_entry(ENTRY_ADDRESS).extents == (
            recorded(DATA_BLOCK, size_bytes=2048),
        )
    assert caplog.messages == [
        (
            "UDF ALLOCATION_EXTENT_DESCRIPTOR in block 50 of partition 0 has a "
            "bad CRC; used anyway"
        ),
    ]


def continued_entry(aed: bytes) -> dict[int, bytes]:
    """Return a volume whose entry's list continues in `aed`, at AED_BLOCK.

    Args:
        aed: The Allocation Extent Descriptor's block.
    """
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(
            AED_BLOCK,
            size_bytes=2048,
            extent_type=3,
        ),
    )
    return with_entry(entry, blocks={AED_BLOCK: aed})


@pytest.mark.parametrize(
    ("sectors", "message"),
    [
        (
            with_entry(file_set_descriptor(ENTRY_BLOCK)),
            "no FILE_ENTRY or EXTENDED_FILE_ENTRY in block 10 of partition 0",
        ),
        (
            with_entry(file_entry(ENTRY_BLOCK + 1)),
            "no FILE_ENTRY or EXTENDED_FILE_ENTRY in block 10 of partition 0",
        ),
        (
            with_entry(
                with_bytes(
                    file_entry(ENTRY_BLOCK),
                    offset=20,  # Strategy Type
                    data=(4096).to_bytes(length=2, byteorder="little"),
                ),
            ),
            "unsupported ICB strategy type 4096 in block 10 of partition 0",
        ),
        (
            with_entry(
                file_entry(ENTRY_BLOCK, size_bytes=1024 * 2048 + 1),
            ),
            (
                "the FILE_ENTRY in block 10 of partition 0 gives a size of "
                "2097153 bytes, more than the disc holds"
            ),
        ),
        (
            with_entry(
                with_bytes(
                    file_entry(ENTRY_BLOCK),
                    offset=172,  # Length of Allocation Descriptors
                    data=(2048).to_bytes(length=4, byteorder="little"),
                ),
            ),
            (
                "allocation descriptors in block 10 of partition 0 run past "
                "the end of the block"
            ),
        ),
        (
            with_entry(file_entry(ENTRY_BLOCK, allocation_type=2)),
            (
                "unsupported allocation descriptor type 2 in block 10 of "
                "partition 0"
            ),
        ),
        (
            with_entry(
                file_entry(
                    ENTRY_BLOCK,
                    allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=2048)
                    + bytes(3),
                ),
            ),
            (
                "allocation descriptors in block 10 of partition 0 end partway "
                "through one"
            ),
        ),
        (
            with_entry(
                file_entry(
                    ENTRY_BLOCK,
                    allocation_descriptors=short_ad(
                        DATA_BLOCK,
                        size_bytes=2048,
                    ),
                    size_bytes=5000,
                ),
            ),
            (
                "the FILE_ENTRY in block 10 of partition 0 gives a size of "
                "5000 bytes, but its extents hold 2048"
            ),
        ),
        (
            with_entry(
                file_entry(
                    ENTRY_BLOCK,
                    allocation_descriptors=long_ad(
                        DATA_BLOCK,
                        size_bytes=2048,
                        partition_reference=5,
                    ),
                    allocation_type=1,
                ),
            ),
            "partition reference 5 has no partition map",
        ),
        (
            continued_entry(file_entry(AED_BLOCK)),
            "no ALLOCATION_EXTENT_DESCRIPTOR in block 50 of partition 0",
        ),
        (
            with_entry(
                file_entry(
                    ENTRY_BLOCK,
                    allocation_descriptors=short_ad(
                        AED_BLOCK,
                        size_bytes=30,
                        extent_type=3,
                    ),
                ),
                {
                    AED_BLOCK: allocation_extent_descriptor(
                        AED_BLOCK,
                        allocation_descriptors=short_ad(
                            DATA_BLOCK,
                            size_bytes=2048,
                        ),
                    ),
                },
            ),
            (
                "allocation descriptors in block 50 of partition 0 run past "
                "their extent"
            ),
        ),
        (
            continued_entry(
                allocation_extent_descriptor(
                    AED_BLOCK,
                    allocation_descriptors=short_ad(
                        AED_BLOCK,
                        size_bytes=2048,
                        extent_type=3,
                    ),
                ),
            ),
            "allocation descriptors lead back to block 50 of partition 0",
        ),
        (
            with_entry(
                file_entry(
                    ENTRY_BLOCK,
                    allocation_descriptors=short_ad(
                        AED_BLOCK,
                        size_bytes=2048,
                        extent_type=3,
                    ),
                ),
                {
                    AED_BLOCK: allocation_extent_descriptor(
                        AED_BLOCK,
                        allocation_descriptors=short_ad(
                            AED_BLOCK + 1,
                            size_bytes=2048,
                            extent_type=3,
                        ),
                    ),
                    AED_BLOCK + 1: allocation_extent_descriptor(
                        AED_BLOCK + 1,
                        allocation_descriptors=short_ad(
                            AED_BLOCK,
                            size_bytes=2048,
                            extent_type=3,
                        ),
                    ),
                },
            ),
            "allocation descriptors lead back to block 50 of partition 0",
        ),
    ],
    ids=[
        "another descriptor",
        "elsewhere",
        "strategy",
        "larger than the disc",
        "descriptors past the block",
        "ext_ads",
        "part of a descriptor",
        "extents too short",
        "no such partition",
        "no allocation extent descriptor",
        "descriptors past their extent",
        "loop",
        "loop through two",
    ],
)
def test_read_file_entry_refuses_an_invalid_one(
    sectors: dict[int, bytes],
    message: str,
) -> None:
    file_system = read_file_system(sectors)
    with pytest.raises(DiscFormatError) as error_info:
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(ENTRY_ADDRESS)
    assert str(error_info.value) == message


def test_read_file_entry_refuses_a_block_outside_its_partition() -> None:
    file_system = read_file_system(udf_sectors())
    address = UdfBlockAddress(partition=PARTITION, block=PARTITION_SECTOR_COUNT)
    with pytest.raises(
        DiscFormatError,
        match=r"^block 512 is outside partition 0$",
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(address)


def test_read_file_entry_bounds_the_allocation_extent_descriptors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # With a limit of 1, a list continuing in two descriptors is refused.
    monkeypatch.setattr(
        "disc_badger.disc.udf.file_system._FILE_MAX_ALLOCATION_EXTENT_DESCRIPTORS",
        1,
    )
    sectors = continued_entry(
        allocation_extent_descriptor(
            AED_BLOCK,
            allocation_descriptors=short_ad(
                AED_BLOCK + 1,
                size_bytes=2048,
                extent_type=3,
            ),
        ),
    )
    file_system = read_file_system(sectors)
    with pytest.raises(
        DiscFormatError,
        match=(
            r"^the allocation descriptors in block 10 of partition 0 continue "
            r"in more than 1 ALLOCATION_EXTENT_DESCRIPTOR blocks$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(ENTRY_ADDRESS)


################################################################################
# File data
################################################################################

# A file of three extents: a block of "A", 100 bytes not recorded, then 1,000
# bytes of the next extent's block of "B".
SPREAD_SIZE_BYTES = 2048 + 100 + 1000


def spread_file() -> tuple[UdfFileSystem, UdfFileEntry, SectorSourceFake]:
    """Return a file system, the spread file's entry, and their source."""
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=2048)
        + short_ad(0, size_bytes=100, extent_type=2)
        + short_ad(OTHER_DATA_BLOCK, size_bytes=2048),
        size_bytes=SPREAD_SIZE_BYTES,
    )
    sectors = with_entry(
        entry,
        {DATA_BLOCK: b"A" * 2048, OTHER_DATA_BLOCK: b"B" * 2048},
    )
    source = source_for(sectors)
    file_system = UdfFileSystem(source)
    return file_system, file_system.read_file_entry(ENTRY_ADDRESS), source


def test_read_file_range_reads_every_kind_of_extent() -> None:
    file_system, entry, _ = spread_file()
    assert file_system.read_file_range(
        entry,
        offset=0,
        size_bytes=SPREAD_SIZE_BYTES,
    ) == (b"A" * 2048 + bytes(100) + b"B" * 1000)


def test_read_file_range_reads_only_the_blocks_it_needs() -> None:
    file_system, entry, source = spread_file()
    source.reads.clear()
    data = file_system.read_file_range(entry, offset=2000, size_bytes=200)
    assert data == b"A" * 48 + bytes(100) + b"B" * 52
    assert source.reads == [
        (PARTITION_FIRST_LBA + DATA_BLOCK, 1),
        (PARTITION_FIRST_LBA + OTHER_DATA_BLOCK, 1),
    ]


def test_read_file_range_skips_the_extents_before_the_range() -> None:
    file_system, entry, source = spread_file()
    source.reads.clear()
    data = file_system.read_file_range(entry, offset=2158, size_bytes=20)
    assert data == b"B" * 20
    assert source.reads == [(PARTITION_FIRST_LBA + OTHER_DATA_BLOCK, 1)]


def test_read_file_range_stops_at_the_end_of_the_range() -> None:
    file_system, entry, source = spread_file()
    source.reads.clear()
    data = file_system.read_file_range(entry, offset=0, size_bytes=2048)
    assert data == b"A" * 2048
    assert source.reads == [(PARTITION_FIRST_LBA + DATA_BLOCK, 1)]


def test_read_file_range_reads_consecutive_blocks_at_once() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=3 * 2048),
        size_bytes=3 * 2048,
    )
    blocks = {DATA_BLOCK + index: bytes([index]) * 2048 for index in range(3)}
    source = source_for(with_entry(entry, blocks=blocks))
    file_system = UdfFileSystem(source)
    file = file_system.read_file_entry(ENTRY_ADDRESS)
    source.reads.clear()
    data = file_system.read_file_range(file, offset=2058, size_bytes=2048)
    assert data == bytes([1]) * 2038 + bytes([2]) * 10
    assert source.reads == [(PARTITION_FIRST_LBA + DATA_BLOCK + 1, 2)]


def test_read_file_range_reads_embedded_data() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=b"hello",
        size_bytes=4,
        allocation_type=3,
    )
    file_system = read_file_system(with_entry(entry))
    file = file_system.read_file_entry(ENTRY_ADDRESS)
    assert file_system.read_file_range(file, offset=1, size_bytes=3) == b"ell"


def test_read_file_range_reads_nothing_for_no_bytes() -> None:
    file_system, entry, source = spread_file()
    source.reads.clear()
    assert file_system.read_file_range(entry, offset=0, size_bytes=0) == b""
    assert not source.reads


@pytest.mark.parametrize(
    ("offset", "size_bytes"),
    [(-1, 10), (0, -1), (SPREAD_SIZE_BYTES - 10, 11)],
    ids=["before", "negative size", "past the end"],
)
def test_read_file_range_refuses_a_range_outside_the_file(
    offset: int,
    size_bytes: int,
) -> None:
    file_system, entry, _ = spread_file()
    with pytest.raises(
        ValueError,
        match=rf"in a file of {SPREAD_SIZE_BYTES} bytes$",
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_range(
            entry,
            offset=offset,
            size_bytes=size_bytes,
        )


def test_read_file_range_raises_unread_for_an_unread_sector() -> None:
    file_system, entry, source = spread_file()
    source.unread.add(PARTITION_FIRST_LBA + OTHER_DATA_BLOCK)
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_system.read_file_range(
            entry,
            offset=0,
            size_bytes=SPREAD_SIZE_BYTES,
        )
    assert error_info.value.lba == PARTITION_FIRST_LBA + OTHER_DATA_BLOCK


def test_read_file_range_refuses_a_block_outside_its_partition() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(
            PARTITION_SECTOR_COUNT - 1,
            size_bytes=2 * 2048,
        ),
        size_bytes=2 * 2048,
    )
    file_system = read_file_system(with_entry(entry))
    file = file_system.read_file_entry(ENTRY_ADDRESS)
    with pytest.raises(
        DiscFormatError,
        match=r"^block 512 is outside partition 0$",
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_range(file, offset=0, size_bytes=4096)


################################################################################
# Metadata partitions
################################################################################

METADATA_PARTITION = UdfPartitionMetadata(
    partition=PARTITION,
    metadata_file_block=METADATA_FILE_BLOCK,
    mirror_file_block=MIRROR_FILE_BLOCK,
    mirror_has_own_copy=True,
)
METADATA_FILE_LBA = PARTITION_FIRST_LBA + METADATA_FILE_BLOCK
MIRROR_FILE_LBA = PARTITION_FIRST_LBA + MIRROR_FILE_BLOCK
METADATA_LBAS = metadata_block_lbas(METADATA_FILE_EXTENTS)
MIRROR_LBAS = metadata_block_lbas(MIRROR_FILE_EXTENTS)
ROOT_ADDRESS = UdfBlockAddress(partition=METADATA_PARTITION, block=ROOT_BLOCK)


def test_file_system_reads_the_file_set_in_the_metadata_partition() -> None:
    source = source_for(metadata_udf_sectors())
    file_system = UdfFileSystem(source)
    assert file_system.volume.file_set_extent == recorded(
        FILE_SET_BLOCK,
        size_bytes=2048,
        partition=METADATA_PARTITION,
    )
    assert file_system.root_address == ROOT_ADDRESS
    root = file_system.read_file_entry(file_system.root_address)
    assert root.file_type == DIRECTORY_FILE_TYPE

    # The metadata file's blocks were read where its extents put them, and its
    # File Entry only once. The mirror wasn't needed, so wasn't read.
    assert (METADATA_LBAS[FILE_SET_BLOCK], 1) in source.reads
    assert (METADATA_LBAS[ROOT_BLOCK], 1) in source.reads
    assert source.reads.count((METADATA_FILE_LBA, 1)) == 1
    assert (MIRROR_FILE_LBA, 1) not in source.reads


def test_metadata_uses_the_mirror_if_the_metadata_file_is_unread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    source = source_for(metadata_udf_sectors(), unread=(METADATA_FILE_LBA,))
    with caplog.at_level(logging.WARNING):
        file_system = UdfFileSystem(source)
        root = file_system.read_file_entry(file_system.root_address)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert (MIRROR_LBAS[FILE_SET_BLOCK], 1) in source.reads
    assert (MIRROR_LBAS[ROOT_BLOCK], 1) in source.reads

    # The metadata file's File Entry was tried once, and why it can't be used
    # logged once, though two blocks needed it.
    assert source.reads.count((METADATA_FILE_LBA, 1)) == 1
    assert caplog.messages == [
        (
            f"UDF METADATA_FILE can't be used (sector {METADATA_FILE_LBA} "
            "wasn't read)"
        ),
    ]


def test_metadata_uses_the_mirror_if_the_metadata_file_is_invalid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_udf_sectors()
    sectors[METADATA_FILE_LBA] = file_entry(
        METADATA_FILE_BLOCK,
        file_type=PLAIN_FILE_TYPE,
    )
    source = source_for(sectors)
    with caplog.at_level(logging.WARNING):
        file_system = UdfFileSystem(source)
        root = file_system.read_file_entry(file_system.root_address)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert (MIRROR_LBAS[FILE_SET_BLOCK], 1) in source.reads

    # Why the metadata file can't be used is logged once, though two blocks
    # needed it.
    assert caplog.messages == [
        (
            "UDF METADATA_FILE can't be used (the METADATA_FILE in block 8 of "
            "partition 0 has file type 5, not 250)"
        ),
    ]


def test_metadata_reads_a_blocks_mirror_copy_if_its_own_is_unread() -> None:
    unread = METADATA_LBAS[ROOT_BLOCK]
    file_system = read_file_system(metadata_udf_sectors(), unread=(unread,))
    root = file_system.read_file_entry(ROOT_ADDRESS)
    assert root.file_type == DIRECTORY_FILE_TYPE


def test_metadata_finds_a_block_in_a_later_extent() -> None:
    # Metadata block 3 is the second block of the metadata file's second extent.
    sectors = metadata_udf_sectors()
    sectors[METADATA_LBAS[3]] = file_entry(3)
    source = source_for(sectors)
    file_system = UdfFileSystem(source)
    address = UdfBlockAddress(partition=METADATA_PARTITION, block=3)
    assert file_system.read_file_entry(address).file_type == DIRECTORY_FILE_TYPE
    assert (PARTITION_FIRST_LBA + 41, 1) in source.reads


def test_metadata_reads_the_mirror_for_a_block_not_recorded() -> None:
    # The metadata file's first two blocks are allocated but not recorded, so
    # the File Set Descriptor, in block 0, is read from the mirror.
    sectors = metadata_udf_sectors()
    sectors[METADATA_FILE_LBA] = file_entry(
        METADATA_FILE_BLOCK,
        allocation_descriptors=(
            short_ad(16, size_bytes=2 * 2048, extent_type=1)
            + short_ad(40, size_bytes=2 * 2048)
        ),
        size_bytes=4 * 2048,
        file_type=METADATA_FILE_TYPE,
    )
    source = source_for(sectors)
    assert UdfFileSystem(source).root_address == ROOT_ADDRESS
    assert (MIRROR_LBAS[FILE_SET_BLOCK], 1) in source.reads
    assert (METADATA_LBAS[FILE_SET_BLOCK], 1) not in source.reads


def test_metadata_reads_the_mirror_only_when_needed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The mirror's File Entry isn't valid, which only matters once a block's own
    # sector can't be read.
    sectors = metadata_udf_sectors()
    sectors[MIRROR_FILE_LBA] = file_entry(
        MIRROR_FILE_BLOCK,
        file_type=PLAIN_FILE_TYPE,
    )
    source = source_for(sectors, unread=(METADATA_LBAS[ROOT_BLOCK],))
    with caplog.at_level(logging.WARNING):
        file_system = UdfFileSystem(source)
    assert not caplog.messages
    assert (MIRROR_FILE_LBA, 1) not in source.reads

    # Reading the root needs the mirror, which can't be used: the sector that
    # wasn't read is reported, and why the mirror can't be used is logged.
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(UnreadError) as error_info,
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(file_system.root_address)
    assert error_info.value.lba == METADATA_LBAS[ROOT_BLOCK]
    assert caplog.messages == [
        (
            "UDF METADATA_MIRROR_FILE can't be used (the METADATA_MIRROR_FILE "
            "in block 200 of partition 0 has file type 5, not 251)"
        ),
    ]


def test_metadata_raises_unread_if_neither_copy_of_a_block_was_read() -> None:
    unread = (METADATA_LBAS[ROOT_BLOCK], MIRROR_LBAS[ROOT_BLOCK])
    file_system = read_file_system(metadata_udf_sectors(), unread=unread)
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(ROOT_ADDRESS)
    assert error_info.value.lba == METADATA_LBAS[ROOT_BLOCK]


def test_metadata_reads_a_shared_sector_once() -> None:
    # Without its own copy, the mirror gives the metadata file's sector: it
    # isn't read twice.
    unread = METADATA_LBAS[ROOT_BLOCK]
    source = source_for(
        metadata_udf_sectors(duplicate_metadata=False),
        unread=(unread,),
    )
    file_system = UdfFileSystem(source)
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(file_system.root_address)
    assert source.reads.count((unread, 1)) == 1


def test_metadata_raises_a_kept_error_afresh_each_time() -> None:
    # The metadata file can't be used, and the mirror's sector for the root
    # wasn't read, so each read raises the error kept for the metadata file. Its
    # traceback doesn't grow with each raise.
    unread = (METADATA_FILE_LBA, MIRROR_LBAS[ROOT_BLOCK])
    file_system = read_file_system(metadata_udf_sectors(), unread=unread)
    frame_counts: list[int] = []
    for _ in range(2):
        with pytest.raises(UnreadError) as error_info:
            # It raises, so there is no result to use.
            _ = file_system.read_file_entry(ROOT_ADDRESS)
        assert error_info.value.lba == METADATA_FILE_LBA
        frames = traceback.extract_tb(error_info.value.__traceback__)
        frame_counts.append(len(frames))
    assert frame_counts[0] == frame_counts[1]


# Metadata blocks the metadata file holds, but nothing else uses.
ENTRY_METADATA_BLOCK = 2
AED_METADATA_BLOCK = 3


def metadata_aed() -> bytes:
    """Return an Allocation Extent Descriptor at AED_METADATA_BLOCK.

    Its one short_ad gives the metadata partition's block 0.
    """
    return allocation_extent_descriptor(
        AED_METADATA_BLOCK,
        allocation_descriptors=short_ad(0, size_bytes=2048),
    )


@pytest.mark.parametrize(
    "block",
    [FILE_SET_BLOCK, ROOT_BLOCK],
    ids=["file set", "file entry"],
)
def test_metadata_reads_the_mirror_for_a_descriptor_with_a_bad_crc(
    block: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_udf_sectors()
    lba = METADATA_LBAS[block]
    sectors[lba] = with_bad_crc(sectors[lba])
    source = source_for(sectors)
    with caplog.at_level(logging.WARNING):
        file_system = UdfFileSystem(source)
        root = file_system.read_file_entry(file_system.root_address)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert (MIRROR_LBAS[block], 1) in source.reads
    assert not caplog.messages


@pytest.mark.parametrize(
    "spoil",
    [with_bad_crc, with_bad_checksum],
    ids=["bad crc", "tag not valid"],
)
def test_metadata_reads_the_mirror_for_an_aed_that_isnt_good(
    spoil: Callable[[bytes], bytes],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A File Entry in the metadata partition, whose list continues in an
    # Allocation Extent Descriptor there. The metadata file's copy of the
    # descriptor has a bad CRC, or a tag that isn't valid; the mirror's is good.
    sectors = metadata_udf_sectors()
    entry = file_entry(
        ENTRY_METADATA_BLOCK,
        allocation_descriptors=short_ad(
            AED_METADATA_BLOCK,
            size_bytes=2048,
            extent_type=3,
        ),
        size_bytes=2048,
    )
    for lbas in (METADATA_LBAS, MIRROR_LBAS):
        sectors[lbas[ENTRY_METADATA_BLOCK]] = entry
    sectors[METADATA_LBAS[AED_METADATA_BLOCK]] = spoil(metadata_aed())
    sectors[MIRROR_LBAS[AED_METADATA_BLOCK]] = metadata_aed()
    file_system = read_file_system(sectors)
    address = UdfBlockAddress(
        partition=METADATA_PARTITION,
        block=ENTRY_METADATA_BLOCK,
    )
    with caplog.at_level(logging.WARNING):
        extents = file_system.read_file_entry(address).extents
    assert extents == (
        recorded(0, size_bytes=2048, partition=METADATA_PARTITION),
    )
    assert not caplog.messages


@pytest.mark.parametrize(
    ("mirror_copy", "unread"),
    [
        (with_bad_crc(file_entry(ROOT_BLOCK, file_type=PLAIN_FILE_TYPE)), ()),
        (file_set_descriptor(ROOT_BLOCK), ()),
        (file_entry(ROOT_BLOCK, file_type=PLAIN_FILE_TYPE), (MIRROR_LBAS[1],)),
        (extended_file_entry(ROOT_BLOCK, file_type=PLAIN_FILE_TYPE), ()),
    ],
    ids=["bad crc too", "another descriptor", "unread", "extended"],
)
def test_metadata_uses_a_bad_crc_if_the_mirror_has_no_good_copy(
    mirror_copy: bytes,
    unread: tuple[int, ...],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The metadata file's copy is used, logged: it's a directory, which the
    # mirror's isn't.
    sectors = metadata_udf_sectors()
    lba = METADATA_LBAS[ROOT_BLOCK]
    sectors[lba] = with_bad_crc(sectors[lba])
    sectors[MIRROR_LBAS[ROOT_BLOCK]] = mirror_copy
    file_system = read_file_system(sectors, unread=unread)
    with caplog.at_level(logging.WARNING):
        root = file_system.read_file_entry(ROOT_ADDRESS)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert caplog.messages == [
        (
            "UDF FILE_ENTRY in block 1 of the metadata partition has a bad "
            "CRC; used anyway"
        ),
    ]


def test_metadata_keeps_a_bad_crc_over_a_terminating_descriptor(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A Terminating Descriptor is expected in the File Set Descriptor's extent,
    # but isn't a copy of the File Set Descriptor.
    sectors = metadata_udf_sectors()
    lba = METADATA_LBAS[FILE_SET_BLOCK]
    sectors[lba] = with_bad_crc(sectors[lba])
    sectors[MIRROR_LBAS[FILE_SET_BLOCK]] = terminating_descriptor(
        FILE_SET_BLOCK,
    )
    with caplog.at_level(logging.WARNING):
        file_system = read_file_system(sectors)
    assert file_system.root_address == ROOT_ADDRESS
    assert caplog.messages == [
        (
            "UDF FILE_SET_DESCRIPTOR in block 0 of the metadata partition has "
            "a bad CRC; used anyway"
        ),
    ]


def test_metadata_reads_a_shared_descriptor_with_a_bad_crc_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Without its own copy, the mirror gives the metadata file's sector: it
    # isn't read again.
    sectors = metadata_udf_sectors(duplicate_metadata=False)
    lba = METADATA_LBAS[ROOT_BLOCK]
    sectors[lba] = with_bad_crc(sectors[lba])
    source = source_for(sectors)
    file_system = UdfFileSystem(source)
    with caplog.at_level(logging.WARNING):
        root = file_system.read_file_entry(ROOT_ADDRESS)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert source.reads.count((lba, 1)) == 1
    assert len(caplog.messages) == 1


@pytest.mark.parametrize(
    "block",
    [FILE_SET_BLOCK, ROOT_BLOCK],
    ids=["file set", "file entry"],
)
@pytest.mark.parametrize(
    "spoil",
    [with_bad_checksum, with_other_location, zeroed],
    ids=["bad checksum", "another location", "zeros"],
)
def test_metadata_reads_the_mirror_for_a_descriptor_whose_tag_isnt_valid(
    block: int,
    spoil: Callable[[bytes], bytes],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Zeros in block 0 make a valid tag, but of no descriptor expected there.
    sectors = metadata_udf_sectors()
    lba = METADATA_LBAS[block]
    sectors[lba] = spoil(sectors[lba])
    source = source_for(sectors)
    with caplog.at_level(logging.WARNING):
        file_system = UdfFileSystem(source)
        root = file_system.read_file_entry(file_system.root_address)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert (MIRROR_LBAS[block], 1) in source.reads
    assert not caplog.messages


def test_metadata_reads_the_mirror_for_a_descriptor_of_another_kind(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The metadata file's copy is a valid File Set Descriptor, where the root's
    # File Entry is expected.
    sectors = metadata_udf_sectors()
    sectors[METADATA_LBAS[ROOT_BLOCK]] = file_set_descriptor(ROOT_BLOCK)
    file_system = read_file_system(sectors)
    with caplog.at_level(logging.WARNING):
        root = file_system.read_file_entry(ROOT_ADDRESS)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert not caplog.messages


def test_metadata_uses_a_bad_crc_in_the_mirror_if_the_tag_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A descriptor with a bad CRC can still be used, and one without a valid tag
    # can't.
    sectors = metadata_udf_sectors()
    lba = METADATA_LBAS[ROOT_BLOCK]
    mirror_lba = MIRROR_LBAS[ROOT_BLOCK]
    sectors[lba] = with_bad_checksum(sectors[lba])
    sectors[mirror_lba] = with_bad_crc(sectors[mirror_lba])
    file_system = read_file_system(sectors)
    with caplog.at_level(logging.WARNING):
        root = file_system.read_file_entry(ROOT_ADDRESS)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert caplog.messages == [
        (
            "UDF FILE_ENTRY in block 1 of the metadata partition has a bad "
            "CRC; used anyway"
        ),
    ]


@pytest.mark.parametrize(
    ("duplicate_metadata", "mirror_copy"),
    [
        (True, with_bad_checksum(file_entry(ROOT_BLOCK))),
        (True, file_set_descriptor(ROOT_BLOCK)),
        (False, None),
    ],
    ids=["mirror's tag not valid", "another descriptor", "no copy of its own"],
)
def test_metadata_refuses_a_descriptor_no_copy_has_a_valid_tag_for(
    *,
    duplicate_metadata: bool,
    mirror_copy: bytes | None,
) -> None:
    # Without its own copy, the mirror gives the metadata file's sector: it
    # isn't read again.
    sectors = metadata_udf_sectors(duplicate_metadata=duplicate_metadata)
    lba = METADATA_LBAS[ROOT_BLOCK]
    sectors[lba] = with_bad_checksum(sectors[lba])
    if mirror_copy is not None:
        sectors[MIRROR_LBAS[ROOT_BLOCK]] = mirror_copy
    source = source_for(sectors)
    file_system = UdfFileSystem(source)
    with pytest.raises(
        DiscFormatError,
        match=(
            r"^no FILE_ENTRY or EXTENDED_FILE_ENTRY in block 1 of the metadata "
            r"partition$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(ROOT_ADDRESS)
    assert source.reads.count((lba, 1)) == 1


def read_root_entry(source: SectorSourceFake) -> UdfFileEntry:
    """Return the root directory's File Entry, from the sectors in `source`.

    Args:
        source: The disc's sectors.
    """
    file_system = UdfFileSystem(source)
    return file_system.read_file_entry(file_system.root_address)


@pytest.mark.parametrize(
    ("spoiled_lba", "unread_lba"),
    [
        (METADATA_LBAS[FILE_SET_BLOCK], MIRROR_LBAS[FILE_SET_BLOCK]),
        (METADATA_LBAS[ROOT_BLOCK], MIRROR_LBAS[ROOT_BLOCK]),
        (METADATA_LBAS[ROOT_BLOCK], MIRROR_FILE_LBA),
        (MIRROR_LBAS[FILE_SET_BLOCK], METADATA_LBAS[FILE_SET_BLOCK]),
        (MIRROR_LBAS[ROOT_BLOCK], METADATA_LBAS[ROOT_BLOCK]),
        (MIRROR_LBAS[ROOT_BLOCK], METADATA_FILE_LBA),
    ],
    ids=[
        "mirror's file set",
        "mirror's file entry",
        "mirror's own file entry",
        "metadata file's file set",
        "metadata file's file entry",
        "metadata file's own file entry",
    ],
)
def test_metadata_raises_unread_if_only_an_unread_copy_could_be_valid(
    spoiled_lba: int,
    unread_lba: int,
) -> None:
    # Another attempt may read the other copy, or the File Entry of the file
    # that says where it is.
    sectors = metadata_udf_sectors()
    sectors[spoiled_lba] = with_bad_checksum(sectors[spoiled_lba])
    source = source_for(sectors, unread=(unread_lba,))
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_root_entry(source)
    assert error_info.value.lba == unread_lba


def test_metadata_uses_a_bad_crc_if_only_the_mirror_was_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_udf_sectors()
    mirror_lba = MIRROR_LBAS[ROOT_BLOCK]
    sectors[mirror_lba] = with_bad_crc(sectors[mirror_lba])
    file_system = read_file_system(
        sectors,
        unread=(METADATA_LBAS[ROOT_BLOCK],),
    )
    with caplog.at_level(logging.WARNING):
        root = file_system.read_file_entry(ROOT_ADDRESS)
    assert root.file_type == DIRECTORY_FILE_TYPE
    assert caplog.messages == [
        (
            "UDF FILE_ENTRY in block 1 of the metadata partition has a bad "
            "CRC; used anyway"
        ),
    ]


def test_read_file_range_reads_blocks_across_metadata_extents() -> None:
    # The file's data is metadata blocks 1 and 2, which are the last block of
    # the metadata file's first extent and the first of its second, so not
    # consecutive sectors. Block 1 holds the root's File Entry, which ends in
    # zeros.
    sectors = metadata_udf_sectors()
    sectors[METADATA_LBAS[2]] = b"C" * 2048
    sectors[PARTITION_FIRST_LBA + ENTRY_BLOCK] = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=long_ad(
            1,
            size_bytes=2 * 2048,
            partition_reference=1,
        ),
        size_bytes=2 * 2048,
        allocation_type=1,
    )
    source = source_for(sectors)
    file_system = UdfFileSystem(source)
    file = file_system.read_file_entry(ENTRY_ADDRESS)
    source.reads.clear()
    data = file_system.read_file_range(file, offset=2040, size_bytes=16)
    assert data == bytes(8) + b"C" * 8
    assert source.reads == [(METADATA_LBAS[1], 1), (METADATA_LBAS[2], 1)]


def test_metadata_refuses_a_block_past_the_metadata_file() -> None:
    file_system = read_file_system(metadata_udf_sectors())
    address = UdfBlockAddress(partition=METADATA_PARTITION, block=4)
    with pytest.raises(
        DiscFormatError,
        match=r"^metadata block 4 isn't recorded in the metadata file$",
    ):
        # It raises, so there is no result to use.
        _ = file_system.read_file_entry(address)


def with_metadata_entries(
    make_entry: Callable[[int, int], bytes],
) -> dict[int, bytes]:
    """Return a metadata volume with the metadata file and mirror replaced.

    Args:
        make_entry: A function returning each one's File Entry, given its block
            and file type.
    """
    sectors = metadata_udf_sectors()
    sectors[METADATA_FILE_LBA] = make_entry(
        METADATA_FILE_BLOCK,
        METADATA_FILE_TYPE,
    )
    sectors[MIRROR_FILE_LBA] = make_entry(
        MIRROR_FILE_BLOCK,
        METADATA_MIRROR_FILE_TYPE,
    )
    return sectors


def test_metadata_raises_unread_if_one_file_is_unread_and_one_invalid() -> None:
    # The unread one is reported, as another attempt might read it.
    sectors = metadata_udf_sectors()
    sectors[MIRROR_FILE_LBA] = file_entry(
        MIRROR_FILE_BLOCK,
        file_type=PLAIN_FILE_TYPE,
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_file_system(sectors, unread=(METADATA_FILE_LBA,))
    assert error_info.value.lba == METADATA_FILE_LBA


def test_metadata_raises_unread_if_neither_metadata_file_was_read() -> None:
    # The metadata file's sector is reported, as it's tried first.
    unread = (METADATA_FILE_LBA, MIRROR_FILE_LBA)
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_file_system(metadata_udf_sectors(), unread=unread)
    assert error_info.value.lba == METADATA_FILE_LBA


@pytest.mark.parametrize(
    ("sectors", "message"),
    [
        (
            with_metadata_entries(
                lambda block, _: file_entry(block, file_type=PLAIN_FILE_TYPE),
            ),
            (
                "the METADATA_FILE in block 8 of partition 0 has file type 5, "
                "not 250"
            ),
        ),
        (
            with_metadata_entries(
                lambda block, file_type: file_entry(
                    block,
                    long_ad(0, size_bytes=2048, partition_reference=1),
                    size_bytes=2048,
                    file_type=file_type,
                    allocation_type=1,
                ),
            ),
            "the METADATA_FILE's data isn't in blocks of its partition",
        ),
        (
            with_metadata_entries(
                lambda block, file_type: file_entry(
                    block,
                    allocation_descriptors=b"data",
                    size_bytes=4,
                    file_type=file_type,
                    allocation_type=3,
                ),
            ),
            "the METADATA_FILE's data isn't in blocks of its partition",
        ),
        (
            with_metadata_entries(
                lambda block, file_type: file_entry(
                    block,
                    long_ad(
                        0,
                        size_bytes=2048,
                        partition_reference=1,
                        extent_type=3,
                    ),
                    file_type=file_type,
                    allocation_type=1,
                ),
            ),
            "the METADATA_FILE's descriptors are in the partition it maps",
        ),
        (
            with_metadata_entries(
                lambda block, file_type: file_entry(
                    block,
                    short_ad(PARTITION_SECTOR_COUNT, size_bytes=2048),
                    size_bytes=2048,
                    file_type=file_type,
                ),
            ),
            "block 512 is outside partition 0",
        ),
    ],
    ids=[
        "wrong type",
        "data in metadata",
        "embedded data",
        "descriptors in metadata",
        "data outside its partition",
    ],
)
def test_metadata_refuses_metadata_files_it_cant_use(
    sectors: dict[int, bytes],
    message: str,
) -> None:
    # Both copies are invalid the same way: the metadata file's is reported.
    with pytest.raises(DiscFormatError) as error_info:
        # It raises, so there is no result to use.
        _ = read_file_system(sectors)
    assert str(error_info.value) == message


################################################################################
# Directories
################################################################################

DIRECTORY_PATH = "/DIR"

# The FID for the parent directory, which has no name.
PARENT_FID = file_identifier_descriptor(
    b"",
    long_ad(ROOT_BLOCK, size_bytes=2048),
    characteristics=PARENT_CHARACTERISTIC | DIRECTORY_CHARACTERISTIC,
)


def fid(
    name: str,
    block: int = DATA_BLOCK,
    characteristics: int = 0,
    implementation_use: bytes = b"",
) -> bytes:
    """Return a FID naming `name`, in 8-bit characters.

    Args:
        name: The file's name.
        block: The block of the physical partition holding its File Entry.
        characteristics: Its File Characteristics.
        implementation_use: Its Implementation Use field.
    """
    return file_identifier_descriptor(
        compressed_unicode(name),
        long_ad(block, size_bytes=2048),
        characteristics=characteristics,
        implementation_use=implementation_use,
    )


def listed(
    name: str,
    block: int,
) -> UdfDirectoryEntry:
    """Return the entry `fid(name, block)` gives.

    Args:
        name: The file's name.
        block: The block of the physical partition holding its File Entry.
    """
    return UdfDirectoryEntry(
        name=name,
        address=UdfBlockAddress(partition=PARTITION, block=block),
    )


def read_entry_directory(source: SectorSourceFake) -> UdfDirectory:
    """Return the directory whose File Entry is at ENTRY_BLOCK of `source`.

    Args:
        source: The disc's sectors.
    """
    file_system = UdfFileSystem(source)
    directory = file_system.read_file_entry(ENTRY_ADDRESS)
    return file_system.read_directory(directory, DIRECTORY_PATH)


def read_directory(directory_data: bytes) -> UdfDirectory:
    """Return a directory whose File Entry holds its data, `directory_data`.

    Args:
        directory_data: The directory's data.
    """
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=directory_data,
        size_bytes=len(directory_data),
        allocation_type=3,
    )
    return read_entry_directory(source_for(with_entry(entry)))


def test_read_directory_lists_its_entries_in_order() -> None:
    directory = read_directory(
        PARENT_FID
        + fid("VIDEO_TS", block=11, characteristics=DIRECTORY_CHARACTERISTIC)
        + fid("AUDIO_TS", block=12, characteristics=DIRECTORY_CHARACTERISTIC),
    )
    assert directory == UdfDirectory(
        entries=(listed("VIDEO_TS", block=11), listed("AUDIO_TS", block=12)),
        partly_parsed=False,
    )


@pytest.mark.parametrize(
    "directory_data",
    [b"", PARENT_FID],
    ids=["no data", "parent only"],
)
def test_read_directory_reads_an_empty_directory(
    directory_data: bytes,
) -> None:
    assert read_directory(directory_data) == UdfDirectory(
        entries=(),
        partly_parsed=False,
    )


def test_read_directory_reads_its_data_from_blocks() -> None:
    # 60 FIDs of 48 bytes each: the 43rd runs from the first block into the
    # second.
    names = [f"FILE{index:02}" for index in range(60)]
    directory_data = b"".join(fid(name) for name in names)
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, len(directory_data)),
        size_bytes=len(directory_data),
    )
    blocks = {
        DATA_BLOCK: directory_data[:2048],
        DATA_BLOCK + 1: directory_data[2048:],
    }
    directory = read_entry_directory(source_for(with_entry(entry, blocks)))
    assert [file.name for file in directory.entries] == names


def test_read_directory_ignores_too_few_bytes_for_a_fid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 37 bytes can't hold the fields every FID has.
    with caplog.at_level(logging.WARNING):
        directory = read_directory(fid("VIDEO_TS", block=11) + bytes(37))
    assert directory == UdfDirectory(
        entries=(listed("VIDEO_TS", block=11),),
        partly_parsed=False,
    )
    assert not caplog.messages


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [
        (
            with_bad_checksum(fid("D")),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 120",
        ),
        (
            # Its Implementation Use is longer than the rest of the data.
            fid("D", implementation_use=bytes(1000))[:40],
            (
                "the FILE_IDENTIFIER_DESCRIPTOR at byte 120 runs past the "
                "directory's data"
            ),
        ),
    ],
    ids=["bad tag", "past the data"],
)
def test_read_directory_ends_at_an_invalid_fid(
    invalid: bytes,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Three FIDs of 40 bytes, then one that isn't valid: the rest can't be
    # found, so the FID after it gives no entry.
    with caplog.at_level(logging.WARNING):
        directory = read_directory(
            fid("A", block=11)
            + fid("B", block=12)
            + fid("C", block=13)
            + invalid
            + fid("E", block=14),
        )
    assert directory == UdfDirectory(
        entries=(
            listed("A", block=11),
            listed("B", block=12),
            listed("C", block=13),
        ),
        partly_parsed=True,
    )
    assert caplog.messages == [
        f"UDF directory '/DIR' is invalid from FID 4 ({reason})",
    ]


def test_read_directory_skips_fids_it_cant_use(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The parent, deleted, and metadata FIDs give no file, so aren't logged.
    with caplog.at_level(logging.WARNING):
        directory = read_directory(
            PARENT_FID
            + fid("DELETED", characteristics=DELETED_CHARACTERISTIC)
            + fid("STREAM", characteristics=METADATA_CHARACTERISTIC)
            + file_identifier_descriptor(
                b"\x07AB",
                long_ad(DATA_BLOCK, size_bytes=2048),
            )
            + fid("A/B")
            + fid("KEPT", block=11),
        )
    assert directory == UdfDirectory(
        entries=(listed("KEPT", block=11),),
        partly_parsed=False,
    )
    assert caplog.messages == [
        (
            "UDF directory '/DIR': FID 4 skipped (Compression ID 7 is neither "
            "8 nor 16)"
        ),
        "UDF directory '/DIR': FID 5 skipped (the name 'A/B' holds '/')",
    ]


def test_read_directory_keeps_the_first_of_names_alike_ignoring_case(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Case folding makes "STRASSE" and the same word with an Eszett alike, as
    # lower case wouldn't.
    with caplog.at_level(logging.WARNING):
        directory = read_directory(
            fid("VIDEO_TS", block=11)
            + fid("video_ts", block=12)
            + fid("STRASSE", block=13)
            + fid("straße", block=14),
        )
    assert directory.entries == (
        listed("VIDEO_TS", block=11),
        listed("STRASSE", block=13),
    )
    assert caplog.messages == [
        (
            "UDF directory '/DIR': FID 2 skipped ('video_ts' is listed "
            "already, ignoring case)"
        ),
        (
            "UDF directory '/DIR': FID 4 skipped ('stra\\xdfe' is listed "
            "already, ignoring case)"
        ),
    ]


def test_read_directory_lists_a_name_a_deleted_fid_had(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        directory = read_directory(
            fid("VIDEO_TS", block=11, characteristics=DELETED_CHARACTERISTIC)
            + fid("video_ts", block=12),
        )
    assert directory.entries == (listed("video_ts", block=12),)
    assert not caplog.messages


def test_read_directory_reads_fids_up_to_its_limit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "disc_badger.disc.udf.directory._DIRECTORY_MAX_FIDS",
        2,
    )
    with caplog.at_level(logging.WARNING):
        directory = read_directory(fid("A") + fid("B"))
    assert [file.name for file in directory.entries] == ["A", "B"]
    assert not caplog.messages


def test_read_directory_ignores_the_fids_past_its_limit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The parent's FID counts toward the limit, though it gives no entry. The
    # FID after the second isn't valid, but isn't read, so the list isn't partly
    # parsed.
    monkeypatch.setattr(
        "disc_badger.disc.udf.directory._DIRECTORY_MAX_FIDS",
        2,
    )
    with caplog.at_level(logging.WARNING):
        directory = read_directory(PARENT_FID + fid("A") + bytes(40))
    assert directory == UdfDirectory(
        entries=(listed("A", block=DATA_BLOCK),),
        partly_parsed=False,
    )
    assert caplog.messages == [
        "UDF directory '/DIR' holds more than 2 FIDs; the rest are ignored",
    ]


def test_read_directory_reads_data_up_to_its_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "disc_badger.disc.udf.file_system.DIRECTORY_MAX_SIZE_BYTES",
        80,
    )
    directory = read_directory(fid("A") + fid("B"))
    assert [file.name for file in directory.entries] == ["A", "B"]


def test_read_directory_refuses_too_much_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "disc_badger.disc.udf.file_system.DIRECTORY_MAX_SIZE_BYTES",
        79,
    )
    with pytest.raises(
        DiscFormatError,
        match=r"^the directory '/DIR' holds 80 bytes, more than 79$",
    ):
        # It raises, so there is no result to use.
        _ = read_directory(fid("A") + fid("B"))


def test_read_directory_raises_unread_for_unread_data() -> None:
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, size_bytes=80),
        size_bytes=80,
    )
    lba = PARTITION_FIRST_LBA + DATA_BLOCK
    source = source_for(with_entry(entry), unread=(lba,))
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_entry_directory(source)
    assert error_info.value.lba == lba


BAD_CRC_MESSAGE = (
    "UDF FILE_IDENTIFIER_DESCRIPTOR in directory '/DIR' (FID 2) has a bad "
    "CRC; used anyway"
)


def test_read_directory_uses_a_fid_with_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A physical partition records each block once, so the block isn't read
    # again.
    directory_data = fid("A", block=11) + with_bad_crc(fid("B", block=12))
    entry = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=short_ad(DATA_BLOCK, len(directory_data)),
        size_bytes=len(directory_data),
    )
    source = source_for(with_entry(entry, {DATA_BLOCK: directory_data}))
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source)
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]
    assert source.reads.count((PARTITION_FIRST_LBA + DATA_BLOCK, 1)) == 1


# The directory's data in the metadata partition starts at this block.
DIRECTORY_METADATA_BLOCK = 2


def metadata_directory_sectors(
    metadata_copy: bytes,
    mirror_copy: bytes | None,
) -> dict[int, bytes]:
    """Return a metadata volume with a directory in the metadata partition.

    Its data, up to 2 blocks in each copy, starts at DIRECTORY_METADATA_BLOCK
    there. Its File Entry is at ENTRY_BLOCK of the physical partition.

    Args:
        metadata_copy: The directory's data in the metadata file.
        mirror_copy: The directory's data in the mirror, or None for a mirror
            that gives the metadata file's sectors.
    """
    sectors = metadata_udf_sectors(duplicate_metadata=mirror_copy is not None)
    sectors[PARTITION_FIRST_LBA + ENTRY_BLOCK] = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=long_ad(
            DIRECTORY_METADATA_BLOCK,
            size_bytes=len(metadata_copy),
            partition_reference=1,
        ),
        size_bytes=len(metadata_copy),
        allocation_type=1,
    )
    for lbas, copy in (
        (METADATA_LBAS, metadata_copy),
        (MIRROR_LBAS, mirror_copy),
    ):
        if copy is None:
            continue
        for index in range(0, len(copy), 2048):
            lba = lbas[DIRECTORY_METADATA_BLOCK + index // 2048]
            sectors[lba] = copy[index : index + 2048]
    return sectors


def test_read_directory_reads_the_mirror_for_fids_with_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The mirror's copies give other blocks, so they show which copy was used.
    # Its sector is read once for both, and the metadata file's isn't read
    # again.
    sectors = metadata_directory_sectors(
        metadata_copy=(
            with_bad_crc(fid("A", block=11)) + with_bad_crc(fid("B", block=12))
        ),
        mirror_copy=fid("A", block=13) + fid("B", block=14),
    )
    source = source_for(sectors)
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source)
    assert directory.entries == (listed("A", block=13), listed("B", block=14))
    assert not caplog.messages
    for lbas in (METADATA_LBAS, MIRROR_LBAS):
        assert source.reads.count((lbas[DIRECTORY_METADATA_BLOCK], 1)) == 1


# The first FID ends 20 bytes before the first block does, so the second runs
# into the next block.
FIRST_OF_TWO_BLOCKS = fid("A", block=11, implementation_use=bytes(1988))
SECOND_OF_TWO_BLOCKS = fid("B", block=12)


def test_read_directory_reads_the_mirror_for_a_fid_in_two_blocks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=FIRST_OF_TWO_BLOCKS + with_bad_crc(SECOND_OF_TWO_BLOCKS),
        mirror_copy=FIRST_OF_TWO_BLOCKS + SECOND_OF_TWO_BLOCKS,
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert (
        len(FIRST_OF_TWO_BLOCKS)
        < SECTOR_SIZE_BYTES
        < len(FIRST_OF_TWO_BLOCKS + SECOND_OF_TWO_BLOCKS)
    )
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert not caplog.messages


def test_read_directory_uses_a_bad_crc_if_part_of_the_mirror_is_unread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The mirror's second block wasn't read, so its copy of the second FID can't
    # be used, though its first block holds the part that differs.
    sectors = metadata_directory_sectors(
        metadata_copy=FIRST_OF_TWO_BLOCKS + with_bad_crc(SECOND_OF_TWO_BLOCKS),
        mirror_copy=FIRST_OF_TWO_BLOCKS + SECOND_OF_TWO_BLOCKS,
    )
    unread = (MIRROR_LBAS[DIRECTORY_METADATA_BLOCK + 1],)
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors, unread=unread))
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]


def test_read_directory_tries_an_unread_mirror_sector_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=(
            with_bad_crc(fid("A", block=11)) + with_bad_crc(fid("B", block=12))
        ),
        mirror_copy=fid("A", block=13) + fid("B", block=14),
    )
    mirror_lba = MIRROR_LBAS[DIRECTORY_METADATA_BLOCK]
    source = source_for(sectors, unread=(mirror_lba,))
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source)
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [
        (
            "UDF FILE_IDENTIFIER_DESCRIPTOR in directory '/DIR' (FID 1) has a "
            "bad CRC; used anyway"
        ),
        BAD_CRC_MESSAGE,
    ]
    assert source.reads.count((mirror_lba, 1)) == 1


@pytest.mark.parametrize(
    ("mirror_copy", "unread"),
    [
        (fid("A", block=11) + with_bad_crc(fid("B", block=13)), ()),
        (fid("A", block=11) + fid("BB", block=13), ()),
        (fid("A", block=11) + bytes(40), ()),
        (
            fid("A", block=11) + fid("B", block=13),
            (MIRROR_LBAS[DIRECTORY_METADATA_BLOCK],),
        ),
    ],
    ids=["bad crc too", "another size", "not valid", "unread"],
)
def test_read_directory_uses_a_bad_crc_if_the_mirror_has_no_good_copy(
    mirror_copy: bytes,
    unread: tuple[int, ...],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
        mirror_copy=mirror_copy,
    )
    source = source_for(sectors, unread=unread)
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source)
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]
    assert source.reads.count((METADATA_LBAS[DIRECTORY_METADATA_BLOCK], 1)) == 1


def test_read_directory_reads_the_mirror_for_a_fid_in_two_extents(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The directory's first extent ends 8 bytes before its block does, and the
    # second starts at the next block. The second FID starts 12 bytes before the
    # first extent ends, so runs into the second.
    first = fid("A", block=11, implementation_use=bytes(1988))
    second = fid("B", block=12)
    first_extent_size_bytes = len(first) + 12
    sectors = metadata_udf_sectors()
    sectors[PARTITION_FIRST_LBA + ENTRY_BLOCK] = file_entry(
        ENTRY_BLOCK,
        allocation_descriptors=(
            long_ad(
                DIRECTORY_METADATA_BLOCK,
                size_bytes=first_extent_size_bytes,
                partition_reference=1,
            )
            + long_ad(
                DIRECTORY_METADATA_BLOCK + 1,
                size_bytes=len(second) - 12,
                partition_reference=1,
            )
        ),
        size_bytes=len(first) + len(second),
        allocation_type=1,
    )
    for lbas, copy in (
        (METADATA_LBAS, first + with_bad_crc(second)),
        (MIRROR_LBAS, first + second),
    ):
        sectors[lbas[DIRECTORY_METADATA_BLOCK]] = copy[:first_extent_size_bytes]
        sectors[lbas[DIRECTORY_METADATA_BLOCK + 1]] = copy[
            first_extent_size_bytes:
        ]
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert not caplog.messages


def test_read_directory_uses_a_bad_crc_if_the_mirror_cant_be_used(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
        mirror_copy=fid("A", block=11) + fid("B", block=13),
    )
    sectors[MIRROR_FILE_LBA] = file_entry(
        MIRROR_FILE_BLOCK,
        file_type=PLAIN_FILE_TYPE,
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [
        (
            "UDF METADATA_MIRROR_FILE can't be used (the METADATA_MIRROR_FILE "
            "in block 200 of partition 0 has file type 5, not 251)"
        ),
        BAD_CRC_MESSAGE,
    ]


def test_read_directory_uses_a_bad_crc_if_the_mirror_doesnt_record_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The mirror records only the metadata partition's first two blocks.
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
        mirror_copy=fid("A", block=11) + fid("B", block=13),
    )
    sectors[MIRROR_FILE_LBA] = file_entry(
        MIRROR_FILE_BLOCK,
        allocation_descriptors=short_ad(
            MIRROR_FILE_EXTENTS[0][0],
            size_bytes=2 * 2048,
        ),
        size_bytes=2 * 2048,
        file_type=METADATA_MIRROR_FILE_TYPE,
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]


@pytest.mark.parametrize(
    ("unread", "invalid_metadata_file", "messages"),
    [
        (
            (METADATA_LBAS[DIRECTORY_METADATA_BLOCK],),
            False,
            [BAD_CRC_MESSAGE],
        ),
        (
            (),
            True,
            [
                (
                    "UDF METADATA_FILE can't be used (the METADATA_FILE in "
                    "block 8 of partition 0 has file type 5, not 250)"
                ),
                BAD_CRC_MESSAGE,
            ],
        ),
    ],
    ids=["metadata file's sector unread", "metadata file invalid"],
)
def test_read_directory_reads_a_mirror_sector_used_already_once(
    unread: tuple[int, ...],
    *,
    invalid_metadata_file: bool,
    messages: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The block was read from the mirror, whose copy has the bad CRC, so the
    # mirror has no other copy to read.
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + fid("B", block=13),
        mirror_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
    )
    if invalid_metadata_file:
        sectors[METADATA_FILE_LBA] = file_entry(
            METADATA_FILE_BLOCK,
            file_type=PLAIN_FILE_TYPE,
        )
    source = source_for(sectors, unread=unread)
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source)
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == messages
    assert source.reads.count((MIRROR_LBAS[DIRECTORY_METADATA_BLOCK], 1)) == 1


def test_read_directory_reads_a_shared_fid_with_a_bad_crc_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Without its own copy, the mirror gives the metadata file's sector: it
    # isn't read again.
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
        mirror_copy=None,
    )
    source = source_for(sectors)
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source)
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]
    assert source.reads.count((METADATA_LBAS[DIRECTORY_METADATA_BLOCK], 1)) == 1


def test_read_directory_uses_a_bad_crc_in_a_file_entry_in_metadata(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The directory's data is in its File Entry, which was read already, so the
    # mirror isn't needed.
    directory_data = fid("A", block=11) + with_bad_crc(fid("B", block=12))
    sectors = metadata_udf_sectors()
    sectors[METADATA_LBAS[DIRECTORY_METADATA_BLOCK]] = file_entry(
        DIRECTORY_METADATA_BLOCK,
        allocation_descriptors=directory_data,
        size_bytes=len(directory_data),
        allocation_type=3,
    )
    source = source_for(sectors)
    file_system = UdfFileSystem(source)
    address = UdfBlockAddress(
        partition=METADATA_PARTITION,
        block=DIRECTORY_METADATA_BLOCK,
    )
    with caplog.at_level(logging.WARNING):
        directory = file_system.read_directory(
            file_system.read_file_entry(address),
            DIRECTORY_PATH,
        )
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]
    assert (MIRROR_FILE_LBA, 1) not in source.reads


# A FID whose tag isn't valid, and whose Implementation Use length says it takes
# 56 bytes, though it holds the 40 a FID of a one-letter name takes.
INVALID_FID = with_bad_checksum(
    with_bytes(fid("B", block=12), offset=36, data=b"\x10\x00"),
)


def test_read_directory_reads_the_mirror_for_a_fid_that_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The mirror's copy is 40 bytes, so the list continues after it there, not
    # where the metadata file's copy says it ends.
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + INVALID_FID + fid("C", block=13),
        mirror_copy=fid("A", block=11) + fid("B", block=12) + bytes(40),
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory == UdfDirectory(
        entries=(
            listed("A", block=11),
            listed("B", block=12),
            listed("C", block=13),
        ),
        partly_parsed=False,
    )
    assert not caplog.messages


def test_read_directory_reads_the_mirror_for_each_fid_that_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=(
            with_bad_checksum(fid("A", block=11))
            + fid("B", block=12)
            + with_bad_checksum(fid("C", block=13))
        ),
        mirror_copy=fid("A", block=11) + bytes(40) + fid("C", block=13),
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (
        listed("A", block=11),
        listed("B", block=12),
        listed("C", block=13),
    )
    assert not caplog.messages


def test_read_directory_uses_a_bad_crc_in_the_mirror_for_a_fid_that_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + INVALID_FID + fid("C", block=13),
        mirror_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (
        listed("A", block=11),
        listed("B", block=12),
        listed("C", block=13),
    )
    assert caplog.messages == [BAD_CRC_MESSAGE]


def test_read_directory_reads_the_mirror_for_a_bad_crc_after_a_mirror_fid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The FID with a bad CRC starts where the mirror's copy of the FID before it
    # ends, so that's where its own mirror copy is read from.
    sectors = metadata_directory_sectors(
        metadata_copy=(
            fid("A", block=11) + INVALID_FID + with_bad_crc(fid("C", block=13))
        ),
        mirror_copy=(
            fid("A", block=11) + fid("B", block=12) + fid("C", block=14)
        ),
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (
        listed("A", block=11),
        listed("B", block=12),
        listed("C", block=14),
    )
    assert not caplog.messages


@pytest.mark.parametrize(
    "mirror_copy",
    [
        fid("A", block=11) + with_bad_checksum(fid("B", block=12)),
        # Its Implementation Use length says it takes 72 bytes, more than the 40
        # left in the directory's data.
        (
            fid("A", block=11)
            + with_bytes(fid("B", block=12), offset=36, data=b"\x20\x00")
        ),
        None,
    ],
    ids=["not valid either", "past the data", "no copy of its own"],
)
def test_read_directory_ends_at_a_fid_no_copy_is_valid_for(
    mirror_copy: bytes | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + INVALID_FID,
        mirror_copy=mirror_copy,
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory == UdfDirectory(
        entries=(listed("A", block=11),),
        partly_parsed=True,
    )
    assert caplog.messages == [
        (
            "UDF directory '/DIR' is invalid from FID 2 (the "
            "FILE_IDENTIFIER_DESCRIPTOR at byte 40 runs past the directory's "
            "data)"
        ),
    ]


@pytest.mark.parametrize(
    ("invalid_in_mirror", "unread_lba"),
    [
        (False, MIRROR_LBAS[DIRECTORY_METADATA_BLOCK]),
        (False, MIRROR_FILE_LBA),
        (True, METADATA_LBAS[DIRECTORY_METADATA_BLOCK]),
        (True, METADATA_FILE_LBA),
    ],
    ids=[
        "mirror's copy",
        "mirror's own file entry",
        "metadata file's copy",
        "metadata file's own file entry",
    ],
)
def test_read_directory_raises_unread_if_only_an_unread_copy_could_be_valid(
    *,
    invalid_in_mirror: bool,
    unread_lba: int,
) -> None:
    # Another attempt may read the other copy, or the File Entry of the file
    # that says where it is.
    valid_copy = fid("A", block=11) + fid("B", block=12)
    invalid_copy = fid("A", block=11) + INVALID_FID
    sectors = metadata_directory_sectors(
        metadata_copy=valid_copy if invalid_in_mirror else invalid_copy,
        mirror_copy=invalid_copy if invalid_in_mirror else valid_copy,
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_entry_directory(source_for(sectors, unread=(unread_lba,)))
    assert error_info.value.lba == unread_lba


def test_read_directory_uses_a_bad_crc_if_only_the_mirror_was_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + fid("B", block=12),
        mirror_copy=fid("A", block=11) + with_bad_crc(fid("B", block=12)),
    )
    unread = (METADATA_LBAS[DIRECTORY_METADATA_BLOCK],)
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors, unread=unread))
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [BAD_CRC_MESSAGE]


def test_read_directory_counts_fids_from_the_mirror_toward_its_limit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "disc_badger.disc.udf.directory._DIRECTORY_MAX_FIDS",
        2,
    )
    sectors = metadata_directory_sectors(
        metadata_copy=fid("A", block=11) + INVALID_FID + fid("C", block=13),
        mirror_copy=fid("A", block=11) + fid("B", block=12),
    )
    with caplog.at_level(logging.WARNING):
        directory = read_entry_directory(source_for(sectors))
    assert directory.entries == (listed("A", block=11), listed("B", block=12))
    assert caplog.messages == [
        "UDF directory '/DIR' holds more than 2 FIDs; the rest are ignored",
    ]

# SPDX-License-Identifier: GPL-3.0-or-later

import logging

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.udf.descriptor_tag import TagIdentifier
from disc_badger.disc.udf.partition import UdfPartitionMetadata
from disc_badger.disc.udf.volume import read_volume
from tests.fakes import (
    ANCHOR_LBAS,
    EXPECTED_VOLUME,
    FILE_SET_BLOCK,
    MAIN_LOGICAL_LBA,
    MAIN_SEQUENCE_LBA,
    PARTITION,
    PARTITION_OFFSET,
    RESERVE_LOGICAL_LBA,
    RESERVE_SEQUENCE_LBA,
    SEQUENCE_SECTOR_COUNT,
    TERMINATING_OFFSET,
    make_descriptor,
    make_logical_volume_descriptor,
    make_long_ad,
    make_metadata_partition_map,
    make_partition_descriptor,
    make_sector_source,
    make_terminating_descriptor,
    make_type_1_map,
    make_type_2_map,
    make_udf_sectors,
    make_volume_descriptor_pointer,
    with_bad_crc,
    with_bytes,
)


def test_read_volume_reads_the_main_sequence() -> None:
    source = make_sector_source(make_udf_sectors())
    assert read_volume(source) == EXPECTED_VOLUME
    sequence_reads = [lba for lba, _ in source.reads if lba < ANCHOR_LBAS[0]]
    assert sequence_reads == list(
        range(MAIN_SEQUENCE_LBA, MAIN_SEQUENCE_LBA + TERMINATING_OFFSET + 1),
    )


def test_read_volume_uses_the_reserve_if_the_main_wasnt_read() -> None:
    source = make_sector_source(
        sectors=make_udf_sectors(),
        unread=(MAIN_SEQUENCE_LBA,),
    )
    assert read_volume(source) == EXPECTED_VOLUME


def test_read_volume_uses_the_prevailing_descriptor() -> None:
    # Of two Logical Volume Descriptors, the one with the higher number wins,
    # even when it comes first.
    sectors = make_udf_sectors()
    sectors[MAIN_LOGICAL_LBA] = make_logical_volume_descriptor(
        lba=MAIN_LOGICAL_LBA,
        sequence_number=2,
    )
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    sectors[terminating_lba] = make_logical_volume_descriptor(
        lba=terminating_lba,
        logical_volume_identifier="OLDER",
        sequence_number=1,
        block_size_bytes=4096,
    )
    sectors[terminating_lba + 1] = make_terminating_descriptor(
        terminating_lba + 1,
    )
    assert read_volume(make_sector_source(sectors)) == EXPECTED_VOLUME


@pytest.mark.parametrize(
    "identifier",
    [4, TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER],
    ids=["unlisted", "listed"],
)
def test_read_volume_skips_a_descriptor_it_doesnt_use(identifier: int) -> None:
    # 4 is an Implementation Use Volume Descriptor, which `TagIdentifier`
    # doesn't list.
    sectors = make_udf_sectors()
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    sectors[terminating_lba] = make_descriptor(
        identifier=identifier,
        tag_location=terminating_lba,
        body=b"",
    )
    sectors[terminating_lba + 1] = make_terminating_descriptor(
        terminating_lba + 1,
    )
    source = make_sector_source(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert (terminating_lba + 1, 1) in source.reads


def test_read_volume_follows_a_pointer_to_the_next_extent() -> None:
    sectors = make_udf_sectors()
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    next_lba = 100
    sectors[MAIN_LOGICAL_LBA] = make_volume_descriptor_pointer(
        lba=MAIN_LOGICAL_LBA,
        next_lba=next_lba,
    )
    sectors[next_lba] = make_logical_volume_descriptor(next_lba)
    sectors[next_lba + 1] = make_terminating_descriptor(next_lba + 1)
    del sectors[terminating_lba]
    source = make_sector_source(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert (next_lba, 1) in source.reads


def test_read_volume_stops_at_a_pointer_back() -> None:
    # A pointer back to the start of its own sequence, where a Terminating
    # Descriptor should be. The walk stops there, and keeps what it found.
    sectors = make_udf_sectors()
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    sectors[terminating_lba] = make_volume_descriptor_pointer(
        lba=terminating_lba,
        next_lba=MAIN_SEQUENCE_LBA,
    )
    source = make_sector_source(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert source.reads.count((MAIN_SEQUENCE_LBA, 1)) == 1


def test_read_volume_stops_at_the_end_of_the_extent() -> None:
    # No Terminating Descriptor: the walk reads the extent's 16 sectors.
    sectors = make_udf_sectors()
    del sectors[MAIN_SEQUENCE_LBA + TERMINATING_OFFSET]
    source = make_sector_source(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    last_read = MAIN_SEQUENCE_LBA + SEQUENCE_SECTOR_COUNT - 1
    assert (last_read, 1) in source.reads
    assert (last_read + 1, 1) not in source.reads


def test_read_volume_prefers_a_sequence_without_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = make_udf_sectors()
    sectors[MAIN_LOGICAL_LBA] = with_bad_crc(sectors[MAIN_LOGICAL_LBA])
    source = make_sector_source(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert (RESERVE_LOGICAL_LBA, 1) in source.reads
    assert not caplog.records


def test_read_volume_uses_a_bad_crc_rather_than_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = make_udf_sectors()
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = with_bad_crc(sectors[lba])
    with caplog.at_level(logging.WARNING):
        assert read_volume(make_sector_source(sectors)) == EXPECTED_VOLUME
    assert caplog.messages == [
        (
            "UDF LOGICAL_VOLUME_DESCRIPTOR in sector "
            f"{MAIN_LOGICAL_LBA} used, despite a bad CRC"
        ),
    ]


def test_read_volume_needs_a_logical_volume_descriptor() -> None:
    sectors = make_udf_sectors()
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = bytes(SECTOR_SIZE_BYTES)
    with pytest.raises(
        DiscFormatError,
        match=r"^no LOGICAL_VOLUME_DESCRIPTOR$",
    ):
        # It raises, so there is no result to use.
        _ = read_volume(make_sector_source(sectors))


def test_read_volume_needs_a_partition_descriptor_for_each_map() -> None:
    sectors = make_udf_sectors()
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        lba = first_lba + PARTITION_OFFSET
        sectors[lba] = make_partition_descriptor(lba=lba, partition_number=1)
    with pytest.raises(
        DiscFormatError,
        match="no PARTITION_DESCRIPTOR for partition 0",
    ):
        # It raises, so there is no result to use.
        _ = read_volume(make_sector_source(sectors))


def test_read_volume_reports_unread_before_invalid() -> None:
    sectors = make_udf_sectors()
    del sectors[RESERVE_LOGICAL_LBA]
    source = make_sector_source(sectors=sectors, unread=(MAIN_LOGICAL_LBA,))
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_volume(source)
    assert error_info.value.lba == MAIN_LOGICAL_LBA


def make_logical_volume_sectors(
    block_size_bytes: int = 2048,
    partition_maps: tuple[bytes, ...] = (make_type_1_map(),),
    map_table_size_bytes: int | None = None,
) -> dict[int, bytes]:
    """Return a volume whose two Logical Volume Descriptors are both these.

    Args:
        block_size_bytes: The volume's Logical Block Size.
        partition_maps: The descriptors' partition maps, in order.
        map_table_size_bytes: The map table's length, or None for the maps' own.
    """
    sectors = make_udf_sectors()
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = make_logical_volume_descriptor(
            lba=lba,
            block_size_bytes=block_size_bytes,
            partition_maps=partition_maps,
        )
        if map_table_size_bytes is not None:
            sectors[lba] = with_bytes(
                sector=sectors[lba],
                offset=264,  # Map Table Length
                data=map_table_size_bytes.to_bytes(
                    length=4,
                    byteorder="little",
                ),
            )
    return sectors


@pytest.mark.parametrize(
    ("sectors", "message"),
    [
        (
            make_logical_volume_sectors(block_size_bytes=4096),
            "logical block size is 4096 bytes (2048 bytes required)",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(make_type_2_map("*UDF Virtual Partition"),),
            ),
            "unsupported partition type '*UDF Virtual Partition'",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(make_type_2_map("*UDF \x1b[2J"),),
            ),
            # An escape (1Bh) could change what the terminal shows.
            r"unsupported partition type '*UDF \x1b[2J'",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(bytes([3, 6, 0, 0, 0, 0]),),
            ),
            "unsupported partition map type 3",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(bytes([1, 8]) + bytes(6),),
            ),
            "Type 1 partition map is 8 bytes (6 bytes required)",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(bytes([2, 6, 0, 0, 0, 0]),),
            ),
            "Type 2 partition map is 6 bytes (64 bytes required)",
        ),
        (
            make_logical_volume_sectors(map_table_size_bytes=4),
            "partition map 0 has a bad length",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(bytes([1, 0, 0, 0, 0, 0]),),
            ),
            "partition map 0 has a bad length",
        ),
        (
            make_logical_volume_sectors(map_table_size_bytes=2048),
            "partition map table runs past its sector",
        ),
        (
            make_logical_volume_sectors(
                partition_maps=(make_type_1_map(),) * 17,
            ),
            (
                "the LOGICAL_VOLUME_DESCRIPTOR lists 17 partition maps "
                "(at most 16 allowed)"
            ),
        ),
    ],
    ids=[
        "block size",
        "virtual partition",
        "unsafe identifier",
        "map type",
        "type 1 size",
        "type 2 size",
        "map past the table",
        "map of length 0",
        "table past the sector",
        "too many maps",
    ],
)
def test_read_volume_refuses_an_invalid_logical_volume(
    sectors: dict[int, bytes],
    message: str,
) -> None:
    with pytest.raises(DiscFormatError) as error_info:
        # It raises, so there is no result to use.
        _ = read_volume(make_sector_source(sectors))
    assert str(error_info.value) == message


def test_read_volume_reads_the_partitions_in_map_order() -> None:
    maps = (
        make_type_1_map(),
        make_metadata_partition_map(
            metadata_file_block=64,
            mirror_file_block=96,
        ),
        make_type_2_map("*UDF Sparable Partition"),
    )
    sectors = make_logical_volume_sectors(partition_maps=maps)
    assert read_volume(make_sector_source(sectors)).partitions == (
        PARTITION,
        UdfPartitionMetadata(
            physical_partition=PARTITION,
            metadata_file_block=64,
            mirror_file_block=96,
            mirror_has_own_copy=True,
        ),
        PARTITION,  # A sparable partition reads like a physical one.
    )


def test_read_volume_reads_a_mirror_without_its_own_copy() -> None:
    maps = (
        make_type_1_map(),
        make_metadata_partition_map(
            metadata_file_block=64,
            mirror_file_block=96,
            duplicate_metadata=False,
        ),
    )
    sectors = make_logical_volume_sectors(partition_maps=maps)
    metadata = read_volume(make_sector_source(sectors)).partitions[1]
    assert isinstance(metadata, UdfPartitionMetadata)
    assert not metadata.mirror_has_own_copy


def test_read_volume_needs_a_partition_descriptor_for_a_metadata_map() -> None:
    maps = (
        make_type_1_map(),
        make_metadata_partition_map(
            metadata_file_block=64,
            mirror_file_block=96,
            partition_number=1,
        ),
    )
    sectors = make_logical_volume_sectors(partition_maps=maps)
    with pytest.raises(
        DiscFormatError,
        match="no PARTITION_DESCRIPTOR for partition 1",
    ):
        # It raises, so there is no result to use.
        _ = read_volume(make_sector_source(sectors))


def test_read_volume_refuses_a_file_set_in_a_partition_it_lacks() -> None:
    sectors = make_udf_sectors()
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = with_bytes(
            sector=sectors[lba],
            offset=248,  # Logical Volume Contents Use
            data=make_long_ad(
                block=FILE_SET_BLOCK,
                size_bytes=2048,
                partition_reference=3,
            ),
        )
    with pytest.raises(
        DiscFormatError,
        match=r"^partition reference 3 has no partition map$",
    ):
        # It raises, so there is no result to use.
        _ = read_volume(make_sector_source(sectors))

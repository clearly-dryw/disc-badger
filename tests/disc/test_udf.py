# SPDX-License-Identifier: GPL-3.0-or-later
"""The UDF volume: tags, the anchor, and the volume descriptors."""

import logging

import pytest

from disc_badger.disc import DiscFormatError, UnreadError
from disc_badger.disc.udf import (
    Extent,
    Tag,
    TagIdentifier,
    UdfPartitionMetadata,
    UdfPartitionPhysical,
    UdfVolume,
    decode_dstring,
    parse_tag,
    read_anchor,
    read_volume,
)
from tests.fakes import (
    ANCHOR_LBAS,
    COMPRESSION_ID_16_BITS,
    LOGICAL_OFFSET,
    LOGICAL_VOLUME_IDENTIFIER,
    MAIN_SEQUENCE_LBA,
    PARTITION_FIRST_LBA,
    PARTITION_OFFSET,
    PARTITION_SECTOR_COUNT,
    RESERVE_SEQUENCE_LBA,
    SEQUENCE_SECTOR_COUNT,
    TERMINATING_OFFSET,
    UDF_SECTOR_COUNT,
    VOLUME_IDENTIFIER,
    SectorSourceFake,
    anchor,
    descriptor,
    dstring,
    logical_volume_descriptor,
    metadata_partition_map,
    partition_descriptor,
    terminating_descriptor,
    type_1_map,
    type_2_map,
    udf_sectors,
    volume_descriptor_pointer,
    with_bad_checksum,
    with_bad_crc,
    with_bytes,
)

# Where the anchor's copies are tried, in order, on a disc of UDF_SECTOR_COUNT:
# sector 256, the last sector, 256 before the last, then 512. Restated here on
# purpose, so a wrong one in the reader is caught.
ANCHOR_ORDER = [256, 1023, 767, 512]

MAIN_LOGICAL_LBA = MAIN_SEQUENCE_LBA + LOGICAL_OFFSET
RESERVE_LOGICAL_LBA = RESERVE_SEQUENCE_LBA + LOGICAL_OFFSET
PARTITION = UdfPartitionPhysical(
    number=0,
    first_lba=PARTITION_FIRST_LBA,
    sector_count=PARTITION_SECTOR_COUNT,
)
EXPECTED_VOLUME = UdfVolume(
    logical_volume_identifier=LOGICAL_VOLUME_IDENTIFIER,
    volume_identifier=VOLUME_IDENTIFIER,
    partitions=(PARTITION,),
)


def source_for(
    sectors: dict[int, bytes],
    unread: tuple[int, ...] = (),
) -> SectorSourceFake:
    """Return a source of UDF_SECTOR_COUNT sectors holding `sectors`."""
    return SectorSourceFake(
        sector_count=UDF_SECTOR_COUNT,
        sectors=sectors,
        unread=unread,
    )


################################################################################
# Text
################################################################################


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (dstring("MY_DISC", size_bytes=32), "MY_DISC"),
        (
            dstring(
                "Ünïcode 映画",
                size_bytes=32,
                compression_id=COMPRESSION_ID_16_BITS,
            ),
            "Ünïcode 映画",
        ),
        (bytes(32), ""),
        # An odd byte at the end of 16-bit text has no pair, so is left out.
        (b"\x10\x00A\x00" + bytes(27) + b"\x04", "A"),
        # A half of a UTF-16 pair can't be decoded.
        (b"\x10\xd8\x00\x00A" + bytes(26) + b"\x05", "\ufffdA"),
        # A Compression ID UDF doesn't define.
        (b"\x07AB" + bytes(28) + b"\x03", ""),
        # More bytes in use than the field holds: only the field is read.
        (b"\x08" + b"A" * 30 + b"\xff", "A" * 30),
    ],
    ids=[
        "8-bit",
        "16-bit",
        "empty",
        "odd byte",
        "half pair",
        "unknown compression",
        "length too large",
    ],
)
def test_decode_dstring(
    raw: bytes,
    text: str,
) -> None:
    assert decode_dstring(raw) == text


################################################################################
# Descriptor tags
################################################################################

TERMINATING_LBA = 35
TERMINATING = terminating_descriptor(TERMINATING_LBA)


def test_parse_tag_reads_a_valid_tag() -> None:
    assert parse_tag(TERMINATING, tag_location=TERMINATING_LBA) == Tag(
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


################################################################################
# The anchor
################################################################################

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
            "UDF Anchor Volume Descriptor Pointer in sector 256 has a bad CRC; "
            "used anyway"
        ),
    ]


def test_read_anchor_raises_when_no_copy_is_valid() -> None:
    sectors = {lba: with_bad_checksum(anchor(lba)) for lba in ANCHOR_LBAS}
    with pytest.raises(
        DiscFormatError,
        match="no UDF anchor in sectors 256, 1023, 767, 512",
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


################################################################################
# Volume descriptors
################################################################################


def test_read_volume_reads_the_main_sequence() -> None:
    source = source_for(udf_sectors())
    assert read_volume(source) == EXPECTED_VOLUME
    sequence_reads = [lba for lba, _ in source.reads if lba < ANCHOR_ORDER[0]]
    assert sequence_reads == list(
        range(MAIN_SEQUENCE_LBA, MAIN_SEQUENCE_LBA + TERMINATING_OFFSET + 1),
    )


def test_read_volume_uses_the_reserve_if_the_main_wasnt_read() -> None:
    source = source_for(udf_sectors(), unread=(MAIN_SEQUENCE_LBA,))
    assert read_volume(source) == EXPECTED_VOLUME


def test_read_volume_uses_the_prevailing_descriptor() -> None:
    # Of two Logical Volume Descriptors, the one with the higher number wins,
    # even when it comes first.
    sectors = udf_sectors()
    sectors[MAIN_LOGICAL_LBA] = logical_volume_descriptor(
        MAIN_LOGICAL_LBA,
        sequence_number=2,
    )
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    sectors[terminating_lba] = logical_volume_descriptor(
        terminating_lba,
        logical_volume_identifier="OLDER",
        sequence_number=1,
        block_size_bytes=4096,
    )
    sectors[terminating_lba + 1] = terminating_descriptor(terminating_lba + 1)
    assert read_volume(source_for(sectors)) == EXPECTED_VOLUME


@pytest.mark.parametrize(
    "identifier",
    [4, TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER],
    ids=["unlisted", "listed"],
)
def test_read_volume_skips_a_descriptor_it_doesnt_use(identifier: int) -> None:
    # 4 is an Implementation Use Volume Descriptor, which `TagIdentifier`
    # doesn't list.
    sectors = udf_sectors()
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    sectors[terminating_lba] = descriptor(
        identifier,
        tag_location=terminating_lba,
        body=b"",
    )
    sectors[terminating_lba + 1] = terminating_descriptor(terminating_lba + 1)
    source = source_for(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert (terminating_lba + 1, 1) in source.reads


def test_read_volume_follows_a_pointer_to_the_next_extent() -> None:
    sectors = udf_sectors()
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    next_lba = 100
    sectors[MAIN_LOGICAL_LBA] = volume_descriptor_pointer(
        MAIN_LOGICAL_LBA,
        next_lba=next_lba,
    )
    sectors[next_lba] = logical_volume_descriptor(next_lba)
    sectors[next_lba + 1] = terminating_descriptor(next_lba + 1)
    del sectors[terminating_lba]
    source = source_for(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert (next_lba, 1) in source.reads


def test_read_volume_stops_at_a_pointer_back() -> None:
    # A pointer back to the start of its own sequence, where a Terminating
    # Descriptor should be. The walk stops there, and keeps what it found.
    sectors = udf_sectors()
    terminating_lba = MAIN_SEQUENCE_LBA + TERMINATING_OFFSET
    sectors[terminating_lba] = volume_descriptor_pointer(
        terminating_lba,
        next_lba=MAIN_SEQUENCE_LBA,
    )
    source = source_for(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert source.reads.count((MAIN_SEQUENCE_LBA, 1)) == 1


def test_read_volume_stops_at_the_end_of_the_extent() -> None:
    # No Terminating Descriptor: the walk reads the extent's 16 sectors.
    sectors = udf_sectors()
    del sectors[MAIN_SEQUENCE_LBA + TERMINATING_OFFSET]
    source = source_for(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    last_read = MAIN_SEQUENCE_LBA + SEQUENCE_SECTOR_COUNT - 1
    assert (last_read, 1) in source.reads
    assert (last_read + 1, 1) not in source.reads


def test_read_volume_prefers_a_sequence_without_a_bad_crc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = udf_sectors()
    sectors[MAIN_LOGICAL_LBA] = with_bad_crc(sectors[MAIN_LOGICAL_LBA])
    source = source_for(sectors)
    assert read_volume(source) == EXPECTED_VOLUME
    assert (RESERVE_LOGICAL_LBA, 1) in source.reads
    assert not caplog.records


def test_read_volume_uses_a_bad_crc_rather_than_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sectors = udf_sectors()
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = with_bad_crc(sectors[lba])
    with caplog.at_level(logging.WARNING):
        assert read_volume(source_for(sectors)) == EXPECTED_VOLUME
    assert caplog.messages == [
        (
            "UDF Logical Volume Descriptor in sector "
            f"{MAIN_LOGICAL_LBA} has a bad CRC; used anyway"
        ),
    ]


def test_read_volume_needs_a_partition_descriptor_for_each_map() -> None:
    sectors = udf_sectors()
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        lba = first_lba + PARTITION_OFFSET
        sectors[lba] = partition_descriptor(lba, partition_number=1)
    with pytest.raises(
        DiscFormatError,
        match="no Partition Descriptor for partition 0",
    ):
        # It raises, so there is no result to use.
        _ = read_volume(source_for(sectors))


def test_read_volume_reports_unread_before_invalid() -> None:
    sectors = udf_sectors()
    del sectors[RESERVE_LOGICAL_LBA]
    source = source_for(sectors, unread=(MAIN_LOGICAL_LBA,))
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_volume(source)
    assert error_info.value.lba == MAIN_LOGICAL_LBA


def logical_volume_sectors(
    block_size_bytes: int = 2048,
    partition_maps: tuple[bytes, ...] = (type_1_map(),),
    map_table_size_bytes: int | None = None,
) -> dict[int, bytes]:
    """Return a volume whose two Logical Volume Descriptors are both these.

    The map table's length is the maps' unless `map_table_size_bytes` says
    otherwise.
    """
    sectors = udf_sectors()
    for lba in (MAIN_LOGICAL_LBA, RESERVE_LOGICAL_LBA):
        sectors[lba] = logical_volume_descriptor(
            lba,
            block_size_bytes=block_size_bytes,
            partition_maps=partition_maps,
        )
        if map_table_size_bytes is not None:
            sectors[lba] = with_bytes(
                sectors[lba],
                offset=264,  # Map Table Length
                data=map_table_size_bytes.to_bytes(
                    length=4, byteorder="little"
                ),
            )
    return sectors


@pytest.mark.parametrize(
    ("sectors", "message"),
    [
        (
            logical_volume_sectors(block_size_bytes=4096),
            "logical block size is not 2048",
        ),
        (
            logical_volume_sectors(
                partition_maps=(type_2_map("*UDF Virtual Partition"),),
            ),
            "unsupported partition type '*UDF Virtual Partition'",
        ),
        (
            logical_volume_sectors(
                partition_maps=(type_2_map("*UDF \x1b[2J"),),
            ),
            # An escape (1Bh) could change what the terminal shows.
            r"unsupported partition type '*UDF \x1b[2J'",
        ),
        (
            logical_volume_sectors(partition_maps=(bytes([3, 6, 0, 0, 0, 0]),)),
            "unsupported partition map type 3",
        ),
        (
            logical_volume_sectors(partition_maps=(bytes([1, 8]) + bytes(6),)),
            "Type 1 partition map is 8 bytes, not 6",
        ),
        (
            logical_volume_sectors(partition_maps=(bytes([2, 6, 0, 0, 0, 0]),)),
            "Type 2 partition map is 6 bytes, not 64",
        ),
        (
            logical_volume_sectors(map_table_size_bytes=4),
            "partition map 0 has a bad length",
        ),
        (
            logical_volume_sectors(partition_maps=(bytes([1, 0, 0, 0, 0, 0]),)),
            "partition map 0 has a bad length",
        ),
        (
            logical_volume_sectors(map_table_size_bytes=2048),
            "partition map table runs past its sector",
        ),
        (
            logical_volume_sectors(partition_maps=(type_1_map(),) * 17),
            "17 partition maps: at most 16 allowed",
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
        _ = read_volume(source_for(sectors))
    assert str(error_info.value) == message


def test_read_volume_reads_the_partitions_in_map_order() -> None:
    maps = (
        type_1_map(),
        metadata_partition_map(metadata_file_block=64, mirror_file_block=96),
        type_2_map("*UDF Sparable Partition"),
    )
    sectors = logical_volume_sectors(partition_maps=maps)
    assert read_volume(source_for(sectors)).partitions == (
        PARTITION,
        UdfPartitionMetadata(
            partition=PARTITION,
            metadata_file_block=64,
            mirror_file_block=96,
            mirror_has_own_copy=True,
        ),
        PARTITION,  # A sparable partition reads like a physical one.
    )


def test_read_volume_reads_a_mirror_without_its_own_copy() -> None:
    maps = (
        type_1_map(),
        metadata_partition_map(
            metadata_file_block=64,
            mirror_file_block=96,
            duplicate_metadata=False,
        ),
    )
    sectors = logical_volume_sectors(partition_maps=maps)
    metadata = read_volume(source_for(sectors)).partitions[1]
    assert isinstance(metadata, UdfPartitionMetadata)
    assert not metadata.mirror_has_own_copy


def test_read_volume_needs_a_partition_descriptor_for_a_metadata_map() -> None:
    maps = (
        type_1_map(),
        metadata_partition_map(
            metadata_file_block=64,
            mirror_file_block=96,
            partition_number=1,
        ),
    )
    sectors = logical_volume_sectors(partition_maps=maps)
    with pytest.raises(
        DiscFormatError,
        match="no Partition Descriptor for partition 1",
    ):
        # It raises, so there is no result to use.
        _ = read_volume(source_for(sectors))

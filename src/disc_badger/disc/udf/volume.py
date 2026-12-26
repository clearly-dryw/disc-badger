# SPDX-License-Identifier: GPL-3.0-or-later
"""The volume, read from its Volume Descriptor Sequences."""

from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.sector_source import (
    SECTOR_SIZE_BYTES,
    SectorSource,
    UnreadError,
)
from disc_badger.disc.udf.allocation_descriptor import (
    UdfExtentRecorded,
    parse_long_ad,
)
from disc_badger.disc.udf.anchor import read_anchor
from disc_badger.disc.udf.basic_types import (
    decode_dstring,
    parse_uint,
)
from disc_badger.disc.udf.descriptor_tag import (
    TagIdentifier,
    log_bad_crc,
)
from disc_badger.disc.udf.partition import (
    MAP_HEADER_SIZE_BYTES,
    MAP_LENGTH_BYTE,
    UdfPartition,
    parse_partition_map,
)
from disc_badger.disc.udf.volume_descriptor_sequence import (
    VolumeDescriptor,
    VolumeDescriptors,
    read_volume_descriptors,
)

# The Primary Volume Descriptor, from ECMA-167 part 3 section 10.1, figure 6::
#
#     bytes 0-15     Descriptor Tag
#     bytes 16-19    Volume Descriptor Sequence Number
#     bytes 20-23    Primary Volume Descriptor Number
#     bytes 24-55    Volume Identifier (a dstring)
#     bytes 56-57    Volume Sequence Number
#     bytes 58-59    Maximum Volume Sequence Number
#     bytes 60-61    Interchange Level
#     bytes 62-63    Maximum Interchange Level
#     bytes 64-67    Character Set List
#     bytes 68-71    Maximum Character Set List
#     bytes 72-199   Volume Set Identifier (a dstring)
#     bytes 200-263  Descriptor Character Set
#     bytes 264-327  Explanatory Character Set
#     bytes 328-335  Volume Abstract
#     bytes 336-343  Volume Copyright Notice
#     bytes 344-375  Application Identifier
#     bytes 376-387  Recording Date and Time
#     bytes 388-419  Implementation Identifier
#     bytes 420-483  Implementation Use
#     bytes 484-487  Predecessor Volume Descriptor Sequence Location
#     bytes 488-489  Flags
#     bytes 490-511  Reserved
_VOLUME_IDENTIFIER_BYTES = slice(24, 56)

# The Logical Volume Descriptor, from ECMA-167 part 3 section 10.6, figure 15::
#
#     bytes 0-15     Descriptor Tag
#     bytes 16-19    Volume Descriptor Sequence Number
#     bytes 20-83    Descriptor Character Set
#     bytes 84-211   Logical Volume Identifier (a dstring)
#     bytes 212-215  Logical Block Size (in bytes)
#     bytes 216-247  Domain Identifier
#     bytes 248-263  Logical Volume Contents Use (a long_ad: the File Set
#                    Descriptor's extent, UDF 2.60 section 2.2.4.4)
#     bytes 264-267  Map Table Length (MT_L, in bytes)
#     bytes 268-271  Number of Partition Maps
#     bytes 272-303  Implementation Identifier
#     bytes 304-431  Implementation Use
#     bytes 432-439  Integrity Sequence Extent
#     bytes 440-     Partition Maps (MT_L bytes)
#
# The Partition Maps field holds the maps back to back, as many as Number of
# Partition Maps says. Each is as long as its own Partition Map Length says, so
# a map is found only by stepping over the ones before it.
_LOGICAL_VOLUME_IDENTIFIER_BYTES = slice(84, 212)
_LOGICAL_BLOCK_SIZE_BYTES = slice(212, 216)
_LOGICAL_VOLUME_CONTENTS_USE_BYTES = slice(248, 264)
_MAP_TABLE_LENGTH_BYTES = slice(264, 268)
_NUMBER_OF_PARTITION_MAPS_BYTES = slice(268, 272)
_PARTITION_MAPS_OFFSET = 440

# Bound the partition maps read, as the disc is untrusted input. A DVD's volume
# typically has one map, and a Blu-ray's two: one for its physical partition,
# and one for its metadata partition. UDF 2.60 allows at most 3. Each of at most
# 2 partitions has a Type 1 or sparable map (section 2's table and section
# 2.2.9). A virtual or metadata partition adds one more (sections 2.2.8 and
# 2.2.10). Section 2.2.4.7 allows no other kinds. The limit allows over 5 times
# that.
_LVD_MAX_PARTITION_MAPS = 16


@dataclass(frozen=True)
class UdfVolume:
    """What a UDF volume's descriptors say about it.

    Attributes:
        logical_volume_identifier: The name the Logical Volume Descriptor gives
            it; empty if none.
        volume_identifier: The name the Primary Volume Descriptor gives it;
            empty if none.
        partitions: Its partitions, in the order its partition maps list them. A
            file's location names a partition by its index here, its partition
            reference. A partition is one of two kinds, which find a block
            differently:

            - `UdfPartitionPhysical`: a run of sectors, holding the block at the
              sector that far into it.
            - `UdfPartitionMetadata`: the blocks of a file held in a physical
              partition, found through that file's File Entry.
        file_set_extent: Where its File Set Descriptor is: the descriptor of its
            files.
    """

    logical_volume_identifier: str
    volume_identifier: str  # As ECMA-167 calls it, without "Primary"
    partitions: tuple[UdfPartition, ...]
    file_set_extent: UdfExtentRecorded


def _parse_partition_maps(
    lvd: bytes,
    partition_descriptors: dict[int, VolumeDescriptor],
) -> tuple[UdfPartition, ...]:
    """Return the partitions the maps in `lvd` name, in the maps' order.

    Args:
        lvd: A Logical Volume Descriptor's sector.
        partition_descriptors: The volume's Partition Descriptors, by partition
            number.

    Raises:
        DiscFormatError: If the map table holds too many maps or runs past its
            sector, or a map runs past the table, is a kind this reader doesn't
            support, is the wrong size for its type, or names a partition no
            Partition Descriptor describes.
    """
    # Check the map table fits in the descriptor's sector.
    map_count = parse_uint(lvd[_NUMBER_OF_PARTITION_MAPS_BYTES])
    if map_count > _LVD_MAX_PARTITION_MAPS:
        message = (
            f"the LOGICAL_VOLUME_DESCRIPTOR lists {map_count} partition maps "
            f"(at most {_LVD_MAX_PARTITION_MAPS} allowed)"
        )
        raise DiscFormatError(message)
    table_end = _PARTITION_MAPS_OFFSET + parse_uint(
        lvd[_MAP_TABLE_LENGTH_BYTES],
    )
    if table_end > len(lvd):
        raise DiscFormatError("partition map table runs past its sector")

    # Walk the maps, each starting where the one before it ended.
    partitions: list[UdfPartition] = []
    map_offset = _PARTITION_MAPS_OFFSET
    for index in range(map_count):
        length_offset = map_offset + MAP_LENGTH_BYTE
        map_size_bytes = lvd[length_offset] if length_offset < table_end else 0
        map_end = map_offset + map_size_bytes
        if map_size_bytes < MAP_HEADER_SIZE_BYTES or map_end > table_end:
            message = f"partition map {index} has a bad length"
            raise DiscFormatError(message)
        partitions.append(
            parse_partition_map(
                partition_map=lvd[map_offset:map_end],
                partition_descriptors=partition_descriptors,
            ),
        )
        map_offset = map_end
    return tuple(partitions)


def _parse_volume(volume_descriptors: VolumeDescriptors) -> UdfVolume:
    """Return the volume the descriptors describe.

    Args:
        volume_descriptors: The descriptors read from one sequence.

    Raises:
        UnreadError: If part of their sequence wasn't read.
        DiscFormatError: If the sequence lacks a descriptor the volume needs, or
            holds an invalid one.
    """
    # Check the sequence was read whole, and has a Logical Volume Descriptor.
    if volume_descriptors.unread_lba is not None:
        raise UnreadError(volume_descriptors.unread_lba)
    if volume_descriptors.logical is None:
        name = TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR.name
        raise DiscFormatError(f"no {name}")
    lvd = volume_descriptors.logical.data

    # Check the volume uses the sectors' size for its blocks.
    block_size_bytes = parse_uint(lvd[_LOGICAL_BLOCK_SIZE_BYTES])
    if block_size_bytes != SECTOR_SIZE_BYTES:
        message = (
            f"logical block size is {block_size_bytes} bytes "
            f"({SECTOR_SIZE_BYTES} bytes required)"
        )
        raise DiscFormatError(message)

    # Read the partitions the volume's maps name, each from its Partition
    # Descriptor.
    partitions = _parse_partition_maps(
        lvd=lvd,
        partition_descriptors=volume_descriptors.partitions,
    )

    # Find the File Set Descriptor, in one of those partitions.
    file_set_extent = parse_long_ad(
        long_ad=lvd[_LOGICAL_VOLUME_CONTENTS_USE_BYTES],
        partitions=partitions,
    )

    primary = volume_descriptors.primary
    return UdfVolume(
        logical_volume_identifier=decode_dstring(
            lvd[_LOGICAL_VOLUME_IDENTIFIER_BYTES],
        ),
        volume_identifier=(
            decode_dstring(primary.data[_VOLUME_IDENTIFIER_BYTES])
            if primary is not None
            else ""
        ),
        partitions=partitions,
        file_set_extent=file_set_extent,
    )


def read_volume(source: SectorSource) -> UdfVolume:
    """Return what the disc's UDF volume descriptors say about it.

    Use the main Volume Descriptor Sequence if it can be used whole, or the
    reserve if it can't; one with a bad CRC is used only if no other can be.

    Args:
        source: The disc's sectors.

    Raises:
        UnreadError: If no copy of the anchor could be read, or no sequence can
            be used and part of one wasn't read.
        DiscFormatError: If no anchor is found where its copies may be, or no
            sequence can be used and every part of them was read.
    """
    # Read the anchor, which says where the Volume Descriptor Sequences start:
    # the main one, and the reserve if recorded.
    volume_descriptor_sequence_extents = read_anchor(source)

    # Read the volume from each sequence the anchor gives, and return the first
    # with no bad CRCs.
    bad_crc_sequences: list[tuple[VolumeDescriptors, UdfVolume]] = []
    failures: list[UnreadError | DiscFormatError] = []
    for extent in volume_descriptor_sequence_extents:
        # Read the sequence's volume. If it can't be used, skip it, retaining
        # why, to report if no sequence can be.
        volume_descriptors = read_volume_descriptors(
            source=source,
            first_extent=extent,
        )
        try:
            volume = _parse_volume(volume_descriptors)
        except (UnreadError, DiscFormatError) as error:
            failures.append(error)
            continue

        # Skip a sequence with bad CRCs: the two are copies of each other, so
        # the other may have none. Retain it to fall back on if not.
        if volume_descriptors.find_bad_crc_descriptors():
            bad_crc_sequences.append((volume_descriptors, volume))
            continue

        # Every check passed: use this volume.
        return volume

    # No sequence is free of bad CRCs. If none could be used at all, raise,
    # reporting the first sector that couldn't be read, as another attempt might
    # read it, or the first format error if every sector was read.
    if not bad_crc_sequences:
        unread = [error for error in failures if isinstance(error, UnreadError)]
        raise unread[0] if unread else failures[0]

    # Every sequence that could be used has bad CRCs: use the first one's volume
    # rather than discard it, and log each bad CRC. A bad CRC doesn't mean a
    # read failed: the drive's error correction passed, so the disc was likely
    # made wrongly, or is a crafted copy.
    volume_descriptors, volume = bad_crc_sequences[0]
    for descriptor in volume_descriptors.find_bad_crc_descriptors():
        log_bad_crc(
            identifier=descriptor.identifier,
            descriptor_location=f"sector {descriptor.lba}",
        )
    return volume

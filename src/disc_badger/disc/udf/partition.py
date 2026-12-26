# SPDX-License-Identifier: GPL-3.0-or-later
"""The partitions a volume's files are in."""

from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES
from disc_badger.disc.udf.basic_types import (
    parse_entity_identifier,
    parse_uint,
)
from disc_badger.disc.udf.descriptor_tag import TagIdentifier
from disc_badger.disc.udf.volume_descriptor_sequence import VolumeDescriptor

# The Partition Descriptor, from ECMA-167 part 3 section 10.5, figure 11::
#
#     bytes 0-15     Descriptor Tag
#     bytes 16-19    Volume Descriptor Sequence Number
#     bytes 20-21    Partition Flags
#     bytes 22-23    Partition Number
#     bytes 24-55    Partition Contents
#     bytes 56-183   Partition Contents Use
#     bytes 184-187  Access Type
#     bytes 188-191  Partition Starting Location (its first sector)
#     bytes 192-195  Partition Length (in sectors)
#     bytes 196-227  Implementation Identifier
#     bytes 228-355  Implementation Use
#     bytes 356-511  Reserved
_PARTITION_STARTING_LOCATION_BYTES = slice(188, 192)
_PARTITION_LENGTH_BYTES = slice(192, 196)

# Every partition map starts with its type and its length in bytes, from
# ECMA-167 part 3 section 10.7.1, figure 16. A Type 1 Partition Map names a
# partition on the disc, from section 10.7.2, figure 18::
#
#     byte 0     Partition Map Type (1)
#     byte 1     Partition Map Length (6)
#     bytes 2-3  Volume Sequence Number
#     bytes 4-5  Partition Number
#
# A Type 2 Partition Map names one in a way ECMA-167 leaves to others. UDF 2.60
# sections 2.2.8 to 2.2.10 define three kinds, each laid out this way, with
# fields of its own after the Partition Number::
#
#     byte 0       Partition Map Type (2)
#     byte 1       Partition Map Length (64)
#     bytes 2-3    Reserved 1
#     bytes 4-35   Partition Type Identifier (an EntityID naming the kind)
#     bytes 36-37  Volume Sequence Number
#     bytes 38-39  Partition Number
#     bytes 40-63  the kind's own fields
#
# A Metadata Partition Map fills those fields this way, from UDF 2.60 section
# 2.2.10::
#
#     bytes 40-43  Metadata File Location (a block of the partition numbered)
#     bytes 44-47  Metadata Mirror File Location (likewise)
#     bytes 48-51  Metadata Bitmap File Location
#     bytes 52-55  Allocation Unit Size (in blocks)
#     bytes 56-57  Alignment Unit Size (in blocks)
#     byte 58      Flags
#                  bits 7-1: reserved
#                  bit 0: Duplicate Metadata Flag (0: the mirror file lists the
#                         metadata file's own sectors; 1: it has its own copy)
#     bytes 59-63  Reserved 2
_MAP_TYPE_BYTE = 0
MAP_LENGTH_BYTE = 1
MAP_HEADER_SIZE_BYTES = 2
_MAP_TYPE_1 = 1
_MAP_TYPE_1_SIZE_BYTES = 6
_MAP_TYPE_1_PARTITION_NUMBER_BYTES = slice(4, 6)
_MAP_TYPE_2 = 2
_MAP_TYPE_2_SIZE_BYTES = 64
_MAP_TYPE_2_IDENTIFIER_BYTES = slice(4, 36)
_MAP_TYPE_2_PARTITION_NUMBER_BYTES = slice(38, 40)
_METADATA_FILE_LOCATION_BYTES = slice(40, 44)
_METADATA_MIRROR_FILE_LOCATION_BYTES = slice(44, 48)
_METADATA_FLAGS_BYTE = 58
_DUPLICATE_METADATA_FLAG = 0x01

# The Type 2 kinds this reader supports: pressed video discs use the metadata
# partition, and a sparable partition reads like an ordinary one, as pressed
# discs have no defects to remap. The third kind, a virtual partition, is for
# discs written a little at a time.
_METADATA_PARTITION_IDENTIFIER = "*UDF Metadata Partition"
_SPARABLE_PARTITION_IDENTIFIER = "*UDF Sparable Partition"

# A block is a sector: `_parse_volume` refuses a volume whose blocks are any
# other size.
BLOCK_SIZE_BYTES = SECTOR_SIZE_BYTES


@dataclass(frozen=True)
class UdfPartitionPhysical:
    """A partition that is a run of the disc's sectors.

    Its block b is sector `first_lba + b`.

    Attributes:
        number: Its partition number, which its map and Partition Descriptor
            share.
        first_lba: The sector it starts at: its block 0.
        sector_count: How many sectors it has.
    """

    number: int
    first_lba: int
    sector_count: int


@dataclass(frozen=True)
class UdfPartitionMetadata:
    """A metadata partition: one whose blocks are those of the metadata file.

    Its block m is the m-th block of the metadata file, whose File Entry is in
    `physical_partition`. The mirror file maps the same blocks, so it can stand
    in where the metadata file can't be read.

    Attributes:
        physical_partition: The partition holding the metadata file and its
            mirror.
        metadata_file_block: The block of `physical_partition` holding the
            metadata file's File Entry.
        mirror_file_block: The block of `physical_partition` holding the mirror
            file's File Entry.
        mirror_has_own_copy: Whether the mirror file's data is a copy in other
            sectors. If not, the mirror file lists the metadata file's own
            sectors, and only its File Entry is a second copy.
    """

    physical_partition: UdfPartitionPhysical
    metadata_file_block: int
    mirror_file_block: int
    mirror_has_own_copy: bool


type UdfPartition = UdfPartitionPhysical | UdfPartitionMetadata
"""A partition of either kind; `UdfVolume.partitions` says how each finds a
block."""


@dataclass(frozen=True)
class UdfBlockAddress:
    """Where a block is: which partition, and how far into it.

    Attributes:
        partition: The partition holding the block.
        block: The block's number in the partition, from 0.
    """

    partition: UdfPartition
    block: int


def _parse_partition(
    number: int,
    partition_descriptors: dict[int, VolumeDescriptor],
) -> UdfPartitionPhysical:
    """Return the partition with this number, from its Partition Descriptor.

    Args:
        number: The partition's number.
        partition_descriptors: The volume's Partition Descriptors, by partition
            number.

    Raises:
        DiscFormatError: If no descriptor has the number.
    """
    descriptor = partition_descriptors.get(number)
    if descriptor is None:
        name = TagIdentifier.PARTITION_DESCRIPTOR.name
        raise DiscFormatError(f"no {name} for partition {number}")
    return UdfPartitionPhysical(
        number=number,
        first_lba=parse_uint(
            descriptor.data[_PARTITION_STARTING_LOCATION_BYTES],
        ),
        sector_count=parse_uint(descriptor.data[_PARTITION_LENGTH_BYTES]),
    )


def parse_partition_map(
    partition_map: bytes,
    partition_descriptors: dict[int, VolumeDescriptor],
) -> UdfPartition:
    """Return the partition a partition map names.

    Args:
        partition_map: The map, as long as its own Partition Map Length says.
        partition_descriptors: The volume's Partition Descriptors, by partition
            number.

    Raises:
        DiscFormatError: If the map is a kind this reader doesn't support, is
            the wrong size for its type, or names a partition no Partition
            Descriptor describes.
    """
    # A Type 1 map names a partition on the disc by its number.
    map_type = partition_map[_MAP_TYPE_BYTE]
    size_bytes = len(partition_map)
    if map_type == _MAP_TYPE_1:
        if size_bytes != _MAP_TYPE_1_SIZE_BYTES:
            message = (
                f"Type 1 partition map is {size_bytes} bytes "
                f"({_MAP_TYPE_1_SIZE_BYTES} bytes required)"
            )
            raise DiscFormatError(message)
        number = parse_uint(partition_map[_MAP_TYPE_1_PARTITION_NUMBER_BYTES])
        return _parse_partition(
            number=number,
            partition_descriptors=partition_descriptors,
        )

    # Every other map must be a Type 2 map, of a Type 2 map's size.
    if map_type != _MAP_TYPE_2:
        raise DiscFormatError(f"unsupported partition map type {map_type}")
    if size_bytes != _MAP_TYPE_2_SIZE_BYTES:
        message = (
            f"Type 2 partition map is {size_bytes} bytes "
            f"({_MAP_TYPE_2_SIZE_BYTES} bytes required)"
        )
        raise DiscFormatError(message)

    # Check the map is of a kind this reader supports, then read the partition
    # it numbers.
    identifier = parse_entity_identifier(
        partition_map[_MAP_TYPE_2_IDENTIFIER_BYTES],
    )
    if identifier not in (
        _METADATA_PARTITION_IDENTIFIER,
        _SPARABLE_PARTITION_IDENTIFIER,
    ):
        # The identifier is from the disc, so `!a` escapes anything unsafe to
        # show.
        message = f"unsupported partition type {identifier!a}"
        raise DiscFormatError(message)
    number = parse_uint(partition_map[_MAP_TYPE_2_PARTITION_NUMBER_BYTES])
    partition = _parse_partition(
        number=number,
        partition_descriptors=partition_descriptors,
    )

    # A sparable partition reads like a physical one, as pressed discs have no
    # defects to remap.
    if identifier == _SPARABLE_PARTITION_IDENTIFIER:
        return partition

    # A metadata partition's blocks are those of the metadata file, which the
    # partition the map numbers holds.
    flags = partition_map[_METADATA_FLAGS_BYTE]
    return UdfPartitionMetadata(
        physical_partition=partition,
        metadata_file_block=parse_uint(
            partition_map[_METADATA_FILE_LOCATION_BYTES],
        ),
        mirror_file_block=parse_uint(
            partition_map[_METADATA_MIRROR_FILE_LOCATION_BYTES],
        ),
        mirror_has_own_copy=bool(flags & _DUPLICATE_METADATA_FLAG),
    )


def describe_block(address: UdfBlockAddress) -> str:
    """Return where a block is, in words, for a message.

    Args:
        address: The block's address.
    """
    partition = address.partition
    if isinstance(partition, UdfPartitionMetadata):
        return f"block {address.block} of the metadata partition"
    return f"block {address.block} of partition {partition.number}"


def find_partition(
    partitions: tuple[UdfPartition, ...],
    reference: int,
) -> UdfPartition:
    """Return the partition a partition reference names.

    Args:
        partitions: The volume's partitions, by partition reference number.
        reference: The partition reference number, an index into the volume's
            partition maps.

    Raises:
        DiscFormatError: If the volume has no partition map at that index.
    """
    if reference >= len(partitions):
        message = f"partition reference {reference} has no partition map"
        raise DiscFormatError(message)
    return partitions[reference]


def find_physical_lba(
    partition: UdfPartitionPhysical,
    block: int,
    block_count: int,
) -> int:
    """Return the sector holding block `block` of a physical partition.

    Args:
        partition: The partition.
        block: The block's number in the partition.
        block_count: How many blocks from there the caller needs.

    Raises:
        DiscFormatError: If the partition doesn't hold all `block_count` blocks
            from there.
    """
    last_block = block + block_count - 1
    if last_block >= partition.sector_count:
        message = f"block {last_block} is outside partition {partition.number}"
        raise DiscFormatError(message)
    return partition.first_lba + block

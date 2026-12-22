# SPDX-License-Identifier: GPL-3.0-or-later
"""Allocation descriptors: the extents of a file's data, in partitions."""

import math
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.udf.basic_types import parse_uint
from disc_badger.disc.udf.partition import (
    BLOCK_SIZE_BYTES,
    UdfBlockAddress,
    UdfPartition,
    find_partition,
)

# A long_ad, from ECMA-167 part 4 section 14.14.2, figure 43. Its location is an
# lb_addr, from section 7.1, figure 1::
#
#     bytes 0-3    Extent Length
#                  bits 31-30: the extent's type
#                  bits 29-0: its length, in bytes
#     bytes 4-7    Logical Block Number (the extent's first block)
#     bytes 8-9    Partition Reference Number
#     bytes 10-15  Implementation Use
#
# A short_ad, from section 14.14.1, figure 41, is the first 8 bytes alone.
#
# The extent's type, from section 14.14.1.1, figure 42::
#
#     0  recorded and allocated
#     1  not recorded but allocated
#     2  not recorded and not allocated
#     3  the next extent of allocation descriptors
_AD_EXTENT_LENGTH_BYTES = slice(0, 4)
_AD_BLOCK_BYTES = slice(4, 8)
_AD_PARTITION_REFERENCE_BYTES = slice(8, 10)
_SHORT_AD_SIZE_BYTES = 8
_LONG_AD_SIZE_BYTES = 16
_EXTENT_TYPE_SHIFT = 30
_EXTENT_LENGTH_MASK = (1 << _EXTENT_TYPE_SHIFT) - 1
_EXTENT_TYPE_RECORDED = 0
_EXTENT_TYPE_NEXT_DESCRIPTORS = 3

# The ways a File Entry gives its data's extents. ext_ads (2) are left out: UDF
# 2.60 section 2.3.10 offers only short_ads and long_ads.
_ALLOCATION_SHORT_ADS = 0
_ALLOCATION_LONG_ADS = 1
ALLOCATION_EMBEDDED = 3
ALLOCATION_DESCRIPTOR_SIZES_BYTES = {
    _ALLOCATION_SHORT_ADS: _SHORT_AD_SIZE_BYTES,
    _ALLOCATION_LONG_ADS: _LONG_AD_SIZE_BYTES,
}


@dataclass(frozen=True)
class UdfExtentRecorded:
    """A run of blocks recorded in a partition.

    It holds part of a file's data, or a sequence of descriptors.

    Attributes:
        address: Where its first block is.
        size_bytes: How many bytes it holds, which may end partway through a
            block.
    """

    address: UdfBlockAddress
    size_bytes: int

    @property
    def block_count(self) -> int:
        """How many blocks it uses, the last perhaps only in part."""
        return math.ceil(self.size_bytes / BLOCK_SIZE_BYTES)


@dataclass(frozen=True)
class UdfExtentUnrecorded:
    """Part of a file's data that isn't recorded, which reads as zeros.

    Attributes:
        size_bytes: How many bytes it holds.
    """

    size_bytes: int


@dataclass(frozen=True)
class UdfExtentEmbedded:
    """A file's data recorded in its File Entry, in place of extents.

    Attributes:
        data: The data, which may run on past the file's end.
    """

    data: bytes

    @property
    def size_bytes(self) -> int:
        """How many bytes it holds."""
        return len(self.data)


type UdfExtent = UdfExtentRecorded | UdfExtentUnrecorded | UdfExtentEmbedded
"""Part of a file's data, of any kind; `UdfFileEntry.extents` says how each is
read."""


@dataclass(frozen=True)
class AllocationDescriptors:
    """The extents one list of allocation descriptors gives.

    Attributes:
        extents: The extents of the file's data, in order.
        next_extent: Where the list continues, in an Allocation Extent
            Descriptor; None if it ends here.
    """

    extents: tuple[UdfExtentRecorded | UdfExtentUnrecorded, ...]
    next_extent: UdfExtentRecorded | None


def parse_long_ad(
    long_ad: bytes,
    partitions: tuple[UdfPartition, ...],
) -> UdfExtentRecorded:
    """Return the extent a long_ad gives, whatever its type says.

    Args:
        long_ad: The long_ad's 16 bytes.
        partitions: The volume's partitions, by partition reference number.

    Raises:
        DiscFormatError: If it names a partition the volume doesn't have.
    """
    reference = parse_uint(long_ad[_AD_PARTITION_REFERENCE_BYTES])
    extent_length = parse_uint(long_ad[_AD_EXTENT_LENGTH_BYTES])
    return UdfExtentRecorded(
        address=UdfBlockAddress(
            partition=find_partition(
                partitions=partitions,
                reference=reference,
            ),
            block=parse_uint(long_ad[_AD_BLOCK_BYTES]),
        ),
        size_bytes=extent_length & _EXTENT_LENGTH_MASK,
    )


def parse_allocation_descriptors(
    descriptors: bytes,
    allocation_type: int,
    partition: UdfPartition,
    partitions: tuple[UdfPartition, ...],
    descriptor_location: str,
) -> AllocationDescriptors:
    """Return the extents a list of short_ads or long_ads gives.

    Args:
        descriptors: The list's bytes.
        allocation_type: How the list is recorded, as a File Entry's ICB Tag
            says: short_ads or long_ads, a key of
            `ALLOCATION_DESCRIPTOR_SIZES_BYTES`.
        partition: The partition holding the list, where a short_ad's extent is.
        partitions: The volume's partitions, by partition reference number.
        descriptor_location: Where the descriptor holding the list is, such as
            "block 10 of partition 0", for messages.

    Raises:
        DiscFormatError: If the list ends partway through a descriptor, or a
            long_ad names a partition the volume doesn't have.
    """
    # Check the list holds whole descriptors.
    descriptor_size_bytes = ALLOCATION_DESCRIPTOR_SIZES_BYTES[allocation_type]
    if len(descriptors) % descriptor_size_bytes:
        message = (
            f"allocation descriptors in {descriptor_location} end partway "
            "through one"
        )
        raise DiscFormatError(message)

    # Read the descriptors in order, until one of length 0 ends the list or one
    # gives the next extent of descriptors.
    extents: list[UdfExtentRecorded | UdfExtentUnrecorded] = []
    for offset in range(0, len(descriptors), descriptor_size_bytes):
        descriptor = descriptors[offset : offset + descriptor_size_bytes]
        extent_length = parse_uint(descriptor[_AD_EXTENT_LENGTH_BYTES])
        extent_type = extent_length >> _EXTENT_TYPE_SHIFT
        size_bytes = extent_length & _EXTENT_LENGTH_MASK
        if size_bytes == 0:
            break

        # An extent that isn't recorded has no blocks, so reads as zeros.
        if extent_type not in (
            _EXTENT_TYPE_RECORDED,
            _EXTENT_TYPE_NEXT_DESCRIPTORS,
        ):
            extents.append(UdfExtentUnrecorded(size_bytes=size_bytes))
            continue

        # Find the extent's blocks: a long_ad names their partition, and a
        # short_ad's are in the list's own.
        extent_partition = (
            find_partition(
                partitions=partitions,
                reference=parse_uint(descriptor[_AD_PARTITION_REFERENCE_BYTES]),
            )
            if allocation_type == _ALLOCATION_LONG_ADS
            else partition
        )
        extent = UdfExtentRecorded(
            address=UdfBlockAddress(
                partition=extent_partition,
                block=parse_uint(descriptor[_AD_BLOCK_BYTES]),
            ),
            size_bytes=size_bytes,
        )
        if extent_type == _EXTENT_TYPE_NEXT_DESCRIPTORS:
            return AllocationDescriptors(
                extents=tuple(extents),
                next_extent=extent,
            )
        extents.append(extent)
    return AllocationDescriptors(extents=tuple(extents), next_extent=None)

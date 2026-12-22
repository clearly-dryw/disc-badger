# SPDX-License-Identifier: GPL-3.0-or-later
"""Volume Descriptor Sequences, read for the volume's descriptors."""

# Reading a sequence is a walk: one sector at a time from the start of its
# extent, keeping the descriptors the volume is read from. A Volume Descriptor
# Pointer continues the walk in another extent, and a Terminating Descriptor
# ends it.

from dataclasses import dataclass, field

from disc_badger.disc.sector_source import SectorSource, UnreadError
from disc_badger.disc.udf.basic_types import parse_uint
from disc_badger.disc.udf.descriptor_tag import TagIdentifier, parse_tag
from disc_badger.disc.udf.extent import Extent, parse_extent

# The sequence number that decides which version prevails is the Volume
# Descriptor Sequence Number, at bytes 16-19 of every descriptor in a sequence
# (ECMA-167 part 3 section 8.4.3).
_SEQUENCE_NUMBER_BYTES = slice(16, 20)

# Bound the walk through one sequence, as the disc is untrusted input. A
# sequence is typically recorded in one extent of 16 sectors, the fewest UDF
# 2.60 allows (section 2's table). It holds a few descriptors, then a
# Terminating Descriptor. The standards don't bound its length, as it may
# continue in any number of extents (ECMA-167 part 3 section 8.4.2). These
# limits allow 16 times the usual sectors, and 9 extents.
_SEQUENCE_MAX_SECTORS = 256
_SEQUENCE_MAX_POINTERS = 8

# The Volume Descriptor Pointer, from ECMA-167 part 3 section 10.3, figure 9::
#
#     bytes 0-15    Descriptor Tag
#     bytes 16-19   Volume Descriptor Sequence Number
#     bytes 20-27   Next Volume Descriptor Sequence Extent (length 0: none)
#     bytes 28-511  Reserved
_NEXT_EXTENT_OFFSET = 20

# The kinds of volume descriptor a walk uses: those the volume is read from, and
# those that continue or end the walk.
_VOLUME_DESCRIPTOR_IDENTIFIERS = frozenset(
    {
        TagIdentifier.PRIMARY_VOLUME_DESCRIPTOR,
        TagIdentifier.PARTITION_DESCRIPTOR,
        TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR,
        TagIdentifier.VOLUME_DESCRIPTOR_POINTER,
        TagIdentifier.TERMINATING_DESCRIPTOR,
    },
)

# A Partition Descriptor's Partition Number, at bytes 22-23 (ECMA-167 part 3
# section 10.5, figure 11), says which partition it describes.
_PARTITION_NUMBER_BYTES = slice(22, 24)


@dataclass(frozen=True)
class VolumeDescriptor:
    """One volume descriptor kept from a sequence.

    Attributes:
        identifier: What the descriptor is.
        lba: The sector it was read from.
        sequence_number: Its Volume Descriptor Sequence Number; the higher
            version prevails.
        data: The whole sector, tag included.
        bad_crc: Whether its CRC is wrong.
    """

    identifier: TagIdentifier
    lba: int
    sequence_number: int
    data: bytes
    bad_crc: bool


@dataclass
class VolumeDescriptors:
    """The descriptors read from one Volume Descriptor Sequence.

    Attributes:
        primary: The prevailing Primary Volume Descriptor; None if there was
            none.
        logical: The prevailing Logical Volume Descriptor; None if there was
            none.
        partitions: The prevailing Partition Descriptors, by partition number.
        unread_lba: The first sector that couldn't be read, which ended the
            reading; None if every sector the reading came to was read.
    """

    primary: VolumeDescriptor | None = None
    logical: VolumeDescriptor | None = None
    partitions: dict[int, VolumeDescriptor] = field(
        default_factory=dict[int, VolumeDescriptor],
    )
    unread_lba: int | None = None

    def find_bad_crc_descriptors(self) -> list[VolumeDescriptor]:
        """Return which of the prevailing descriptors have a wrong CRC."""
        kept = [self.primary, self.logical, *self.partitions.values()]
        return [
            descriptor
            for descriptor in kept
            if descriptor is not None and descriptor.bad_crc
        ]


def _prevails(
    descriptor: VolumeDescriptor,
    kept: VolumeDescriptor | None,
) -> bool:
    """Return whether a descriptor replaces the copy kept so far.

    Args:
        descriptor: The descriptor just read.
        kept: The copy kept so far; None if there is none.
    """
    return kept is None or descriptor.sequence_number > kept.sequence_number


def _keep(
    volume_descriptors: VolumeDescriptors,
    descriptor: VolumeDescriptor,
) -> None:
    """Keep a descriptor among those found, if it prevails over the one kept.

    Args:
        volume_descriptors: The descriptors found so far, changed in place.
        descriptor: The descriptor just read.
    """
    if descriptor.identifier == TagIdentifier.PRIMARY_VOLUME_DESCRIPTOR:
        if _prevails(descriptor=descriptor, kept=volume_descriptors.primary):
            volume_descriptors.primary = descriptor
    elif descriptor.identifier == TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR:
        if _prevails(descriptor=descriptor, kept=volume_descriptors.logical):
            volume_descriptors.logical = descriptor
    elif descriptor.identifier == TagIdentifier.PARTITION_DESCRIPTOR:
        number = parse_uint(descriptor.data[_PARTITION_NUMBER_BYTES])
        if _prevails(
            descriptor=descriptor,
            kept=volume_descriptors.partitions.get(number),
        ):
            volume_descriptors.partitions[number] = descriptor


def read_volume_descriptors(
    source: SectorSource,
    first_extent: Extent,
) -> VolumeDescriptors:
    """Return the descriptors of the sequence that starts at `first_extent`.

    Reading ends at a Terminating Descriptor, at the end of the extents, at a
    pointer back to an extent already read, or at a sector that can't be read.

    Args:
        source: The disc's sectors.
        first_extent: The sequence's first extent, as the anchor gives it.
    """
    volume_descriptors = VolumeDescriptors()
    followed_extent_lbas = {first_extent.lba}
    pointers_followed = 0
    lba = first_extent.lba
    end_lba = first_extent.lba + first_extent.sector_count
    for _ in range(_SEQUENCE_MAX_SECTORS):
        # If the extent has another sector, read it.
        if lba >= end_lba:
            break
        try:
            sector = source.read(lba=lba, count=1)
        except UnreadError as error:
            volume_descriptors.unread_lba = error.lba
            break

        # Skip a sector that isn't a descriptor the walk uses: one with no valid
        # tag, or of another kind.
        tag = parse_tag(descriptor_bytes=sector, tag_location=lba)
        if tag is None or tag.identifier not in _VOLUME_DESCRIPTOR_IDENTIFIERS:
            lba += 1
            continue

        # Stop at the end of the sequence.
        if tag.identifier == TagIdentifier.TERMINATING_DESCRIPTOR:
            break

        # At a pointer to the next extent, follow it. If it leads back, or
        # `_SEQUENCE_MAX_POINTERS` have been followed, stop.
        if tag.identifier == TagIdentifier.VOLUME_DESCRIPTOR_POINTER:
            next_extent = parse_extent(
                descriptor_bytes=sector,
                offset=_NEXT_EXTENT_OFFSET,
            )
            if (
                pointers_followed == _SEQUENCE_MAX_POINTERS
                or next_extent.lba in followed_extent_lbas
            ):
                break
            pointers_followed += 1
            followed_extent_lbas.add(next_extent.lba)
            lba = next_extent.lba
            end_lba = next_extent.lba + next_extent.sector_count
            continue

        # If the volume is read from the descriptor, and it prevails over the
        # one kept, keep it.
        _keep(
            volume_descriptors=volume_descriptors,
            descriptor=VolumeDescriptor(
                identifier=TagIdentifier(tag.identifier),
                lba=lba,
                sequence_number=parse_uint(sector[_SEQUENCE_NUMBER_BYTES]),
                data=sector,
                bad_crc=tag.bad_crc,
            ),
        )
        lba += 1
    return volume_descriptors

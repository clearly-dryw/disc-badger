# SPDX-License-Identifier: GPL-3.0-or-later
"""The UDF file system's volume, read from untrusted sectors.

`read_volume` finds the volume through its anchor and reads the descriptors that
describe it, using another copy of each where one can't be used.
"""

# DVDs and Blu-rays keep their files in UDF, the Universal Disk Format. Its
# structures are defined in ECMA-167, and the UDF specification narrows them
# down. Every integer in them is little-endian.
#
# The standards' terms this file uses:
#
# - Descriptor: a record on the disc describing part of the file system, such as
#   where the volume's parts are, what the volume is called, or where a file's
#   data is. Following descriptors from one to the next is how a reader finds
#   the files. Each is usually one sector long, and starts with a tag saying
#   what kind it is, which also lets a reader check it was recorded correctly.
# - Extent: a run of consecutive sectors, given by the LBA of its first sector
#   and how many bytes it holds. It's how a descriptor says where something else
#   is, such as a sequence of descriptors or a piece of a file's data.
# - Anchor: the Anchor Volume Descriptor Pointer, a descriptor at a fixed LBA,
#   so a reader can find it knowing nothing else about the disc. A disc records
#   it in two or more set places, near its start and its end, every copy
#   pointing to the same sequences, so one damaged copy doesn't hide the volume.
# - Volume Descriptor Sequence: a run of descriptors that together describe the
#   volume. A disc usually records it twice: the main sequence, and a backup in
#   other sectors, the reserve. It's recorded in one extent, or in several
#   linked by Volume Descriptor Pointers; the anchor gives the first extent of
#   each sequence. A descriptor may appear in a sequence more than once, as a
#   disc that's written to again records newer versions. The version with the
#   highest sequence number prevails: it's the newest, and the one a reader
#   uses. "Prevailing" is ECMA-167's word for it, so the code uses it too.
# - Logical Volume Descriptor: the descriptor of the volume the files are in. It
#   gives the volume's name, the size of its blocks, and a partition map naming
#   each partition the volume uses.
# - Partition: a run of sectors holding files.
# - Partition Descriptor: the descriptor saying where on the disc a partition
#   is.
# - Partition reference: a partition's index in the Logical Volume Descriptor's
#   partition maps, which is how a file's location names its partition.
# - Metadata partition: a partition whose blocks are those of a file, the
#   metadata file, held in another partition. UDF 2.50 and later keep file
#   entries and directories there, and a mirror file can keep a second copy.
# - Primary Volume Descriptor: the descriptor of the disc as a whole, which
#   gives it a name too.
#
# How the volume is read: the anchor gives the extents of the main sequence and
# of the reserve. Walking a sequence finds its descriptors, and the volume is
# read from those: from the main sequence's, or the reserve's if the main one
# can't be used whole. A copy of the anchor or a sequence with a bad CRC is
# passed over for one without, and used only if there's none.
#
# A disc may have been made wrongly, or a copy of one crafted, so every
# descriptor's tag is checked before the descriptor is used, every offset is
# checked against the data read, and every loop is bounded.

import logging
from binascii import crc_hqx
from dataclasses import dataclass, field
from enum import IntEnum, unique

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.sector_source import (
    SECTOR_SIZE_BYTES,
    SectorSource,
    UnreadError,
)

_LOGGER = logging.getLogger(__name__)


def _parse_uint(raw: bytes) -> int:
    """Return the little-endian unsigned integer in `raw`."""
    return int.from_bytes(raw, byteorder="little")


################################################################################
# Text
################################################################################

# A dstring, from ECMA-167 part 1 section 7.2.12, counting from 0 as UDF 2.60
# section 2.1.3 restates it; n is the field's size::
#
#     bytes 0 to n-2  the characters, in OSTA Compressed Unicode, then zeros
#     byte n-1        how many bytes the characters use
#
# OSTA Compressed Unicode, from UDF 2.60 section 2.1.1::
#
#     byte 0    Compression ID (8: one byte per character; 16: two bytes per
#               character, most significant first)
#     bytes 1-  Compressed Bit Stream
_COMPRESSION_ID_8_BITS = 8
_COMPRESSION_ID_16_BITS = 16
_UTF16_UNIT_SIZE_BYTES = 2


def decode_dstring(raw: bytes) -> str:
    """Return the text in a dstring field; "" if it holds none.

    Characters in an unknown compression give "" too. A UTF-16 half pair becomes
    U+FFFD.
    """
    # Find the bytes in use, which can't be more than the field holds.
    used_size_bytes = min(raw[-1], len(raw) - 1)
    if used_size_bytes == 0:
        return ""

    # Decode the characters after the Compression ID. Byte 1 of 16-bit text
    # pairs with byte 2, and so on; an odd byte at the end has no pair.
    compression_id = raw[0]
    characters = raw[1:used_size_bytes]
    if compression_id == _COMPRESSION_ID_8_BITS:
        return characters.decode("latin-1")
    if compression_id == _COMPRESSION_ID_16_BITS:
        paired_size_bytes = len(characters) - (
            len(characters) % _UTF16_UNIT_SIZE_BYTES
        )
        paired = characters[:paired_size_bytes]
        return paired.decode("utf-16-be", errors="replace")
    return ""


# An EntityID (a regid in ECMA-167), from UDF 2.60 section 2.1.5::
#
#     byte 0       Flags
#     bytes 1-23   Identifier (ASCII, ended by zeros)
#     bytes 24-31  Identifier Suffix
_ENTITY_ID_IDENTIFIER_BYTES = slice(1, 24)


def _parse_entity_identifier(entity_id: bytes) -> str:
    """Return the Identifier of an EntityID, without its zeros."""
    identifier = entity_id[_ENTITY_ID_IDENTIFIER_BYTES].rstrip(b"\0")
    return identifier.decode("latin-1")


################################################################################
# Descriptor tags
################################################################################

# The tag every descriptor starts with, from ECMA-167 part 3 section 7.2, figure
# 2::
#
#     bytes 0-1    Tag Identifier (what the descriptor is)
#     bytes 2-3    Descriptor Version
#     byte 4       Tag Checksum (the sum of bytes 0-3 and 5-15, modulo 256)
#     byte 5       Reserved
#     bytes 6-7    Tag Serial Number
#     bytes 8-9    Descriptor CRC (of the bytes after the tag; CRC-ITU-T, also
#                  called CRC-16-CCITT)
#     bytes 10-11  Descriptor CRC Length (how many bytes the CRC covers)
#     bytes 12-15  Tag Location (the sector the descriptor is in)
_TAG_SIZE_BYTES = 16
_TAG_IDENTIFIER_BYTES = slice(0, 2)
_TAG_CHECKSUM_BYTE = 4
_DESCRIPTOR_CRC_BYTES = slice(8, 10)
_DESCRIPTOR_CRC_LENGTH_BYTES = slice(10, 12)
_TAG_LOCATION_BYTES = slice(12, 16)
_TAG_CHECKSUM_MODULUS = 256


# The values are from ECMA-167 part 3, figure 3.
@unique
class TagIdentifier(IntEnum):
    """What a descriptor is, from its tag."""

    PRIMARY_VOLUME_DESCRIPTOR = 1
    ANCHOR_VOLUME_DESCRIPTOR_POINTER = 2
    VOLUME_DESCRIPTOR_POINTER = 3
    PARTITION_DESCRIPTOR = 5
    LOGICAL_VOLUME_DESCRIPTOR = 6
    TERMINATING_DESCRIPTOR = 8

    @property
    def descriptor_name(self) -> str:
        """Return the descriptor's name, as ECMA-167 writes it."""
        return self.name.replace("_", " ").title()


@dataclass(frozen=True)
class Tag:
    """The tag of a descriptor that passed its checks."""

    identifier: int
    """What the descriptor is: a `TagIdentifier`, or another number."""
    bad_crc: bool
    """Whether the descriptor's CRC is wrong."""


def parse_tag(
    descriptor_bytes: bytes,
    tag_location: int,
) -> Tag | None:
    """Return the tag of the descriptor at `tag_location`, or None if absent.

    `tag_location` is where the descriptor is, as its tag's Tag Location says:
    its sector. A descriptor counts as absent when its tag's checksum is wrong,
    the tag names another location, or the CRC covers more bytes than
    `descriptor_bytes`.
    """
    # If the descriptor is long enough, take the tag from its start.
    if len(descriptor_bytes) < _TAG_SIZE_BYTES:
        return None
    tag_bytes = descriptor_bytes[:_TAG_SIZE_BYTES]

    # Check the tag's checksum, which covers every byte of it but its own.
    checksum = sum(tag_bytes) - tag_bytes[_TAG_CHECKSUM_BYTE]
    if checksum % _TAG_CHECKSUM_MODULUS != tag_bytes[_TAG_CHECKSUM_BYTE]:
        return None

    # Check the descriptor is where the tag says, so a stray copy found
    # elsewhere isn't taken for it.
    if _parse_uint(tag_bytes[_TAG_LOCATION_BYTES]) != tag_location:
        return None

    # If the descriptor holds the bytes after the tag, compute their CRC.
    crc_end = _TAG_SIZE_BYTES + _parse_uint(
        tag_bytes[_DESCRIPTOR_CRC_LENGTH_BYTES]
    )
    if crc_end > len(descriptor_bytes):
        return None
    crc = crc_hqx(descriptor_bytes[_TAG_SIZE_BYTES:crc_end], 0)

    return Tag(
        identifier=_parse_uint(tag_bytes[_TAG_IDENTIFIER_BYTES]),
        bad_crc=crc != _parse_uint(tag_bytes[_DESCRIPTOR_CRC_BYTES]),
    )


def _log_bad_crc(
    identifier: TagIdentifier,
    descriptor_location: str,
) -> None:
    """Log that a descriptor with a bad CRC is used, as no other could be.

    `descriptor_location` says where it is, such as "sector 256".
    """
    _LOGGER.warning(
        "UDF %s in %s has a bad CRC; used anyway",
        identifier.descriptor_name,
        descriptor_location,
    )


################################################################################
# The anchor
################################################################################

# An extent_ad, from ECMA-167 part 3 section 7.1, figure 1::
#
#     bytes 0-3  Extent Length (in bytes)
#     bytes 4-7  Extent Location (its first sector)
_EXTENT_LENGTH_BYTES = slice(0, 4)
_EXTENT_LOCATION_BYTES = slice(4, 8)
_EXTENT_SIZE_BYTES = 8

# The Anchor Volume Descriptor Pointer, from ECMA-167 part 3 section 10.2,
# figure 8::
#
#     bytes 0-15    Descriptor Tag
#     bytes 16-23   Main Volume Descriptor Sequence Extent
#     bytes 24-31   Reserve Volume Descriptor Sequence Extent (length 0: none)
#     bytes 32-511  Reserved
_MAIN_EXTENT_OFFSET = 16
_RESERVE_EXTENT_OFFSET = 24

# Where the anchor's copies are, in the order they're tried. UDF 2.60 section
# 2.2.3 records it in at least two of:
#
# - sector 256;
# - the last sector;
# - 256 sectors before the last.
#
# A disc whose writing wasn't finished may have only one, at sector 256 or 512.
_ANCHOR_FIRST_LBA = 256
_ANCHOR_BEFORE_LAST_SECTORS = 256
_ANCHOR_UNFINISHED_LBA = 512


@dataclass(frozen=True)
class Extent:
    """A run of sectors: where it starts, and how many bytes it holds."""

    lba: int
    """The first sector."""
    size_bytes: int
    """How many bytes it holds, which may end partway through a sector."""

    @property
    def sector_count(self) -> int:
        """Return how many whole sectors it holds."""
        return self.size_bytes // SECTOR_SIZE_BYTES


def _parse_extent(
    descriptor_bytes: bytes,
    offset: int,
) -> Extent:
    """Return the extent_ad at `offset` in a descriptor."""
    extent_bytes = descriptor_bytes[offset : offset + _EXTENT_SIZE_BYTES]
    return Extent(
        lba=_parse_uint(extent_bytes[_EXTENT_LOCATION_BYTES]),
        size_bytes=_parse_uint(extent_bytes[_EXTENT_LENGTH_BYTES]),
    )


def _list_anchor_lbas(sector_count: int) -> list[int]:
    """Return where the anchor's copies may be, once each, in order to try."""
    last_lba = sector_count - 1
    lbas = [
        _ANCHOR_FIRST_LBA,
        last_lba,
        last_lba - _ANCHOR_BEFORE_LAST_SECTORS,
        _ANCHOR_UNFINISHED_LBA,
    ]
    # On a tiny disc some of these are the same sector, or before the first.
    return list(dict.fromkeys(lba for lba in lbas if lba >= 0))


def _parse_anchor(anchor: bytes) -> list[Extent]:
    """Return the first extent of each sequence an anchor gives."""
    main = _parse_extent(anchor, _MAIN_EXTENT_OFFSET)
    reserve = _parse_extent(anchor, _RESERVE_EXTENT_OFFSET)
    return [main, reserve] if reserve.size_bytes else [main]


def read_anchor(source: SectorSource) -> list[Extent]:
    """Return where the anchor says the Volume Descriptor Sequences start.

    The main sequence comes first, then the reserve if one is recorded. They
    come from the first copy of the anchor with a good CRC, or from the first
    with a bad one if none is good.

    Raise DiscFormatError if no copy is an anchor, or UnreadError naming the
    first copy's sector if none could be read at all.
    """
    # Try each anchor copy in turn, remembering those with a bad CRC, and
    # whether any could be read.
    anchor_lbas = _list_anchor_lbas(source.sector_count)
    bad_crc_anchors: list[tuple[int, bytes]] = []
    any_read = False
    for lba in anchor_lbas:
        # Read the copy. If it can't be read, skip it.
        try:
            anchor_sector = source.read(lba=lba, count=1)
        except UnreadError:
            continue
        any_read = True

        # Skip a sector that isn't an anchor: one with no valid tag, or a tag of
        # another kind.
        anchor_tag = parse_tag(anchor_sector, tag_location=lba)
        if anchor_tag is None or (
            anchor_tag.identifier
            != TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER
        ):
            continue

        # Skip a copy with a bad CRC: every copy is the same, so another may be
        # good. Retain it to fall back on if none is.
        if anchor_tag.bad_crc:
            bad_crc_anchors.append((lba, anchor_sector))
            continue

        # Every check passed: use this copy.
        return _parse_anchor(anchor_sector)

    # No copy is good. If none could be read, or none is an anchor, raise.
    if not any_read:
        raise UnreadError(_ANCHOR_FIRST_LBA)
    if not bad_crc_anchors:
        sectors = ", ".join(str(lba) for lba in anchor_lbas)
        raise DiscFormatError(f"no UDF anchor in sectors {sectors}")

    # Every copy read has a bad CRC: use the first, logging it, rather than lose
    # the volume.
    lba, anchor_sector = bad_crc_anchors[0]
    _log_bad_crc(
        TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER,
        f"sector {lba}",
    )
    return _parse_anchor(anchor_sector)


################################################################################
# Volume descriptors
################################################################################

# Reading a sequence is a walk: one sector at a time from the start of its
# extent, keeping the descriptors the volume is read from. A Volume Descriptor
# Pointer continues the walk in another extent, and a Terminating Descriptor
# ends it.
#
# The sequence number that decides which version prevails is the Volume
# Descriptor Sequence Number, at bytes 16-19 of every descriptor in a sequence
# (ECMA-167 part 3 section 8.4.3).
_SEQUENCE_NUMBER_BYTES = slice(16, 20)

# The bounds of a walk through one sequence: a sequence is usually 16 sectors,
# in one or two extents.
_SEQUENCE_MAX_SECTORS = 256
_SEQUENCE_MAX_POINTERS = 8

# The Volume Descriptor Pointer, from ECMA-167 part 3 section 10.3, figure 9::
#
#     bytes 0-15    Descriptor Tag
#     bytes 16-19   Volume Descriptor Sequence Number
#     bytes 20-27   Next Volume Descriptor Sequence Extent (length 0: none)
#     bytes 28-511  Reserved
_NEXT_EXTENT_OFFSET = 20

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
_PARTITION_NUMBER_BYTES = slice(22, 24)
_PARTITION_STARTING_LOCATION_BYTES = slice(188, 192)
_PARTITION_LENGTH_BYTES = slice(192, 196)

# The Logical Volume Descriptor, from ECMA-167 part 3 section 10.6, figure 15::
#
#     bytes 0-15     Descriptor Tag
#     bytes 16-19    Volume Descriptor Sequence Number
#     bytes 20-83    Descriptor Character Set
#     bytes 84-211   Logical Volume Identifier (a dstring)
#     bytes 212-215  Logical Block Size (in bytes)
#     bytes 216-247  Domain Identifier
#     bytes 248-263  Logical Volume Contents Use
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
_MAP_TABLE_LENGTH_BYTES = slice(264, 268)
_NUMBER_OF_PARTITION_MAPS_BYTES = slice(268, 272)
_PARTITION_MAPS_OFFSET = 440

# Cap the maps read, as the disc is untrusted input; a real disc has a few at
# most.
_LVD_MAX_PARTITION_MAPS = 16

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
_MAP_LENGTH_BYTE = 1
_MAP_HEADER_SIZE_BYTES = 2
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


@dataclass(frozen=True)
class _Descriptor:
    """One volume descriptor kept from a sequence."""

    identifier: TagIdentifier
    """What the descriptor is."""
    lba: int
    """The sector it was read from."""
    sequence_number: int
    """Its Volume Descriptor Sequence Number; the higher version prevails."""
    data: bytes
    """The whole sector, tag included."""
    bad_crc: bool
    """Whether its CRC is wrong."""


@dataclass
class _VolumeDescriptors:
    """The descriptors read from one Volume Descriptor Sequence."""

    primary: _Descriptor | None = None
    """The prevailing Primary Volume Descriptor; None if there was none."""
    logical: _Descriptor | None = None
    """The prevailing Logical Volume Descriptor; None if there was none."""
    partitions: dict[int, _Descriptor] = field(
        default_factory=dict[int, _Descriptor],
    )
    """The prevailing Partition Descriptors, by partition number."""
    unread_lba: int | None = None
    """The first sector that couldn't be read, which ended the reading.

    None if every sector the reading came to was read.
    """

    def find_bad_crc_descriptors(self) -> list[_Descriptor]:
        """Return which of the prevailing descriptors have a wrong CRC."""
        kept = [self.primary, self.logical, *self.partitions.values()]
        return [
            descriptor
            for descriptor in kept
            if descriptor is not None and descriptor.bad_crc
        ]


@dataclass(frozen=True)
class UdfPartitionPhysical:
    """A partition that is a run of the disc's sectors.

    Its block b is sector `first_lba + b`.
    """

    number: int
    """Its partition number, which its map and Partition Descriptor share."""
    first_lba: int
    """The sector it starts at: its block 0."""
    sector_count: int
    """How many sectors it has."""


@dataclass(frozen=True)
class UdfPartitionMetadata:
    """A metadata partition: one whose blocks are those of the metadata file.

    Its block m is the m-th block of the metadata file, whose File Entry is in
    `partition`. The mirror file maps the same blocks, so it can stand in where
    the metadata file can't be read.
    """

    partition: UdfPartitionPhysical
    """The partition holding the metadata file and its mirror."""
    metadata_file_block: int
    """The block of `partition` holding the metadata file's File Entry."""
    mirror_file_block: int
    """The block of `partition` holding the mirror file's File Entry."""
    mirror_has_own_copy: bool
    """Whether the mirror file's data is a copy in other sectors.

    If not, the mirror file lists the metadata file's own sectors, and only its
    File Entry is a second copy.
    """


@dataclass(frozen=True)
class UdfVolume:
    """What a UDF volume's descriptors say about it."""

    logical_volume_identifier: str
    """The name the Logical Volume Descriptor gives it; empty if none."""
    volume_identifier: str  # As ECMA-167 calls it, without "Primary"
    """The name the Primary Volume Descriptor gives it; empty if none."""
    partitions: tuple[UdfPartitionPhysical | UdfPartitionMetadata, ...]
    """Its partitions, in the order its partition maps list them.

    A file's location names a partition by its index here, its partition
    reference. A partition is one of two kinds, which find a block differently:

    - `UdfPartitionPhysical`: a run of sectors, holding the block at the sector
      that far into it.
    - `UdfPartitionMetadata`: the blocks of a file held in a physical partition,
      found through that file's File Entry.
    """


def _prevails(
    descriptor: _Descriptor,
    kept: _Descriptor | None,
) -> bool:
    """Return whether a descriptor replaces the copy kept so far."""
    return kept is None or descriptor.sequence_number > kept.sequence_number


def _keep(
    volume_descriptors: _VolumeDescriptors,
    descriptor: _Descriptor,
) -> None:
    """Keep a descriptor among those found, if it prevails over the one kept."""
    if descriptor.identifier == TagIdentifier.PRIMARY_VOLUME_DESCRIPTOR:
        if _prevails(descriptor, volume_descriptors.primary):
            volume_descriptors.primary = descriptor
    elif descriptor.identifier == TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR:
        if _prevails(descriptor, volume_descriptors.logical):
            volume_descriptors.logical = descriptor
    elif descriptor.identifier == TagIdentifier.PARTITION_DESCRIPTOR:
        number = _parse_uint(descriptor.data[_PARTITION_NUMBER_BYTES])
        if _prevails(descriptor, volume_descriptors.partitions.get(number)):
            volume_descriptors.partitions[number] = descriptor


def _read_volume_descriptors(
    source: SectorSource,
    first_extent: Extent,
) -> _VolumeDescriptors:
    """Return the descriptors of the sequence that starts at `first_extent`.

    Reading ends at a Terminating Descriptor, at the end of the extents, at a
    pointer back to an extent already read, or at a sector that can't be read.
    """
    volume_descriptors = _VolumeDescriptors()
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

        # Skip a sector that isn't a descriptor this reader uses: one with no
        # valid tag, or a kind `TagIdentifier` doesn't list.
        tag = parse_tag(sector, tag_location=lba)
        if tag is None or tag.identifier not in TagIdentifier:
            lba += 1
            continue

        # Stop at the end of the sequence.
        if tag.identifier == TagIdentifier.TERMINATING_DESCRIPTOR:
            break

        # At a pointer to the next extent, follow it, unless it leads back.
        if tag.identifier == TagIdentifier.VOLUME_DESCRIPTOR_POINTER:
            next_extent = _parse_extent(sector, _NEXT_EXTENT_OFFSET)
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
            volume_descriptors,
            _Descriptor(
                identifier=TagIdentifier(tag.identifier),
                lba=lba,
                sequence_number=_parse_uint(sector[_SEQUENCE_NUMBER_BYTES]),
                data=sector,
                bad_crc=tag.bad_crc,
            ),
        )
        lba += 1
    return volume_descriptors


def _parse_partition(
    number: int,
    partition_descriptors: dict[int, _Descriptor],
) -> UdfPartitionPhysical:
    """Return the partition with this number, from its Partition Descriptor.

    Raise DiscFormatError if no descriptor has the number.
    """
    descriptor = partition_descriptors.get(number)
    if descriptor is None:
        name = TagIdentifier.PARTITION_DESCRIPTOR.descriptor_name
        raise DiscFormatError(f"no {name} for partition {number}")
    return UdfPartitionPhysical(
        number=number,
        first_lba=_parse_uint(
            descriptor.data[_PARTITION_STARTING_LOCATION_BYTES],
        ),
        sector_count=_parse_uint(descriptor.data[_PARTITION_LENGTH_BYTES]),
    )


def _parse_partition_map(
    partition_map: bytes,
    partition_descriptors: dict[int, _Descriptor],
) -> UdfPartitionPhysical | UdfPartitionMetadata:
    """Return the partition a partition map names.

    Raise DiscFormatError if the map is a kind this reader doesn't support, or
    names a partition no Partition Descriptor describes.
    """
    # A Type 1 map names a partition on the disc by its number.
    map_type = partition_map[_MAP_TYPE_BYTE]
    size_bytes = len(partition_map)
    if map_type == _MAP_TYPE_1:
        if size_bytes != _MAP_TYPE_1_SIZE_BYTES:
            message = (
                f"Type 1 partition map is {size_bytes} bytes, not "
                f"{_MAP_TYPE_1_SIZE_BYTES}"
            )
            raise DiscFormatError(message)
        number = _parse_uint(partition_map[_MAP_TYPE_1_PARTITION_NUMBER_BYTES])
        return _parse_partition(number, partition_descriptors)

    # Every other map must be a Type 2 map, of a Type 2 map's size.
    if map_type != _MAP_TYPE_2:
        raise DiscFormatError(f"unsupported partition map type {map_type}")
    if size_bytes != _MAP_TYPE_2_SIZE_BYTES:
        message = (
            f"Type 2 partition map is {size_bytes} bytes, not "
            f"{_MAP_TYPE_2_SIZE_BYTES}"
        )
        raise DiscFormatError(message)

    # Check the map is of a kind this reader supports, then read the partition
    # it numbers.
    identifier = _parse_entity_identifier(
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
    number = _parse_uint(partition_map[_MAP_TYPE_2_PARTITION_NUMBER_BYTES])
    partition = _parse_partition(number, partition_descriptors)

    # A sparable partition reads like a physical one, as pressed discs have no
    # defects to remap.
    if identifier == _SPARABLE_PARTITION_IDENTIFIER:
        return partition

    # A metadata partition's blocks are those of the metadata file, which the
    # partition the map numbers holds.
    flags = partition_map[_METADATA_FLAGS_BYTE]
    return UdfPartitionMetadata(
        partition=partition,
        metadata_file_block=_parse_uint(
            partition_map[_METADATA_FILE_LOCATION_BYTES],
        ),
        mirror_file_block=_parse_uint(
            partition_map[_METADATA_MIRROR_FILE_LOCATION_BYTES],
        ),
        mirror_has_own_copy=bool(flags & _DUPLICATE_METADATA_FLAG),
    )


def _parse_partition_maps(
    lvd: bytes,
    partition_descriptors: dict[int, _Descriptor],
) -> tuple[UdfPartitionPhysical | UdfPartitionMetadata, ...]:
    """Return the partitions the maps in `lvd` name, in the maps' order.

    `lvd` is a Logical Volume Descriptor. Raise DiscFormatError if the maps run
    past their table, or one is a kind this reader doesn't support, or names a
    partition no Partition Descriptor describes.
    """
    # Check the map table fits in the descriptor's sector.
    map_count = _parse_uint(lvd[_NUMBER_OF_PARTITION_MAPS_BYTES])
    if map_count > _LVD_MAX_PARTITION_MAPS:
        message = (
            f"{map_count} partition maps: at most {_LVD_MAX_PARTITION_MAPS} "
            "allowed"
        )
        raise DiscFormatError(message)
    table_end = _PARTITION_MAPS_OFFSET + _parse_uint(
        lvd[_MAP_TABLE_LENGTH_BYTES]
    )
    if table_end > len(lvd):
        raise DiscFormatError("partition map table runs past its sector")

    # Walk the maps, each starting where the one before it ended.
    partitions: list[UdfPartitionPhysical | UdfPartitionMetadata] = []
    map_offset = _PARTITION_MAPS_OFFSET
    for index in range(map_count):
        length_offset = map_offset + _MAP_LENGTH_BYTE
        map_size_bytes = lvd[length_offset] if length_offset < table_end else 0
        map_end = map_offset + map_size_bytes
        if map_size_bytes < _MAP_HEADER_SIZE_BYTES or map_end > table_end:
            message = f"partition map {index} has a bad length"
            raise DiscFormatError(message)
        partitions.append(
            _parse_partition_map(
                lvd[map_offset:map_end],
                partition_descriptors,
            ),
        )
        map_offset = map_end
    return tuple(partitions)


def _parse_volume(volume_descriptors: _VolumeDescriptors) -> UdfVolume:
    """Return the volume the descriptors describe.

    Raise UnreadError if part of their sequence wasn't read, or DiscFormatError
    if it lacks a descriptor the volume needs, or holds an invalid one.
    """
    # Check the sequence was read whole, and has a Logical Volume Descriptor.
    if volume_descriptors.unread_lba is not None:
        raise UnreadError(volume_descriptors.unread_lba)
    if volume_descriptors.logical is None:
        name = TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR.descriptor_name
        raise DiscFormatError(f"no {name}")
    lvd = volume_descriptors.logical.data

    # Check the volume uses the sectors' size for its blocks.
    if _parse_uint(lvd[_LOGICAL_BLOCK_SIZE_BYTES]) != SECTOR_SIZE_BYTES:
        message = f"logical block size is not {SECTOR_SIZE_BYTES}"
        raise DiscFormatError(message)

    # Read the partitions the volume's maps name, each from its Partition
    # Descriptor.
    partitions = _parse_partition_maps(lvd, volume_descriptors.partitions)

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
    )


def read_volume(source: SectorSource) -> UdfVolume:
    """Return what the disc's UDF volume descriptors say about it.

    Use the main Volume Descriptor Sequence if it can be used whole, or the
    reserve if it can't; one with a bad CRC is used only if no other can be. If
    no sequence can be used, raise UnreadError if part of one wasn't read, or
    DiscFormatError if every part was.
    """
    # Read the anchor, which says where the Volume Descriptor Sequences start:
    # the main one, and the reserve if recorded.
    volume_descriptor_sequence_extents = read_anchor(source)

    # Read the volume from each sequence the anchor gives, and return the first
    # with no bad CRCs.
    bad_crc_sequences: list[tuple[_VolumeDescriptors, UdfVolume]] = []
    failures: list[UnreadError | DiscFormatError] = []
    for extent in volume_descriptor_sequence_extents:
        # Read the sequence's volume. If it can't be used, skip it, retaining
        # why, to report if no sequence can be.
        volume_descriptors = _read_volume_descriptors(source, extent)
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
        _log_bad_crc(descriptor.identifier, f"sector {descriptor.lba}")
    return volume

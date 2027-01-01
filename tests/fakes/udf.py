# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic UDF volume structures, as sectors for `SectorSourceFake`.

`make_udf_sectors` builds a small, valid volume, `make_metadata_udf_sectors` one
with a metadata partition, and `make_udf_sectors_with_files` one holding given
files; the other functions build their descriptors one at a time, so a test can
replace or alter any of them.
"""

# The layouts are in `disc_badger.disc.udf`. Offsets and values are restated
# here on purpose, rather than imported, so a wrong one in the reader is caught.

import math
from binascii import crc_hqx
from collections.abc import Mapping, Sequence

from disc_badger.disc import SECTOR_SIZE_BYTES
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.udf.allocation_descriptor import UdfExtentRecorded
from disc_badger.disc.udf.descriptor_tag import TagIdentifier
from disc_badger.disc.udf.directory import UdfDirectoryEntry
from disc_badger.disc.udf.partition import (
    UdfBlockAddress,
    UdfPartition,
    UdfPartitionMetadata,
    UdfPartitionPhysical,
)
from disc_badger.disc.udf.volume import UdfVolume
from tests.fakes.file_source import FileSourceFake
from tests.fakes.sector_source import SectorSourceFake

# A small disc: 1,024 sectors, with the anchor at sector 256 and at the last
# sector, the main Volume Descriptor Sequence at 32, and its reserve at 48. Each
# sequence has room for 16 sectors, UDF's minimum.
UDF_SECTOR_COUNT = 1024
MAIN_SEQUENCE_LBA = 32
RESERVE_SEQUENCE_LBA = 48
SEQUENCE_SECTOR_COUNT = 16
ANCHOR_LBAS = (256, UDF_SECTOR_COUNT - 1)

# Where a reader looks for the anchor on that disc, in order: sector 256, the
# last sector, 256 before the last, then 512.
ANCHOR_SEARCH_LBAS = (
    256,
    UDF_SECTOR_COUNT - 1,
    UDF_SECTOR_COUNT - 1 - 256,
    512,
)

# The volume's one partition, between the anchors.
PARTITION_FIRST_LBA = 272
PARTITION_SECTOR_COUNT = 512

# The blocks of the partition holding the File Set Descriptor and the root
# directory's File Entry.
FILE_SET_BLOCK = 0
ROOT_BLOCK = 1

# The block of the physical partition holding the File Entry of a file a FID
# lists, unless a test gives another.
LISTED_FILE_BLOCK = 20

# A volume with a metadata partition, as UDF 2.50 and later record, has
# partition reference 1 too: the blocks of the metadata file, whose File Entry
# is in the physical partition, as is its mirror's. The metadata file's 4 blocks
# are in two extents, so they aren't consecutive sectors; the mirror's own copy
# is in one. Each extent is (first block, block count).
METADATA_FILE_BLOCK = 8
MIRROR_FILE_BLOCK = 200
METADATA_FILE_EXTENTS = ((16, 2), (40, 2))
MIRROR_FILE_EXTENTS = ((300, 4),)

# File types, from ECMA-167 part 4 section 14.6.6 and UDF 2.60 section 2.2.13.1.
DIRECTORY_FILE_TYPE = 4
PLAIN_FILE_TYPE = 5
METADATA_FILE_TYPE = 250
METADATA_MIRROR_FILE_TYPE = 251

# Where each descriptor is in a sequence this module builds.
PRIMARY_OFFSET = 0
PARTITION_OFFSET = 1
LOGICAL_OFFSET = 2
TERMINATING_OFFSET = 3

LOGICAL_VOLUME_IDENTIFIER = "MY_DISC"
VOLUME_IDENTIFIER = "PVD_NAME"

# The path a test gives a directory it reads, which messages name.
DIRECTORY_PATH = "/DIR"

# Where each sequence `make_udf_sectors` builds has its Logical Volume
# Descriptor.
MAIN_LOGICAL_LBA = MAIN_SEQUENCE_LBA + LOGICAL_OFFSET
RESERVE_LOGICAL_LBA = RESERVE_SEQUENCE_LBA + LOGICAL_OFFSET

# The volume `make_udf_sectors` builds, as the reader should find it.
PARTITION = UdfPartitionPhysical(
    number=0,
    first_lba=PARTITION_FIRST_LBA,
    sector_count=PARTITION_SECTOR_COUNT,
)
EXPECTED_VOLUME = UdfVolume(
    logical_volume_identifier=LOGICAL_VOLUME_IDENTIFIER,
    volume_identifier=VOLUME_IDENTIFIER,
    partitions=(PARTITION,),
    file_set_extent=UdfExtentRecorded(
        address=UdfBlockAddress(partition=PARTITION, block=FILE_SET_BLOCK),
        size_bytes=2048,
    ),
)

# The metadata partition `make_metadata_udf_sectors` builds, as the reader
# should find it.
METADATA_PARTITION = UdfPartitionMetadata(
    physical_partition=PARTITION,
    metadata_file_block=METADATA_FILE_BLOCK,
    mirror_file_block=MIRROR_FILE_BLOCK,
    mirror_has_own_copy=True,
)

COMPRESSION_ID_8_BITS = 8
COMPRESSION_ID_16_BITS = 16

# A FID's File Characteristics, from ECMA-167 part 4 section 14.4.3.
EXISTENCE_CHARACTERISTIC = 0x01
DIRECTORY_CHARACTERISTIC = 0x02
DELETED_CHARACTERISTIC = 0x04
PARENT_CHARACTERISTIC = 0x08
METADATA_CHARACTERISTIC = 0x10

_DESCRIPTOR_SIZE_BYTES = 512
_TAG_SIZE_BYTES = 16
_DESCRIPTOR_VERSION = 3


def _pack_u16(value: int) -> bytes:
    return value.to_bytes(length=2, byteorder="little")


def _pack_u32(value: int) -> bytes:
    return value.to_bytes(length=4, byteorder="little")


def encode_compressed_unicode(
    text: str,
    compression_id: int = COMPRESSION_ID_8_BITS,
) -> bytes:
    """Return `text` in OSTA Compressed Unicode, in 8-bit or 16-bit characters.

    Args:
        text: The text.
        compression_id: The Compression ID to record: 8 or 16 for 8-bit or
            16-bit characters. Any other gets 8-bit characters.
    """
    encoding = (
        "utf-16-be" if compression_id == COMPRESSION_ID_16_BITS else "latin-1"
    )
    return bytes([compression_id]) + text.encode(encoding)


def encode_dstring(
    text: str,
    size_bytes: int,
    compression_id: int = COMPRESSION_ID_8_BITS,
) -> bytes:
    """Return `text` as a dstring field, in 8-bit or 16-bit characters.

    Args:
        text: The text; "" for none.
        size_bytes: The field's size.
        compression_id: The Compression ID to record: 8 or 16 for 8-bit or
            16-bit characters. Any other gets 8-bit characters.
    """
    # Record a dstring with no text as all zeros, its length too, as UDF 2.60
    # section 2.1.3 says.
    if not text:
        return bytes(size_bytes)
    used = encode_compressed_unicode(text=text, compression_id=compression_id)
    return used.ljust(size_bytes - 1, b"\0") + bytes([len(used)])


def make_entity_id(identifier: str) -> bytes:
    """Return an EntityID with this Identifier, and no flags or suffix.

    Args:
        identifier: The Identifier, in ASCII, at most 23 characters.
    """
    return (b"\0" + identifier.encode("ascii")).ljust(32, b"\0")


def make_descriptor(
    identifier: int,
    tag_location: int,
    body: bytes,
) -> bytes:
    """Return a descriptor: a valid tag, then `body`, the bytes after it.

    Args:
        identifier: Its Tag Identifier.
        tag_location: Its sector, or in a partition, its block.
        body: The bytes after the tag.
    """
    tag = bytearray(_TAG_SIZE_BYTES)
    tag[0:2] = _pack_u16(identifier)
    tag[2:4] = _pack_u16(_DESCRIPTOR_VERSION)
    tag[8:10] = _pack_u16(crc_hqx(body, 0))
    tag[10:12] = _pack_u16(len(body))
    tag[12:16] = _pack_u32(tag_location)
    tag[4] = sum(tag) % 256  # the checksum, of every byte but itself (still 0)
    return bytes(tag) + body


def with_bytes(
    sector: bytes,
    offset: int,
    data: bytes,
) -> bytes:
    """Return a descriptor with `data` at `offset`, and a tag to match.

    Args:
        sector: The descriptor to change.
        offset: Where `data` goes, in bytes from the descriptor's start.
        data: The bytes to put there.
    """
    changed = sector[:offset] + data + sector[offset + len(data) :]
    return make_descriptor(
        identifier=int.from_bytes(sector[0:2], byteorder="little"),
        tag_location=int.from_bytes(sector[12:16], byteorder="little"),
        body=changed[_TAG_SIZE_BYTES:],
    )


def with_bad_crc(sector: bytes) -> bytes:
    """Return a descriptor whose CRC is wrong, though its tag is valid.

    Args:
        sector: The descriptor to change.
    """
    tag = bytearray(sector[:_TAG_SIZE_BYTES])
    tag[8] ^= 0xFF  # the CRC's first byte
    tag[4] = (sum(tag) - tag[4]) % 256  # the checksum, of every byte but itself
    return bytes(tag) + sector[_TAG_SIZE_BYTES:]


def with_bad_checksum(sector: bytes) -> bytes:
    """Return a descriptor whose tag checksum is wrong.

    Args:
        sector: The descriptor to change.
    """
    return sector[:4] + bytes([(sector[4] + 1) % 256]) + sector[5:]


def with_other_location(sector: bytes) -> bytes:
    """Return a descriptor whose tag gives the next block as its location.

    Args:
        sector: The descriptor to change.
    """
    return make_descriptor(
        identifier=int.from_bytes(sector[0:2], byteorder="little"),
        tag_location=int.from_bytes(sector[12:16], byteorder="little") + 1,
        body=sector[_TAG_SIZE_BYTES:],
    )


def zeroed(sector: bytes) -> bytes:
    """Return zeros in place of `sector`, as many bytes as it has.

    Args:
        sector: The sector to replace.
    """
    return bytes(len(sector))


def make_extent_ad(
    lba: int,
    sector_count: int,
) -> bytes:
    """Return an extent_ad: its length in bytes, then its first sector.

    Args:
        lba: The extent's first sector.
        sector_count: How many sectors it holds.
    """
    return _pack_u32(sector_count * SECTOR_SIZE_BYTES) + _pack_u32(lba)


def make_short_ad(
    block: int,
    size_bytes: int,
    extent_type: int = 0,
) -> bytes:
    """Return a short_ad: an extent in the partition of what records it.

    Args:
        block: The extent's first block.
        size_bytes: How many bytes it holds.
        extent_type: Its type: 0 recorded, 1 and 2 not recorded, and 3 the next
            extent of allocation descriptors.
    """
    return _pack_u32(extent_type << 30 | size_bytes) + _pack_u32(block)


def make_recorded_extent(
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


def make_long_ad(
    block: int,
    size_bytes: int,
    partition_reference: int = 0,
    extent_type: int = 0,
) -> bytes:
    """Return a long_ad: an extent in the partition `partition_reference` names.

    Args:
        block: The extent's first block.
        size_bytes: How many bytes it holds.
        partition_reference: The partition's index among the volume's partition
            maps.
        extent_type: Its type, as for `make_short_ad`.
    """
    return (
        make_short_ad(
            block=block,
            size_bytes=size_bytes,
            extent_type=extent_type,
        )
        + _pack_u16(partition_reference)
        + bytes(6)  # Implementation Use
    )


def make_anchor(
    lba: int,
    main_lba: int = MAIN_SEQUENCE_LBA,
    reserve_lba: int | None = RESERVE_SEQUENCE_LBA,
) -> bytes:
    """Return an Anchor Volume Descriptor Pointer.

    Args:
        lba: Its sector.
        main_lba: Where the main Volume Descriptor Sequence starts.
        reserve_lba: Where the reserve starts, or None for no reserve.
    """
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[16:24] = make_extent_ad(
        lba=main_lba,
        sector_count=SEQUENCE_SECTOR_COUNT,
    )
    if reserve_lba is not None:
        raw[24:32] = make_extent_ad(
            lba=reserve_lba,
            sector_count=SEQUENCE_SECTOR_COUNT,
        )
    return make_descriptor(
        identifier=TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER,
        tag_location=lba,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_volume_descriptor_pointer(
    lba: int,
    next_lba: int,
    next_sector_count: int = SEQUENCE_SECTOR_COUNT,
) -> bytes:
    """Return a Volume Descriptor Pointer to the next extent of a sequence.

    Args:
        lba: Its sector.
        next_lba: Where the next extent starts.
        next_sector_count: How many sectors the next extent has.
    """
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[20:28] = make_extent_ad(lba=next_lba, sector_count=next_sector_count)
    return make_descriptor(
        identifier=TagIdentifier.VOLUME_DESCRIPTOR_POINTER,
        tag_location=lba,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_primary_volume_descriptor(
    lba: int,
    volume_identifier: str = VOLUME_IDENTIFIER,
    sequence_number: int = 1,
) -> bytes:
    """Return a Primary Volume Descriptor.

    Args:
        lba: Its sector.
        volume_identifier: The name it gives the volume.
        sequence_number: Its Volume Descriptor Sequence Number.
    """
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[16:20] = _pack_u32(sequence_number)
    raw[24:56] = encode_dstring(text=volume_identifier, size_bytes=32)
    return make_descriptor(
        identifier=TagIdentifier.PRIMARY_VOLUME_DESCRIPTOR,
        tag_location=lba,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_partition_descriptor(
    lba: int,
    partition_number: int = 0,
    sequence_number: int = 1,
    first_lba: int = PARTITION_FIRST_LBA,
    sector_count: int = PARTITION_SECTOR_COUNT,
) -> bytes:
    """Return a Partition Descriptor.

    Args:
        lba: Its sector.
        partition_number: The partition's number.
        sequence_number: Its Volume Descriptor Sequence Number.
        first_lba: The partition's first sector.
        sector_count: How many sectors the partition has.
    """
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[16:20] = _pack_u32(sequence_number)
    raw[22:24] = _pack_u16(partition_number)
    raw[188:192] = _pack_u32(first_lba)
    raw[192:196] = _pack_u32(sector_count)
    return make_descriptor(
        identifier=TagIdentifier.PARTITION_DESCRIPTOR,
        tag_location=lba,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_type_1_map(partition_number: int = 0) -> bytes:
    """Return a Type 1 Partition Map, naming a partition on this disc.

    Args:
        partition_number: The partition's number.
    """
    volume_sequence_number = 1
    return (
        bytes([1, 6])
        + _pack_u16(volume_sequence_number)
        + _pack_u16(partition_number)
    )


def make_type_2_map(
    identifier: str,
    partition_number: int = 0,
) -> bytes:
    """Return a Type 2 Partition Map of the kind `identifier` names.

    Args:
        identifier: The Identifier of the map's EntityID, such as "*UDF Metadata
            Partition".
        partition_number: The number of the partition it names.
    """
    volume_sequence_number = 1
    return (
        bytes([2, 64, 0, 0])
        + make_entity_id(identifier)
        + _pack_u16(volume_sequence_number)
        + _pack_u16(partition_number)
    ).ljust(64, b"\0")


def make_metadata_partition_map(
    metadata_file_block: int,
    mirror_file_block: int,
    partition_number: int = 0,
    *,
    duplicate_metadata: bool = True,
) -> bytes:
    """Return a Metadata Partition Map, a Type 2 map.

    Args:
        metadata_file_block: The block of the physical partition holding the
            metadata file's File Entry.
        mirror_file_block: The block of the physical partition holding the
            mirror file's File Entry.
        partition_number: The physical partition's number.
        duplicate_metadata: Whether the mirror file's data is a copy in other
            sectors, as the map's Flags say.
    """
    raw = bytearray(
        make_type_2_map(
            identifier="*UDF Metadata Partition",
            partition_number=partition_number,
        ),
    )
    raw[40:44] = _pack_u32(metadata_file_block)
    raw[44:48] = _pack_u32(mirror_file_block)
    raw[58] = 1 if duplicate_metadata else 0  # Flags
    return bytes(raw)


def make_logical_volume_descriptor(
    lba: int,
    logical_volume_identifier: str = LOGICAL_VOLUME_IDENTIFIER,
    sequence_number: int = 1,
    block_size_bytes: int = SECTOR_SIZE_BYTES,
    partition_maps: Sequence[bytes] = (make_type_1_map(),),
) -> bytes:
    """Return a Logical Volume Descriptor.

    It says the File Set Descriptor is at FILE_SET_BLOCK of the first partition.

    Args:
        lba: Its sector.
        logical_volume_identifier: The name it gives the volume.
        sequence_number: Its Volume Descriptor Sequence Number.
        block_size_bytes: The volume's Logical Block Size.
        partition_maps: Its partition maps, in order.
    """
    maps = b"".join(partition_maps)
    raw = bytearray(440 + len(maps))
    raw[16:20] = _pack_u32(sequence_number)
    raw[84:212] = encode_dstring(text=logical_volume_identifier, size_bytes=128)
    raw[212:216] = _pack_u32(block_size_bytes)
    raw[248:264] = make_long_ad(
        block=FILE_SET_BLOCK,
        size_bytes=SECTOR_SIZE_BYTES,
    )
    raw[264:268] = _pack_u32(len(maps))
    raw[268:272] = _pack_u32(len(partition_maps))
    raw[440:] = maps
    return make_descriptor(
        identifier=TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR,
        tag_location=lba,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_terminating_descriptor(tag_location: int) -> bytes:
    """Return a Terminating Descriptor, ending a sequence, at `tag_location`.

    Args:
        tag_location: Its sector, or in a partition, its block.
    """
    return make_descriptor(
        identifier=TagIdentifier.TERMINATING_DESCRIPTOR,
        tag_location=tag_location,
        body=bytes(_DESCRIPTOR_SIZE_BYTES - _TAG_SIZE_BYTES),
    )


def make_file_set_descriptor(
    block: int,
    root_location: bytes = make_long_ad(
        block=ROOT_BLOCK,
        size_bytes=SECTOR_SIZE_BYTES,
    ),
) -> bytes:
    """Return a File Set Descriptor, at `block` of its partition.

    Args:
        block: Its block in its partition.
        root_location: A long_ad: where the root directory's File Entry is.
    """
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[400:416] = root_location
    return make_descriptor(
        identifier=TagIdentifier.FILE_SET_DESCRIPTOR,
        tag_location=block,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def _make_file_entry_fields(
    lengths_offset: int,
    allocation_descriptors: bytes,
    size_bytes: int,
    file_type: int,
    allocation_type: int,
) -> bytes:
    """Return the bytes of a File Entry of either kind after its tag.

    Args:
        lengths_offset: Where its Length of Extended Attributes is, in bytes
            from the descriptor's start. That length is 0, and its Length of
            Allocation Descriptors follows it.
        allocation_descriptors: Its allocation descriptors, or with embedded
            data, the data itself.
        size_bytes: The file's size: its Information Length.
        file_type: What the file is, as its File Type number.
        allocation_type: What `allocation_descriptors` are: 0 short_ads, 1
            long_ads, or 3 the data itself.
    """
    raw = bytearray(lengths_offset + 8)
    raw[20:22] = _pack_u16(4)  # Strategy Type
    raw[27] = file_type
    raw[34:36] = _pack_u16(allocation_type)  # Flags
    raw[56:64] = size_bytes.to_bytes(length=8, byteorder="little")
    raw[lengths_offset + 4 : lengths_offset + 8] = _pack_u32(
        len(allocation_descriptors),
    )
    return bytes(raw[_TAG_SIZE_BYTES:]) + allocation_descriptors


def make_file_entry(
    block: int,
    allocation_descriptors: bytes = b"",
    size_bytes: int = 0,
    file_type: int = DIRECTORY_FILE_TYPE,
    allocation_type: int = 0,
) -> bytes:
    """Return a File Entry, at `block` of its partition.

    Args:
        block: Its block in its partition.
        allocation_descriptors: Its allocation descriptors, or with embedded
            data, the data itself.
        size_bytes: The file's size: its Information Length.
        file_type: What the file is, as its File Type number.
        allocation_type: What `allocation_descriptors` are: 0 short_ads, 1
            long_ads, or 3 the data itself.
    """
    return make_descriptor(
        identifier=TagIdentifier.FILE_ENTRY,
        tag_location=block,
        body=_make_file_entry_fields(
            lengths_offset=168,
            allocation_descriptors=allocation_descriptors,
            size_bytes=size_bytes,
            file_type=file_type,
            allocation_type=allocation_type,
        ),
    )


def make_extended_file_entry(
    block: int,
    allocation_descriptors: bytes = b"",
    size_bytes: int = 0,
    file_type: int = DIRECTORY_FILE_TYPE,
    allocation_type: int = 0,
) -> bytes:
    """Return an Extended File Entry, as `make_file_entry` returns a File Entry.

    Args:
        block: Its block in its partition.
        allocation_descriptors: As for `make_file_entry`.
        size_bytes: As for `make_file_entry`.
        file_type: As for `make_file_entry`.
        allocation_type: As for `make_file_entry`.
    """
    return make_descriptor(
        identifier=TagIdentifier.EXTENDED_FILE_ENTRY,
        tag_location=block,
        body=_make_file_entry_fields(
            lengths_offset=208,
            allocation_descriptors=allocation_descriptors,
            size_bytes=size_bytes,
            file_type=file_type,
            allocation_type=allocation_type,
        ),
    )


def make_allocation_extent_descriptor(
    block: int,
    allocation_descriptors: bytes,
) -> bytes:
    """Return an Allocation Extent Descriptor, at `block`, with its list.

    Args:
        block: Its block in its partition.
        allocation_descriptors: The list of allocation descriptors it holds.
    """
    raw = bytearray(24)
    raw[20:24] = _pack_u32(len(allocation_descriptors))
    raw += allocation_descriptors
    return make_descriptor(
        identifier=TagIdentifier.ALLOCATION_EXTENT_DESCRIPTOR,
        tag_location=block,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_file_identifier_descriptor(
    file_identifier: bytes,
    icb: bytes,
    characteristics: int = 0,
    implementation_use: bytes = b"",
    tag_location: int = 0,
) -> bytes:
    """Return a FID (File Identifier Descriptor), with its padding.

    Args:
        file_identifier: The file's name, in OSTA Compressed Unicode.
        icb: A long_ad: where its File Entry is.
        characteristics: Its File Characteristics.
        implementation_use: Its Implementation Use field.
        tag_location: Its Tag Location, which may be anything, as the reader
            doesn't check it.
    """
    raw = bytearray(38)
    raw[16:18] = _pack_u16(1)  # File Version Number
    raw[18] = characteristics
    raw[19] = len(file_identifier)
    raw[20:36] = icb
    raw[36:38] = _pack_u16(len(implementation_use))
    raw += implementation_use + file_identifier
    raw += bytes(-len(raw) % 4)  # Padding
    return make_descriptor(
        identifier=TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR,
        tag_location=tag_location,
        body=bytes(raw[_TAG_SIZE_BYTES:]),
    )


def make_fid(
    name: str,
    block: int = LISTED_FILE_BLOCK,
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
    return make_file_identifier_descriptor(
        file_identifier=encode_compressed_unicode(name),
        icb=make_long_ad(block=block, size_bytes=2048),
        characteristics=characteristics,
        implementation_use=implementation_use,
    )


def make_directory_entry(
    name: str,
    block: int,
) -> UdfDirectoryEntry:
    """Return the entry `make_fid(name=name, block=block)` gives.

    Args:
        name: The file's name.
        block: The block of the physical partition holding its File Entry.
    """
    return UdfDirectoryEntry(
        name=name,
        address=UdfBlockAddress(partition=PARTITION, block=block),
    )


def make_volume_sequence(
    first_lba: int,
    logical_volume_identifier: str = LOGICAL_VOLUME_IDENTIFIER,
    volume_identifier: str = VOLUME_IDENTIFIER,
    partition_maps: Sequence[bytes] = (make_type_1_map(),),
) -> dict[int, bytes]:
    """Return a Volume Descriptor Sequence starting at `first_lba`, by sector.

    It holds a Primary Volume Descriptor, a Partition Descriptor, a Logical
    Volume Descriptor, and a Terminating Descriptor.

    Args:
        first_lba: Its first sector.
        logical_volume_identifier: The name its Logical Volume Descriptor gives
            the volume.
        volume_identifier: The name its Primary Volume Descriptor gives the
            volume.
        partition_maps: Its Logical Volume Descriptor's partition maps, in
            order.
    """
    return {
        first_lba + PRIMARY_OFFSET: make_primary_volume_descriptor(
            lba=first_lba + PRIMARY_OFFSET,
            volume_identifier=volume_identifier,
        ),
        first_lba + PARTITION_OFFSET: make_partition_descriptor(
            first_lba + PARTITION_OFFSET,
        ),
        first_lba + LOGICAL_OFFSET: make_logical_volume_descriptor(
            lba=first_lba + LOGICAL_OFFSET,
            logical_volume_identifier=logical_volume_identifier,
            partition_maps=partition_maps,
        ),
        first_lba + TERMINATING_OFFSET: make_terminating_descriptor(
            first_lba + TERMINATING_OFFSET,
        ),
    }


def make_udf_sectors(
    logical_volume_identifier: str = LOGICAL_VOLUME_IDENTIFIER,
    volume_identifier: str = VOLUME_IDENTIFIER,
) -> dict[int, bytes]:
    """Return the sectors of a valid UDF volume on a disc of UDF_SECTOR_COUNT.

    Both copies of the sequence are the same, and so are both anchors. Its one
    partition holds the File Set Descriptor at FILE_SET_BLOCK, and the root
    directory's File Entry at ROOT_BLOCK.

    Args:
        logical_volume_identifier: The name its Logical Volume Descriptors give
            the volume.
        volume_identifier: The name its Primary Volume Descriptors give the
            volume.
    """
    sectors = {lba: make_anchor(lba) for lba in ANCHOR_LBAS}
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        sectors |= make_volume_sequence(
            first_lba=first_lba,
            logical_volume_identifier=logical_volume_identifier,
            volume_identifier=volume_identifier,
        )
    sectors[PARTITION_FIRST_LBA + FILE_SET_BLOCK] = make_file_set_descriptor(
        FILE_SET_BLOCK,
    )
    sectors[PARTITION_FIRST_LBA + ROOT_BLOCK] = make_file_entry(ROOT_BLOCK)
    return sectors


def _add_directory(
    sectors: dict[int, bytes],
    files: FileSource,
    path: str,
    parent_block: int,
    first_free_block: int,
) -> int:
    """Add the directory at `path` in `files` to `sectors`.

    Args:
        sectors: The volume's sectors, by address, which the directory is added
            to.
        files: The files to take the directory from.
        path: The directory's path in `files`.
        parent_block: The block holding its parent directory's File Entry.
        first_free_block: The block its File Entry takes. Its files' File
            Entries and data take the blocks after it.

    Returns:
        The first block still free after the directory and its files.
    """
    block = first_free_block

    # Start with the FID of the parent directory: every directory has exactly
    # one (ECMA-167 part 4 section 8.6), first (UDF 2.60 section 2.3.4). A
    # directory's FIDs are in its File Entry, so their tags give its block.
    fids = make_file_identifier_descriptor(
        file_identifier=b"",
        icb=make_long_ad(block=parent_block, size_bytes=SECTOR_SIZE_BYTES),
        characteristics=DIRECTORY_CHARACTERISTIC | PARENT_CHARACTERISTIC,
        tag_location=block,
    )

    # Add each file, and the FID naming it, with its File Entry in the next free
    # block.
    free_block = block + 1
    for name in files.list_directory(path):
        child_path = path.rstrip("/") + "/" + name
        child_block = free_block
        is_directory = files.is_directory(child_path)
        fids += make_file_identifier_descriptor(
            file_identifier=encode_compressed_unicode(name),
            icb=make_long_ad(block=child_block, size_bytes=SECTOR_SIZE_BYTES),
            characteristics=DIRECTORY_CHARACTERISTIC if is_directory else 0,
            tag_location=block,
        )
        if is_directory:
            free_block = _add_directory(
                sectors=sectors,
                files=files,
                path=child_path,
                parent_block=block,
                first_free_block=child_block,
            )
            continue

        # A file's data is in one extent, in the blocks after its File Entry.
        data = files.read_file(child_path)
        block_count = math.ceil(len(data) / SECTOR_SIZE_BYTES)
        data_block = child_block + 1
        sectors[PARTITION_FIRST_LBA + child_block] = make_file_entry(
            block=child_block,
            allocation_descriptors=(
                make_short_ad(block=data_block, size_bytes=len(data))
                if data
                else b""
            ),
            size_bytes=len(data),
            file_type=PLAIN_FILE_TYPE,
        )
        for index in range(block_count):
            start = index * SECTOR_SIZE_BYTES
            sectors[PARTITION_FIRST_LBA + data_block + index] = data[
                start : start + SECTOR_SIZE_BYTES
            ]
        free_block = data_block + block_count

    # Add the directory's File Entry, holding its FIDs, which must fit in its
    # block.
    directory_file_entry = make_file_entry(
        block=block,
        allocation_descriptors=fids,
        size_bytes=len(fids),
        allocation_type=3,
    )
    assert len(directory_file_entry) <= SECTOR_SIZE_BYTES, (
        f"the directory {path!a} has too many files for its File Entry"
    )
    sectors[PARTITION_FIRST_LBA + block] = directory_file_entry
    return free_block


def make_udf_sectors_with_files(files: Mapping[str, bytes]) -> dict[int, bytes]:
    """Return the sectors of a valid UDF volume holding `files`.

    The directories on the way are made, each listing its names in the order
    `files` first gives them. Each file's File Entry takes the next free block
    of the partition, depth first from the root directory's at ROOT_BLOCK, and a
    file's data the blocks after it. Every directory's FIDs are in its File
    Entry, which has room for a few dozen.

    Args:
        files: Each file's data by its path, as `FileSourceFake` takes it. Each
            directory's FIDs must fit in its File Entry, and the files in the
            partition.
    """
    # Arrange the files in directories as `FileSourceFake` does, which checks
    # that a disc could hold them.
    file_source = FileSourceFake(files)

    # Add them to a volume, from the root directory, whose File Entry is at
    # ROOT_BLOCK, and which is its own parent (ECMA-167 part 4 section 8.6).
    sectors = make_udf_sectors()
    first_free_block = _add_directory(
        sectors=sectors,
        files=file_source,
        path="/",
        parent_block=ROOT_BLOCK,
        first_free_block=ROOT_BLOCK,
    )
    assert first_free_block <= PARTITION_SECTOR_COUNT, (
        f"the files need {first_free_block} blocks, more than the partition's "
        f"{PARTITION_SECTOR_COUNT}"
    )
    return sectors


def list_metadata_block_lbas(
    extents: Sequence[tuple[int, int]] = METADATA_FILE_EXTENTS,
) -> list[int]:
    """Return the sectors of a metadata file's blocks, in block order.

    Args:
        extents: The file's extents, each (first block, block count) in the
            physical partition.
    """
    return [
        PARTITION_FIRST_LBA + first_block + index
        for first_block, block_count in extents
        for index in range(block_count)
    ]


def make_metadata_udf_sectors(
    *,
    duplicate_metadata: bool = True,
) -> dict[int, bytes]:
    """Return the sectors of a valid UDF volume with a metadata partition.

    The metadata partition holds the File Set Descriptor at its block
    FILE_SET_BLOCK, and the root directory's File Entry at ROOT_BLOCK.

    Args:
        duplicate_metadata: Whether the mirror file's data is a copy in other
            sectors. If not, the mirror file gives the metadata file's sectors.
    """
    # The volume, whose second partition map is the metadata partition's, and
    # whose File Set Descriptor is there.
    maps = (
        make_type_1_map(),
        make_metadata_partition_map(
            metadata_file_block=METADATA_FILE_BLOCK,
            mirror_file_block=MIRROR_FILE_BLOCK,
            duplicate_metadata=duplicate_metadata,
        ),
    )
    sectors = {lba: make_anchor(lba) for lba in ANCHOR_LBAS}
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        sectors |= make_volume_sequence(
            first_lba=first_lba,
            partition_maps=maps,
        )
        logical_lba = first_lba + LOGICAL_OFFSET
        sectors[logical_lba] = with_bytes(
            sector=sectors[logical_lba],
            offset=248,  # Logical Volume Contents Use
            data=make_long_ad(
                block=FILE_SET_BLOCK,
                size_bytes=SECTOR_SIZE_BYTES,
                partition_reference=1,
            ),
        )

    # The metadata file and its mirror. If `duplicate_metadata`, each gives the
    # metadata partition's blocks in its own sectors; if not, the mirror gives
    # the metadata file's.
    mirror_extents = (
        MIRROR_FILE_EXTENTS if duplicate_metadata else METADATA_FILE_EXTENTS
    )
    for block, file_type, extents in (
        (METADATA_FILE_BLOCK, METADATA_FILE_TYPE, METADATA_FILE_EXTENTS),
        (MIRROR_FILE_BLOCK, METADATA_MIRROR_FILE_TYPE, mirror_extents),
    ):
        lbas = list_metadata_block_lbas(extents)
        sectors[PARTITION_FIRST_LBA + block] = make_file_entry(
            block=block,
            allocation_descriptors=b"".join(
                make_short_ad(
                    block=first_block,
                    size_bytes=block_count * SECTOR_SIZE_BYTES,
                )
                for first_block, block_count in extents
            ),
            size_bytes=len(lbas) * SECTOR_SIZE_BYTES,
            file_type=file_type,
        )
        sectors[lbas[FILE_SET_BLOCK]] = make_file_set_descriptor(
            block=FILE_SET_BLOCK,
            root_location=make_long_ad(
                block=ROOT_BLOCK,
                size_bytes=SECTOR_SIZE_BYTES,
                partition_reference=1,
            ),
        )
        sectors[lbas[ROOT_BLOCK]] = make_file_entry(ROOT_BLOCK)
    return sectors


def make_sector_source(
    sectors: dict[int, bytes],
    unread: tuple[int, ...] = (),
) -> SectorSourceFake:
    """Return a source of UDF_SECTOR_COUNT sectors holding `sectors`.

    Args:
        sectors: Each sector's data, by its address.
        unread: The addresses of the sectors that weren't read.
    """
    return SectorSourceFake(
        sector_count=UDF_SECTOR_COUNT,
        sectors=sectors,
        unread=unread,
    )

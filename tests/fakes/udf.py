# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic UDF volume structures, as sectors for `SectorSourceFake`.

`udf_sectors` builds a small, valid volume; the other functions build its
descriptors one at a time, so a test can replace or alter any of them.
"""

# The layouts are in `disc_badger.disc.udf`. Offsets and values are restated
# here on purpose, rather than imported, so a wrong one in the reader is caught.

from binascii import crc_hqx
from collections.abc import Sequence

from disc_badger.disc import SECTOR_SIZE_BYTES
from disc_badger.disc.udf.descriptor_tag import TagIdentifier
from disc_badger.disc.udf.partition import UdfPartitionPhysical
from disc_badger.disc.udf.volume import UdfVolume
from tests.fakes.sector_source import SectorSourceFake

# A small disc: 1,024 sectors, with the anchor at sector 256 and at the last
# sector, the main Volume Descriptor Sequence at 32, and its reserve at 48. Each
# sequence has room for 16 sectors, UDF's minimum.
UDF_SECTOR_COUNT = 1024
MAIN_SEQUENCE_LBA = 32
RESERVE_SEQUENCE_LBA = 48
SEQUENCE_SECTOR_COUNT = 16
ANCHOR_LBAS = (256, UDF_SECTOR_COUNT - 1)

# The volume's one partition, between the anchors.
PARTITION_FIRST_LBA = 272
PARTITION_SECTOR_COUNT = 512

# Where each descriptor is in a sequence this module builds.
PRIMARY_OFFSET = 0
PARTITION_OFFSET = 1
LOGICAL_OFFSET = 2
TERMINATING_OFFSET = 3

LOGICAL_VOLUME_IDENTIFIER = "MY_DISC"
VOLUME_IDENTIFIER = "PVD_NAME"

# Where each sequence `udf_sectors` builds has its Logical Volume Descriptor.
MAIN_LOGICAL_LBA = MAIN_SEQUENCE_LBA + LOGICAL_OFFSET
RESERVE_LOGICAL_LBA = RESERVE_SEQUENCE_LBA + LOGICAL_OFFSET

# The volume `udf_sectors` builds, as the reader should find it.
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

COMPRESSION_ID_8_BITS = 8
COMPRESSION_ID_16_BITS = 16

_DESCRIPTOR_SIZE_BYTES = 512
_TAG_SIZE_BYTES = 16
_DESCRIPTOR_VERSION = 3


def _u16(value: int) -> bytes:
    return value.to_bytes(length=2, byteorder="little")


def _u32(value: int) -> bytes:
    return value.to_bytes(length=4, byteorder="little")


def dstring(
    text: str,
    size_bytes: int,
    compression_id: int = COMPRESSION_ID_8_BITS,
) -> bytes:
    """Return `text` as a dstring field, in 8-bit or 16-bit characters.

    Any other Compression ID gets 8-bit characters.
    """
    encoding = (
        "utf-16-be" if compression_id == COMPRESSION_ID_16_BITS else "latin-1"
    )
    used = bytes([compression_id]) + text.encode(encoding) if text else b""
    return used.ljust(size_bytes - 1, b"\0") + bytes([len(used)])


def entity_id(identifier: str) -> bytes:
    """Return an EntityID with this Identifier, and no flags or suffix."""
    return (b"\0" + identifier.encode("ascii")).ljust(32, b"\0")


def descriptor(
    identifier: int,
    tag_location: int,
    body: bytes,
) -> bytes:
    """Return a descriptor: a valid tag, then `body`, the bytes after it.

    `tag_location` is its sector.
    """
    tag = bytearray(_TAG_SIZE_BYTES)
    tag[0:2] = _u16(identifier)
    tag[2:4] = _u16(_DESCRIPTOR_VERSION)
    tag[8:10] = _u16(crc_hqx(body, 0))
    tag[10:12] = _u16(len(body))
    tag[12:16] = _u32(tag_location)
    tag[4] = sum(tag) % 256  # the checksum, of every byte but itself (still 0)
    return bytes(tag) + body


def with_bytes(
    sector: bytes,
    offset: int,
    data: bytes,
) -> bytes:
    """Return a descriptor with `data` at `offset`, and a tag to match."""
    changed = sector[:offset] + data + sector[offset + len(data) :]
    return descriptor(
        int.from_bytes(sector[0:2], byteorder="little"),  # Tag Identifier
        int.from_bytes(sector[12:16], byteorder="little"),  # Tag Location
        changed[_TAG_SIZE_BYTES:],
    )


def with_bad_crc(sector: bytes) -> bytes:
    """Return a descriptor whose CRC is wrong, though its tag is valid."""
    tag = bytearray(sector[:_TAG_SIZE_BYTES])
    tag[8] ^= 0xFF  # the CRC's first byte
    tag[4] = (sum(tag) - tag[4]) % 256  # the checksum, of every byte but itself
    return bytes(tag) + sector[_TAG_SIZE_BYTES:]


def with_bad_checksum(sector: bytes) -> bytes:
    """Return a descriptor whose tag checksum is wrong."""
    return sector[:4] + bytes([(sector[4] + 1) % 256]) + sector[5:]


def extent_ad(
    lba: int,
    sector_count: int,
) -> bytes:
    """Return an extent_ad: its length in bytes, then its first sector."""
    return _u32(sector_count * SECTOR_SIZE_BYTES) + _u32(lba)


def anchor(
    lba: int,
    main_lba: int = MAIN_SEQUENCE_LBA,
    reserve_lba: int | None = RESERVE_SEQUENCE_LBA,
) -> bytes:
    """Return an Anchor Volume Descriptor Pointer."""
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[16:24] = extent_ad(main_lba, SEQUENCE_SECTOR_COUNT)
    if reserve_lba is not None:
        raw[24:32] = extent_ad(reserve_lba, SEQUENCE_SECTOR_COUNT)
    return descriptor(
        TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER,
        lba,
        bytes(raw[_TAG_SIZE_BYTES:]),
    )


def volume_descriptor_pointer(
    lba: int,
    next_lba: int,
    next_sector_count: int = SEQUENCE_SECTOR_COUNT,
) -> bytes:
    """Return a Volume Descriptor Pointer to the next extent of a sequence."""
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[20:28] = extent_ad(next_lba, next_sector_count)
    return descriptor(
        TagIdentifier.VOLUME_DESCRIPTOR_POINTER,
        lba,
        bytes(raw[_TAG_SIZE_BYTES:]),
    )


def primary_volume_descriptor(
    lba: int,
    volume_identifier: str = VOLUME_IDENTIFIER,
    sequence_number: int = 1,
) -> bytes:
    """Return a Primary Volume Descriptor."""
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[16:20] = _u32(sequence_number)
    raw[24:56] = dstring(volume_identifier, size_bytes=32)
    return descriptor(
        TagIdentifier.PRIMARY_VOLUME_DESCRIPTOR,
        lba,
        bytes(raw[_TAG_SIZE_BYTES:]),
    )


def partition_descriptor(
    lba: int,
    partition_number: int = 0,
    sequence_number: int = 1,
    first_lba: int = PARTITION_FIRST_LBA,
    sector_count: int = PARTITION_SECTOR_COUNT,
) -> bytes:
    """Return a Partition Descriptor."""
    raw = bytearray(_DESCRIPTOR_SIZE_BYTES)
    raw[16:20] = _u32(sequence_number)
    raw[22:24] = _u16(partition_number)
    raw[188:192] = _u32(first_lba)
    raw[192:196] = _u32(sector_count)
    return descriptor(
        TagIdentifier.PARTITION_DESCRIPTOR,
        lba,
        bytes(raw[_TAG_SIZE_BYTES:]),
    )


def type_1_map(partition_number: int = 0) -> bytes:
    """Return a Type 1 Partition Map, naming a partition on this disc."""
    volume_sequence_number = 1
    return bytes([1, 6]) + _u16(volume_sequence_number) + _u16(partition_number)


def type_2_map(
    identifier: str,
    partition_number: int = 0,
) -> bytes:
    """Return a Type 2 Partition Map of the kind `identifier` names."""
    volume_sequence_number = 1
    return (
        bytes([2, 64, 0, 0])
        + entity_id(identifier)
        + _u16(volume_sequence_number)
        + _u16(partition_number)
    ).ljust(64, b"\0")


def metadata_partition_map(
    metadata_file_block: int,
    mirror_file_block: int,
    partition_number: int = 0,
    *,
    duplicate_metadata: bool = True,
) -> bytes:
    """Return a Metadata Partition Map, a Type 2 map."""
    raw = bytearray(type_2_map("*UDF Metadata Partition", partition_number))
    raw[40:44] = _u32(metadata_file_block)
    raw[44:48] = _u32(mirror_file_block)
    raw[58] = 1 if duplicate_metadata else 0  # Flags
    return bytes(raw)


def logical_volume_descriptor(
    lba: int,
    logical_volume_identifier: str = LOGICAL_VOLUME_IDENTIFIER,
    sequence_number: int = 1,
    block_size_bytes: int = SECTOR_SIZE_BYTES,
    partition_maps: Sequence[bytes] = (type_1_map(),),
) -> bytes:
    """Return a Logical Volume Descriptor."""
    maps = b"".join(partition_maps)
    raw = bytearray(440 + len(maps))
    raw[16:20] = _u32(sequence_number)
    raw[84:212] = dstring(logical_volume_identifier, size_bytes=128)
    raw[212:216] = _u32(block_size_bytes)
    raw[264:268] = _u32(len(maps))
    raw[268:272] = _u32(len(partition_maps))
    raw[440:] = maps
    return descriptor(
        TagIdentifier.LOGICAL_VOLUME_DESCRIPTOR,
        lba,
        bytes(raw[_TAG_SIZE_BYTES:]),
    )


def terminating_descriptor(tag_location: int) -> bytes:
    """Return a Terminating Descriptor, ending a sequence, at `tag_location`."""
    return descriptor(
        TagIdentifier.TERMINATING_DESCRIPTOR,
        tag_location,
        bytes(_DESCRIPTOR_SIZE_BYTES - _TAG_SIZE_BYTES),
    )


def volume_sequence(
    first_lba: int,
    logical_volume_identifier: str = LOGICAL_VOLUME_IDENTIFIER,
    volume_identifier: str = VOLUME_IDENTIFIER,
) -> dict[int, bytes]:
    """Return a Volume Descriptor Sequence starting at `first_lba`, by sector.

    It holds a Primary Volume Descriptor, a Partition Descriptor, a Logical
    Volume Descriptor with one Type 1 Partition Map, and a Terminating
    Descriptor.
    """
    return {
        first_lba + PRIMARY_OFFSET: primary_volume_descriptor(
            first_lba + PRIMARY_OFFSET,
            volume_identifier,
        ),
        first_lba + PARTITION_OFFSET: partition_descriptor(
            first_lba + PARTITION_OFFSET,
        ),
        first_lba + LOGICAL_OFFSET: logical_volume_descriptor(
            first_lba + LOGICAL_OFFSET,
            logical_volume_identifier,
        ),
        first_lba + TERMINATING_OFFSET: terminating_descriptor(
            first_lba + TERMINATING_OFFSET,
        ),
    }


def udf_sectors(
    logical_volume_identifier: str = LOGICAL_VOLUME_IDENTIFIER,
    volume_identifier: str = VOLUME_IDENTIFIER,
) -> dict[int, bytes]:
    """Return the sectors of a valid UDF volume on a disc of UDF_SECTOR_COUNT.

    Both copies of the sequence are the same, and so are both anchors.
    """
    sectors = {lba: anchor(lba) for lba in ANCHOR_LBAS}
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        sectors |= volume_sequence(
            first_lba,
            logical_volume_identifier,
            volume_identifier,
        )
    return sectors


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

# SPDX-License-Identifier: GPL-3.0-or-later
"""Descriptor tags: what each descriptor is, and whether it's intact."""

import logging
from binascii import crc_hqx
from dataclasses import dataclass
from enum import IntEnum, unique

from disc_badger.disc.udf.basic_types import format_standard_name, parse_uint

_LOGGER = logging.getLogger(__name__)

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
#     bytes 12-15  Tag Location (where the descriptor is: its sector for a
#                  volume descriptor, or its block in its partition for a
#                  descriptor of a file, part 4 section 7.2.8)
_TAG_SIZE_BYTES = 16
_TAG_IDENTIFIER_BYTES = slice(0, 2)
_TAG_CHECKSUM_BYTE = 4
_DESCRIPTOR_CRC_BYTES = slice(8, 10)
_DESCRIPTOR_CRC_LENGTH_BYTES = slice(10, 12)
_TAG_LOCATION_BYTES = slice(12, 16)
_TAG_CHECKSUM_MODULUS = 256


# The values are from ECMA-167 part 3, figure 3, and part 4, figure 3.
@unique
class TagIdentifier(IntEnum):
    """What a descriptor is, from its tag."""

    PRIMARY_VOLUME_DESCRIPTOR = 1
    ANCHOR_VOLUME_DESCRIPTOR_POINTER = 2
    VOLUME_DESCRIPTOR_POINTER = 3
    PARTITION_DESCRIPTOR = 5
    LOGICAL_VOLUME_DESCRIPTOR = 6
    TERMINATING_DESCRIPTOR = 8
    FILE_SET_DESCRIPTOR = 256
    FILE_IDENTIFIER_DESCRIPTOR = 257
    ALLOCATION_EXTENT_DESCRIPTOR = 258
    FILE_ENTRY = 261
    EXTENDED_FILE_ENTRY = 266

    @property
    def descriptor_name(self) -> str:
        """The descriptor's name, as ECMA-167 writes it."""
        return format_standard_name(self.name)


@dataclass(frozen=True)
class Tag:
    """The tag of a descriptor that passed its checks.

    Attributes:
        identifier: What the descriptor is: a `TagIdentifier`, or another
            number.
        bad_crc: Whether the descriptor's CRC is wrong.
    """

    identifier: int
    bad_crc: bool


def parse_tag(
    descriptor_bytes: bytes,
    tag_location: int | None,
) -> Tag | None:
    """Return a descriptor's tag, or None if the descriptor is absent.

    A descriptor counts as absent when `descriptor_bytes` is shorter than a tag,
    the tag's checksum is wrong, the tag names another location, or the CRC
    covers more bytes than `descriptor_bytes`.

    Args:
        descriptor_bytes: The descriptor, starting with its tag.
        tag_location: Where the descriptor is, as its tag's Tag Location says:
            its sector, or for a descriptor of a file, its block in its
            partition; None if its location isn't checked.
    """
    # If the descriptor is long enough, take the tag from its start.
    if len(descriptor_bytes) < _TAG_SIZE_BYTES:
        return None
    tag_bytes = descriptor_bytes[:_TAG_SIZE_BYTES]

    # Check the tag's checksum, which covers every byte of it but its own.
    checksum = sum(tag_bytes) - tag_bytes[_TAG_CHECKSUM_BYTE]
    if checksum % _TAG_CHECKSUM_MODULUS != tag_bytes[_TAG_CHECKSUM_BYTE]:
        return None

    # If the descriptor's location is checked, check it's where the tag says, so
    # a stray copy found elsewhere isn't taken for it.
    if (
        tag_location is not None
        and parse_uint(tag_bytes[_TAG_LOCATION_BYTES]) != tag_location
    ):
        return None

    # If the descriptor holds the bytes after the tag, compute their CRC.
    crc_end = _TAG_SIZE_BYTES + parse_uint(
        tag_bytes[_DESCRIPTOR_CRC_LENGTH_BYTES]
    )
    if crc_end > len(descriptor_bytes):
        return None
    crc = crc_hqx(descriptor_bytes[_TAG_SIZE_BYTES:crc_end], 0)

    return Tag(
        identifier=parse_uint(tag_bytes[_TAG_IDENTIFIER_BYTES]),
        bad_crc=crc != parse_uint(tag_bytes[_DESCRIPTOR_CRC_BYTES]),
    )


def log_bad_crc(
    identifier: TagIdentifier,
    descriptor_location: str,
) -> None:
    """Log that a descriptor with a bad CRC is used, as no other could be.

    Args:
        identifier: What the descriptor is.
        descriptor_location: Where it is, such as "sector 256" or "block 10 of
            partition 0".
    """
    _LOGGER.warning(
        "UDF %s in %s has a bad CRC; used anyway",
        identifier.descriptor_name,
        descriptor_location,
    )

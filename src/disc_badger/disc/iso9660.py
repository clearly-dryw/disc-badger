# SPDX-License-Identifier: GPL-3.0-or-later
"""The volume name in a disc's ISO 9660 file system, if it has one.

Many DVDs carry an ISO 9660 file system beside UDF, for older systems. Only its
name is read, where UDF gives none.
"""

# ISO 9660's volume descriptors start at sector 16 (ECMA-119 section 6.7.1); the
# first is the Primary Volume Descriptor. Its layout, from section 8.4, table 4,
# which counts from 1; these count from 0::
#
#     byte 0          Volume Descriptor Type (1: a Primary Volume Descriptor)
#     bytes 1-5       Standard Identifier ("CD001")
#     byte 6          Volume Descriptor Version
#     byte 7          Unused Field
#     bytes 8-39      System Identifier
#     bytes 40-71     Volume Identifier (ASCII, ended by spaces)
#     bytes 72-2047   further fields, not read here

from disc_badger.disc.sector_source import SectorSource

_PRIMARY_VOLUME_DESCRIPTOR_LBA = 16
_VOLUME_DESCRIPTOR_TYPE_BYTE = 0
_PRIMARY_VOLUME_DESCRIPTOR_TYPE = 1
_STANDARD_IDENTIFIER_BYTES = slice(1, 6)
_STANDARD_IDENTIFIER = b"CD001"
_VOLUME_IDENTIFIER_BYTES = slice(40, 72)


def read_volume_identifier(source: SectorSource) -> str | None:
    """Return the volume's name, from its ISO 9660 file system.

    Args:
        source: Where to read the disc's sectors from.

    Returns:
        The name, or None if the disc has no ISO 9660 file system or name.

    Raises:
        UnreadError: If the sector the name would be in can't be read.
    """
    # Check the sector holds a Primary Volume Descriptor.
    sector = source.read(lba=_PRIMARY_VOLUME_DESCRIPTOR_LBA, count=1)
    if (
        sector[_VOLUME_DESCRIPTOR_TYPE_BYTE] != _PRIMARY_VOLUME_DESCRIPTOR_TYPE
        or sector[_STANDARD_IDENTIFIER_BYTES] != _STANDARD_IDENTIFIER
    ):
        return None

    # Read the name. It should be ASCII padded with spaces; anything else is
    # replaced, and zeros are treated as padding too.
    name = sector[_VOLUME_IDENTIFIER_BYTES].decode("ascii", errors="replace")
    return name.rstrip(" \0") or None

# SPDX-License-Identifier: GPL-3.0-or-later
"""Extents, by which a descriptor says where something else is."""

from dataclasses import dataclass

from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES
from disc_badger.disc.udf.basic_types import parse_uint

# An extent_ad, from ECMA-167 part 3 section 7.1, figure 1::
#
#     bytes 0-3  Extent Length (in bytes)
#     bytes 4-7  Extent Location (its first sector)
_EXTENT_LENGTH_BYTES = slice(0, 4)
_EXTENT_LOCATION_BYTES = slice(4, 8)
_EXTENT_SIZE_BYTES = 8


@dataclass(frozen=True)
class Extent:
    """A run of sectors: where it starts, and how many bytes it holds.

    Attributes:
        lba: The first sector.
        size_bytes: How many bytes it holds, which may end partway through a
            sector.
    """

    lba: int
    size_bytes: int

    @property
    def sector_count(self) -> int:
        """How many whole sectors it holds."""
        return self.size_bytes // SECTOR_SIZE_BYTES


def parse_extent(
    descriptor_bytes: bytes,
    offset: int,
) -> Extent:
    """Return the extent_ad at `offset` in a descriptor.

    Args:
        descriptor_bytes: The descriptor.
        offset: Where the extent_ad starts in it, in bytes.
    """
    extent_bytes = descriptor_bytes[offset : offset + _EXTENT_SIZE_BYTES]
    return Extent(
        lba=parse_uint(extent_bytes[_EXTENT_LOCATION_BYTES]),
        size_bytes=parse_uint(extent_bytes[_EXTENT_LENGTH_BYTES]),
    )

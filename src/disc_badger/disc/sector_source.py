# SPDX-License-Identifier: GPL-3.0-or-later
"""Sector sources, where the parsers get a disc's sectors from, and runs."""

# Every parser reads a disc's sectors through a source, so the same parser reads
# a disc in a drive, a rip folder, or test data, and never needs to know which.
# A source never hands over bytes it doesn't have. A sector it can't supply
# raises UnreadError, rather than reading as zeros, which a parser would take
# for real data: an empty directory, or no file system at all.

from dataclasses import dataclass
from typing import Protocol

SECTOR_SIZE_BYTES = 2048
"""The size of a sector on a DVD or Blu-ray."""


class UnreadError(Exception):
    """A sector a source can't supply: untried, failed, or past the disc's end.

    An untried sector hasn't been asked for yet; a failed one was, and gave no
    data.

    Attributes:
        lba: The address of the first sector that can't be supplied.
    """

    def __init__(self, lba: int) -> None:
        """Record the address of the first sector that can't be supplied.

        Args:
            lba: The sector's address.
        """
        self.lba = lba
        super().__init__(f"sector {lba} wasn't read")


class SectorSource(Protocol):
    """The sectors of one disc, wherever they come from.

    A source may read them from a drive, from a rip folder's cache, or from a
    disc image; a map, where there is one, says which sectors were read.

    Attributes:
        sector_count: How many sectors the disc has.
    """

    sector_count: int

    def read(
        self,
        lba: int,
        count: int,
    ) -> bytes:
        """Return `count` sectors from address `lba`, 2,048 bytes each.

        Return all of them or none.

        Args:
            lba: The first sector's address, 0 or more.
            count: How many sectors to read, 1 or more.

        Raises:
            UnreadError: If any can't be supplied, such as one past the end of
                the disc. It names the lowest-numbered of them, whatever order
                the source reads in.
        """
        # Every implementation raises ValueError for a negative `lba`, or a
        # `count` under 1: either is a caller's bug.
        ...


@dataclass(frozen=True)
class SectorRange:
    """A run of consecutive sectors on the disc.

    Attributes:
        first_lba: The address of its first sector.
        sector_count: How many sectors it holds, 1 or more.
    """

    first_lba: int
    sector_count: int

    @property
    def stop_lba(self) -> int:
        """The address of the sector after its last."""
        return self.first_lba + self.sector_count

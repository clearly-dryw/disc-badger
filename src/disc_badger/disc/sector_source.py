# SPDX-License-Identifier: GPL-3.0-or-later
"""Sector sources: where the parsers get a disc's sectors from."""

# Every parser reads a disc's sectors through a source, so the same parser reads
# a disc in a drive, a rip folder, or test data, and never needs to know which.
# A source never hands over bytes it doesn't have. A sector it can't supply
# raises UnreadError, rather than reading as zeros, which a parser would take
# for real data: an empty directory, or no file system at all.
#
# A sector is named by its LBA (logical block address): its number, counting
# from 0 at the start of the disc.

from typing import Protocol

SECTOR_SIZE_BYTES = 2048
"""The size of a sector on a DVD or Blu-ray."""


class UnreadError(Exception):
    """A sector a source can't supply: untried, failed, or past the disc's end.

    An untried sector hasn't been asked for yet; a failed one was, and gave no
    data.
    """

    def __init__(self, lba: int) -> None:
        """Record the address of the first sector that can't be supplied."""
        self.lba = lba
        super().__init__(f"sector {lba} wasn't read")


class SectorSource(Protocol):
    """The sectors of one disc, wherever they come from.

    A source may read them from a drive, from a rip folder's cache, or from a
    disc image; a map, where there is one, says which sectors were read.
    """

    sector_count: int
    """How many sectors the disc has."""

    def read(
        self,
        lba: int,
        count: int,
    ) -> bytes:
        """Return `count` sectors from address `lba`, 2,048 bytes each.

        Return all of them or none. If any can't be supplied, such as one past
        the end of the disc, raise UnreadError naming the lowest-numbered of
        them, whatever order the source reads in. A negative `lba`, or a `count`
        under 1, is a bug: raise ValueError.
        """
        ...

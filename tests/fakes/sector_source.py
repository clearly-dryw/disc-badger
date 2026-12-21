# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for a sector source: `SectorSourceFake`."""

from collections.abc import Iterable, Mapping
from typing import override

from disc_badger.disc import SECTOR_SIZE_BYTES, SectorSource, UnreadError


class SectorSourceFake(SectorSource):
    """Synthetic sectors in memory, some of them unread.

    A sector missing from `sectors` reads as zeros, unless it's in `unread`; a
    shorter one is padded with zeros. Every read is recorded in `reads`.

    Attributes:
        sector_count: How many sectors the disc has.
        sectors: Each sector's data, by its address.
        unread: The addresses of the sectors that weren't read.
        reads: Each read's address and count, in order.
    """

    def __init__(
        self,
        sector_count: int,
        sectors: Mapping[int, bytes] | None = None,
        unread: Iterable[int] = (),
    ) -> None:
        """Hold the sectors.

        Args:
            sector_count: How many sectors the disc has.
            sectors: Each sector's data, by its address, each at most 2,048
                bytes, or None for none.
            unread: The addresses of the sectors that weren't read.
        """
        self.sector_count = sector_count
        self.sectors = dict(sectors or {})
        self.unread = set(unread)
        self.reads: list[tuple[int, int]] = []
        oversized = [
            lba
            for lba, data in self.sectors.items()
            if len(data) > SECTOR_SIZE_BYTES
        ]
        if oversized:
            raise ValueError(f"sectors longer than 2,048 bytes: {oversized}")

    @override
    def read(
        self,
        lba: int,
        count: int,
    ) -> bytes:
        if lba < 0 or count < 1:
            raise ValueError(f"no sectors to read at {lba}, count {count}")
        self.reads.append((lba, count))
        data = bytearray()
        for sector in range(lba, lba + count):
            if sector >= self.sector_count or sector in self.unread:
                raise UnreadError(sector)
            sector_data = self.sectors.get(sector, b"")
            data += sector_data.ljust(SECTOR_SIZE_BYTES, b"\0")
        return bytes(data)

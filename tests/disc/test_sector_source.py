# SPDX-License-Identifier: GPL-3.0-or-later

from disc_badger.disc import UnreadError
from disc_badger.disc.sector_source import SectorRange

ANCHOR_LBA = 256  # any address; this is where UDF's anchor is


def test_an_unread_sector_is_named() -> None:
    error = UnreadError(ANCHOR_LBA)
    assert error.lba == ANCHOR_LBA
    assert str(error) == "sector 256 wasn't read"


# A run, and the run after it.
RUN = SectorRange(first_lba=10, sector_count=5)
RUN_AFTER = SectorRange(first_lba=15, sector_count=2)


def test_a_sector_range_stops_after_its_last_sector() -> None:
    assert RUN.stop_lba == RUN_AFTER.first_lba

# SPDX-License-Identifier: GPL-3.0-or-later

from disc_badger.disc import UnreadError

ANCHOR_LBA = 256  # any address; this is where UDF's anchor is


def test_an_unread_sector_is_named() -> None:
    error = UnreadError(ANCHOR_LBA)
    assert error.lba == ANCHOR_LBA
    assert str(error) == "sector 256 wasn't read"

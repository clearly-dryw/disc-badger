# SPDX-License-Identifier: GPL-3.0-or-later
"""The volume name in an ISO 9660 file system."""

import pytest

from disc_badger.disc import UnreadError
from disc_badger.disc.iso9660 import read_volume_identifier
from tests.fakes import (
    ISO9660_PRIMARY_LBA,
    SectorSourceFake,
    iso9660_primary_volume_descriptor,
)


@pytest.mark.parametrize(
    ("sector", "name"),
    [
        (iso9660_primary_volume_descriptor("ISO_NAME"), "ISO_NAME"),
        (iso9660_primary_volume_descriptor(""), None),
        (b"\x01CD001\x01\x00" + bytes(64), None),  # padded with zeros
        (b"\x02CD001" + bytes(34) + b"ISO_NAME", None),  # not a primary one
        (b"\x01CD002" + bytes(34) + b"ISO_NAME", None),  # not ISO 9660
    ],
    ids=["name", "spaces", "zeros", "another type", "another standard"],
)
def test_read_volume_identifier(
    sector: bytes,
    name: str | None,
) -> None:
    source = SectorSourceFake(
        sector_count=32,
        sectors={ISO9660_PRIMARY_LBA: sector},
    )
    assert read_volume_identifier(source) == name


def test_read_volume_identifier_needs_its_sector() -> None:
    source = SectorSourceFake(sector_count=32, unread=[ISO9660_PRIMARY_LBA])
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = read_volume_identifier(source)

# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscStructure`: how one disc is organized, and its label."""

import logging

import pytest

from disc_badger.disc import (
    DiscFormatError,
    DiscStructure,
    UdfVolume,
    UnreadError,
)
from disc_badger.disc.udf import UdfPartitionPhysical
from tests.fakes import (
    ANCHOR_LBAS,
    COMPRESSION_ID_16_BITS,
    ISO9660_PRIMARY_LBA,
    LOGICAL_OFFSET,
    MAIN_SEQUENCE_LBA,
    PARTITION_FIRST_LBA,
    PARTITION_SECTOR_COUNT,
    RESERVE_SEQUENCE_LBA,
    UDF_SECTOR_COUNT,
    SectorSourceFake,
    dstring,
    iso9660_primary_volume_descriptor,
    logical_volume_descriptor,
    udf_sectors,
    with_bytes,
)


def structure_of(
    sectors: dict[int, bytes],
    unread: tuple[int, ...] = (),
) -> DiscStructure:
    """Return the structure read from a source of UDF_SECTOR_COUNT sectors."""
    return DiscStructure(
        SectorSourceFake(
            sector_count=UDF_SECTOR_COUNT,
            sectors=sectors,
            unread=unread,
        ),
    )


def test_structure_reads_its_udf_volume() -> None:
    structure = structure_of(udf_sectors())
    assert structure.sector_count == UDF_SECTOR_COUNT
    assert structure.udf_volume == UdfVolume(
        logical_volume_identifier="MY_DISC",
        volume_identifier="PVD_NAME",
        partitions=(
            UdfPartitionPhysical(
                number=0,
                first_lba=PARTITION_FIRST_LBA,
                sector_count=PARTITION_SECTOR_COUNT,
            ),
        ),
    )


@pytest.mark.parametrize(
    ("logical_volume_identifier", "volume_identifier", "iso9660_name", "label"),
    [
        ("MY_DISC", "PVD_NAME", "ISO_NAME", "MY_DISC"),
        ("", "PVD_NAME", "ISO_NAME", "PVD_NAME"),
        ("   ", "PVD_NAME", "ISO_NAME", "PVD_NAME"),
        ("", "", "ISO_NAME", "ISO_NAME"),
        ("", "", None, None),
        (" MY_DISC  ", "", None, "MY_DISC"),
    ],
    ids=[
        "logical volume",
        "primary volume",
        "only spaces",
        "ISO 9660",
        "nothing",
        "spaces trimmed",
    ],
)
def test_structure_label_is_its_first_name(
    logical_volume_identifier: str,
    volume_identifier: str,
    iso9660_name: str | None,
    label: str,
) -> None:
    sectors = udf_sectors(logical_volume_identifier, volume_identifier)
    if iso9660_name is not None:
        sectors[ISO9660_PRIMARY_LBA] = iso9660_primary_volume_descriptor(
            iso9660_name,
        )
    assert structure_of(sectors).label == label


def test_structure_label_in_16_bit_characters() -> None:
    sectors = udf_sectors()
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        lba = first_lba + LOGICAL_OFFSET
        sectors[lba] = with_bytes(
            logical_volume_descriptor(lba),
            offset=84,  # Logical Volume Identifier
            data=dstring(
                "Ünïcode 映画",
                size_bytes=128,
                compression_id=COMPRESSION_ID_16_BITS,
            ),
        )
    assert structure_of(sectors).label == "Ünïcode 映画"


def test_structure_needs_its_udf_volume() -> None:
    iso9660_only = {
        ISO9660_PRIMARY_LBA: iso9660_primary_volume_descriptor("ISO_NAME"),
    }
    with pytest.raises(DiscFormatError, match="no UDF anchor"):
        # It raises, so there is no result to use.
        _ = structure_of(iso9660_only)
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = structure_of({}, unread=(*ANCHOR_LBAS, 767, 512))


def test_structure_label_needs_no_iso9660_sector_when_udf_names_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    structure = structure_of(udf_sectors(), unread=(ISO9660_PRIMARY_LBA,))
    assert structure.label == "MY_DISC"
    assert not caplog.records


def test_structure_label_is_none_if_iso9660_sector_is_unread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        structure = structure_of(
            udf_sectors(logical_volume_identifier="", volume_identifier=""),
            unread=(ISO9660_PRIMARY_LBA,),
        )
    assert structure.label is None
    assert caplog.messages == [
        "sector 16 wasn't read, so the disc's name may be missing",
    ]

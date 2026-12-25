# SPDX-License-Identifier: GPL-3.0-or-later

import logging

import pytest

from disc_badger.disc import (
    DiscFormatError,
    DiscStructure,
    DiscType,
    UnreadError,
)
from tests.fakes import (
    ANCHOR_SEARCH_LBAS,
    BLU_RAY_INDEX,
    COMPRESSION_ID_16_BITS,
    EXPECTED_VOLUME,
    FILE_SET_BLOCK,
    ISO9660_PRIMARY_LBA,
    LOGICAL_OFFSET,
    MAIN_SEQUENCE_LBA,
    PARTITION_FIRST_LBA,
    RESERVE_SEQUENCE_LBA,
    ROOT_BLOCK,
    UDF_SECTOR_COUNT,
    UHD_INDEX,
    SectorSourceFake,
    encode_dstring,
    make_iso9660_primary_volume_descriptor,
    make_logical_volume_descriptor,
    make_udf_sectors,
    make_udf_sectors_with_files,
    with_bytes,
)

# `make_udf_sectors_with_files` gives a file's data the block after its File
# Entry, and the first file or directory in the root directory the block after
# the root directory's.
DATA_TO_FILE_ENTRY_BLOCKS = 1
FIRST_DIRECTORY_LBA = PARTITION_FIRST_LBA + ROOT_BLOCK + 1


def read_structure(
    sectors: dict[int, bytes],
    unread: tuple[int, ...] = (),
) -> DiscStructure:
    """Return the structure read from a source of `UDF_SECTOR_COUNT` sectors.

    Args:
        sectors: Each sector's data, by its address.
        unread: The addresses of the sectors that weren't read.
    """
    return DiscStructure(
        SectorSourceFake(
            sector_count=UDF_SECTOR_COUNT,
            sectors=sectors,
            unread=unread,
        ),
    )


def test_structure_reads_its_udf_volume() -> None:
    structure = read_structure(make_udf_sectors())
    assert structure.sector_count == UDF_SECTOR_COUNT
    assert structure.udf_volume == EXPECTED_VOLUME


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
    sectors = make_udf_sectors(
        logical_volume_identifier=logical_volume_identifier,
        volume_identifier=volume_identifier,
    )
    if iso9660_name is not None:
        sectors[ISO9660_PRIMARY_LBA] = make_iso9660_primary_volume_descriptor(
            iso9660_name,
        )
    assert read_structure(sectors).label == label


def test_structure_label_in_16_bit_characters() -> None:
    sectors = make_udf_sectors()
    for first_lba in (MAIN_SEQUENCE_LBA, RESERVE_SEQUENCE_LBA):
        lba = first_lba + LOGICAL_OFFSET
        sectors[lba] = with_bytes(
            sector=make_logical_volume_descriptor(lba),
            offset=84,  # Logical Volume Identifier
            data=encode_dstring(
                text="Ünïcode 映画",
                size_bytes=128,
                compression_id=COMPRESSION_ID_16_BITS,
            ),
        )
    assert read_structure(sectors).label == "Ünïcode 映画"


def test_structure_needs_its_udf_volume() -> None:
    iso9660_only = {
        ISO9660_PRIMARY_LBA: make_iso9660_primary_volume_descriptor("ISO_NAME"),
    }
    with pytest.raises(
        DiscFormatError,
        match="no UDF ANCHOR_VOLUME_DESCRIPTOR_POINTER",
    ):
        # It raises, so there is no result to use.
        _ = read_structure(iso9660_only)
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = read_structure(sectors={}, unread=ANCHOR_SEARCH_LBAS)


def test_structure_label_needs_no_iso9660_sector_when_udf_names_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    structure = read_structure(
        sectors=make_udf_sectors(),
        unread=(ISO9660_PRIMARY_LBA,),
    )
    assert structure.label == "MY_DISC"
    assert not caplog.records


def test_structure_label_is_none_if_iso9660_sector_is_unread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        structure = read_structure(
            sectors=make_udf_sectors(
                logical_volume_identifier="",
                volume_identifier="",
            ),
            unread=(ISO9660_PRIMARY_LBA,),
        )
    assert structure.label is None
    assert caplog.messages == [
        "sector 16 wasn't read, so the disc's name may be missing",
    ]


def test_structure_reads_its_disc_type() -> None:
    sectors = make_udf_sectors_with_files({"BDMV/index.bdmv": UHD_INDEX})
    structure = read_structure(sectors)
    assert structure.disc_type == DiscType.UHD


def find_data_lba(
    sectors: dict[int, bytes],
    data: bytes,
) -> int:
    """Return the address of the one sector starting with `data`.

    Args:
        sectors: Each sector's data, by its address.
        data: What the sector starts with.
    """
    [lba] = [lba for lba, sector in sectors.items() if sector.startswith(data)]
    return lba


@pytest.mark.parametrize(
    ("blocks_before_data", "outcome"),
    [(0, "used"), (DATA_TO_FILE_ENTRY_BLOCKS, "checked")],
    ids=["data", "file entry"],
)
def test_structure_reads_the_backup_index_if_the_first_is_unread(
    blocks_before_data: int,
    outcome: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The backup makes the disc a UHD, so a UHD shows it was used.
    sectors = make_udf_sectors_with_files(
        {
            "BDMV/index.bdmv": BLU_RAY_INDEX,
            "BDMV/BACKUP/index.bdmv": UHD_INDEX,
        },
    )
    index_data_lba = find_data_lba(sectors=sectors, data=BLU_RAY_INDEX)
    unread_lba = index_data_lba - blocks_before_data
    with caplog.at_level(logging.WARNING):
        structure = read_structure(sectors=sectors, unread=(unread_lba,))
    assert structure.disc_type == DiscType.UHD
    assert caplog.messages == [
        (
            f"sector {unread_lba} wasn't read, so BDMV/index.bdmv can't be "
            f"{outcome}"
        ),
    ]


@pytest.mark.parametrize(
    ("blocks_before_data", "files"),
    [
        (0, {}),
        (DATA_TO_FILE_ENTRY_BLOCKS, {"BDMV/PLAYLIST/00000.mpls": b"MPLS0200"}),
    ],
    ids=["data", "file entry"],
)
def test_structure_asks_once_for_an_index_it_cant_read(
    blocks_before_data: int,
    files: dict[str, bytes],
) -> None:
    # With only its data unread, the index is still there, so the disc holds a
    # Blu-ray. With its File Entry unread, the index may be there or not, so the
    # directory of playlists makes the disc a Blu-ray.
    sectors = make_udf_sectors_with_files(
        {"BDMV/index.bdmv": BLU_RAY_INDEX} | files,
    )
    index_data_lba = find_data_lba(sectors=sectors, data=BLU_RAY_INDEX)
    unread_lba = index_data_lba - blocks_before_data
    source = SectorSourceFake(
        sector_count=UDF_SECTOR_COUNT,
        sectors=sectors,
        unread=(unread_lba,),
    )
    structure = DiscStructure(source)
    assert structure.disc_type == DiscType.BLU_RAY_OR_UHD
    asked = [
        (lba, sector_count)
        for lba, sector_count in source.reads
        if lba <= unread_lba < lba + sector_count
    ]
    assert len(asked) == 1


@pytest.mark.parametrize(
    "unread_lba",
    [
        PARTITION_FIRST_LBA + FILE_SET_BLOCK,
        PARTITION_FIRST_LBA + ROOT_BLOCK,
        FIRST_DIRECTORY_LBA,
    ],
    ids=["file set", "root directory", "BDMV directory"],
)
def test_structure_raises_if_it_cant_find_the_directories(
    unread_lba: int,
) -> None:
    # Without the File Set Descriptor, the root directory, or the Blu-ray
    # directory, whether the disc holds the directories that give its type isn't
    # known.
    sectors = make_udf_sectors_with_files({"BDMV/index.bdmv": UHD_INDEX})
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_structure(sectors=sectors, unread=(unread_lba,))
    assert error_info.value.lba == unread_lba

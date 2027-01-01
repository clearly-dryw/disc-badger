# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.file_source.file_source_udf import FileSourceUdf
from disc_badger.disc.sector_source import SectorRange
from disc_badger.disc.udf import UdfFileSystem
from tests.fakes import (
    PARTITION_FIRST_LBA,
    PLAIN_FILE_TYPE,
    ROOT_BLOCK,
    SectorSourceFake,
    make_file_entry,
    make_sector_source,
    make_udf_sectors_with_files,
    with_bad_checksum,
    with_bytes,
)

# `make_udf_sectors_with_files` gives each file's File Entry the next free
# block, and its data the blocks after it, depth first. So the root directory's
# File Entry is at ROOT_BLOCK, BDMV's at 2, PLAYLIST's at 3, the playlist file's
# at 4 and its data at 5, STREAM's at 6, and the stream file's at 7.
FILES = {
    "BDMV/PLAYLIST/00000.mpls": b"MPLS0200",
    "BDMV/STREAM/00000.m2ts": b"",
}
ROOT_LBA = PARTITION_FIRST_LBA + ROOT_BLOCK
PLAYLIST_LBA = PARTITION_FIRST_LBA + 3
PLAYLIST_FILE_LBA = PARTITION_FIRST_LBA + 4
PLAYLIST_DATA_LBA = PARTITION_FIRST_LBA + 5

# The file type of a symbolic link, from ECMA-167 part 4 section 14.6.6, figure
# 17.
SYMBOLIC_LINK_FILE_TYPE = 12


def make_file_source(source: SectorSourceFake) -> FileSourceUdf:
    """Return a file source over the UDF volume in `source`.

    Args:
        source: The sectors holding the UDF volume.
    """
    return FileSourceUdf(UdfFileSystem(source))


def test_file_source_udf_reads_each_directory_once() -> None:
    # Both paths go through the root directory and BDMV, so the second reads
    # only STREAM's File Entry, and a directory already read needs no read.
    source = make_sector_source(make_udf_sectors_with_files(FILES))
    file_source = make_file_source(source)
    assert file_source.list_directory("BDMV/PLAYLIST") == ("00000.mpls",)
    assert file_source.list_directory("BDMV/STREAM") == ("00000.m2ts",)
    assert file_source.is_directory("BDMV")
    assert len(source.reads) == len(set(source.reads))
    assert source.reads.count((ROOT_LBA, 1)) == 1


def test_file_source_udf_reads_each_file_entry_once() -> None:
    # Finding the size, reading a range, and reading the whole file each need
    # the playlist file's File Entry, so only the first reads it.
    source = make_sector_source(make_udf_sectors_with_files(FILES))
    file_source = make_file_source(source)
    path = "BDMV/PLAYLIST/00000.mpls"
    assert file_source.read_file_size_bytes(path) == len(FILES[path])
    first_four = file_source.read_file_range(
        path=path,
        offset=0,
        size_bytes=4,
    )
    assert first_four == FILES[path][:4]
    assert file_source.read_file(path) == FILES[path]
    assert source.reads.count((PLAYLIST_FILE_LBA, 1)) == 1


def test_file_source_udf_prefetches_file_entries_without_the_data() -> None:
    source = make_sector_source(make_udf_sectors_with_files(FILES))
    file_source = make_file_source(source)
    file_source.prefetch_files(list(FILES))
    assert (PLAYLIST_FILE_LBA, 1) in source.reads
    assert (PLAYLIST_DATA_LBA, 1) not in source.reads

    # Finding the files again reads nothing more.
    read_count = len(source.reads)
    for path, data in FILES.items():
        assert file_source.read_file_size_bytes(path) == len(data)
    assert len(source.reads) == read_count


def test_file_source_udf_skips_a_file_entry_not_read_when_prefetching() -> None:
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(PLAYLIST_FILE_LBA,)),
    )
    path = "BDMV/PLAYLIST/00000.mpls"
    file_source.prefetch_files([path])

    # Reading the file reports the File Entry that wasn't read.
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes(path)
    assert error_info.value.lba == PLAYLIST_FILE_LBA


def test_file_source_udf_names_a_directory_by_its_recorded_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The root directory's two FIDs, its parent's and its subdirectory's, take
    # 80 bytes, and the subdirectory's two take 100, so only the subdirectory
    # holds more than the limit.
    monkeypatch.setattr(
        "disc_badger.disc.udf.file_system.DIRECTORY_MAX_SIZE_BYTES",
        90,
    )
    sectors = make_udf_sectors_with_files({"A/LONG_DIRECTORY_NAME/FILE": b""})
    file_source = make_file_source(make_sector_source(sectors))
    with pytest.raises(
        DiscFormatError,
        match=(
            r"^the directory '/A' is 100 bytes "
            r"\(at most 90 bytes allowed\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = file_source.list_directory("a\\long_directory_name")


@pytest.mark.parametrize(
    "unread_lba",
    [ROOT_LBA, PLAYLIST_LBA, PLAYLIST_FILE_LBA, PLAYLIST_DATA_LBA],
    ids=["root directory", "directory on the way", "file entry", "file data"],
)
def test_file_source_udf_raises_unread_for_a_file_not_read(
    unread_lba: int,
) -> None:
    # A directory that wasn't read may hold the name, so it isn't missing.
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(unread_lba,)),
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_source.read_file("BDMV/PLAYLIST/00000.mpls")
    assert error_info.value.lba == unread_lba


@pytest.mark.parametrize(
    "unread_lba",
    [ROOT_LBA, PLAYLIST_LBA, PLAYLIST_FILE_LBA],
    ids=["root directory", "directory on the way", "file entry"],
)
def test_file_source_udf_raises_unread_for_a_size_not_read(
    unread_lba: int,
) -> None:
    # Reading the size needs every File Entry on the way, but not the file's
    # data.
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(unread_lba,)),
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("BDMV/PLAYLIST/00000.mpls")
    assert error_info.value.lba == unread_lba


def test_file_source_udf_reads_a_size_without_reading_the_data() -> None:
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(PLAYLIST_DATA_LBA,)),
    )
    path = "BDMV/PLAYLIST/00000.mpls"
    assert file_source.read_file_size_bytes(path) == len(FILES[path])

    # Reading the file needs the data's sector, so the size was read without it.
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_source.read_file(path)
    assert error_info.value.lba == PLAYLIST_DATA_LBA


def test_file_source_udf_reads_a_files_sectors_without_its_data() -> None:
    # The data's sector wasn't read, so the sectors were found without it.
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(PLAYLIST_DATA_LBA,)),
    )
    sector_ranges = file_source.read_file_sectors("BDMV/PLAYLIST/00000.mpls")
    assert sector_ranges == (
        SectorRange(first_lba=PLAYLIST_DATA_LBA, sector_count=1),
    )


@pytest.mark.parametrize(
    "unread_lba",
    [ROOT_LBA, PLAYLIST_LBA, PLAYLIST_FILE_LBA],
    ids=["root directory", "directory on the way", "file entry"],
)
def test_file_source_udf_raises_unread_when_checking_for_a_file(
    unread_lba: int,
) -> None:
    # Checking for a file needs every File Entry on the way, but not the file's
    # data.
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(unread_lba,)),
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_source.is_file("BDMV/PLAYLIST/00000.mpls")
    assert error_info.value.lba == unread_lba


def test_file_source_udf_checks_for_a_file_without_reading_the_data() -> None:
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(PLAYLIST_DATA_LBA,)),
    )
    assert file_source.is_file("BDMV/PLAYLIST/00000.mpls")


def test_file_source_udf_raises_unread_for_a_directory_not_read() -> None:
    # Listing the directory, checking it's one, and finding a file in it each
    # need its File Entry.
    sectors = make_udf_sectors_with_files(FILES)
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(PLAYLIST_LBA,)),
    )
    for operation in (
        lambda: file_source.list_directory("BDMV/PLAYLIST"),
        lambda: file_source.is_directory("BDMV/PLAYLIST"),
        lambda: file_source.is_directory("BDMV/PLAYLIST/00000.mpls"),
    ):
        with pytest.raises(UnreadError) as error_info:
            # It raises, so there is no result to use.
            _ = operation()
        assert error_info.value.lba == PLAYLIST_LBA


def test_file_source_udf_raises_for_a_directory_that_isnt_valid() -> None:
    sectors = make_udf_sectors_with_files(FILES)
    sectors[ROOT_LBA] = with_bad_checksum(sectors[ROOT_LBA])
    file_source = make_file_source(make_sector_source(sectors))
    message = (
        r"^no FILE_ENTRY or EXTENDED_FILE_ENTRY in block 1 of partition 0$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.is_directory("BDMV")
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.is_file("BDMV")


def test_file_source_udf_refuses_a_root_that_isnt_a_directory() -> None:
    # A volume whose root isn't a directory has no files, so it isn't valid,
    # rather than empty.
    sectors = make_udf_sectors_with_files(FILES)
    sectors[ROOT_LBA] = make_file_entry(
        block=ROOT_BLOCK,
        file_type=PLAIN_FILE_TYPE,
    )
    file_source = make_file_source(make_sector_source(sectors))
    message = r"^the root directory has file type FILE \(DIRECTORY required\)$"
    for path in ("", "BDMV"):
        with pytest.raises(DiscFormatError, match=message):
            # It raises, so there is no result to use.
            _ = file_source.is_directory(path)
        with pytest.raises(DiscFormatError, match=message):
            # It raises, so there is no result to use.
            _ = file_source.is_file(path)
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.list_directory("")
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file("")
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("")


def test_file_source_udf_refuses_a_name_a_partly_parsed_directory_may_hold(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The root directory's FIDs are its parent's, A's, then B's, 40 bytes each,
    # in its File Entry from byte 176. B's has no valid tag, so the list ends
    # before it, and B may be there.
    sectors = make_udf_sectors_with_files({"A/X": b"", "B/Y": b""})
    sectors[ROOT_LBA] = with_bytes(
        sector=sectors[ROOT_LBA],
        offset=256,
        data=b"\0",
    )
    file_source = make_file_source(make_sector_source(sectors))
    assert file_source.list_directory("/") == ("A",)
    assert file_source.is_directory("A")
    file_message = (
        r"^whether '/' holds 'B/Y' isn't known \(the directory can't be fully "
        r"parsed\)$"
    )
    with pytest.raises(DiscFormatError, match=file_message):
        # It raises, so there is no result to use.
        _ = file_source.read_file("B/Y")
    with pytest.raises(DiscFormatError, match=file_message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("B/Y")
    with pytest.raises(DiscFormatError, match=file_message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(path="B/Y", offset=0, size_bytes=0)
    with pytest.raises(DiscFormatError, match=file_message):
        # It raises, so there is no result to use.
        _ = file_source.is_file("B/Y")
    directory_message = (
        r"^whether '/' holds 'B' isn't known \(the directory can't be fully "
        r"parsed\)$"
    )
    with pytest.raises(DiscFormatError, match=directory_message):
        # It raises, so there is no result to use.
        _ = file_source.is_directory("B")
    with pytest.raises(DiscFormatError, match=directory_message):
        # It raises, so there is no result to use.
        _ = file_source.list_directory("B")
    assert "UDF directory '/' is invalid from FID 3" in caplog.text


def test_file_source_udf_refuses_to_read_a_symbolic_link() -> None:
    # A's File Entry is in the block after the root directory's.
    sectors = make_udf_sectors_with_files({"A": b"B"})
    sectors[ROOT_LBA + 1] = make_file_entry(
        block=ROOT_BLOCK + 1,
        file_type=SYMBOLIC_LINK_FILE_TYPE,
    )
    file_source = make_file_source(make_sector_source(sectors))
    assert file_source.list_directory("") == ("A",)
    assert not file_source.is_file("A")
    message = r"^the file 'A' has file type 12 \(FILE required\)$"
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file("A")
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("A")
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(path="A", offset=0, size_bytes=0)
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_sectors("A")


def test_file_source_udf_reads_only_the_sectors_a_range_needs() -> None:
    # A's File Entry is at block 2, and its three sectors of data at 3 to 5.
    # Only the last wasn't read.
    data = bytes(range(256)) * 24  # 6 KiB, three sectors
    sectors = make_udf_sectors_with_files({"A": data})
    unread_lba = PARTITION_FIRST_LBA + 5
    file_source = make_file_source(
        make_sector_source(sectors=sectors, unread=(unread_lba,)),
    )
    first_two = file_source.read_file_range(
        path="A",
        offset=0,
        size_bytes=2 * SECTOR_SIZE_BYTES,
    )
    assert first_two == data[: 2 * SECTOR_SIZE_BYTES]
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(
            path="A",
            offset=2 * SECTOR_SIZE_BYTES - 1,
            size_bytes=2,
        )
    assert error_info.value.lba == unread_lba

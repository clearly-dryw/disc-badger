# SPDX-License-Identifier: GPL-3.0-or-later

import re
from collections.abc import Callable, Mapping

import pytest

from disc_badger.disc import DiscFormatError
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.file_source.file_source_udf import FileSourceUdf
from disc_badger.disc.udf import UdfFileSystem
from tests.fakes import (
    FileSourceFake,
    make_sector_source,
    make_udf_sectors_with_files,
)

# Files as a disc might hold them. The stream file takes three sectors, so
# reading it takes more than one.
STREAM_DATA = bytes(range(256)) * 20  # 5 KiB
FILES = {
    "VIDEO_TS/VIDEO_TS.IFO": b"DVDVIDEO-VMG",
    "BDMV/PLAYLIST/00000.mpls": b"MPLS0200",
    "BDMV/STREAM/00000.m2ts": STREAM_DATA,
    "EMPTY.TXT": b"",
}


def make_file_source_udf(files: Mapping[str, bytes]) -> FileSource:
    """Return a UDF file source over a volume holding `files`.

    Args:
        files: Each file's data, by its path.
    """
    sectors = make_udf_sectors_with_files(files)
    return FileSourceUdf(UdfFileSystem(make_sector_source(sectors)))


# Run a test with each file source, holding the same files.
each_file_source = pytest.mark.parametrize(
    "make_file_source",
    [make_file_source_udf, FileSourceFake],
    ids=["udf", "fake"],
)


@each_file_source
def test_file_source_lists_a_directory_in_its_order(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    assert file_source.list_directory("/") == ("VIDEO_TS", "BDMV", "EMPTY.TXT")
    assert file_source.list_directory("BDMV") == ("PLAYLIST", "STREAM")
    assert file_source.list_directory("\\BDMV\\PLAYLIST\\") == ("00000.mpls",)


@each_file_source
def test_file_source_ignores_case_in_names(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    # The names listed are as recorded, whatever case the path gives.
    file_source = make_file_source(FILES)
    assert file_source.list_directory("video_ts") == ("VIDEO_TS.IFO",)
    assert file_source.is_directory("Bdmv/Playlist")
    assert file_source.is_file("bdmv/playlist/00000.MPLS")
    assert file_source.read_file("bdmv/playlist/00000.MPLS") == b"MPLS0200"
    size_bytes = file_source.read_file_size_bytes("bdmv/playlist/00000.MPLS")
    assert size_bytes == len(FILES["BDMV/PLAYLIST/00000.mpls"])


@each_file_source
def test_file_source_tells_directories_from_files(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    assert file_source.is_directory("")
    assert file_source.is_directory("BDMV/STREAM")
    assert not file_source.is_directory("EMPTY.TXT")
    assert not file_source.is_directory("MISSING")
    assert not file_source.is_directory("EMPTY.TXT/MISSING")
    assert file_source.is_file("EMPTY.TXT")
    assert file_source.is_file("BDMV/STREAM/00000.m2ts")
    assert not file_source.is_file("")
    assert not file_source.is_file("BDMV/STREAM")
    assert not file_source.is_file("MISSING")
    assert not file_source.is_file("EMPTY.TXT/MISSING")


@each_file_source
def test_file_source_reads_a_file_whole(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    assert file_source.read_file("BDMV/STREAM/00000.m2ts") == STREAM_DATA
    assert file_source.read_file("EMPTY.TXT") == b""


@each_file_source
def test_file_source_reads_a_files_size(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    size_bytes = file_source.read_file_size_bytes("BDMV/STREAM/00000.m2ts")
    assert size_bytes == len(STREAM_DATA)
    assert file_source.read_file_size_bytes("EMPTY.TXT") == 0


@each_file_source
@pytest.mark.parametrize(
    "path",
    ["MISSING", "BDMV/MISSING", "EMPTY.TXT/MISSING"],
    ids=["missing", "missing inside", "inside a file"],
)
def test_file_source_raises_file_not_found_for_a_missing_path(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    path: str,
) -> None:
    file_source = make_file_source(FILES)
    message = rf"^no file or directory '{re.escape(path)}'$"
    with pytest.raises(FileNotFoundError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.list_directory(path)
    with pytest.raises(FileNotFoundError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file(path)
    with pytest.raises(FileNotFoundError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes(path)


@each_file_source
def test_file_source_refuses_to_list_a_file(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    with pytest.raises(
        NotADirectoryError,
        match=r"^'EMPTY\.TXT' isn't a directory$",
    ):
        # It raises, so there is no result to use.
        _ = file_source.list_directory("EMPTY.TXT")


@each_file_source
def test_file_source_refuses_to_read_a_directory(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    message = r"^'BDMV' is a directory$"
    with pytest.raises(IsADirectoryError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file("BDMV")
    with pytest.raises(IsADirectoryError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("BDMV")


@each_file_source
def test_file_source_refuses_to_read_a_file_too_large_whole(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lower the limit after making the file source, which reads the files to
    # build a UDF volume.
    file_source = make_file_source(FILES)
    for module in (
        "disc_badger.disc.file_source.file_source_udf",
        "tests.fakes.file_source",
    ):
        monkeypatch.setattr(
            f"{module}.READ_FILE_MAX_SIZE_BYTES",
            len(STREAM_DATA) - 1,
        )
    with pytest.raises(
        DiscFormatError,
        match=(
            r"^the file 'BDMV/STREAM/00000\.m2ts' holds "
            rf"{len(STREAM_DATA)} bytes, more than {len(STREAM_DATA) - 1}$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = file_source.read_file("BDMV/STREAM/00000.m2ts")


@each_file_source
def test_file_source_reads_the_size_of_a_file_too_large_whole(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The limit bounds only a file read whole, so the size is still read.
    file_source = make_file_source(FILES)
    for module in (
        "disc_badger.disc.file_source.file_source_udf",
        "tests.fakes.file_source",
    ):
        monkeypatch.setattr(
            f"{module}.READ_FILE_MAX_SIZE_BYTES",
            len(STREAM_DATA) - 1,
        )
    size_bytes = file_source.read_file_size_bytes("BDMV/STREAM/00000.m2ts")
    assert size_bytes == len(STREAM_DATA)


@each_file_source
def test_file_source_refuses_dot_names(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    message = r"^the path 'BDMV/\.\.' holds '\.\.'$"
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.list_directory("BDMV/..")
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.is_directory("BDMV/..")
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.is_file("BDMV/..")
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("BDMV/..")
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file("BDMV/..")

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
@pytest.mark.parametrize(
    ("offset", "size_bytes"),
    [
        (0, 10),
        (2000, 2100),
        (len(STREAM_DATA) - 10, 10),
        (len(STREAM_DATA), 0),
    ],
    ids=["start", "across sectors", "end", "empty at the end"],
)
def test_file_source_reads_a_range_of_a_file(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    offset: int,
    size_bytes: int,
) -> None:
    file_source = make_file_source(FILES)
    data = file_source.read_file_range(
        path="BDMV/STREAM/00000.m2ts",
        offset=offset,
        size_bytes=size_bytes,
    )
    assert data == STREAM_DATA[offset : offset + size_bytes]


@each_file_source
def test_file_source_reads_an_empty_range_of_an_empty_file(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    data = file_source.read_file_range(
        path="EMPTY.TXT",
        offset=0,
        size_bytes=0,
    )
    assert data == b""


@each_file_source
@pytest.mark.parametrize(
    ("offset", "size_bytes"),
    [
        (-1, 10),
        (0, -1),
        (len(STREAM_DATA) - 10, 11),
        (len(STREAM_DATA) + 1, 0),
    ],
    ids=[
        "before the start",
        "negative size",
        "past the end",
        "empty past the end",
    ],
)
def test_file_source_refuses_a_range_outside_the_file(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    offset: int,
    size_bytes: int,
) -> None:
    file_source = make_file_source(FILES)
    message = (
        rf"^the range of {size_bytes} bytes at {offset} isn't all in the file "
        rf"\(it's {len(STREAM_DATA)} bytes\)$"
    )
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(
            path="BDMV/STREAM/00000.m2ts",
            offset=offset,
            size_bytes=size_bytes,
        )


@each_file_source
def test_file_source_reads_a_files_size(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    file_source = make_file_source(FILES)
    size_bytes = file_source.read_file_size_bytes("BDMV/STREAM/00000.m2ts")
    assert size_bytes == len(STREAM_DATA)
    assert file_source.read_file_size_bytes("EMPTY.TXT") == 0


@each_file_source
def test_file_source_reads_a_files_sectors(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    # Each source puts the files in different sectors, so only their counts are
    # compared.
    file_source = make_file_source(FILES)
    sector_ranges = file_source.read_file_sectors("BDMV/STREAM/00000.m2ts")
    assert [sector_range.sector_count for sector_range in sector_ranges] == [3]
    assert file_source.read_file_sectors("EMPTY.TXT") == ()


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
    with pytest.raises(FileNotFoundError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(path=path, offset=0, size_bytes=0)
    with pytest.raises(FileNotFoundError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_sectors(path)


@each_file_source
def test_file_source_prefetches_files_skipping_any_not_found(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
) -> None:
    # A directory is prefetched too, without error.
    file_source = make_file_source(FILES)
    file_source.prefetch_files(
        ["VIDEO_TS/VIDEO_TS.IFO", "MISSING", "EMPTY.TXT/MISSING", "BDMV"],
    )
    path = "VIDEO_TS/VIDEO_TS.IFO"
    assert file_source.read_file(path) == FILES[path]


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
    with pytest.raises(IsADirectoryError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(path="BDMV", offset=0, size_bytes=0)
    with pytest.raises(IsADirectoryError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_sectors("BDMV")


@each_file_source
def test_file_source_refuses_to_read_a_file_too_large_whole(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lower the limit after making the file source, which reads the files to
    # build a UDF volume.
    file_source = make_file_source(FILES)
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(STREAM_DATA) - 1,
    )
    with pytest.raises(
        DiscFormatError,
        match=(
            rf"^'BDMV/STREAM/00000\.m2ts' is {len(STREAM_DATA)} bytes "
            rf"\(at most {len(STREAM_DATA) - 1} bytes allowed\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = file_source.read_file("BDMV/STREAM/00000.m2ts")


@each_file_source
def test_file_source_reads_the_size_and_a_range_of_a_file_too_large_whole(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The limit bounds a file read whole, and a range, not the file a range is
    # in: so the size and a range up to the limit are still read.
    file_source = make_file_source(FILES)
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(STREAM_DATA) - 1,
    )
    size_bytes = file_source.read_file_size_bytes("BDMV/STREAM/00000.m2ts")
    assert size_bytes == len(STREAM_DATA)
    data = file_source.read_file_range(
        path="BDMV/STREAM/00000.m2ts",
        offset=1,
        size_bytes=len(STREAM_DATA) - 1,
    )
    assert data == STREAM_DATA[1:]


@each_file_source
def test_file_source_refuses_a_range_too_large(
    make_file_source: Callable[[Mapping[str, bytes]], FileSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The size is checked before the file is looked for, so a range too large is
    # refused even at a path with no file.
    file_source = make_file_source(FILES)
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(STREAM_DATA) - 1,
    )
    with pytest.raises(
        ValueError,
        match=(
            r"^the range of 'BDMV/STREAM/00000\.m2ts' is "
            rf"{len(STREAM_DATA)} bytes "
            rf"\(at most {len(STREAM_DATA) - 1} bytes allowed\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(
            path="BDMV/STREAM/00000.m2ts",
            offset=0,
            size_bytes=len(STREAM_DATA),
        )
    with pytest.raises(ValueError, match=r"^the range of 'MISSING' is "):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(
            path="MISSING",
            offset=0,
            size_bytes=len(STREAM_DATA),
        )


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
        file_source.prefetch_files(["BDMV/.."])
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_size_bytes("BDMV/..")
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file("BDMV/..")
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = file_source.read_file_range(path="BDMV/..", offset=0, size_bytes=0)

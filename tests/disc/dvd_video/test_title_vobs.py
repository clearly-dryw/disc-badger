# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from collections.abc import Callable, Mapping

import pytest

from disc_badger.disc import (
    SECTOR_SIZE_BYTES,
    DiscFormatError,
    DiscUnsupportedError,
    UnreadError,
)
from disc_badger.disc.dvd_video.title_vobs import (
    TitleVobs,
    list_title_vob_paths,
    read_title_vobs,
)
from disc_badger.disc.sector_source import SectorRange
from tests.fakes import FileSourceFake

# Title set 1's title VOBs. The fake lays out the files back to back from sector
# 0, in the order given, so with the IFO first, taking one sector, the first
# title VOB starts at sector 1.
IFO_PATH = "VIDEO_TS/VTS_01_0.IFO"
VOB_1_PATH = "VIDEO_TS/VTS_01_1.VOB"
VOB_2_PATH = "VIDEO_TS/VTS_01_2.VOB"
VOB_3_PATH = "VIDEO_TS/VTS_01_3.VOB"
VOB_4_PATH = "VIDEO_TS/VTS_01_4.VOB"
VOB_5_PATH = "VIDEO_TS/VTS_01_5.VOB"
VOB_1_LBA = 1

# Title VOBs a run of 10 sectors holds, at sector 100.
TITLE_VOBS = TitleVobs(sector_range=SectorRange(first_lba=100, sector_count=10))


def make_sectors(sector_count: int) -> bytes:
    """Return a file's data of `sector_count` whole sectors.

    Args:
        sector_count: How many sectors it holds.
    """
    return bytes(sector_count * SECTOR_SIZE_BYTES)


def read_vobs(
    files: Mapping[str, bytes],
    errors: Mapping[str, UnreadError | DiscFormatError] | None = None,
    file_sectors: Mapping[str, tuple[SectorRange, ...]] | None = None,
    file_sectors_errors: (
        Mapping[str, DiscFormatError | DiscUnsupportedError] | None
    ) = None,
) -> TitleVobs:
    """Return title set 1's title VOBs among `files`, after its IFO file.

    Args:
        files: Each file's data, by its path, as `FileSourceFake` takes them.
        errors: The errors the file source raises, as it takes them.
        file_sectors: The runs of sectors it gives, as it takes them.
        file_sectors_errors: The errors it raises for a file's sectors, as it
            takes them.
    """
    file_source = FileSourceFake(
        files={IFO_PATH: make_sectors(1), **files},
        errors=errors,
        file_sectors=file_sectors,
        file_sectors_errors=file_sectors_errors,
    )
    return read_title_vobs(file_source=file_source, title_set_number=1)


def test_title_vobs_hold_their_own_sectors() -> None:
    assert TITLE_VOBS.holds_sectors(first_sector=0, last_sector=9)
    assert not TITLE_VOBS.holds_sectors(first_sector=5, last_sector=10)


@pytest.mark.parametrize(
    ("first_sector", "last_sector"),
    [(-1, 3), (4, 3)],
    ids=["negative", "ending before it starts"],
)
@pytest.mark.parametrize(
    "method",
    [TITLE_VOBS.holds_sectors, TITLE_VOBS.find_sector_range],
    ids=["holds_sectors", "find_sector_range"],
)
def test_title_vobs_refuse_sectors_that_arent_a_run(
    first_sector: int,
    last_sector: int,
    method: Callable[..., object],
) -> None:
    with pytest.raises(
        ValueError,
        match=(
            rf"^the sectors are {first_sector} to {last_sector} \(a first "
            r"sector of 0 or more, and a last sector at least the first, "
            r"required\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = method(
            first_sector=first_sector,
            last_sector=last_sector,
        )


def test_title_vobs_find_a_run_of_their_sectors() -> None:
    assert TITLE_VOBS.find_sector_range(
        first_sector=2,
        last_sector=4,
    ) == SectorRange(first_lba=102, sector_count=3)


def test_title_vobs_refuse_to_find_sectors_they_dont_hold() -> None:
    with pytest.raises(
        ValueError,
        match=(
            r"^sectors 5 to 10 aren't all in the title VOBs \(they're 10 "
            r"sectors\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = TITLE_VOBS.find_sector_range(first_sector=5, last_sector=10)


def test_list_title_vob_paths_lists_all_nine() -> None:
    assert list_title_vob_paths(12) == [
        f"VIDEO_TS/VTS_12_{number}.VOB" for number in range(1, 10)
    ]


def test_read_title_vobs_reads_one_run_from_the_first(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Title VOB 3 isn't there, nor any after it, as on most discs, so nothing is
    # logged.
    with caplog.at_level(logging.WARNING):
        vobs = read_vobs(
            files={VOB_1_PATH: make_sectors(3), VOB_2_PATH: make_sectors(2)},
        )
    assert vobs.sector_range == SectorRange(first_lba=VOB_1_LBA, sector_count=5)
    assert caplog.messages == []


def test_read_title_vobs_reads_no_data() -> None:
    # The file's data can't be read, but none is needed. It's the only file, so
    # the fake puts it at sector 0.
    file_source = FileSourceFake(
        files={VOB_1_PATH: make_sectors(1)},
        sector_errors={(VOB_1_PATH, 0): UnreadError(lba=0)},
    )
    vobs = read_title_vobs(file_source=file_source, title_set_number=1)
    assert vobs.sector_range == SectorRange(first_lba=0, sector_count=1)


@pytest.mark.parametrize(
    ("vob_3", "reason"),
    [
        ({}, "no file or directory 'VIDEO_TS/VTS_01_3.VOB'"),
        ({f"{VOB_3_PATH}/A": b""}, "'VIDEO_TS/VTS_01_3.VOB' is a directory"),
    ],
    ids=["missing", "a directory"],
)
@pytest.mark.parametrize(
    ("paths_after", "left_out"),
    [
        ([VOB_4_PATH], "'VIDEO_TS/VTS_01_4.VOB' is"),
        (
            [VOB_4_PATH, VOB_5_PATH],
            "'VIDEO_TS/VTS_01_4.VOB', 'VIDEO_TS/VTS_01_5.VOB' are",
        ),
    ],
    ids=["one after", "two after"],
)
def test_read_title_vobs_leaves_out_the_vobs_after_one_not_there(
    caplog: pytest.LogCaptureFixture,
    vob_3: dict[str, bytes],
    reason: str,
    paths_after: list[str],
    left_out: str,
) -> None:
    with caplog.at_level(logging.WARNING):
        vobs = read_vobs(
            files={
                VOB_1_PATH: make_sectors(3),
                VOB_2_PATH: make_sectors(2),
                **vob_3,
                **{path: make_sectors(1) for path in paths_after},
            },
        )
    assert vobs.sector_range == SectorRange(first_lba=VOB_1_LBA, sector_count=5)
    assert caplog.messages == [
        (
            f"title set 1's title VOBs end before title VOB 3 ({reason}), so "
            f"{left_out} left out"
        ),
    ]


@pytest.mark.parametrize(
    ("errors", "file_sectors_errors"),
    [
        ({VOB_2_PATH: DiscFormatError("the file 'X' isn't valid")}, None),
        (None, {VOB_2_PATH: DiscUnsupportedError("the file 'X' isn't valid")}),
    ],
    ids=["not valid", "not supported"],
)
def test_read_title_vobs_ends_before_one_that_cant_be_used(
    caplog: pytest.LogCaptureFixture,
    errors: dict[str, DiscFormatError] | None,
    file_sectors_errors: dict[str, DiscUnsupportedError] | None,
) -> None:
    # Title VOB 2 can't be used: its File Entry isn't valid, or it records where
    # its data is in a way Disc Badger doesn't support.
    with caplog.at_level(logging.WARNING):
        vobs = read_vobs(
            files={
                VOB_1_PATH: make_sectors(3),
                VOB_2_PATH: make_sectors(2),
                VOB_3_PATH: make_sectors(1),
            },
            errors=errors,
            file_sectors_errors=file_sectors_errors,
        )
    assert vobs.sector_range == SectorRange(first_lba=VOB_1_LBA, sector_count=3)
    assert caplog.messages == [
        (
            "title set 1's title VOBs end before title VOB 2 (the file 'X' "
            "isn't valid), so title VOB 2 and any after it are left out"
        ),
    ]


def test_read_title_vobs_ends_before_one_with_no_recorded_sectors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        vobs = read_vobs(
            files={VOB_1_PATH: make_sectors(3), VOB_2_PATH: make_sectors(2)},
            file_sectors={VOB_2_PATH: ()},
        )
    assert vobs.sector_range == SectorRange(first_lba=VOB_1_LBA, sector_count=3)
    assert caplog.messages == [
        (
            "title set 1's title VOBs end before title VOB 2 (the file "
            "'VIDEO_TS/VTS_01_2.VOB' has no recorded sectors), so title VOB 2 "
            "and any after it are left out"
        ),
    ]


def test_read_title_vobs_raises_unread_for_a_vob_not_read() -> None:
    # A title VOB whose File Entry wasn't read doesn't end the title VOBs.
    error = UnreadError(lba=1)
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_vobs(
            files={VOB_1_PATH: make_sectors(3), VOB_2_PATH: make_sectors(2)},
            errors={VOB_2_PATH: error},
        )
    assert error_info.value is error


@pytest.mark.parametrize(
    ("files", "message"),
    [
        (
            {},
            (
                r"^title set 1 has no title VOBs \(no file or directory "
                r"'VIDEO_TS/VTS_01_1\.VOB'\)$"
            ),
        ),
        (
            {f"{VOB_1_PATH}/A": b""},
            (
                r"^title set 1 has no title VOBs \('VIDEO_TS/VTS_01_1\.VOB' is "
                r"a directory\)$"
            ),
        ),
    ],
    ids=["missing", "a directory"],
)
def test_read_title_vobs_needs_the_first(
    files: dict[str, bytes],
    message: str,
) -> None:
    # Title VOB 2 is there, but its sectors are counted from the first's.
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_vobs(files={**files, VOB_2_PATH: make_sectors(2)})


@pytest.mark.parametrize(
    ("errors", "file_sectors_errors", "error_type"),
    [
        (
            {VOB_1_PATH: DiscFormatError("the file 'X' isn't valid")},
            None,
            DiscFormatError,
        ),
        (
            None,
            {VOB_1_PATH: DiscUnsupportedError("the file 'X' isn't valid")},
            DiscUnsupportedError,
        ),
    ],
    ids=["not valid", "not supported"],
)
def test_read_title_vobs_needs_the_first_to_be_usable(
    errors: dict[str, DiscFormatError] | None,
    file_sectors_errors: dict[str, DiscUnsupportedError] | None,
    error_type: type[DiscFormatError | DiscUnsupportedError],
) -> None:
    with pytest.raises(
        error_type,
        match=(
            r"^title set 1's first title VOB can't be used \(the file 'X' "
            r"isn't valid\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = read_vobs(
            files={VOB_1_PATH: make_sectors(3)},
            errors=errors,
            file_sectors_errors=file_sectors_errors,
        )


def test_read_title_vobs_needs_the_first_to_have_recorded_sectors() -> None:
    with pytest.raises(
        DiscFormatError,
        match=(
            r"^title set 1's first title VOB can't be used \(the file "
            r"'VIDEO_TS/VTS_01_1\.VOB' has no recorded sectors\)$"
        ),
    ):
        # It raises, so there is no result to use.
        _ = read_vobs(files={VOB_1_PATH: b""})


def test_read_title_vobs_counts_a_last_partial_sector_whole(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Title VOB 1 ends 1 byte into its second sector, so title VOB 2 starts in
    # its third, where the fake puts it too.
    with caplog.at_level(logging.WARNING):
        vobs = read_vobs(
            files={
                VOB_1_PATH: make_sectors(1) + b"A",
                VOB_2_PATH: make_sectors(2),
            },
        )
    assert vobs.sector_range == SectorRange(first_lba=VOB_1_LBA, sector_count=4)
    assert caplog.messages == [
        (
            "the file 'VIDEO_TS/VTS_01_1.VOB' is 2049 bytes (a whole number "
            "of 2048-byte sectors required), so its last sector is counted "
            "whole"
        ),
    ]


@pytest.mark.parametrize(
    ("path", "sector_ranges", "expected"),
    [
        (
            VOB_2_PATH,
            (SectorRange(first_lba=100, sector_count=2),),
            "sectors 4 to 5",
        ),
        (
            VOB_1_PATH,
            (
                SectorRange(first_lba=VOB_1_LBA, sector_count=1),
                SectorRange(first_lba=100, sector_count=2),
            ),
            "sectors 1 to 3",
        ),
    ],
    ids=["elsewhere", "in two runs"],
)
def test_read_title_vobs_reads_straight_on_past_a_vob_recorded_elsewhere(
    caplog: pytest.LogCaptureFixture,
    path: str,
    sector_ranges: tuple[SectorRange, ...],
    expected: str,
) -> None:
    with caplog.at_level(logging.WARNING):
        vobs = read_vobs(
            files={VOB_1_PATH: make_sectors(3), VOB_2_PATH: make_sectors(2)},
            file_sectors={path: sector_ranges},
        )
    assert vobs.sector_range == SectorRange(first_lba=VOB_1_LBA, sector_count=5)
    assert caplog.messages == [
        (
            f"the file {path!a} isn't recorded as one run in {expected}, where "
            "the title VOBs put it, so those sectors are read for it all the "
            "same"
        ),
    ]

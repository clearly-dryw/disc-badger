# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import re
from collections.abc import Mapping, Sequence
from fractions import Fraction

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.dvd_video.vts import (
    Vts,
    VtsCell,
    VtsCellBlockMode,
    VtsChapter,
    VtsPgc,
)
from tests.fakes import (
    VTS_PTT_SRPT_SECTOR,
    FileSourceFake,
    make_vts_cell,
    make_vts_ifo,
    make_vts_pgc,
    make_vts_pgcit,
)

IFO_PATH = "VIDEO_TS/VTS_01_0.IFO"
BUP_PATH = "VIDEO_TS/VTS_01_0.BUP"
PTT_SRPT_NAME = "the VTS_PTT_SRPT of VTS_01_0"

# The chapters of the titles `make_vts_ifo` lists unless given others, restated
# on purpose.
EXPECTED_TITLES = (
    (
        VtsChapter(pgc_number=1, program_number=1),
        VtsChapter(pgc_number=1, program_number=2),
        VtsChapter(pgc_number=2, program_number=1),
    ),
    (VtsChapter(pgc_number=3, program_number=1),),
)


def read_from(
    ifo: bytes,
    sector_errors: (
        Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
    ) = None,
) -> Vts:
    """Return title set 1, from an IFO and a BUP both holding `ifo`.

    Args:
        ifo: The IFO's data.
        sector_errors: The error a read of a sector of a file raises, as
            `FileSourceFake` takes them.
    """
    file_source = FileSourceFake(
        files={IFO_PATH: ifo, BUP_PATH: ifo},
        sector_errors=sector_errors,
    )
    return Vts(file_source=file_source, number=1)


################################################################################
# Chapters
################################################################################


def test_vts_reads_each_titles_chapters() -> None:
    vts = read_from(make_vts_ifo())
    assert vts.number == 1
    assert vts.read_chapters(1) == EXPECTED_TITLES[0]
    assert vts.read_chapters(2) == EXPECTED_TITLES[1]
    assert not vts.used_backup


def test_vts_reads_a_title_without_chapters() -> None:
    vts = read_from(make_vts_ifo(titles=[[], [(1, 1)]]))
    assert vts.read_chapters(1) == ()
    assert vts.read_chapters(2) == (VtsChapter(pgc_number=1, program_number=1),)


def test_vts_reads_the_most_chapters_allowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 999 chapters, the most allowed, restated on purpose.
    chapters = [(1, number) for number in range(1, 1000)]
    vts = read_from(make_vts_ifo(titles=[chapters]))
    with caplog.at_level(logging.WARNING):
        assert len(vts.read_chapters(1)) == len(chapters)
    assert caplog.messages == []


def test_vts_reads_more_chapters_than_allowed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # One more than 999, the most allowed, restated on purpose.
    chapters = [(1, number) for number in range(1, 1001)]
    vts = read_from(make_vts_ifo(titles=[chapters]))
    with caplog.at_level(logging.WARNING):
        assert len(vts.read_chapters(1)) == len(chapters)
    assert caplog.messages == [
        (
            f"all 1000 of title 1's chapters in {PTT_SRPT_NAME} are read (at "
            "most 999 allowed)"
        ),
    ]


def test_vts_leaves_out_bytes_after_the_last_whole_chapter(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The table's 8-byte header, two titles' 4-byte offsets, their four 4-byte
    # chapters, then 2 bytes more.
    last_byte = 8 + 2 * 4 + 4 * 4 + 2 - 1
    vts = read_from(make_vts_ifo(last_byte=last_byte) + bytes(2))
    with caplog.at_level(logging.WARNING):
        assert vts.read_chapters(2) == EXPECTED_TITLES[1]
    assert caplog.messages == [
        (
            f"the last 2 bytes of title 2's chapters in {PTT_SRPT_NAME} are "
            "left out (a chapter is 4 bytes)"
        ),
    ]


def test_vts_leaves_out_bytes_before_the_next_titles_chapters(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Title 1's chapters run from byte 16 to byte 29, 2 bytes past its three
    # 4-byte chapters.
    titles = [[(1, 1), (1, 2), (2, 1)], [(3, 1)]]
    ifo = make_vts_ifo(titles=titles, title_offsets=[16, 30])
    vts = read_from(ifo)
    with caplog.at_level(logging.WARNING):
        assert vts.read_chapters(1) == EXPECTED_TITLES[0]
    assert caplog.messages == [
        (
            f"the last 2 bytes of title 1's chapters in {PTT_SRPT_NAME} are "
            "left out (a chapter is 4 bytes)"
        ),
    ]


@pytest.mark.parametrize(
    ("title_number", "title_offsets", "chapters", "messages"),
    [
        (
            1,
            [4, 28],
            (),
            [
                (
                    "title 1's chapters in {name} are taken as none (they "
                    "start at byte 4, before the table's list of 2 titles "
                    "ends at byte 15)"
                ),
            ],
        ),
        (
            1,
            [12, 28],
            (),
            [
                (
                    "title 1's chapters in {name} are taken as none (they "
                    "start at byte 12, before the table's list of 2 titles "
                    "ends at byte 15)"
                ),
            ],
        ),
        (
            1,
            [16, 40],
            EXPECTED_TITLES[0] + EXPECTED_TITLES[1],
            [
                (
                    "title 1's chapters in {name} are taken to end at byte 31, "
                    "the table's end (they end at byte 39)"
                ),
            ],
        ),
        (
            1,
            [28, 16],
            (),
            [
                (
                    "title 1's chapters in {name} are taken as none (they end "
                    "at byte 15, before they start at byte 28)"
                ),
            ],
        ),
        (
            1,
            [40, 44],
            (),
            [
                (
                    "title 1's chapters in {name} are taken to end at byte 31, "
                    "the table's end (they end at byte 43)"
                ),
                (
                    "title 1's chapters in {name} are taken as none (they end "
                    "at byte 31, before they start at byte 40)"
                ),
            ],
        ),
        (
            2,
            [16, 12],
            (),
            [
                (
                    "title 2's chapters in {name} are taken as none (they "
                    "start at byte 12, before the table's list of 2 titles "
                    "ends at byte 15)"
                ),
            ],
        ),
        (
            2,
            [16, 36],
            (),
            [
                (
                    "title 2's chapters in {name} are taken as none (they end "
                    "at byte 31, before they start at byte 36)"
                ),
            ],
        ),
    ],
    ids=[
        "in the header",
        "in the list of titles",
        "past the table's end",
        "out of order",
        "starting past the table's end",
        "the last title's in the list of titles",
        "the last title's starting past the table's end",
    ],
)
def test_vts_logs_chapters_in_the_wrong_place(
    title_number: int,
    title_offsets: list[int],
    chapters: tuple[VtsChapter, ...],
    messages: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The table's 8-byte header, two titles' 4-byte offsets, then their four
    # 4-byte chapters, from byte 16 to byte 31.
    vts = read_from(make_vts_ifo(title_offsets=title_offsets))
    with caplog.at_level(logging.WARNING):
        assert vts.read_chapters(title_number) == chapters
    assert caplog.messages == [
        message.format(name=PTT_SRPT_NAME) for message in messages
    ]


def test_vts_reads_only_the_sectors_it_needs() -> None:
    # If read, every sector but the VTSI_MAT's and the VTS_PTT_SRPT's raises.
    ptt_srpt_sector = 3
    ifo = make_vts_ifo(ptt_srpt_sector=ptt_srpt_sector) + bytes(
        SECTOR_SIZE_BYTES,
    )
    unread = UnreadError(lba=1)
    sector_errors = {
        (path, index): unread
        for path in (IFO_PATH, BUP_PATH)
        for index in (1, 2, 4)
    }
    vts = read_from(ifo=ifo, sector_errors=sector_errors)
    assert vts.read_chapters(2) == EXPECTED_TITLES[1]


def test_vts_reads_the_ifo_of_a_title_set_numbered_past_9() -> None:
    number = 12
    file_source = FileSourceFake(
        files={"VIDEO_TS/VTS_12_0.IFO": make_vts_ifo()},
    )
    vts = Vts(file_source=file_source, number=number)
    assert vts.number == number
    assert vts.read_chapters(1) == EXPECTED_TITLES[0]


# 0, and one more than 99, the most allowed, restated on purpose.
@pytest.mark.parametrize("number", [0, 100])
def test_vts_refuses_a_title_set_number_out_of_range(number: int) -> None:
    file_source = FileSourceFake(files={IFO_PATH: make_vts_ifo()})
    message = (
        f"no IFO is named 'VTS_{number:02d}_0' ('VIDEO_TS' or 'VTS_01_0' to "
        "'VTS_99_0' required)"
    )
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        # It raises, so there is no result to use.
        _ = Vts(file_source=file_source, number=number)


def test_vts_reads_a_sector_from_the_backup() -> None:
    vts = read_from(
        ifo=make_vts_ifo(),
        sector_errors={(IFO_PATH, VTS_PTT_SRPT_SECTOR): UnreadError(lba=1)},
    )
    assert vts.read_chapters(1) == EXPECTED_TITLES[0]
    assert vts.used_backup


def test_vts_reads_chapters_from_the_backup_if_the_ifos_arent_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    file_source = FileSourceFake(
        files={
            IFO_PATH: make_vts_ifo(ptt_srpt_sector=0),
            BUP_PATH: make_vts_ifo(),
        },
    )
    vts = Vts(file_source=file_source, number=1)
    with caplog.at_level(logging.WARNING):
        chapters = vts.read_chapters(1)
    assert chapters == EXPECTED_TITLES[0]
    assert vts.used_backup
    assert caplog.messages == [
        (
            f"a table in {IFO_PATH} is read from {BUP_PATH} instead (the "
            "VTSI_MAT of VTS_01_0 gives the VTS_PTT_SRPT's sector as 0 (1 or "
            "more required))"
        ),
    ]


def test_vts_refuses_a_title_number_below_1() -> None:
    vts = read_from(make_vts_ifo())
    message = r"^the title's number is 0 \(1 or more required\)$"
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(0)


################################################################################
# Tables and titles that can't be used
################################################################################


def test_vts_refuses_a_title_it_doesnt_list() -> None:
    vts = read_from(make_vts_ifo())
    message = rf"^{PTT_SRPT_NAME} has no title 3 \(it lists 2\)$"
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(3)


def test_vts_refuses_a_ptt_srpt_at_sector_0() -> None:
    vts = read_from(make_vts_ifo(ptt_srpt_sector=0))
    message = (
        r"^the VTSI_MAT of VTS_01_0 gives the VTS_PTT_SRPT's sector as 0 \(1 "
        r"or more required\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(1)


# 0, and one more than 99, the most allowed, restated on purpose.
@pytest.mark.parametrize("title_count", [0, 100])
def test_vts_refuses_a_title_count_out_of_range(title_count: int) -> None:
    vts = read_from(make_vts_ifo(titles=[[(1, 1)]] * title_count))
    message = (
        rf"^{PTT_SRPT_NAME} lists {title_count} titles \(1 to 99 required\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(1)


def test_vts_refuses_the_last_titles_chapters_if_last_byte_is_0() -> None:
    # The other titles' chapters end where the next title's start.
    vts = read_from(make_vts_ifo(last_byte=0))
    assert vts.read_chapters(1) == EXPECTED_TITLES[0]
    message = (
        rf"^title 2's chapters in {PTT_SRPT_NAME} have no end \(the table's "
        r"last_byte is 0, and title 2 is its last\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(2)


def test_vts_refuses_a_last_byte_inside_the_list_of_titles() -> None:
    # The table's 8-byte header, then two titles' 4-byte offsets.
    vts = read_from(make_vts_ifo(last_byte=9))
    message = (
        rf"^{PTT_SRPT_NAME} ends at byte 9 \(its list of 2 titles ends at byte "
        r"15\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(1)


def test_vts_refuses_chapters_past_the_ifos_end() -> None:
    # The VTSI_MAT's sector, then the table, whose chapters end at byte 31.
    ifo = make_vts_ifo()[:-1]
    message = (
        rf"^the range of 4 bytes at 2076 isn't all in '{IFO_PATH}' \(it's "
        r"2079 bytes\)$"
    )
    vts = read_from(ifo)
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_chapters(2)


def test_vts_raises_a_sector_neither_copy_gives() -> None:
    unread = UnreadError(lba=1)
    sector_errors = {
        (IFO_PATH, VTS_PTT_SRPT_SECTOR): unread,
        (BUP_PATH, VTS_PTT_SRPT_SECTOR): UnreadError(lba=2),
    }
    vts = read_from(ifo=make_vts_ifo(), sector_errors=sector_errors)
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = vts.read_chapters(1)
    assert error_info.value is unread


def test_vts_raises_file_not_found_without_its_ifo() -> None:
    file_source = FileSourceFake(files={"VIDEO_TS/VTS_02_0.IFO": b""})
    with pytest.raises(FileNotFoundError):
        # It raises, so there is no result to use.
        _ = Vts(file_source=file_source, number=1)


################################################################################
# Program chains
################################################################################

PGCIT_NAME = "the VTS_PGCIT of VTS_01_0"

# Where `make_vts_ifo` puts the VTS_PGCIT when given one, after the VTSI_MAT and
# the VTS_PTT_SRPT, one sector each, restated on purpose.
PGCIT_SECTOR = 2

# How long a program chain or a cell `make_vts_pgc` or `make_vts_cell` makes
# plays, unless given another time, restated on purpose: 0:01:23 and 5 frames at
# 25 frames a second.
PLAYBACK_TIME_S = Fraction(83) + Fraction(5, 25)

# The program chains a test's VTS_PGCIT lists, unless it gives others. The
# table's 8-byte header and two 8-byte pointers end at byte 23; program chain 1
# runs from byte 24 for its 236-byte header, 2 programs' 1-byte entries, and 2
# cells' 24-byte entries, to byte 309; program chain 2 runs on for 236 + 1 + 24
# bytes, to byte 570, the table's last.
PGCS = (
    make_vts_pgc(
        entry_cells=[1, 2],
        cells=[
            make_vts_cell(first_sector=100, last_sector=199),
            make_vts_cell(first_sector=200, last_sector=299),
        ],
    ),
    make_vts_pgc(
        entry_cells=[1],
        cells=[make_vts_cell(first_sector=300, last_sector=399)],
    ),
)


def make_cell(
    first_sector: int,
    last_sector: int,
) -> VtsCell:
    """Return a cell not in a block, playing for `PLAYBACK_TIME_S`.

    Args:
        first_sector: Its first sector.
        last_sector: Its last sector.
    """
    return VtsCell(
        block_mode=VtsCellBlockMode.NOT_IN_BLOCK,
        is_angle_block=False,
        is_interleaved=False,
        is_seamless_angle=False,
        playback_time=PLAYBACK_TIME_S,
        first_sector=first_sector,
        last_sector=last_sector,
    )


# Program chain 1 of `PGCS`, as it's read, restated on purpose.
EXPECTED_PGC_1 = VtsPgc(
    playback_time=PLAYBACK_TIME_S,
    is_random=False,
    program_entry_cells=(1, 2),
    cells=(
        make_cell(first_sector=100, last_sector=199),
        make_cell(first_sector=200, last_sector=299),
    ),
)


def read_pgcs_from(
    pgcs: Sequence[bytes] = PGCS,
    last_byte: int | None = None,
    pgc_starts: Sequence[int] | None = None,
) -> Vts:
    """Return title set 1, from an IFO whose VTS_PGCIT lists `pgcs`.

    Args:
        pgcs: Each program chain, as `make_vts_pgc` makes it.
        last_byte: The VTS_PGCIT's last_byte, as `make_vts_pgcit` takes it.
        pgc_starts: Where each program chain starts, as `make_vts_pgcit` takes
            them.
    """
    pgcit = make_vts_pgcit(
        pgcs=pgcs,
        last_byte=last_byte,
        pgc_starts=pgc_starts,
    )
    return read_from(make_vts_ifo(pgcit=pgcit))


def replace_bytes(
    data: bytes,
    start: int,
    new: bytes,
) -> bytes:
    """Return `data` with the bytes from `start` replaced with `new`.

    Args:
        data: The bytes to change.
        start: Where the bytes to replace start.
        new: The bytes to put there.
    """
    return data[:start] + new + data[start + len(new) :]


def test_vts_reads_each_pgc(caplog: pytest.LogCaptureFixture) -> None:
    vts = read_pgcs_from()
    with caplog.at_level(logging.WARNING):
        assert vts.read_pgc(1) == EXPECTED_PGC_1
        assert vts.read_pgc(2) == VtsPgc(
            playback_time=PLAYBACK_TIME_S,
            is_random=False,
            program_entry_cells=(1,),
            cells=(make_cell(first_sector=300, last_sector=399),),
        )
    assert caplog.messages == []
    assert not vts.used_backup


def test_vts_reads_a_pgcs_time_apart_from_its_cells() -> None:
    # 1:00:00 and 0 frames at 30 frames a second, in BCD.
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[make_vts_cell()],
        playback_time=bytes((0x01, 0x00, 0x00, 0xC0)),
    )
    pgc_read = read_pgcs_from([pgc]).read_pgc(1)
    assert pgc_read.playback_time == Fraction(3600)
    assert pgc_read.cells == (make_cell(first_sector=0, last_sector=0),)


def test_vts_reads_only_the_sectors_a_pgc_needs() -> None:
    # If read, every sector but the VTSI_MAT's and the VTS_PGCIT's raises: the
    # VTS_PTT_SRPT's, and one after the table.
    ifo = make_vts_ifo(pgcit=make_vts_pgcit(pgcs=PGCS)) + bytes(
        SECTOR_SIZE_BYTES,
    )
    unread = UnreadError(lba=1)
    sector_errors = {
        (path, index): unread
        for path in (IFO_PATH, BUP_PATH)
        for index in (VTS_PTT_SRPT_SECTOR, PGCIT_SECTOR + 1)
    }
    vts = read_from(ifo=ifo, sector_errors=sector_errors)
    assert vts.read_pgc(1) == EXPECTED_PGC_1


def test_vts_reads_its_pgc_count() -> None:
    assert read_pgcs_from().read_pgc_count() == len(PGCS)


def test_vts_reads_a_pgcit_listing_no_pgcs() -> None:
    vts = read_pgcs_from([])
    assert vts.read_pgc_count() == 0
    with pytest.raises(
        DiscFormatError,
        match=rf"^{PGCIT_NAME} has no program chain 1 \(it lists 0\)$",
    ):
        # It raises, so there is no result to use.
        _ = vts.read_pgc(1)


def test_vts_reads_a_pgc_without_programs_or_cells(
    caplog: pytest.LogCaptureFixture,
) -> None:
    vts = read_pgcs_from([make_vts_pgc(entry_cells=[], cells=[])])
    with caplog.at_level(logging.WARNING):
        assert vts.read_pgc(1) == VtsPgc(
            playback_time=PLAYBACK_TIME_S,
            is_random=False,
            program_entry_cells=(),
            cells=(),
        )
    assert caplog.messages == []


def test_vts_reads_a_pgc_playing_in_a_random_order() -> None:
    # 0x82: shuffle, of 3 programs, as libdvdread prints it.
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[make_vts_cell()],
        playback_mode=0x82,
    )
    vts = read_pgcs_from([pgc])
    assert vts.read_pgc(1).is_random


@pytest.mark.parametrize(
    ("flags", "block_mode", "is_angle_block", "flag_values"),
    [
        # Each flag used set.
        (0b01_01_0101, VtsCellBlockMode.FIRST, True, (True, True)),
        (0b10_01_0000, VtsCellBlockMode.INSIDE, True, (False, False)),
        # A block type other than an angle block's.
        (0b11_10_0000, VtsCellBlockMode.LAST, False, (False, False)),
        # Only the flags not used set: seamless_play and stc_discontinuity.
        (0b00_00_1010, VtsCellBlockMode.NOT_IN_BLOCK, False, (False, False)),
        # An angle block's type, on a cell not in a block.
        (0b00_01_0000, VtsCellBlockMode.NOT_IN_BLOCK, False, (False, False)),
    ],
)
def test_vts_reads_a_cells_block_and_flags(
    flags: int,
    block_mode: VtsCellBlockMode,
    *,
    is_angle_block: bool,
    flag_values: tuple[bool, bool],
) -> None:
    pgc = make_vts_pgc(entry_cells=[1], cells=[make_vts_cell(flags=flags)])
    vts = read_pgcs_from([pgc])
    cell = vts.read_pgc(1).cells[0]
    assert isinstance(cell, VtsCell)
    assert cell.block_mode == block_mode
    assert cell.is_angle_block == is_angle_block
    assert (cell.is_interleaved, cell.is_seamless_angle) == flag_values


def test_vts_holds_a_cell_ending_before_it_starts_as_unusable() -> None:
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[
            make_vts_cell(first_sector=300, last_sector=299),
            make_vts_cell(first_sector=300, last_sector=300),
        ],
    )
    vts = read_pgcs_from([pgc])
    cells = vts.read_pgc(1).cells
    assert isinstance(cells[0], DiscFormatError)
    assert str(cells[0]) == (
        f"cell 1 of program chain 1 in {PGCIT_NAME} ends at sector 299 (it "
        "starts at sector 300)"
    )
    assert cells[1] == make_cell(first_sector=300, last_sector=300)


def test_vts_holds_a_program_starting_at_a_cell_not_there_as_unusable() -> None:
    pgc = make_vts_pgc(
        entry_cells=[0, 2, 3],
        cells=[make_vts_cell(), make_vts_cell()],
    )
    vts = read_pgcs_from([pgc])
    entry_cells = vts.read_pgc(1).program_entry_cells
    assert [
        str(entry_cell)
        if isinstance(entry_cell, DiscFormatError)
        else entry_cell
        for entry_cell in entry_cells
    ] == [
        (
            f"program 1 of program chain 1 in {PGCIT_NAME} starts at cell 0 "
            "(its program chain's cells used are 1 to 2)"
        ),
        2,
        (
            f"program 3 of program chain 1 in {PGCIT_NAME} starts at cell 3 "
            "(its program chain's cells used are 1 to 2)"
        ),
    ]


def test_vts_reads_a_pgc_listed_twice() -> None:
    # Both pointers give program chain 1's start, so both numbers read it.
    vts = read_pgcs_from(pgc_starts=[24, 24])
    assert vts.read_pgc(2) == vts.read_pgc(1) == EXPECTED_PGC_1


def test_vts_reads_pgcs_from_a_pgcit_giving_last_byte_0(
    caplog: pytest.LogCaptureFixture,
) -> None:
    vts = read_pgcs_from(last_byte=0)
    with caplog.at_level(logging.WARNING):
        assert vts.read_pgc(1) == EXPECTED_PGC_1
    assert caplog.messages == []


@pytest.mark.parametrize(
    ("last_byte", "structures"),
    [
        pytest.param(
            15,
            [("header", 259), ("program map", 261), ("cell table", 309)],
            id="the table ending in its pointers",
        ),
        pytest.param(
            260,
            [("program map", 261), ("cell table", 309)],
            id="the program map",
        ),
        pytest.param(308, [("cell table", 309)], id="the cell table"),
    ],
)
def test_vts_logs_a_pgc_past_the_pgcits_end(
    last_byte: int,
    structures: list[tuple[str, int]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Program chain 1's header runs from byte 24 to byte 259, its program map to
    # byte 261, and its cell table to byte 309. Each structure is given with its
    # last byte. It's read all the same.
    vts = read_pgcs_from(last_byte=last_byte)
    with caplog.at_level(logging.WARNING):
        assert vts.read_pgc(1) == EXPECTED_PGC_1
    assert caplog.messages == [
        (
            f"program chain 1's {structure} in {PGCIT_NAME} is read past the "
            f"table's end (it ends at byte {structure_last_byte}, and the "
            f"table at byte {last_byte})"
        )
        for structure, structure_last_byte in structures
    ]


@pytest.mark.parametrize(
    ("offset", "why"),
    [
        pytest.param(0, "its offset is 0", id="offset 0"),
        pytest.param(
            16,
            (
                "it starts at byte 16 of its program chain, before the program "
                "chain's header ends at byte 235"
            ),
            id="inside its header",
        ),
    ],
)
def test_vts_logs_a_program_map_in_the_wrong_place(
    offset: int,
    why: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Program chain 1's header gives its program map's offset at bytes 230-231.
    pgc = replace_bytes(
        data=PGCS[0],
        start=230,
        new=offset.to_bytes(length=2, byteorder="big"),
    )
    vts = read_pgcs_from([pgc])
    with caplog.at_level(logging.WARNING):
        pgc_read = vts.read_pgc(1)
    assert pgc_read.program_entry_cells == ()
    assert pgc_read.cells == EXPECTED_PGC_1.cells
    assert caplog.messages == [
        (
            f"program chain 1's program map in {PGCIT_NAME} is taken as none "
            f"({why})"
        ),
    ]


@pytest.mark.parametrize(
    ("offset", "why"),
    [
        pytest.param(0, "its offset is 0", id="offset 0"),
        pytest.param(
            16,
            (
                "it starts at byte 16 of its program chain, before the program "
                "chain's header ends at byte 235"
            ),
            id="inside its header",
        ),
    ],
)
def test_vts_logs_a_cell_table_in_the_wrong_place(
    offset: int,
    why: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Program chain 1's header gives its cell table's offset at bytes 232-233.
    # With its cells taken as none, its programs start at cells not used.
    pgc = replace_bytes(
        data=PGCS[0],
        start=232,
        new=offset.to_bytes(length=2, byteorder="big"),
    )
    vts = read_pgcs_from([pgc])
    with caplog.at_level(logging.WARNING):
        pgc_read = vts.read_pgc(1)
    assert pgc_read.cells == ()
    assert [str(entry_cell) for entry_cell in pgc_read.program_entry_cells] == [
        (
            f"program {number} of program chain 1 in {PGCIT_NAME} starts at "
            f"cell {number} (none of its program chain's cells are used)"
        )
        for number in (1, 2)
    ]
    assert caplog.messages == [
        (
            f"program chain 1's cell table in {PGCIT_NAME} is taken as none "
            f"({why})"
        ),
    ]


def test_vts_reads_a_pgc_if_the_vtsi_mat_gives_no_ptt_srpt() -> None:
    # Given sector 0, `make_vts_ifo` puts the VTS_PTT_SRPT in sector 1 all the
    # same, but the VTSI_MAT gives it no sector.
    pgcit = make_vts_pgcit(pgcs=PGCS)
    vts = read_from(make_vts_ifo(ptt_srpt_sector=0, pgcit=pgcit))
    assert vts.read_pgc(1) == EXPECTED_PGC_1


def test_vts_reads_a_pgc_from_the_backup() -> None:
    sector_errors = {(IFO_PATH, PGCIT_SECTOR): UnreadError(lba=2)}
    vts = read_from(
        ifo=make_vts_ifo(pgcit=make_vts_pgcit(pgcs=PGCS)),
        sector_errors=sector_errors,
    )
    assert vts.read_pgc(1) == EXPECTED_PGC_1
    assert vts.used_backup


def test_vts_reads_pgcs_from_the_backup_if_the_ifos_arent_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The IFO's VTSI_MAT gives the VTS_PGCIT's sector, at bytes 204-207, as 0.
    ifo = make_vts_ifo(pgcit=make_vts_pgcit(pgcs=PGCS))
    file_source = FileSourceFake(
        files={
            IFO_PATH: replace_bytes(data=ifo, start=204, new=bytes(4)),
            BUP_PATH: ifo,
        },
    )
    vts = Vts(file_source=file_source, number=1)
    with caplog.at_level(logging.WARNING):
        pgc_count = vts.read_pgc_count()
        pgc = vts.read_pgc(1)
    assert pgc_count == len(PGCS)
    assert pgc == EXPECTED_PGC_1
    assert vts.used_backup
    message = (
        f"a table in {IFO_PATH} is read from {BUP_PATH} instead (the VTSI_MAT "
        "of VTS_01_0 gives the VTS_PGCIT's sector as 0 (1 or more required))"
    )
    assert caplog.messages == [message, message]


def test_vts_refuses_pgc_number_0() -> None:
    message = r"^the program chain's number is 0 \(1 or more required\)$"
    vts = read_pgcs_from()
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_pgc(0)


def test_vts_refuses_a_pgc_it_doesnt_list() -> None:
    message = rf"^{PGCIT_NAME} has no program chain 3 \(it lists 2\)$"
    vts = read_pgcs_from()
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = vts.read_pgc(3)


def test_vts_refuses_a_pgcit_at_sector_0() -> None:
    message = (
        r"^the VTSI_MAT of VTS_01_0 gives the VTS_PGCIT's sector as 0 \(1 or "
        r"more required\)$"
    )
    vts = read_from(make_vts_ifo())
    for read in (vts.read_pgc_count, lambda: vts.read_pgc(1)):
        with pytest.raises(DiscFormatError, match=message):
            # It raises, so there is no result to use.
            _ = read()


def test_vts_refuses_a_pgc_inside_the_pointers() -> None:
    # Program chain 2 starts where the default table puts it, so it's read.
    message = re.escape(
        f"program chain 1 in {PGCIT_NAME} starts at byte 16 (the table's list "
        "of 2 program chains ends at byte 23)",
    )
    vts = read_pgcs_from(pgc_starts=[16, 310])
    with pytest.raises(DiscFormatError, match=rf"^{message}$"):
        # It raises, so there is no result to use.
        _ = vts.read_pgc(1)
    assert vts.read_pgc(2).program_entry_cells == (1,)


def test_vts_refuses_a_pgc_past_the_ifos_end() -> None:
    # The table starts at byte 2 * 2048 of the IFO and runs for 571 bytes, to
    # the IFO's end, 4667 bytes in. Program chain 2's header would start at byte
    # 600 of the table. Its last_byte is 0, so nothing is logged for the table's
    # end. Program chain 1 is still read.
    message = re.escape(
        f"the range of 236 bytes at 4696 isn't all in '{IFO_PATH}' (it's 4667 "
        "bytes)",
    )
    vts = read_pgcs_from(last_byte=0, pgc_starts=[24, 600])
    with pytest.raises(DiscFormatError, match=rf"^{message}$"):
        # It raises, so there is no result to use.
        _ = vts.read_pgc(2)
    assert vts.read_pgc(1) == EXPECTED_PGC_1

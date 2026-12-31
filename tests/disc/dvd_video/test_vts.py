# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import re
from collections.abc import Mapping

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.dvd_video.vts import Vts, VtsChapter
from tests.fakes import VTS_PTT_SRPT_SECTOR, FileSourceFake, make_vts_ifo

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

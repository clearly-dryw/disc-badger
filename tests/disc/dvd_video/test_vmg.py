# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from collections.abc import Mapping

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.dvd_video.vmg import Vmg, VmgTitle, read_vmg
from tests.fakes import (
    VMG_TT_SRPT_SECTOR,
    FileSourceFake,
    make_vmg_ifo,
)

IFO_PATH = "VIDEO_TS/VIDEO_TS.IFO"
BUP_PATH = "VIDEO_TS/VIDEO_TS.BUP"

# The titles `make_vmg_ifo` lists unless given others, each with one angle and
# one chapter, restated on purpose.
EXPECTED_TITLES = (
    VmgTitle(
        title_set_number=1,
        title_set_title_number=1,
        angle_count=1,
        chapter_count=1,
    ),
    VmgTitle(
        title_set_number=1,
        title_set_title_number=2,
        angle_count=1,
        chapter_count=1,
    ),
    VmgTitle(
        title_set_number=2,
        title_set_title_number=1,
        angle_count=1,
        chapter_count=1,
    ),
)


def read_from(
    ifo: bytes,
    sector_errors: (
        Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
    ) = None,
) -> Vmg:
    """Return the Video Manager, from an IFO and a BUP both holding `ifo`.

    Args:
        ifo: The IFO's data.
        sector_errors: The error a read of a sector of a file raises, as
            `FileSourceFake` takes them.
    """
    file_source = FileSourceFake(
        files={IFO_PATH: ifo, BUP_PATH: ifo},
        sector_errors=sector_errors,
    )
    return read_vmg(file_source)


################################################################################
# Titles
################################################################################


def test_vmg_lists_each_titles_title_set_and_number() -> None:
    vmg = read_from(make_vmg_ifo())
    assert vmg.titles == EXPECTED_TITLES
    assert not vmg.used_backup


def test_vmg_takes_the_title_count_alone_if_last_byte_is_0() -> None:
    # libdvdread notes that some discs leave it 0.
    vmg = read_from(make_vmg_ifo(last_byte=0))
    assert vmg.titles == EXPECTED_TITLES


@pytest.mark.parametrize(
    ("last_byte", "title_count"),
    [(8 + 2 * 12 - 1, 2), (8 + 2 * 12 + 5, 2)],
    ids=["after an entry", "inside an entry"],
)
def test_vmg_reads_only_the_titles_last_byte_holds(
    last_byte: int,
    title_count: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The TT_SRPT's 8-byte header, then 12-byte entries.
    with caplog.at_level(logging.WARNING):
        vmg = read_from(make_vmg_ifo(last_byte=last_byte))
    assert vmg.titles == EXPECTED_TITLES[:title_count]
    assert caplog.messages == [
        (
            f"only the TT_SRPT's first {title_count} titles are read (it lists "
            f"3, but ends at byte {last_byte})"
        ),
    ]


def test_vmg_reads_every_title_if_last_byte_ends_past_them(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        vmg = read_from(make_vmg_ifo(last_byte=100))
    assert vmg.titles == EXPECTED_TITLES
    assert caplog.messages == []


def test_vmg_reads_only_the_sectors_it_needs() -> None:
    # If read, every sector but the VMGI_MAT's and the TT_SRPT's raises.
    tt_srpt_sector = 3
    ifo = make_vmg_ifo(tt_srpt_sector=tt_srpt_sector) + bytes(SECTOR_SIZE_BYTES)
    unread = UnreadError(lba=1)
    sector_errors = {
        (path, index): unread
        for path in (IFO_PATH, BUP_PATH)
        for index in (1, 2, 4)
    }
    vmg = read_from(ifo=ifo, sector_errors=sector_errors)
    assert vmg.titles == EXPECTED_TITLES


def test_vmg_reads_a_sector_from_the_backup() -> None:
    unread = UnreadError(lba=1)
    vmg = read_from(
        ifo=make_vmg_ifo(),
        sector_errors={(IFO_PATH, VMG_TT_SRPT_SECTOR): unread},
    )
    assert vmg.titles == EXPECTED_TITLES
    assert vmg.used_backup


def test_vmg_reads_the_title_table_from_the_backup_if_the_ifos_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    file_source = FileSourceFake(
        files={IFO_PATH: make_vmg_ifo(last_byte=1), BUP_PATH: make_vmg_ifo()},
    )
    with caplog.at_level(logging.WARNING):
        vmg = read_vmg(file_source)
    assert vmg.titles == EXPECTED_TITLES
    assert vmg.used_backup
    assert caplog.messages == [
        (
            f"a table in {IFO_PATH} is read from {BUP_PATH} instead (the "
            "TT_SRPT ends at byte 1 (at least 19 required, to hold its first "
            "title's entry))"
        ),
    ]


@pytest.mark.parametrize(
    ("title", "message"),
    [
        (
            (0, 1),
            (
                "title 2's entry in the TT_SRPT gives title set 0 (1 to 2 "
                "required)"
            ),
        ),
        (
            (3, 1),
            (
                "title 2's entry in the TT_SRPT gives title set 3 (1 to 2 "
                "required)"
            ),
        ),
        (
            (1, 0),
            "title 2's entry in the TT_SRPT gives VTS_TTN 0 (1 to 99 required)",
        ),
        (
            (1, 100),
            (
                "title 2's entry in the TT_SRPT gives VTS_TTN 100 (1 to 99 "
                "required)"
            ),
        ),
    ],
    ids=["title set 0", "title set past the last", "VTS_TTN 0", "VTS_TTN 100"],
)
def test_vmg_gives_why_a_titles_entry_cant_be_used(
    title: tuple[int, int],
    message: str,
) -> None:
    # The other titles can still be read.
    vmg = read_from(make_vmg_ifo(titles=((1, 1), title, (2, 1))))
    first, second, third = vmg.titles
    assert first == EXPECTED_TITLES[0]
    assert isinstance(second, DiscFormatError)
    assert str(second) == message
    assert third == EXPECTED_TITLES[2]


# 1 and 9 angles, the fewest and most allowed, and 0 and 999 chapters, none and
# the most allowed, restated on purpose.
@pytest.mark.parametrize(
    ("angle_count", "chapter_count"),
    [(1, 0), (9, 999)],
    ids=["fewest", "most"],
)
def test_vmg_reads_a_titles_angle_and_chapter_counts(
    angle_count: int,
    chapter_count: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ifo = make_vmg_ifo(
        titles=[(1, 1)],
        title_set_count=1,
        title_counts=(angle_count, chapter_count),
    )
    with caplog.at_level(logging.WARNING):
        vmg = read_from(ifo)
    assert vmg.titles == (
        VmgTitle(
            title_set_number=1,
            title_set_title_number=1,
            angle_count=angle_count,
            chapter_count=chapter_count,
        ),
    )
    assert caplog.messages == []


# 0 and 10 angles, one either side of what's allowed, and 1000 chapters, one
# more than allowed, restated on purpose.
@pytest.mark.parametrize(
    ("angle_count", "chapter_count", "message"),
    [
        (
            0,
            1,
            (
                "title 1's entry in the TT_SRPT gives 0 angles, taken as they "
                "are (1 to 9 allowed)"
            ),
        ),
        (
            10,
            1,
            (
                "title 1's entry in the TT_SRPT gives 10 angles, taken as they "
                "are (1 to 9 allowed)"
            ),
        ),
        (
            1,
            1000,
            (
                "title 1's entry in the TT_SRPT gives 1000 chapters, taken as "
                "they are (at most 999 allowed)"
            ),
        ),
    ],
    ids=["0 angles", "10 angles", "1000 chapters"],
)
def test_vmg_logs_a_titles_counts_out_of_range(
    angle_count: int,
    chapter_count: int,
    message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ifo = make_vmg_ifo(
        titles=[(1, 1)],
        title_set_count=1,
        title_counts=(angle_count, chapter_count),
    )
    with caplog.at_level(logging.WARNING):
        vmg = read_from(ifo)
    assert vmg.titles == (
        VmgTitle(
            title_set_number=1,
            title_set_title_number=1,
            angle_count=angle_count,
            chapter_count=chapter_count,
        ),
    )
    assert caplog.messages == [message]


def test_vmg_lists_the_most_titles_allowed() -> None:
    # 99 titles and title sets, the most allowed, restated on purpose.
    titles = [(number, number) for number in range(1, 100)]
    vmg = read_from(make_vmg_ifo(titles=titles, title_set_count=99))
    assert vmg.titles == tuple(
        VmgTitle(
            title_set_number=number,
            title_set_title_number=number,
            angle_count=1,
            chapter_count=1,
        )
        for number in range(1, 100)
    )


def test_vmg_reads_a_disc_of_one_title_set() -> None:
    vmg = read_from(make_vmg_ifo(titles=[(1, 1)], title_set_count=1))
    assert vmg.titles == EXPECTED_TITLES[:1]


################################################################################
# Tables that can't be used
################################################################################


# 0, and one more than 99, the most allowed, restated on purpose.
@pytest.mark.parametrize("title_set_count", [0, 100])
def test_vmg_refuses_a_title_set_count_out_of_range(
    title_set_count: int,
) -> None:
    message = (
        rf"^the VMGI_MAT gives {title_set_count} title sets \(1 to 99 "
        r"required\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(make_vmg_ifo(title_set_count=title_set_count))


def test_vmg_refuses_a_tt_srpt_at_sector_0() -> None:
    message = (
        r"^the VMGI_MAT gives the TT_SRPT's sector as 0 \(1 or more "
        r"required\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(make_vmg_ifo(tt_srpt_sector=0))


# 0, and one more than 99, the most allowed, restated on purpose.
@pytest.mark.parametrize("title_count", [0, 100])
def test_vmg_refuses_a_title_count_out_of_range(title_count: int) -> None:
    titles = [(1, 1)] * title_count
    message = rf"^the TT_SRPT lists {title_count} titles \(1 to 99 required\)$"
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(make_vmg_ifo(titles=titles))


def test_vmg_refuses_a_vmgi_mat_past_the_ifos_end() -> None:
    # The fields used end at byte 200.
    ifo = make_vmg_ifo()[:199]
    message = (
        rf"^the range of 200 bytes at 0 isn't all in '{IFO_PATH}' \(it's 199 "
        r"bytes\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(ifo)


def test_vmg_refuses_a_tt_srpt_header_past_the_ifos_end() -> None:
    ifo = make_vmg_ifo(tt_srpt_sector=5)[: 2 * SECTOR_SIZE_BYTES]
    message = (
        rf"^the range of 8 bytes at 10240 isn't all in '{IFO_PATH}' \(it's "
        r"4096 bytes\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(ifo)


def test_vmg_refuses_titles_past_the_ifos_end() -> None:
    # The VMGI_MAT's sector, the TT_SRPT's 8-byte header, and three 12-byte
    # entries, less the last byte.
    ifo = make_vmg_ifo()[:-1]
    message = (
        rf"^the range of 36 bytes at 2056 isn't all in '{IFO_PATH}' \(it's "
        r"2091 bytes\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(ifo)


# Inside the header, and inside the first title's 12-byte entry after it.
@pytest.mark.parametrize("last_byte", [1, 8 + 11 - 1])
def test_vmg_refuses_a_last_byte_before_the_first_titles_end(
    last_byte: int,
) -> None:
    # The first title's entry ends at byte 19, restated on purpose.
    message = (
        rf"^the TT_SRPT ends at byte {last_byte} \(at least 19 required, to "
        r"hold its first title's entry\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_from(make_vmg_ifo(last_byte=last_byte))


def test_vmg_raises_a_sector_neither_copy_gives() -> None:
    unread = UnreadError(lba=1)
    sector_errors = {
        (IFO_PATH, VMG_TT_SRPT_SECTOR): unread,
        (BUP_PATH, VMG_TT_SRPT_SECTOR): UnreadError(lba=2),
    }
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_from(ifo=make_vmg_ifo(), sector_errors=sector_errors)
    assert error_info.value is unread

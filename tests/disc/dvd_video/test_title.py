# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import math
from collections.abc import Mapping, Sequence
from fractions import Fraction

import pytest

from disc_badger.disc import (
    SECTOR_SIZE_BYTES,
    DiscFormatError,
    DiscUnsupportedError,
    UnreadError,
)
from disc_badger.disc.dvd_video import (
    DvdPart,
    DvdTitle,
    DvdTitles,
    read_dvd_titles,
)
from disc_badger.disc.sector_source import SectorRange
from tests.fakes import (
    FileSourceFake,
    make_vmg_ifo,
    make_vts_cell,
    make_vts_ifo,
    make_vts_pgc,
    make_vts_pgcit,
)

VMG_IFO_PATH = "VIDEO_TS/VIDEO_TS.IFO"
VTS_1_IFO_PATH = "VIDEO_TS/VTS_01_0.IFO"
VTS_1_BUP_PATH = "VIDEO_TS/VTS_01_0.BUP"
VTS_2_IFO_PATH = "VIDEO_TS/VTS_02_0.IFO"
VTS_2_BUP_PATH = "VIDEO_TS/VTS_02_0.BUP"
VTS_1_VOB_PATH = "VIDEO_TS/VTS_01_1.VOB"
VTS_2_VOB_PATH = "VIDEO_TS/VTS_02_1.VOB"

# Where each title set's title VOB is on the disc, by the title set's number,
# and how many sectors it holds: enough for the cells of its program chains,
# unless a test gives others.
VOB_LBAS = {1: 1000, 2: 2000}
VTS_1_VOB_SECTOR_COUNT = 400
VTS_2_VOB_SECTOR_COUNT = 50

# How long a program chain or a cell `make_vts_pgc` and `make_vts_cell` make
# plays, restated on purpose: 0:01:23 and 5 frames at 25 frames a second.
PLAYBACK_TIME_S = Fraction(83) + Fraction(5, 25)

# A cell's byte 0 in an angle block, as its first, inside, and last cell, and
# with an angle block's type but not in a block.
ANGLE_FIRST = 0b01_01_0000
ANGLE_INSIDE = 0b10_01_0000
ANGLE_LAST = 0b11_01_0000
ANGLE_NOT_IN_BLOCK = 0b00_01_0000

# The program chains of title set 1, unless a test gives others. The title set
# lists the titles `make_vts_ifo` lists unless given others: title 1, whose
# chapters are programs 1 and 2 of program chain 1 and program 1 of program
# chain 2, and title 2, whose one chapter is program 1 of program chain 3.
VTS_1_PGCS = (
    make_vts_pgc(
        entry_cells=[1, 2],
        cells=[
            make_vts_cell(first_sector=0, last_sector=99),
            make_vts_cell(first_sector=100, last_sector=199),
        ],
    ),
    make_vts_pgc(
        entry_cells=[1],
        cells=[make_vts_cell(first_sector=200, last_sector=299)],
    ),
    make_vts_pgc(
        entry_cells=[1],
        cells=[make_vts_cell(first_sector=300, last_sector=399)],
    ),
)


def make_part(
    pgc_number: int,
    cell_number: int,
    sectors: tuple[int, int],
    title_set_number: int = 1,
) -> DvdPart:
    """Return a part not in an angle block, playing for `PLAYBACK_TIME_S`.

    Args:
        pgc_number: Its program chain's number.
        cell_number: Its cell's number.
        sectors: Its first and last sector.
        title_set_number: Its title set's number.
    """
    return DvdPart(
        title_set_number=title_set_number,
        first_sector=sectors[0],
        last_sector=sectors[1],
        sector_range=SectorRange(
            first_lba=VOB_LBAS[title_set_number] + sectors[0],
            sector_count=sectors[1] - sectors[0] + 1,
        ),
        playback_time=PLAYBACK_TIME_S,
        pgc_number=pgc_number,
        cell_number=cell_number,
        is_angle_block=False,
        is_interleaved=False,
        is_seamless_angle=False,
    )


# The titles the default disc holds, restated on purpose.
EXPECTED_TITLES = (
    DvdTitle(
        number=1,
        title_set_number=1,
        angle_count=1,
        parts=(
            make_part(pgc_number=1, cell_number=1, sectors=(0, 99)),
            make_part(pgc_number=1, cell_number=2, sectors=(100, 199)),
            make_part(pgc_number=2, cell_number=1, sectors=(200, 299)),
        ),
        chapter_starts=(0, 1, 2),
        playback_time=2 * PLAYBACK_TIME_S,
        is_random=False,
        has_cells_past_video=False,
        used_backup=False,
    ),
    DvdTitle(
        number=2,
        title_set_number=1,
        angle_count=1,
        parts=(make_part(pgc_number=3, cell_number=1, sectors=(300, 399)),),
        chapter_starts=(0,),
        playback_time=PLAYBACK_TIME_S,
        is_random=False,
        has_cells_past_video=False,
        used_backup=False,
    ),
    DvdTitle(
        number=3,
        title_set_number=2,
        angle_count=1,
        parts=(
            make_part(
                pgc_number=1,
                cell_number=1,
                sectors=(0, 49),
                title_set_number=2,
            ),
        ),
        chapter_starts=(0,),
        playback_time=PLAYBACK_TIME_S,
        is_random=False,
        has_cells_past_video=False,
        used_backup=False,
    ),
)

# The message logged for title 1, whose title set lists 3 chapters for it while
# the title table gives each title 1.
CHAPTER_COUNT_MESSAGE = (
    "title 1's title set lists 3 chapters for it (the title table gives 1)"
)


def make_vts_1_ifo(
    pgcs: Sequence[bytes] = VTS_1_PGCS,
    titles: Sequence[Sequence[tuple[int, int]]] | None = None,
) -> bytes:
    """Return title set 1's IFO.

    Args:
        pgcs: Its program chains, as `make_vts_pgc` makes them.
        titles: Its titles' chapters, as `make_vts_ifo` takes them, or None for
            the titles it lists unless given others.
    """
    pgcit = make_vts_pgcit(pgcs=pgcs)
    if titles is None:
        return make_vts_ifo(pgcit=pgcit)
    return make_vts_ifo(titles=titles, pgcit=pgcit)


def make_files(
    vts_1_ifo: bytes | None = None,
    vmg_ifo: bytes | None = None,
) -> dict[str, bytes]:
    """Return a disc's files: two title sets, holding titles 1 and 2, and 3.

    Each IFO file has a BUP file holding the same bytes, and each title set has
    one title VOB.

    Args:
        vts_1_ifo: Title set 1's IFO, or None for `make_vts_1_ifo`'s.
        vmg_ifo: The Video Manager's IFO, or None for `make_vmg_ifo`'s.
    """
    if vts_1_ifo is None:
        vts_1_ifo = make_vts_1_ifo()
    if vmg_ifo is None:
        vmg_ifo = make_vmg_ifo()
    vts_2_ifo = make_vts_ifo(
        titles=[[(1, 1)]],
        pgcit=make_vts_pgcit(
            pgcs=[
                make_vts_pgc(
                    entry_cells=[1],
                    cells=[make_vts_cell(first_sector=0, last_sector=49)],
                ),
            ],
        ),
    )
    files: dict[str, bytes] = {}
    for name, ifo in (
        ("VIDEO_TS", vmg_ifo),
        ("VTS_01_0", vts_1_ifo),
        ("VTS_02_0", vts_2_ifo),
    ):
        files[f"VIDEO_TS/{name}.IFO"] = ifo
        files[f"VIDEO_TS/{name}.BUP"] = ifo
    files[VTS_1_VOB_PATH] = bytes(VTS_1_VOB_SECTOR_COUNT * SECTOR_SIZE_BYTES)
    files[VTS_2_VOB_PATH] = bytes(VTS_2_VOB_SECTOR_COUNT * SECTOR_SIZE_BYTES)
    return files


def make_file_source(
    files: Mapping[str, bytes],
    sector_errors: (
        Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
    ) = None,
    file_sectors_errors: Mapping[str, DiscUnsupportedError] | None = None,
) -> FileSourceFake:
    """Return a disc holding `files`, each title VOB at its place in `VOB_LBAS`.

    Args:
        files: The disc's files.
        sector_errors: The error a read of a sector of a file raises, as
            `FileSourceFake` takes them.
        file_sectors_errors: The error finding a file's sectors raises, as
            `FileSourceFake` takes them.
    """
    file_sectors = {
        path: (
            SectorRange(
                first_lba=VOB_LBAS[title_set_number],
                sector_count=math.ceil(len(files[path]) / SECTOR_SIZE_BYTES),
            ),
        )
        for title_set_number, path in ((1, VTS_1_VOB_PATH), (2, VTS_2_VOB_PATH))
        if path in files
    }
    return FileSourceFake(
        files=files,
        sector_errors=sector_errors,
        file_sectors=file_sectors,
        file_sectors_errors=file_sectors_errors,
    )


def read_all(
    files: Mapping[str, bytes],
    sector_errors: (
        Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
    ) = None,
    file_sectors_errors: Mapping[str, DiscUnsupportedError] | None = None,
) -> DvdTitles:
    """Return what the tables of a disc holding `files` say about its titles.

    Args:
        files: The disc's files.
        sector_errors: The error a read of a sector of a file raises, as
            `FileSourceFake` takes them.
        file_sectors_errors: The error finding a file's sectors raises, as
            `FileSourceFake` takes them.
    """
    file_source = make_file_source(
        files=files,
        sector_errors=sector_errors,
        file_sectors_errors=file_sectors_errors,
    )
    return read_dvd_titles(file_source)


def read_titles(
    files: Mapping[str, bytes],
    sector_errors: (
        Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
    ) = None,
    file_sectors_errors: Mapping[str, DiscUnsupportedError] | None = None,
) -> tuple[
    DvdTitle | UnreadError | DiscFormatError | DiscUnsupportedError,
    ...,
]:
    """Return the titles a disc holding `files` gives.

    Args:
        files: The disc's files.
        sector_errors: The error a read of a sector of a file raises, as
            `FileSourceFake` takes them.
        file_sectors_errors: The error finding a file's sectors raises, as
            `FileSourceFake` takes them.
    """
    return read_all(
        files=files,
        sector_errors=sector_errors,
        file_sectors_errors=file_sectors_errors,
    ).titles


def read_title_1(vts_1_ifo: bytes) -> DvdTitle:
    """Return title 1, from a disc whose title set 1 has `vts_1_ifo`.

    Args:
        vts_1_ifo: Title set 1's IFO.
    """
    title = read_titles(make_files(vts_1_ifo))[0]
    assert isinstance(title, DvdTitle)
    return title


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return the messages `caplog` captured at WARNING or above.

    Args:
        caplog: The captured log records.
    """
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
    ]


def test_dvd_titles_are_read() -> None:
    dvd_titles = read_all(make_files())
    assert dvd_titles.titles == EXPECTED_TITLES
    assert not dvd_titles.vmg_used_backup


def test_dvd_titles_say_the_vmg_used_its_backup() -> None:
    sector_errors = {(VMG_IFO_PATH, 1): UnreadError(lba=1)}
    dvd_titles = read_all(files=make_files(), sector_errors=sector_errors)
    assert dvd_titles.titles == EXPECTED_TITLES
    assert dvd_titles.vmg_used_backup


def test_dvd_titles_are_read_in_two_sweeps_across_the_disc() -> None:
    # Title 1 is in title set 2, so reading in title order would read title set
    # 2's tables first.
    files = make_files(vmg_ifo=make_vmg_ifo(titles=[(2, 1), (1, 1), (1, 2)]))
    file_source = make_file_source(files)
    titles = read_dvd_titles(file_source).titles

    # Both copies of both IFO files, and every title VOB each title set may
    # have, are prefetched before any is read. The title VOBs' paths are
    # restated on purpose.
    vob_paths = [
        f"VIDEO_TS/VTS_{title_set_number:02}_{vob_number}.VOB"
        for title_set_number in (1, 2)
        for vob_number in range(1, 10)
    ]
    prefetch_paths = [
        path for method, path in file_source.calls if method == "prefetch_files"
    ]
    assert prefetch_paths == [
        VTS_1_IFO_PATH,
        VTS_1_BUP_PATH,
        *vob_paths[:9],
        VTS_2_IFO_PATH,
        VTS_2_BUP_PATH,
        *vob_paths[9:],
    ]
    ifo_paths = {VTS_1_IFO_PATH, VTS_1_BUP_PATH, VTS_2_IFO_PATH, VTS_2_BUP_PATH}
    ifo_calls = [
        (method, path)
        for method, path in file_source.calls
        if path in ifo_paths
    ]
    assert all(method == "prefetch_files" for method, _ in ifo_calls[:4])

    # Then each copy's first sector is read, and each title set's title VOBs are
    # found, title set 1's first, then title set 1's tables before title set
    # 2's.
    first_sweep_paths = [
        path
        for method, path in file_source.calls
        if method in {"read_file_range", "read_file_sectors"}
        and path in {*ifo_paths, VTS_1_VOB_PATH, VTS_2_VOB_PATH}
    ]
    assert first_sweep_paths[:6] == [
        VTS_1_IFO_PATH,
        VTS_1_BUP_PATH,
        VTS_1_VOB_PATH,
        VTS_2_IFO_PATH,
        VTS_2_BUP_PATH,
        VTS_2_VOB_PATH,
    ]
    read_paths = [
        path for method, path in ifo_calls if method == "read_file_range"
    ]
    table_paths = read_paths[4:]
    vts_1_read_count = table_paths.count(VTS_1_IFO_PATH)
    assert vts_1_read_count > 0
    assert table_paths == (
        [VTS_1_IFO_PATH] * vts_1_read_count
        + [VTS_2_IFO_PATH] * (len(table_paths) - vts_1_read_count)
    )

    # The titles still come in number order.
    assert [
        title.title_set_number
        for title in titles
        if isinstance(title, DvdTitle)
    ] == [2, 1, 1]


def test_dvd_title_logs_a_chapter_count_unlike_the_title_table(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The title table gives each title one chapter; title 1 has three.
    with caplog.at_level(logging.INFO):
        _ = read_titles(make_files())
    assert caplog.messages == [CHAPTER_COUNT_MESSAGE]


def test_dvd_title_adds_a_pgc_named_again_once() -> None:
    title = read_title_1(make_vts_1_ifo(titles=[[(1, 1), (2, 1), (1, 2)]]))
    assert title.parts == EXPECTED_TITLES[0].parts
    assert title.chapter_starts == (0, 2, 1)
    assert title.playback_time == 2 * PLAYBACK_TIME_S


def test_dvd_title_adds_up_its_pgcs_times() -> None:
    # Program chain 1 plays for 1 minute, though its cells' times add up to
    # more: a title's time is its program chains'.
    pgcs = [
        make_vts_pgc(
            entry_cells=[1, 2],
            cells=[
                make_vts_cell(first_sector=0, last_sector=99),
                make_vts_cell(first_sector=100, last_sector=199),
            ],
            playback_time=bytes((0x00, 0x01, 0x00, 0x40)),
        ),
        VTS_1_PGCS[1],
        VTS_1_PGCS[2],
    ]
    title = read_title_1(make_vts_1_ifo(pgcs=pgcs))
    assert title.playback_time == 60 + PLAYBACK_TIME_S


def test_dvd_title_keeps_angle_1_of_an_angle_block() -> None:
    # Cells 2 to 4 are an angle block. Program 2 starts at cell 3, angle 2's, so
    # its chapter starts at angle 1's.
    pgc = make_vts_pgc(
        entry_cells=[1, 3, 5],
        cells=[
            make_vts_cell(first_sector=0, last_sector=9),
            make_vts_cell(first_sector=10, last_sector=19, flags=ANGLE_FIRST),
            make_vts_cell(first_sector=20, last_sector=29, flags=ANGLE_INSIDE),
            make_vts_cell(first_sector=30, last_sector=39, flags=ANGLE_LAST),
            make_vts_cell(first_sector=40, last_sector=49),
        ],
    )
    title = read_title_1(
        make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1), (1, 2), (1, 3)]]),
    )
    assert [
        (part.cell_number, part.is_angle_block) for part in title.parts
    ] == [
        (1, False),
        (2, True),
        (5, False),
    ]
    assert title.chapter_starts == (0, 1, 2)


@pytest.mark.parametrize(
    ("flags", "kept_cells"),
    [
        # A block without its first cell keeps its first.
        ((ANGLE_INSIDE, ANGLE_LAST), [1]),
        # Two blocks, one after the other, keep one cell each.
        ((ANGLE_FIRST, ANGLE_LAST, ANGLE_FIRST, ANGLE_LAST), [1, 3]),
        # A block's first cell starts a new block, even without the last one's
        # end, and a cell after a block's last starts one, even if it isn't the
        # first.
        ((ANGLE_FIRST, ANGLE_INSIDE, ANGLE_FIRST, ANGLE_LAST), [1, 3]),
        ((ANGLE_FIRST, ANGLE_LAST, ANGLE_INSIDE, ANGLE_LAST), [1, 3]),
        # A cell of an angle block's type but not in a block is kept alone.
        ((ANGLE_NOT_IN_BLOCK, ANGLE_NOT_IN_BLOCK), [1, 2]),
    ],
)
def test_dvd_title_keeps_one_cell_of_each_angle_block(
    flags: Sequence[int],
    kept_cells: list[int],
) -> None:
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[make_vts_cell(flags=cell_flags) for cell_flags in flags],
    )
    title = read_title_1(make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1)]]))
    assert [part.cell_number for part in title.parts] == kept_cells


def test_dvd_title_keeps_angle_2_if_angle_1s_cell_cant_be_used() -> None:
    # Cell 1, angle 1's, ends before it starts. The chapter starts at it, so at
    # the next usable cell, cell 2, which is kept in its place.
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[
            make_vts_cell(first_sector=10, last_sector=9, flags=ANGLE_FIRST),
            make_vts_cell(first_sector=20, last_sector=29, flags=ANGLE_INSIDE),
            make_vts_cell(first_sector=30, last_sector=39, flags=ANGLE_LAST),
        ],
    )
    title = read_title_1(make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1)]]))
    assert [part.cell_number for part in title.parts] == [2]
    assert title.parts[0].is_angle_block
    assert title.chapter_starts == (0,)


@pytest.mark.parametrize(
    ("unusable_cell", "kept_cells", "chapter_starts"),
    [
        # Program 2 starts at the cell left out: its chapter starts at the
        # usable cell after it.
        (2, [1, 3], (0, 1)),
        # Program 1 starts at it: its chapter starts at the usable cell after
        # it, where program 2's starts too.
        (1, [2, 3], (0, 0)),
        # The last cell is left out: no chapter starts there.
        (3, [1, 2], (0, 1)),
    ],
)
def test_dvd_title_leaves_out_a_cell_that_cant_be_used(
    unusable_cell: int,
    kept_cells: list[int],
    chapter_starts: tuple[int, ...],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Each cell is 10 sectors, but the one that can't be used ends before it
    # starts. Programs start at cells 1 and 2.
    cells = [
        make_vts_cell(
            first_sector=10 * number,
            last_sector=10 * number + (-1 if number == unusable_cell else 9),
        )
        for number in (1, 2, 3)
    ]
    pgc = make_vts_pgc(entry_cells=[1, 2], cells=cells)
    with caplog.at_level(logging.WARNING):
        title = read_title_1(
            make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1), (1, 2)]]),
        )
    assert [part.cell_number for part in title.parts] == kept_cells
    assert title.chapter_starts == chapter_starts
    assert warnings_of(caplog) == [
        (
            f"a cell is left out of title 1 (cell {unusable_cell} of program "
            "chain 1 in the VTS_PGCIT of VTS_01_0 ends at sector "
            f"{10 * unusable_cell - 1} (it starts at sector "
            f"{10 * unusable_cell}))"
        ),
    ]


def test_dvd_title_starts_a_chapter_at_the_usable_cell_before_if_none_after(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Program 2 starts at cell 2, which ends before it starts, and is the last.
    pgc = make_vts_pgc(
        entry_cells=[1, 2],
        cells=[
            make_vts_cell(first_sector=0, last_sector=9),
            make_vts_cell(first_sector=20, last_sector=19),
        ],
    )
    with caplog.at_level(logging.WARNING):
        title = read_title_1(
            make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1), (1, 2)]]),
        )
    assert [part.cell_number for part in title.parts] == [1]
    assert title.chapter_starts == (0, 0)


@pytest.mark.parametrize(
    ("chapter", "message"),
    [
        (
            (4, 1),
            (
                "chapter 2 of title 1 is left out (it's in program chain 4, "
                "and its title set lists 3 program chains)"
            ),
        ),
        (
            (0, 1),
            (
                "chapter 2 of title 1 is left out (it's in program chain 0, "
                "and its title set lists 3 program chains)"
            ),
        ),
        (
            (1, 3),
            (
                "chapter 2 of title 1 is left out (it starts at program 3 of "
                "program chain 1, which has 2 programs)"
            ),
        ),
        (
            (1, 0),
            (
                "chapter 2 of title 1 is left out (it starts at program 0 of "
                "program chain 1, which has 2 programs)"
            ),
        ),
    ],
    ids=[
        "program chain past the last",
        "program chain 0",
        "program past the last",
        "program 0",
    ],
)
def test_dvd_title_leaves_out_a_chapter_not_there(
    chapter: tuple[int, int],
    message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    titles = [[(1, 1), chapter, (1, 2)], [(3, 1)]]
    with caplog.at_level(logging.WARNING):
        title = read_title_1(make_vts_1_ifo(titles=titles))
    assert title.parts == EXPECTED_TITLES[0].parts[:2]
    assert title.chapter_starts == (0, 1)
    assert warnings_of(caplog) == [message]


def test_dvd_title_leaves_out_a_chapter_whose_program_cant_be_used(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Program 2 starts at cell 3, but the program chain has 2 cells.
    pgc = make_vts_pgc(
        entry_cells=[1, 3],
        cells=[make_vts_cell(), make_vts_cell()],
    )
    with caplog.at_level(logging.WARNING):
        title = read_title_1(
            make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1), (1, 2)]]),
        )
    assert title.chapter_starts == (0,)
    assert warnings_of(caplog) == [
        (
            "chapter 2 of title 1 is left out (program 2 of program chain 1 "
            "in the VTS_PGCIT of VTS_01_0 starts at cell 3 (its program "
            "chain's cells used are 1 to 2))"
        ),
    ]


def test_dvd_title_leaves_out_a_chapter_in_a_pgc_without_usable_cells(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Program chain 2's only cell ends before it starts.
    pgcs = [
        VTS_1_PGCS[0],
        make_vts_pgc(
            entry_cells=[1],
            cells=[make_vts_cell(first_sector=1, last_sector=0)],
        ),
    ]
    with caplog.at_level(logging.WARNING):
        title = read_title_1(
            make_vts_1_ifo(pgcs=pgcs, titles=[[(1, 1), (2, 1)]]),
        )
    assert title.parts == EXPECTED_TITLES[0].parts[:2]
    assert title.chapter_starts == (0,)
    assert warnings_of(caplog) == [
        (
            "a cell is left out of title 1 (cell 1 of program chain 2 in the "
            "VTS_PGCIT of VTS_01_0 ends at sector 0 (it starts at sector 1))"
        ),
        (
            "chapter 2 of title 1 is left out (program chain 2 has no cell "
            "that can be used)"
        ),
    ]


def make_vts_1_ifo_with_pgc_3_apart() -> bytes:
    """Return title set 1's IFO, with program chain 3 in a sector of its own.

    Program chains 1 and 2 run from byte 32 of the table, after its 8-byte
    header and three 8-byte pointers, to byte 32 + 286 + 261 = 579. Program
    chain 3 is put at byte 2048, so it's in the table's second sector, the IFO's
    sector 3, after the VTSI_MAT's and the VTS_PTT_SRPT's. Only title 2 needs
    that sector.
    """
    padding = bytes(SECTOR_SIZE_BYTES - 579)
    pgcit = make_vts_pgcit(
        pgcs=[VTS_1_PGCS[0], VTS_1_PGCS[1], padding + VTS_1_PGCS[2]],
        pgc_starts=[32, 318, SECTOR_SIZE_BYTES],
    )
    return make_vts_ifo(pgcit=pgcit)


def test_dvd_title_whose_pgc_cant_be_read_isnt_read() -> None:
    unread = UnreadError(lba=3)
    sector_errors = {
        (path, 3): unread for path in (VTS_1_IFO_PATH, VTS_1_BUP_PATH)
    }
    titles = read_titles(
        files=make_files(make_vts_1_ifo_with_pgc_3_apart()),
        sector_errors=sector_errors,
    )
    assert titles[0] == EXPECTED_TITLES[0]
    assert titles[1] is unread
    assert titles[2] == EXPECTED_TITLES[2]


# Title set 1's VTS_PGCIT, whose program chain 3's pointer gives byte 5000, past
# the IFO's end: the VTS_PGCIT starts in the IFO's sector 2, and holds 840
# bytes.
VTS_1_PGCIT_WITH_PGC_3_PAST_END = make_vts_pgcit(
    pgcs=VTS_1_PGCS,
    pgc_starts=[32, 318, 5000],
)


def test_dvd_title_leaves_out_chapters_in_a_pgc_that_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Title 1's second chapter is in program chain 3.
    vts_1_ifo = make_vts_ifo(
        titles=[[(1, 1), (3, 1), (1, 2)], [(2, 1)]],
        pgcit=VTS_1_PGCIT_WITH_PGC_3_PAST_END,
    )
    with caplog.at_level(logging.WARNING):
        title = read_title_1(vts_1_ifo)
    assert title.parts == EXPECTED_TITLES[0].parts[:2]
    assert title.chapter_starts == (0, 1)
    assert title.playback_time == PLAYBACK_TIME_S
    past_end_message = (
        "program chain 3's header in the VTS_PGCIT of VTS_01_0 is read past "
        "the table's end (it ends at byte 5235, and the table at byte 839)"
    )
    assert warnings_of(caplog) == [
        # The program chain is read from both copies of the IFO.
        past_end_message,
        past_end_message,
        (
            "chapter 2 of title 1 is left out (the range of 236 bytes at 9096 "
            f"isn't all in {VTS_1_IFO_PATH!a} (it's 4936 bytes))"
        ),
    ]


def test_dvd_title_reads_a_pgc_that_isnt_valid_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Title 1's second and third chapters are in program chain 3.
    vts_1_ifo = make_vts_ifo(
        titles=[[(1, 1), (3, 1), (3, 1)], [(2, 1)]],
        pgcit=VTS_1_PGCIT_WITH_PGC_3_PAST_END,
    )
    with caplog.at_level(logging.WARNING):
        title = read_title_1(vts_1_ifo)
    assert title.chapter_starts == (0,)
    # The program chain is read once, from both copies of the IFO, each logging
    # that it's past the table's end: reading it again would log both again.
    messages = warnings_of(caplog)
    past_end_messages = [
        message for message in messages if "past the table's end" in message
    ]
    assert len(past_end_messages) == len((VTS_1_IFO_PATH, VTS_1_BUP_PATH))
    assert [
        message for message in messages if message.startswith("chapter")
    ] == [
        (
            f"chapter {chapter_number} of title 1 is left out (the range of "
            f"236 bytes at 9096 isn't all in {VTS_1_IFO_PATH!a} (it's 4936 "
            "bytes))"
        )
        for chapter_number in (2, 3)
    ]


def test_dvd_title_whose_only_pgc_isnt_valid_isnt_read() -> None:
    vts_1_ifo = make_vts_ifo(pgcit=VTS_1_PGCIT_WITH_PGC_3_PAST_END)
    titles = read_titles(make_files(vts_1_ifo))
    assert titles[0] == EXPECTED_TITLES[0]
    assert isinstance(titles[1], DiscFormatError)
    assert str(titles[1]) == (
        "title 2 has no video (its chapters name no program chain with a cell "
        "that can be used)"
    )
    assert titles[2] == EXPECTED_TITLES[2]


@pytest.mark.parametrize(
    ("vts_1_ifo", "message"),
    [
        # The program chain's only cell ends before it starts.
        (
            make_vts_1_ifo(
                pgcs=[
                    make_vts_pgc(
                        entry_cells=[1],
                        cells=[make_vts_cell(first_sector=1, last_sector=0)],
                    ),
                ],
                titles=[[(1, 1)]],
            ),
            (
                "title 1 has no video (its chapters name no program chain with "
                "a cell that can be used)"
            ),
        ),
        # Title 1's list of chapters is empty.
        (
            make_vts_1_ifo(titles=[[]]),
            "title 1 has no video (its title set lists no chapters for it)",
        ),
    ],
    ids=["no cell", "no chapters"],
)
def test_dvd_title_without_video_isnt_read(
    vts_1_ifo: bytes,
    message: str,
) -> None:
    titles = read_titles(make_files(vts_1_ifo))
    assert isinstance(titles[0], DiscFormatError)
    assert str(titles[0]) == message
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_titles_of_a_title_set_without_an_ifo_arent_read() -> None:
    files = make_files()
    del files[VTS_1_IFO_PATH]
    del files[VTS_1_BUP_PATH]
    titles = read_titles(files)
    assert isinstance(titles[0], DiscFormatError)
    assert str(titles[0]) == (
        f"title set 1 has no tables (no file {VTS_1_IFO_PATH!a} or "
        f"{VTS_1_BUP_PATH!a})"
    )
    assert titles[1] is titles[0]
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_titles_of_a_title_set_whose_ifo_cant_be_read_arent_read() -> None:
    unread = UnreadError(lba=0)
    sector_errors = {
        (path, 0): unread for path in (VTS_1_IFO_PATH, VTS_1_BUP_PATH)
    }
    titles = read_titles(files=make_files(), sector_errors=sector_errors)
    assert isinstance(titles[0], UnreadError)
    assert titles[1] is titles[0]
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_title_leaves_out_a_cell_past_its_title_sets_title_vobs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Title set 1's title VOB holds 250 sectors, so program chain 2's only cell,
    # sectors 200 to 299, and program chain 3's, sectors 300 to 399, aren't all
    # in it.
    files = make_files()
    files[VTS_1_VOB_PATH] = bytes(250 * SECTOR_SIZE_BYTES)
    with caplog.at_level(logging.WARNING):
        titles = read_titles(files)
    title_1 = titles[0]
    assert isinstance(title_1, DvdTitle)
    assert title_1.parts == EXPECTED_TITLES[0].parts[:2]
    assert title_1.chapter_starts == (0, 1)
    assert title_1.has_cells_past_video
    assert isinstance(titles[1], DiscFormatError)
    assert str(titles[1]) == (
        "title 2 has no video (its chapters name no program chain with a cell "
        "that can be used)"
    )
    assert titles[2] == EXPECTED_TITLES[2]
    assert warnings_of(caplog)[:2] == [
        (
            "a cell is left out of title 1 (cell 1 of program chain 2 in the "
            "VTS_PGCIT of VTS_01_0, sectors 200 to 299, isn't all in title set "
            "1's title VOBs (they're 250 sectors))"
        ),
        (
            "chapter 3 of title 1 is left out (program chain 2 has no cell "
            "that can be used)"
        ),
    ]


def test_dvd_title_keeps_angle_2_if_angle_1s_cell_is_past_the_vobs() -> None:
    # Cells 2 and 3 are an angle block, and angle 1's cell, cell 2, is past the
    # title VOB's 400 sectors, so angle 2's is kept in its place.
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[
            make_vts_cell(first_sector=0, last_sector=9),
            make_vts_cell(first_sector=400, last_sector=409, flags=ANGLE_FIRST),
            make_vts_cell(first_sector=10, last_sector=19, flags=ANGLE_LAST),
        ],
    )
    title = read_title_1(make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1)]]))
    assert [part.cell_number for part in title.parts] == [1, 3]
    assert title.parts[1].is_angle_block
    assert title.has_cells_past_video


def test_dvd_title_says_another_angles_cell_is_past_the_vobs() -> None:
    # Cells 2 and 3 are an angle block, and angle 2's cell, cell 3, is past the
    # title VOB's 400 sectors. Angle 1's cell is kept all the same.
    pgc = make_vts_pgc(
        entry_cells=[1],
        cells=[
            make_vts_cell(first_sector=0, last_sector=9),
            make_vts_cell(first_sector=10, last_sector=19, flags=ANGLE_FIRST),
            make_vts_cell(first_sector=400, last_sector=409, flags=ANGLE_LAST),
        ],
    )
    title = read_title_1(make_vts_1_ifo(pgcs=[pgc], titles=[[(1, 1)]]))
    assert [part.cell_number for part in title.parts] == [1, 2]
    assert title.has_cells_past_video


def test_dvd_titles_of_a_title_set_without_title_vobs_arent_read() -> None:
    files = make_files()
    del files[VTS_1_VOB_PATH]
    titles = read_titles(files)
    assert isinstance(titles[0], DiscFormatError)
    assert str(titles[0]) == (
        "title set 1 has no title VOBs (no file or directory "
        f"{VTS_1_VOB_PATH!a})"
    )
    assert titles[1] is titles[0]
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_titles_of_a_title_set_with_unsupported_vobs_arent_read() -> None:
    unsupported = DiscUnsupportedError("FAKE")
    titles = read_titles(
        files=make_files(),
        file_sectors_errors={VTS_1_VOB_PATH: unsupported},
    )
    assert isinstance(titles[0], DiscUnsupportedError)
    assert str(titles[0]) == (
        "title set 1's first title VOB can't be used (FAKE)"
    )
    assert titles[1] is titles[0]
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_title_whose_entry_isnt_valid_isnt_read() -> None:
    # Title 2's entry gives title set 3, but the disc has 2.
    vmg_ifo = make_vmg_ifo(titles=[(1, 1), (3, 1), (2, 1)])
    titles = read_titles(make_files(vmg_ifo=vmg_ifo))
    assert titles[0] == EXPECTED_TITLES[0]
    assert isinstance(titles[1], DiscFormatError)
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_title_past_its_title_sets_titles_isnt_read() -> None:
    # Title 2 is title 3 of title set 1, which has 2.
    vmg_ifo = make_vmg_ifo(titles=[(1, 1), (1, 3), (2, 1)])
    titles = read_titles(make_files(vmg_ifo=vmg_ifo))
    assert titles[0] == EXPECTED_TITLES[0]
    assert isinstance(titles[1], DiscFormatError)
    assert titles[2] == EXPECTED_TITLES[2]


def test_dvd_title_plays_in_a_random_order_if_a_pgc_does() -> None:
    pgcs = [
        VTS_1_PGCS[0],
        make_vts_pgc(
            entry_cells=[1],
            cells=[make_vts_cell(first_sector=200, last_sector=299)],
            playback_mode=0x82,
        ),
        VTS_1_PGCS[2],
    ]
    titles = read_titles(make_files(make_vts_1_ifo(pgcs=pgcs)))
    assert [
        title.is_random for title in titles if isinstance(title, DvdTitle)
    ] == [True, False, False]


def test_dvd_title_gives_its_angle_count() -> None:
    vmg_ifo = make_vmg_ifo(title_counts=(3, 1))
    titles = read_titles(make_files(vmg_ifo=vmg_ifo))
    assert [
        title.angle_count for title in titles if isinstance(title, DvdTitle)
    ] == [3, 3, 3]


def test_dvd_titles_say_their_title_set_used_its_backup() -> None:
    # Title 2, read after title 1, needs a sector the IFO can't give.
    sector_errors = {(VTS_1_IFO_PATH, 3): UnreadError(lba=3)}
    titles = read_titles(
        files=make_files(make_vts_1_ifo_with_pgc_3_apart()),
        sector_errors=sector_errors,
    )
    assert [
        title.used_backup for title in titles if isinstance(title, DvdTitle)
    ] == [True, True, False]

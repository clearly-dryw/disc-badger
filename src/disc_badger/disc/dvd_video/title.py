# SPDX-License-Identifier: GPL-3.0-or-later
"""`read_dvd_titles`: each title's video and chapters, from its tables."""

# A title plays the program chains its chapters name, in the order its chapters
# first name them. Its parts are their cells, each once, in that order: a
# chapter that names a program chain again starts inside parts already listed.
# Of an angle block's cells, only angle 1's is kept: Disc Badger rips angle 1.
#
# A program chain, cell, or chapter that can't be used is left out, and logged,
# as libdvdread leaves out a program chain it can't read and keeps the rest of
# the table (`ifoRead_PGCIT_internal` in `src/ifo_read.c`). The title keeps the
# rest of its video, unless none is left.
#
# The title sets' IFO files are read in two sweeps across the disc, rather than
# one jump out and back for each: first each title set's two copies' first
# sectors, as opening an IFO file checks them, then each title set's tables.

import logging
from dataclasses import dataclass, replace
from fractions import Fraction

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.dvd_video.ifo import make_ifo_copy_paths
from disc_badger.disc.dvd_video.vmg import VmgTitle, read_vmg
from disc_badger.disc.dvd_video.vts import (
    VTS_IFO_FILE_NUMBER,
    Vts,
    VtsCell,
    VtsCellBlockMode,
    VtsChapter,
    VtsPgc,
    make_vts_file_name,
)
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.sector_source import UnreadError

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class DvdPart:
    """A part of a title: one cell's video, in its title set's title VOBs.

    Attributes:
        title_set_number: Which title set's video holds it, from 1.
        first_sector: Its first sector, counted from the start of the title
            set's title VOBs.
        last_sector: Its last sector, counted likewise.
        playback_time: How long it plays, in seconds.
        pgc_number: Which of the title set's program chains it's from, from 1.
        cell_number: Which of that program chain's cells it is, from 1.
        is_angle_block: Whether its cell is the cell kept of an angle block:
            angle 1's, unless that one can't be used.
        is_interleaved: Whether its video is interleaved with other angles'.
        is_seamless_angle: Whether a player can change angle in it without a
            pause.
    """

    title_set_number: int
    first_sector: int
    last_sector: int
    playback_time: Fraction
    pgc_number: int
    cell_number: int
    is_angle_block: bool
    is_interleaved: bool
    is_seamless_angle: bool


@dataclass(frozen=True)
class DvdTitle:
    """A title: its video, as parts, and where its chapters start.

    Attributes:
        number: The title's number on the disc, from 1.
        title_set_number: Which title set holds it, from 1.
        angle_count: How many angles the title has, as the title table gives it.
        parts: Its parts, in the order they play.
        chapter_starts: Where each chapter starts, chapter 1 first, as the index
            in `parts` of the part it starts at. A chapter that can't be used is
            left out, and logged.
        playback_time: How long it plays, in seconds: the sum of the times of
            the program chains it plays.
        is_random: Whether a player plays any of its program chains' programs in
            a random order.
        used_backup: Whether its title set's IFO's backup copy gave any sector
            used, because the primary copy couldn't give it, or a table in it
            wasn't valid.
    """

    number: int
    title_set_number: int
    angle_count: int
    parts: tuple[DvdPart, ...]
    chapter_starts: tuple[int, ...]
    playback_time: Fraction
    is_random: bool
    used_backup: bool


@dataclass(frozen=True)
class DvdTitles:
    """What the disc's tables say about its titles.

    Attributes:
        titles: Each title, title 1 first: a `DvdTitle`, or an `UnreadError` or
            a `DiscFormatError` saying why the title can't be read. One title
            that can't be read leaves the others readable, so a caller checks
            each with `isinstance`, and uses the others.
        vmg_used_backup: Whether `VIDEO_TS.BUP` gave any sector used, because
            `VIDEO_TS.IFO` couldn't give it, or its title table wasn't valid.
    """

    titles: tuple[DvdTitle | UnreadError | DiscFormatError, ...]
    vmg_used_backup: bool


def _divide_into_runs(
    cells: tuple[VtsCell | DiscFormatError, ...],
    title_name: str,
) -> list[list[tuple[int, VtsCell]]]:
    """Return a program chain's cells in runs: a title keeps each run's first.

    Each angle block is one run, from its first cell to its last, and every
    other cell is a run of its own. A cell that can't be used is logged and left
    out.

    Args:
        cells: The program chain's cells, cell 1 first.
        title_name: How a message names the title, such as "title 1".

    Returns:
        Each run, in order, each cell in it as its number, from 1, and the cell.
    """
    runs: list[list[tuple[int, VtsCell]]] = []
    is_in_block = False
    for cell_number, cell in enumerate(cells, start=1):
        # Leave out a cell that can't be used: there's no video to locate.
        if isinstance(cell, DiscFormatError):
            _LOGGER.warning("a cell is left out of %s (%s)", title_name, cell)
            continue

        # Give a cell outside an angle block a run of its own.
        if not cell.is_angle_block:
            runs.append([(cell_number, cell)])
            is_in_block = False
            continue

        # If a cell of an angle block is its block's first, or the cell before
        # it ended a block or wasn't in one, start a run: a block missing its
        # first cell then starts at its first cell there is.
        if not is_in_block or cell.block_mode == VtsCellBlockMode.FIRST:
            runs.append([])
        runs[-1].append((cell_number, cell))
        is_in_block = cell.block_mode != VtsCellBlockMode.LAST
    return runs


def _make_part(
    vts: Vts,
    pgc_number: int,
    cell_number: int,
    cell: VtsCell,
) -> DvdPart:
    """Return the part a title plays a cell as.

    Args:
        vts: The cell's title set's tables.
        pgc_number: The cell's program chain's number, from 1.
        cell_number: The cell's number in its program chain, from 1.
        cell: The cell.
    """
    return DvdPart(
        title_set_number=vts.number,
        first_sector=cell.first_sector,
        last_sector=cell.last_sector,
        playback_time=cell.playback_time,
        pgc_number=pgc_number,
        cell_number=cell_number,
        is_angle_block=cell.is_angle_block,
        is_interleaved=cell.is_interleaved,
        is_seamless_angle=cell.is_seamless_angle,
    )


def _add_pgc_parts(
    pgc: VtsPgc,
    pgc_number: int,
    vts: Vts,
    title_name: str,
    parts: list[DvdPart],
) -> dict[int, int]:
    """Add a program chain's kept cells to a title's parts.

    Of each run of cells, the first is kept: angle 1's cell of an angle block,
    or a cell outside one.

    Args:
        pgc: The program chain.
        pgc_number: Its number, from 1.
        vts: Its title set's tables.
        title_name: How a message names the title, such as "title 1".
        parts: The title's parts so far, which the kept cells' parts are added
            to.

    Returns:
        Each usable cell's part's index in `parts`, by the cell's number.
    """
    # Divide the cells into runs, and keep the first of each. Every cell of a
    # run is played as the cell kept, so a chapter starting at another angle's
    # cell starts at angle 1's.
    part_indexes: dict[int, int] = {}
    for run in _divide_into_runs(cells=pgc.cells, title_name=title_name):
        kept_number, kept_cell = run[0]
        for cell_number, _ in run:
            part_indexes[cell_number] = len(parts)
        parts.append(
            _make_part(
                vts=vts,
                pgc_number=pgc_number,
                cell_number=kept_number,
                cell=kept_cell,
            ),
        )
    return part_indexes


def _find_chapter_start(
    chapter: VtsChapter,
    chapter_name: str,
    pgc: VtsPgc,
    part_indexes: dict[int, int],
) -> int | None:
    """Return the part a chapter starts at: its program's first cell's.

    If that cell can't be used, the chapter starts at the nearest usable cell
    after it, or if there's none, the nearest before it. A chapter whose program
    isn't there or can't be used, or whose program chain has no usable cell, is
    left out, and logged.

    Args:
        chapter: The chapter.
        chapter_name: How a message names the chapter, such as "chapter 1 of
            title 1".
        pgc: The chapter's program chain.
        part_indexes: The index in the title's parts of the part each of the
            program chain's usable cells is played as, by the cell's number.

    Returns:
        The part's index in the title's parts, or None if it's left out.
    """
    # Find the cell the chapter's program starts at. If the program isn't there
    # or can't be used, leave the chapter out.
    program_number = chapter.program_number
    if not (1 <= program_number <= len(pgc.program_entry_cells)):
        _LOGGER.warning(
            "%s is left out (it starts at program %d of program chain %d, "
            "which has %d programs)",
            chapter_name,
            program_number,
            chapter.pgc_number,
            len(pgc.program_entry_cells),
        )
        return None
    entry_cell = pgc.program_entry_cells[program_number - 1]
    if isinstance(entry_cell, DiscFormatError):
        _LOGGER.warning("%s is left out (%s)", chapter_name, entry_cell)
        return None

    # Find the cell's part, or the nearest usable cell's, after it first.
    if entry_cell in part_indexes:
        return part_indexes[entry_cell]
    later = [number for number in part_indexes if number > entry_cell]
    if later:
        return part_indexes[min(later)]
    earlier = [number for number in part_indexes if number < entry_cell]
    if earlier:
        return part_indexes[max(earlier)]

    # The program chain has no usable cell: leave the chapter out.
    _LOGGER.warning(
        "%s is left out (program chain %d has no cell that can be used)",
        chapter_name,
        chapter.pgc_number,
    )
    return None


def _read_chapters(
    vts: Vts,
    vmg_title: VmgTitle,
    title_name: str,
) -> tuple[VtsChapter, ...]:
    """Read where each of a title's chapters starts, from its title set's list.

    The title set's list is the one used. If the title table gives another count
    of the title's chapters, that's logged.

    Args:
        vts: The title's title set's tables.
        vmg_title: The title's entry in the Video Manager's title table.
        title_name: How a message names the title, such as "title 1".

    Returns:
        Where each chapter starts, chapter 1 first.

    Raises:
        UnreadError: If a sector it needs wasn't read from either copy of the
            title set's IFO.
        DiscFormatError: If the structures it needs aren't valid, or the title
            set lists no chapters for the title.
    """
    # Read the chapters. If there are none, raise: the chapters name the program
    # chains the title plays, so it has no video.
    chapters = vts.read_chapters(vmg_title.title_set_title_number)
    if not chapters:
        message = (
            f"{title_name} has no video (its title set lists no chapters for "
            "it)"
        )
        raise DiscFormatError(message)

    # Log a count unlike the title table's.
    if len(chapters) != vmg_title.chapter_count:
        _LOGGER.info(
            "%s's title set lists %d chapters for it (the title table gives "
            "%d)",
            title_name,
            len(chapters),
            vmg_title.chapter_count,
        )
    return chapters


def _build_title(
    number: int,
    vmg_title: VmgTitle,
    vts: Vts,
) -> DvdTitle:
    """Build a title from its title set's tables.

    Its `used_backup` says whether the title set's IFO's backup copy gave any
    sector used so far.

    Args:
        number: The title's number on the disc, from 1.
        vmg_title: The title's entry in the Video Manager's title table.
        vts: The title's title set's tables.

    Returns:
        The title.

    Raises:
        UnreadError: If a sector it needs wasn't read from either copy of the
            title set's IFO.
        DiscFormatError: If the structures it needs aren't valid, its title set
            lists no chapters for it, or none of its chapters' program chains
            has a cell that can be used.
    """
    # Read the title's chapters, and how many program chains its title set has.
    title_name = f"title {number}"
    chapters = _read_chapters(
        vts=vts,
        vmg_title=vmg_title,
        title_name=title_name,
    )
    pgc_count = vts.read_pgc_count()

    # Find where each chapter starts, adding the kept cells of the program
    # chains the chapters name to the title's parts as they're met.
    parts: list[DvdPart] = []
    pgcs: dict[int, VtsPgc | DiscFormatError] = {}
    pgc_part_indexes: dict[int, dict[int, int]] = {}
    chapter_starts: list[int] = []
    for chapter_number, chapter in enumerate(chapters, start=1):
        # Leave out a chapter in a program chain the title set doesn't list.
        chapter_name = f"chapter {chapter_number} of {title_name}"
        pgc_number = chapter.pgc_number
        if not (1 <= pgc_number <= pgc_count):
            _LOGGER.warning(
                "%s is left out (it's in program chain %d, and its title set "
                "lists %d program chains)",
                chapter_name,
                pgc_number,
                pgc_count,
            )
            continue

        # Read the program chain the first time a chapter names it. If it isn't
        # valid, keep why, and leave out each chapter in it.
        if pgc_number not in pgcs:
            try:
                pgcs[pgc_number] = vts.read_pgc(pgc_number)
            except DiscFormatError as error:
                pgcs[pgc_number] = error
        pgc = pgcs[pgc_number]
        if isinstance(pgc, DiscFormatError):
            _LOGGER.warning("%s is left out (%s)", chapter_name, pgc)
            continue

        # Add the program chain's kept cells to the title's parts the first time
        # a chapter names it.
        if pgc_number not in pgc_part_indexes:
            pgc_part_indexes[pgc_number] = _add_pgc_parts(
                pgc=pgc,
                pgc_number=pgc_number,
                vts=vts,
                title_name=title_name,
                parts=parts,
            )

        # Find the part the chapter starts at, unless it's left out.
        part_index = _find_chapter_start(
            chapter=chapter,
            chapter_name=chapter_name,
            pgc=pgc,
            part_indexes=pgc_part_indexes[pgc_number],
        )
        if part_index is None:
            continue
        chapter_starts.append(part_index)

    # If the title has no video, raise: there's nothing to rip.
    if not parts:
        message = (
            f"{title_name} has no video (its chapters name no program chain "
            "with a cell that can be used)"
        )
        raise DiscFormatError(message)

    # Build the title, from the program chains it plays.
    played_pgcs = [pgc for pgc in pgcs.values() if isinstance(pgc, VtsPgc)]
    return DvdTitle(
        number=number,
        title_set_number=vts.number,
        angle_count=vmg_title.angle_count,
        parts=tuple(parts),
        chapter_starts=tuple(chapter_starts),
        playback_time=sum(
            (pgc.playback_time for pgc in played_pgcs),
            start=Fraction(0),
        ),
        is_random=any(pgc.is_random for pgc in played_pgcs),
        used_backup=vts.used_backup,
    )


def _build_titles(
    vts: Vts,
    vmg_titles: list[tuple[int, VmgTitle]],
) -> dict[int, DvdTitle | UnreadError | DiscFormatError]:
    """Build a title set's titles from its tables.

    Args:
        vts: The title set's tables.
        vmg_titles: The title set's titles, each as its number on the disc and
            its entry in the Video Manager's title table.

    Returns:
        Each title, or why it can't be built, by its number on the disc.
    """
    # Build each title. If it can't be built, keep why.
    titles: dict[int, DvdTitle | UnreadError | DiscFormatError] = {}
    for number, vmg_title in vmg_titles:
        try:
            titles[number] = _build_title(
                number=number,
                vmg_title=vmg_title,
                vts=vts,
            )
        except (UnreadError, DiscFormatError) as error:
            titles[number] = error

    # Say for each title whether the title set's IFO's backup copy gave any
    # sector used, now that every one of them has been built: a later title may
    # need a sector an earlier one didn't.
    return {
        number: (
            replace(title, used_backup=vts.used_backup)
            if isinstance(title, DvdTitle)
            else title
        )
        for number, title in titles.items()
    }


def _read_title_set(
    file_source: FileSource,
    number: int,
) -> Vts:
    """Return a title set's tables, from its IFO file or the IFO's backup.

    Args:
        file_source: The disc's files.
        number: The title set's number, from 1 to 99.

    Returns:
        The title set's tables.

    Raises:
        UnreadError: If no copy of the IFO could be chosen, and something needed
            to check one wasn't read.
        DiscFormatError: If neither copy of the IFO is there, or no copy could
            be chosen, and everything needed to check them was read.
    """
    # Find the IFO file. The Video Manager lists the title set, so a missing IFO
    # file is a fault of the disc's tables, as one that can't be used is.
    try:
        return Vts(file_source=file_source, number=number)
    except FileNotFoundError as error:
        message = f"title set {number} has no tables ({error})"
        raise DiscFormatError(message) from error


def read_dvd_titles(file_source: FileSource) -> DvdTitles:
    """Read each title's video and chapters, from the disc's tables.

    Only the tables are read, never the video.

    Args:
        file_source: The disc's files.

    Returns:
        What the disc's tables say about its titles.

    Raises:
        FileNotFoundError: If neither `VIDEO_TS.IFO` nor `VIDEO_TS.BUP` is
            there.
        UnreadError: If a sector the Video Manager's title table needs wasn't
            read from either copy.
        DiscFormatError: If the Video Manager's title table isn't valid.
    """
    # Read the Video Manager's title table, and group its titles by title set.
    # If a title's entry in the table can't be used, keep why.
    vmg = read_vmg(file_source)
    titles: dict[int, DvdTitle | UnreadError | DiscFormatError] = {}
    vmg_titles_by_set: dict[int, list[tuple[int, VmgTitle]]] = {}
    for number, vmg_title in enumerate(vmg.titles, start=1):
        if isinstance(vmg_title, DiscFormatError):
            titles[number] = vmg_title
            continue
        vmg_titles_by_set.setdefault(vmg_title.title_set_number, []).append(
            (number, vmg_title),
        )
    title_set_numbers = sorted(vmg_titles_by_set)

    # Prefetch both copies of every title set's IFO file before reading any.
    # What finds them, such as UDF's File Entries, typically sits together near
    # the start of the disc, and the copies across it, so finding each just
    # before reading it would move the drive's head out and back once for each
    # title set, typically a few tenths of a second each way.
    file_source.prefetch_files(
        [
            path
            for number in title_set_numbers
            for path in make_ifo_copy_paths(
                make_vts_file_name(
                    number=number,
                    file_number=VTS_IFO_FILE_NUMBER,
                ),
            )
        ],
    )

    # Find each title set's IFO file in number order, the order a DVD typically
    # records them in, so the drive reads both copies' first sectors in one
    # sweep across the disc. If a title set's can't be found, keep why for each
    # of its titles.
    title_sets: dict[int, Vts] = {}
    for title_set_number in title_set_numbers:
        try:
            title_sets[title_set_number] = _read_title_set(
                file_source=file_source,
                number=title_set_number,
            )
        except (UnreadError, DiscFormatError) as error:
            titles.update(
                (number, error)
                for number, _ in vmg_titles_by_set[title_set_number]
            )

    # Build each title set's titles from its tables, in number order, so the
    # drive reads the tables in a second sweep.
    for title_set_number, vts in title_sets.items():
        titles.update(
            _build_titles(
                vts=vts,
                vmg_titles=vmg_titles_by_set[title_set_number],
            ),
        )

    # Put the titles back in number order.
    return DvdTitles(
        titles=tuple(title for _, title in sorted(titles.items())),
        vmg_used_backup=vmg.used_backup,
    )

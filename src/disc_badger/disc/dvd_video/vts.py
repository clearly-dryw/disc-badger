# SPDX-License-Identifier: GPL-3.0-or-later
"""`Vts`: a title set's tables, from its IFO file, read as they're needed."""

# A title set's IFO starts with its VTSI_MAT (Video Title Set Information
# Management Table), from libdvdread's `src/dvdread/ifo_types.h`, `vtsi_mat_t`.
# Only the fields this module uses are listed::
#
#     bytes 200-203  vts_ptt_srpt: the sector where the VTS_PTT_SRPT starts,
#                    counted from the start of the IFO
#     bytes 204-207  vts_pgcit: the sector where the VTS_PGCIT starts, counted
#                    likewise
#
# The VTS_PTT_SRPT (Part of Title Search Pointer Table) lists each of the title
# set's titles' chapters, from libdvdread's `vts_ptt_srpt_t`::
#
#     bytes 0-1  nr_of_srpts: how many titles it lists
#     bytes 2-3  zero_1
#     bytes 4-7  last_byte: the offset of its last byte
#     bytes 8-   ttu_offset: where each title's chapters start, as an offset
#                from the start of the table, title 1 first, back to back, 4
#                bytes each
#
# A title's chapters run from its offset to the next title's, or to last_byte
# for the last title, back to back, each from libdvdread's `ptt_info_t`::
#
#     bytes 0-1  pgcn: which program chain the chapter is in, from 1
#     bytes 2-3  pgn: which of that program chain's programs the chapter starts
#                at, from 1
#
# libdvdread notes that some discs leave last_byte 0. A title's chapters then
# end only where the next title's start, so the last title's chapters have no
# known end.
#
# The VTS_PGCIT (Program Chain Information Table) lists the title set's program
# chains, from libdvdread's `pgcit_t`::
#
#     bytes 0-1  nr_of_pgci_srp: how many program chains it lists
#     bytes 2-3  zero_1
#     bytes 4-7  last_byte: the offset of its last byte
#     bytes 8-   pgci_srp: a pointer to each program chain, program chain 1
#                first, back to back, 8 bytes each
#
# A pointer, from libdvdread's `pgci_srp_t`, of which only the field used is
# listed::
#
#     bytes 4-7  pgc_start_byte: where the program chain starts, as an offset
#                from the start of the table
#
# A program chain starts with its header, from libdvdread's `pgc_t`, 236 bytes,
# of which only the fields used are listed::
#
#     byte 2         nr_of_programs: how many programs it has
#     byte 3         nr_of_cells: how many cells it has
#     bytes 4-7      playback_time: how long it plays, as `playback_time.py`
#                    gives its layout
#     byte 162       pg_playback_mode: 0 if its programs play one after
#                    another, or another value if they play in a random order
#     bytes 230-231  program_map_offset: where its program map starts, as an
#                    offset from the start of the program chain
#     bytes 232-233  cell_playback_offset: where its cell table starts, counted
#                    likewise
#
# Its program map gives each program's first cell, program 1 first, back to
# back, as the cell's number from 1, in 1 byte. Its cell table gives each cell,
# cell 1 first, back to back, 24 bytes each, from libdvdread's
# `cell_playback_t`, of which only the fields used are listed::
#
#     byte 0       bits 7-6: block_mode: where the cell is in a block of
#                  cells: 0 not in one, 1 its first cell, 2 inside it, 3 its
#                  last cell
#                  bits 5-4: block_type: 1 if the block is an angle block
#                  bit 2: interleaved
#                  bit 0: seamless_angle
#     bytes 4-7    playback_time: how long it plays
#     bytes 8-11   first_sector: its first sector, counted from the start of
#                  the title set's title VOBs
#     bytes 20-23  last_sector: its last sector, counted likewise

import logging
from dataclasses import dataclass
from enum import IntEnum
from fractions import Fraction

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.dvd_video.ifo import IfoFile
from disc_badger.disc.dvd_video.playback_time import parse_playback_time
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES

_LOGGER = logging.getLogger(__name__)

# The fields of the VTSI_MAT used.
_PTT_SRPT_SECTOR_BYTES = slice(200, 204)
_PGCIT_SECTOR_BYTES = slice(204, 208)

# How much of the VTSI_MAT is read: up to the end of its last field used,
# vts_pgcit.
_VTSI_MAT_READ_SIZE_BYTES = _PGCIT_SECTOR_BYTES.stop  # 208

# The header of a table listing entries, such as the VTS_PTT_SRPT, and its
# fields.
_TABLE_HEADER_SIZE_BYTES = 8
_ENTRY_COUNT_BYTES = slice(0, 2)
_LAST_BYTE_BYTES = slice(4, 8)

# A title's offset, in the VTS_PTT_SRPT's list after its header.
_TITLE_OFFSET_SIZE_BYTES = 4

# A chapter's entry, and its fields.
_CHAPTER_SIZE_BYTES = 4
_PGC_NUMBER_BYTES = slice(0, 2)
_PROGRAM_NUMBER_BYTES = slice(2, 4)

# A program chain's pointer, in the VTS_PGCIT's list after its header, and its
# field.
_PGC_POINTER_SIZE_BYTES = 8
_PGC_START_BYTES = slice(4, 8)

# A program chain's header, and its fields.
_PGC_HEADER_SIZE_BYTES = 236
_PROGRAM_COUNT_BYTE = 2
_CELL_COUNT_BYTE = 3
_PGC_PLAYBACK_TIME_BYTES = slice(4, 8)
_PLAYBACK_MODE_BYTE = 162
_PROGRAM_MAP_OFFSET_BYTES = slice(230, 232)
_CELL_TABLE_OFFSET_BYTES = slice(232, 234)

# A program's entry in the program map.
_PROGRAM_ENTRY_SIZE_BYTES = 1

# A cell's entry, and its fields.
_CELL_SIZE_BYTES = 24
_CELL_FLAGS_BYTE = 0
_BLOCK_MODE_SHIFT = 6
_BLOCK_TYPE_SHIFT = 4
_BLOCK_TYPE_MASK = 0b11
_BLOCK_TYPE_ANGLE = 1
_INTERLEAVED_FLAG = 0b100
_SEAMLESS_ANGLE_FLAG = 0b1
_CELL_PLAYBACK_TIME_BYTES = slice(4, 8)
_FIRST_SECTOR_BYTES = slice(8, 12)
_LAST_SECTOR_BYTES = slice(20, 24)

# A disc's title sets are numbered from 1 to 99, as their files' names hold two
# digits, from `VTS_01_0.IFO` to `VTS_99_0.IFO`. A title set holds at most 99
# titles, as libdvdread checks. A real disc typically has a few title sets, and
# a real title set one title or a few.
VTS_MAX_NUMBER = 99
"""The highest number a title set may have."""
VTS_MAX_TITLES = 99
"""The most titles a title set may hold."""

# A title has at most 999 chapters, as libdvdread checks, but libdvdread only
# logs a title with more, and reads them all: so does Disc Badger. The IFO's
# size limit already bounds how many are read. A real title typically has a few
# dozen.
TITLE_MAX_CHAPTERS = 999
"""The most chapters a title may have."""

# A title set's program chains need no limit of their own. The VTS_PGCIT gives
# their count in 2 bytes, so at most 65,535, and a program chain is read only
# when asked for, reading only its own pointer, so no count reads too much. A
# real title set typically has from one program chain to a few dozen; libdvdread
# notes one with 1,338.


@dataclass(frozen=True)
class _VtsiMat:
    """The VTSI_MAT's fields used.

    Attributes:
        ptt_srpt_sector: The sector where the VTS_PTT_SRPT starts, counted from
            the start of the IFO.
        pgcit_sector: The sector where the VTS_PGCIT starts, counted likewise.
    """

    ptt_srpt_sector: int
    pgcit_sector: int


@dataclass(frozen=True)
class _TableHeader:
    """What the header of a table listing entries says.

    Attributes:
        ifo_offset: Where the table starts, in bytes from the start of the IFO.
        entry_count: How many entries it lists.
        list_end: The offset of the first byte after its list of entries, from
            the start of the table.
        size_bytes: How many bytes it holds, or None if its last_byte is 0, so
            it doesn't say.
    """

    ifo_offset: int
    entry_count: int
    list_end: int
    size_bytes: int | None


@dataclass(frozen=True)
class VtsChapter:
    """Where a chapter of a title starts.

    The numbers are as the disc gives them, unchecked: either may be 0, or past
    the program chains or programs there are.

    Attributes:
        pgc_number: Which program chain the chapter is in, from 1.
        program_number: Which of that program chain's programs it starts at,
            from 1.
    """

    pgc_number: int
    program_number: int


class VtsCellBlockMode(IntEnum):
    """Where a cell is in a block of cells, such as an angle block."""

    NOT_IN_BLOCK = 0
    FIRST = 1
    INSIDE = 2
    LAST = 3


@dataclass(frozen=True)
class VtsCell:
    """A program chain's cell: where its video is, and how it plays.

    Attributes:
        block_mode: Where the cell is in a block of cells.
        is_angle_block: Whether its block is an angle block. False for a cell
            not in a block.
        is_interleaved: Whether its video is interleaved: divided into units
            that alternate with other cells' units on the disc, as an angle
            block's cells' may be.
        is_seamless_angle: Whether a player can change angle in it without a
            pause.
        playback_time: How long it plays, in seconds.
        first_sector: Its first sector, counted from the start of the title
            set's title VOBs.
        last_sector: Its last sector, counted likewise, at or after its first.
    """

    block_mode: VtsCellBlockMode
    is_angle_block: bool
    is_interleaved: bool
    is_seamless_angle: bool
    playback_time: Fraction
    first_sector: int
    last_sector: int


@dataclass(frozen=True)
class VtsPgc:
    """A program chain: its cells, and the programs they're divided into.

    Attributes:
        playback_time: How long it plays, in seconds.
        is_random: Whether a player plays its programs in a random order, rather
            than one after another.
        program_entry_cells: Each program's first cell, program 1 first, as the
            cell's number from 1, or a `DiscFormatError` saying why the
            program's entry can't be used. One that can't be used leaves only
            its own program unusable, so a caller checks each with `isinstance`,
            and uses the others.
        cells: Each cell, cell 1 first, or a `DiscFormatError` saying why the
            cell can't be used. One that can't be used leaves only its own cell
            unusable, so a caller checks each with `isinstance`, and uses the
            others.
    """

    playback_time: Fraction
    is_random: bool
    program_entry_cells: tuple[int | DiscFormatError, ...]
    cells: tuple[VtsCell | DiscFormatError, ...]


def _parse_table_header(
    header: bytes,
    ifo_offset: int,
    entry_size_bytes: int,
) -> _TableHeader:
    """Return what the header of a table listing entries says.

    Args:
        header: The header's bytes.
        ifo_offset: Where the table starts, in bytes from the start of the IFO.
        entry_size_bytes: The size of each entry in the table's list.
    """
    entry_count = int.from_bytes(header[_ENTRY_COUNT_BYTES], byteorder="big")
    last_byte = int.from_bytes(header[_LAST_BYTE_BYTES], byteorder="big")
    return _TableHeader(
        ifo_offset=ifo_offset,
        entry_count=entry_count,
        list_end=_TABLE_HEADER_SIZE_BYTES + entry_count * entry_size_bytes,
        size_bytes=last_byte + 1 if last_byte else None,
    )


def _parse_chapter(entry: bytes) -> VtsChapter:
    """Return where a chapter starts, from its entry in the VTS_PTT_SRPT.

    Args:
        entry: The chapter's entry.
    """
    return VtsChapter(
        pgc_number=int.from_bytes(entry[_PGC_NUMBER_BYTES], byteorder="big"),
        program_number=int.from_bytes(
            entry[_PROGRAM_NUMBER_BYTES],
            byteorder="big",
        ),
    )


def _parse_cell(
    entry: bytes,
    description: str,
) -> VtsCell | DiscFormatError:
    """Return a cell, from its entry in a cell table, or why it can't be used.

    Why is returned rather than raised, as it leaves only this cell unusable,
    and the next entry is parsed.

    Args:
        entry: The cell's entry.
        description: How a message names the cell, such as "cell 2 of program
            chain 1 in the VTS_PGCIT of VTS_01_0".
    """
    first_sector = int.from_bytes(entry[_FIRST_SECTOR_BYTES], byteorder="big")
    last_sector = int.from_bytes(entry[_LAST_SECTOR_BYTES], byteorder="big")
    if last_sector < first_sector:
        return DiscFormatError(
            f"{description} ends at sector {last_sector} (it starts at sector "
            f"{first_sector})",
        )

    # Take a cell as in an angle block only if it's in a block, as libdvdnav
    # does: it reads a cell's block type only for a cell in a block.
    flags = entry[_CELL_FLAGS_BYTE]
    block_mode = VtsCellBlockMode(flags >> _BLOCK_MODE_SHIFT)
    block_type = (flags >> _BLOCK_TYPE_SHIFT) & _BLOCK_TYPE_MASK
    return VtsCell(
        block_mode=block_mode,
        is_angle_block=(
            block_mode != VtsCellBlockMode.NOT_IN_BLOCK
            and block_type == _BLOCK_TYPE_ANGLE
        ),
        is_interleaved=bool(flags & _INTERLEAVED_FLAG),
        is_seamless_angle=bool(flags & _SEAMLESS_ANGLE_FLAG),
        playback_time=parse_playback_time(
            time_bytes=entry[_CELL_PLAYBACK_TIME_BYTES],
            description=f"the playback time of {description}",
        ),
        first_sector=first_sector,
        last_sector=last_sector,
    )


def _parse_program_entry(
    entry_cell: int,
    cell_count: int,
    description: str,
) -> int | DiscFormatError:
    """Return a program's first cell, or why its entry can't be used.

    Why is returned rather than raised, as it leaves only this program unusable,
    and the next entry is parsed.

    Args:
        entry_cell: The program's entry: its first cell's number.
        cell_count: How many of the program chain's cells are used.
        description: How a message names the program, such as "program 2 of
            program chain 1 in the VTS_PGCIT of VTS_01_0".
    """
    if cell_count == 0:
        return DiscFormatError(
            f"{description} starts at cell {entry_cell} (none of its program "
            "chain's cells are used)",
        )
    if not (1 <= entry_cell <= cell_count):
        return DiscFormatError(
            f"{description} starts at cell {entry_cell} (its program chain's "
            f"cells used are 1 to {cell_count})",
        )
    return entry_cell


def _log_if_past_end(
    header: _TableHeader,
    end: int,
    description: str,
) -> None:
    """Log a structure ending past its table's end, if the table gives one.

    Args:
        header: What the table's header says.
        end: The offset of the first byte after the structure, from the start of
            the table.
        description: How a message names the structure, such as "program chain
            1's header in the VTS_PGCIT of VTS_01_0".
    """
    if header.size_bytes is not None and end > header.size_bytes:
        _LOGGER.warning(
            "%s is read past the table's end (it ends at byte %d, and the "
            "table at byte %d)",
            description,
            end - 1,
            header.size_bytes - 1,
        )


def _make_vts_ifo_name(number: int) -> str:
    """Return the name of a title set's IFO file, such as `VTS_01_0`.

    The name is without its directory or extension, as `IfoFile` takes it.

    Args:
        number: The title set's number, from 1 to 99.
    """
    return f"VTS_{number:02d}_0"


class Vts:
    """A title set's tables, from its IFO file, read as they're needed.

    Attributes:
        number: The title set's number, from 1 to 99.
    """

    number: int

    def __init__(
        self,
        file_source: FileSource,
        number: int,
    ) -> None:
        """Find a copy of the IFO file of title set `number`.

        Args:
            file_source: The disc's files.
            number: The title set's number, from 1 to 99.

        Raises:
            FileNotFoundError: If neither copy of its IFO is there.
            UnreadError: If no copy could be chosen, and something needed to
                check one wasn't read.
            DiscFormatError: If no copy could be chosen, and everything needed
                to check them was read.
            ValueError: If `number` isn't 1 to 99, a caller's bug.
        """
        self.number = number
        self._ifo = IfoFile(
            file_source=file_source,
            name=_make_vts_ifo_name(number),
        )
        self._ptt_srpt_name = f"the VTS_PTT_SRPT of {self._ifo.name}"
        self._pgcit_name = f"the VTS_PGCIT of {self._ifo.name}"

    def _read_vtsi_mat(self) -> _VtsiMat:
        """Read the VTSI_MAT's fields used.

        Returns:
            The VTSI_MAT's fields used.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold them.
        """
        vtsi_mat = self._ifo.read_range(
            offset=0,
            size_bytes=_VTSI_MAT_READ_SIZE_BYTES,
        )
        return _VtsiMat(
            ptt_srpt_sector=int.from_bytes(
                vtsi_mat[_PTT_SRPT_SECTOR_BYTES],
                byteorder="big",
            ),
            pgcit_sector=int.from_bytes(
                vtsi_mat[_PGCIT_SECTOR_BYTES],
                byteorder="big",
            ),
        )

    def _find_table_offset(
        self,
        sector: int,
        table_name: str,
    ) -> int:
        """Return where a table starts in the IFO, from its sector.

        Args:
            sector: The sector the VTSI_MAT gives the table.
            table_name: The table's name, such as "VTS_PTT_SRPT".

        Returns:
            Where the table starts, in bytes from the start of the IFO.

        Raises:
            DiscFormatError: If the sector is 0, which holds the VTSI_MAT.
        """
        if sector == 0:
            message = (
                f"the VTSI_MAT of {self._ifo.name} gives the {table_name}'s "
                "sector as 0 (1 or more required)"
            )
            raise DiscFormatError(message)
        return sector * SECTOR_SIZE_BYTES

    def _read_ptt_srpt_header(self, ptt_srpt_offset: int) -> _TableHeader:
        """Read the VTS_PTT_SRPT's header.

        Args:
            ptt_srpt_offset: Where the VTS_PTT_SRPT starts, in bytes from the
                start of the IFO.

        Returns:
            What the header says.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold the header, or the
                header isn't valid.
        """
        name = self._ptt_srpt_name
        header = _parse_table_header(
            header=self._ifo.read_range(
                offset=ptt_srpt_offset,
                size_bytes=_TABLE_HEADER_SIZE_BYTES,
            ),
            ifo_offset=ptt_srpt_offset,
            entry_size_bytes=_TITLE_OFFSET_SIZE_BYTES,
        )

        # Check how many titles it lists.
        title_count = header.entry_count
        if not (1 <= title_count <= VTS_MAX_TITLES):
            message = (
                f"{name} lists {title_count} titles (1 to {VTS_MAX_TITLES} "
                "required)"
            )
            raise DiscFormatError(message)

        # If last_byte is given, check it doesn't end the table inside its list
        # of titles: libdvdread refuses such a table too.
        if (
            header.size_bytes is not None
            and header.size_bytes < header.list_end
        ):
            message = (
                f"{name} ends at byte {header.size_bytes - 1} (its list of "
                f"{title_count} titles ends at byte {header.list_end - 1})"
            )
            raise DiscFormatError(message)

        return header

    def _read_pgcit_header(self, pgcit_offset: int) -> _TableHeader:
        """Read the VTS_PGCIT's header.

        Any count of program chains is read, 0 too, as libdvdread reads it, and
        last_byte isn't checked against the list of program chains, as
        libdvdread doesn't check it.

        Args:
            pgcit_offset: Where the VTS_PGCIT starts, in bytes from the start of
                the IFO.

        Returns:
            What the header says.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold the header.
        """
        return _parse_table_header(
            header=self._ifo.read_range(
                offset=pgcit_offset,
                size_bytes=_TABLE_HEADER_SIZE_BYTES,
            ),
            ifo_offset=pgcit_offset,
            entry_size_bytes=_PGC_POINTER_SIZE_BYTES,
        )

    def _read_pgc_list(
        self,
        header: _TableHeader,
        pgc_start: int,
        list_offset: int,
        size_bytes: int,
        description: str,
    ) -> bytes:
        """Read a list after a program chain's header, such as its cell table.

        A list whose offset is 0, or that starts inside the program chain's
        header, is logged and taken as none. One past the table's end is logged
        and read all the same.

        Args:
            header: What the VTS_PGCIT's header says.
            pgc_start: Where the program chain starts, from the start of the
                table.
            list_offset: Where the list starts, from the start of the program
                chain, as its header gives it.
            size_bytes: The list's size, 0 if the program chain has none.
            description: How a message names the list, such as "program chain
                1's cell table in the VTS_PGCIT of VTS_01_0".

        Returns:
            The list's bytes, none if it's taken as none.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold the list.
        """
        # If the program chain has no entries for the list, there's nothing to
        # read. A real program chain then typically gives the offset as 0.
        if size_bytes == 0:
            return b""

        # If the offset is 0, take the list as none, as libdvdread does.
        if list_offset == 0:
            _LOGGER.warning(
                "%s is taken as none (its offset is 0)",
                description,
            )
            return b""

        # If the list starts inside the program chain's header, take it as none:
        # those bytes are the header's fields, not the list's entries.
        if list_offset < _PGC_HEADER_SIZE_BYTES:
            _LOGGER.warning(
                "%s is taken as none (it starts at byte %d of its program "
                "chain, before the program chain's header ends at byte %d)",
                description,
                list_offset,
                _PGC_HEADER_SIZE_BYTES - 1,
            )
            return b""

        # Read the list, past the table's end too, as libdvdread does.
        list_start = pgc_start + list_offset
        _log_if_past_end(
            header=header,
            end=list_start + size_bytes,
            description=description,
        )
        return self._ifo.read_range(
            offset=header.ifo_offset + list_start,
            size_bytes=size_bytes,
        )

    def _read_chapters(self, title_number: int) -> tuple[VtsChapter, ...]:
        """Read where a title's chapters start, as `read_chapters` does.

        Args:
            title_number: The title's number in the title set, from 1: its
                VTS_TTN.

        Returns:
            Where each chapter starts, chapter 1 first.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold what it needs, the
                structures it needs aren't valid, or the title set has no title
                `title_number`.
        """
        name = self._ptt_srpt_name

        # Find where the table starts, and read its header. If it doesn't list
        # the title, raise.
        vtsi_mat = self._read_vtsi_mat()
        ptt_srpt_offset = self._find_table_offset(
            sector=vtsi_mat.ptt_srpt_sector,
            table_name="VTS_PTT_SRPT",
        )
        header = self._read_ptt_srpt_header(ptt_srpt_offset)
        if title_number > header.entry_count:
            message = (
                f"{name} has no title {title_number} (it lists "
                f"{header.entry_count})"
            )
            raise DiscFormatError(message)

        # Find where the title's chapters start, and where they end: where the
        # next title's start, or for the last title, where the table ends. If
        # the table doesn't say, raise.
        offset_list = self._ifo.read_range(
            offset=header.ifo_offset + _TABLE_HEADER_SIZE_BYTES,
            size_bytes=header.list_end - _TABLE_HEADER_SIZE_BYTES,
        )
        title_offsets = [
            int.from_bytes(
                offset_list[index : index + _TITLE_OFFSET_SIZE_BYTES],
                byteorder="big",
            )
            for index in range(0, len(offset_list), _TITLE_OFFSET_SIZE_BYTES)
        ]
        title_start = title_offsets[title_number - 1]
        is_last = title_number == header.entry_count
        title_end = (
            header.size_bytes if is_last else title_offsets[title_number]
        )
        description = f"title {title_number}'s chapters in {name}"
        if title_end is None:
            message = (
                f"{description} have no end (the table's last_byte is 0, and "
                f"title {title_number} is its last)"
            )
            raise DiscFormatError(message)

        # If the chapters start before the list of titles ends, take them as
        # none: those bytes are the table's header and the titles' offsets, not
        # chapters.
        if title_start < header.list_end:
            _LOGGER.warning(
                "%s are taken as none (they start at byte %d, before the "
                "table's list of %d titles ends at byte %d)",
                description,
                title_start,
                header.entry_count,
                header.list_end - 1,
            )
            return ()

        # If the chapters run past the table's end, take only those inside it,
        # as libdvdread does.
        if header.size_bytes is not None and title_end > header.size_bytes:
            _LOGGER.warning(
                "%s are taken to end at byte %d, the table's end (they end at "
                "byte %d)",
                description,
                header.size_bytes - 1,
                title_end - 1,
            )
            title_end = header.size_bytes

        # If the chapters end before they start, take them as none, as
        # libdvdread does: it notes real discs with titles of no chapters.
        if title_end < title_start:
            _LOGGER.warning(
                "%s are taken as none (they end at byte %d, before they start "
                "at byte %d)",
                description,
                title_end - 1,
                title_start,
            )
            return ()

        # Log more chapters than are allowed, or bytes after the last whole
        # chapter, but read the chapters all the same, as libdvdread does: a
        # disc may leave a few bytes, as libdvdread notes.
        chapter_count, extra_size_bytes = divmod(
            title_end - title_start,
            _CHAPTER_SIZE_BYTES,
        )
        if chapter_count > TITLE_MAX_CHAPTERS:
            _LOGGER.warning(
                "all %d of %s are read (at most %d allowed)",
                chapter_count,
                description,
                TITLE_MAX_CHAPTERS,
            )
        if extra_size_bytes:
            _LOGGER.warning(
                "the last %d bytes of %s are left out (a chapter is %d bytes)",
                extra_size_bytes,
                description,
                _CHAPTER_SIZE_BYTES,
            )

        # Read the chapters.
        entries = self._ifo.read_range(
            offset=header.ifo_offset + title_start,
            size_bytes=chapter_count * _CHAPTER_SIZE_BYTES,
        )
        return tuple(
            _parse_chapter(entries[index : index + _CHAPTER_SIZE_BYTES])
            for index in range(0, len(entries), _CHAPTER_SIZE_BYTES)
        )

    def _read_pgc_count(self) -> int:
        """Read how many program chains the title set lists.

        Returns:
            How many program chains it lists, which may be 0.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold what it needs, or
                the VTSI_MAT gives the VTS_PGCIT no sector.
        """
        vtsi_mat = self._read_vtsi_mat()
        pgcit_offset = self._find_table_offset(
            sector=vtsi_mat.pgcit_sector,
            table_name="VTS_PGCIT",
        )
        return self._read_pgcit_header(pgcit_offset).entry_count

    def _read_pgc(self, pgc_number: int) -> VtsPgc:
        """Read a program chain, as `read_pgc` does.

        Args:
            pgc_number: The program chain's number in the title set, from 1.

        Returns:
            The program chain.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold what it needs, the
                structures it needs aren't valid, or the title set has no
                program chain `pgc_number`.
        """
        name = self._pgcit_name

        # Find where the table starts, and read its header. If it doesn't list
        # the program chain, raise.
        vtsi_mat = self._read_vtsi_mat()
        pgcit_offset = self._find_table_offset(
            sector=vtsi_mat.pgcit_sector,
            table_name="VTS_PGCIT",
        )
        header = self._read_pgcit_header(pgcit_offset)
        if pgc_number > header.entry_count:
            message = (
                f"{name} has no program chain {pgc_number} (it lists "
                f"{header.entry_count})"
            )
            raise DiscFormatError(message)

        # Find where the program chain starts, from its pointer. If it starts
        # before the list of program chains ends, raise: those bytes are the
        # table's header and pointers, not a program chain.
        pointer = self._ifo.read_range(
            offset=(
                header.ifo_offset
                + _TABLE_HEADER_SIZE_BYTES
                + (pgc_number - 1) * _PGC_POINTER_SIZE_BYTES
            ),
            size_bytes=_PGC_POINTER_SIZE_BYTES,
        )
        pgc_start = int.from_bytes(pointer[_PGC_START_BYTES], byteorder="big")
        if pgc_start < header.list_end:
            message = (
                f"program chain {pgc_number} in {name} starts at byte "
                f"{pgc_start} (the table's list of {header.entry_count} "
                f"program chains ends at byte {header.list_end - 1})"
            )
            raise DiscFormatError(message)

        # Read the program chain's header, past the table's end too, as
        # libdvdread does.
        _log_if_past_end(
            header=header,
            end=pgc_start + _PGC_HEADER_SIZE_BYTES,
            description=f"program chain {pgc_number}'s header in {name}",
        )
        pgc_header = self._ifo.read_range(
            offset=header.ifo_offset + pgc_start,
            size_bytes=_PGC_HEADER_SIZE_BYTES,
        )

        # Read the program map and the cell table.
        program_count = pgc_header[_PROGRAM_COUNT_BYTE]
        cell_count = pgc_header[_CELL_COUNT_BYTE]
        program_map = self._read_pgc_list(
            header=header,
            pgc_start=pgc_start,
            list_offset=int.from_bytes(
                pgc_header[_PROGRAM_MAP_OFFSET_BYTES],
                byteorder="big",
            ),
            size_bytes=program_count * _PROGRAM_ENTRY_SIZE_BYTES,
            description=f"program chain {pgc_number}'s program map in {name}",
        )
        cell_table = self._read_pgc_list(
            header=header,
            pgc_start=pgc_start,
            list_offset=int.from_bytes(
                pgc_header[_CELL_TABLE_OFFSET_BYTES],
                byteorder="big",
            ),
            size_bytes=cell_count * _CELL_SIZE_BYTES,
            description=f"program chain {pgc_number}'s cell table in {name}",
        )

        # Parse the program chain. A program's first cell is checked against the
        # cells used, so a cell table taken as none leaves every program
        # unusable.
        pgc_name = f"program chain {pgc_number} in {name}"
        cells = tuple(
            _parse_cell(
                entry=cell_table[offset : offset + _CELL_SIZE_BYTES],
                description=(
                    f"cell {offset // _CELL_SIZE_BYTES + 1} of {pgc_name}"
                ),
            )
            for offset in range(0, len(cell_table), _CELL_SIZE_BYTES)
        )
        return VtsPgc(
            playback_time=parse_playback_time(
                time_bytes=pgc_header[_PGC_PLAYBACK_TIME_BYTES],
                description=(
                    f"program chain {pgc_number}'s playback time in {name}"
                ),
            ),
            is_random=pgc_header[_PLAYBACK_MODE_BYTE] != 0,
            program_entry_cells=tuple(
                _parse_program_entry(
                    entry_cell=entry_cell,
                    cell_count=len(cells),
                    description=f"program {number} of {pgc_name}",
                )
                for number, entry_cell in enumerate(program_map, start=1)
            ),
            cells=cells,
        )

    # Copies -------------------------------------------------------------------

    @property
    def used_backup(self) -> bool:
        """Whether the IFO's backup copy gave any sector used so far."""
        return self._ifo.used_backup

    # Chapters -----------------------------------------------------------------

    def read_chapters(self, title_number: int) -> tuple[VtsChapter, ...]:
        """Read where each of a title's chapters starts.

        Chapters the table gives in the wrong place are logged, and read as
        libdvdread reads them where their bytes can be chapters: chapters past
        the table's end are left out, and a title whose chapters end before they
        start has none. A title whose chapters start before the table's list of
        titles ends has none too.

        More than 999 chapters are logged and all read, and bytes after the last
        whole chapter are logged and left out.

        Args:
            title_number: The title's number in the title set, from 1: its
                VTS_TTN.

        Returns:
            Where each chapter starts, chapter 1 first.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold what it needs, the
                structures it needs aren't valid, or the title set has no title
                `title_number`.
            ValueError: If `title_number` is below 1, a caller's bug.
        """
        if title_number < 1:
            message = (
                f"the title's number is {title_number} (1 or more required)"
            )
            raise ValueError(message)
        return self._ifo.read_table(
            lambda: self._read_chapters(title_number),
        )

    # Program chains -----------------------------------------------------------

    def read_pgc_count(self) -> int:
        """Read how many program chains the title set lists.

        Returns:
            How many program chains it lists, which may be 0.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold what it needs, or
                the VTSI_MAT gives the VTS_PGCIT no sector.
        """
        return self._ifo.read_table(self._read_pgc_count)

    def read_pgc(self, pgc_number: int) -> VtsPgc:
        """Read a program chain.

        Structures the table gives in the wrong place are logged, and read as
        libdvdread reads them where their bytes can be what they're said to be:
        a program chain, program map, or cell table past the table's end is read
        all the same, and a program map or cell table whose offset is 0 is taken
        as none. A program map or cell table starting inside the program chain's
        header is taken as none too.

        A program whose first cell isn't one of the program chain's cells, or a
        cell ending before it starts, is held as a `DiscFormatError` in its
        place, leaving only itself unusable.

        Args:
            pgc_number: The program chain's number in the title set, from 1.

        Returns:
            The program chain.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the IFO is too short to hold what it needs, the
                structures it needs aren't valid, or the title set has no
                program chain `pgc_number`.
            ValueError: If `pgc_number` is below 1, a caller's bug.
        """
        if pgc_number < 1:
            message = (
                f"the program chain's number is {pgc_number} (1 or more "
                "required)"
            )
            raise ValueError(message)
        return self._ifo.read_table(lambda: self._read_pgc(pgc_number))

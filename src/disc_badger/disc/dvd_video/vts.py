# SPDX-License-Identifier: GPL-3.0-or-later
"""`Vts`: a title set's tables, from its IFO file, read as they're needed."""

# A title set's IFO starts with its VTSI_MAT (Video Title Set Information
# Management Table), from libdvdread's `src/dvdread/ifo_types.h`, `vtsi_mat_t`.
# Only the fields this module uses are listed::
#
#     bytes 200-203  vts_ptt_srpt: the sector where the VTS_PTT_SRPT starts,
#                    counted from the start of the IFO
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

import logging
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.dvd_video.ifo import IfoFile
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES

_LOGGER = logging.getLogger(__name__)

# The fields of the VTSI_MAT used.
_PTT_SRPT_SECTOR_BYTES = slice(200, 204)

# How much of the VTSI_MAT is read: up to the end of its last field used,
# vts_ptt_srpt.
_VTSI_MAT_READ_SIZE_BYTES = _PTT_SRPT_SECTOR_BYTES.stop  # 204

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


@dataclass(frozen=True)
class _VtsiMat:
    """The VTSI_MAT's fields used.

    Attributes:
        ptt_srpt_sector: The sector where the VTS_PTT_SRPT starts, counted from
            the start of the IFO.
    """

    ptt_srpt_sector: int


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

    # Copies -------------------------------------------------------------------

    @property
    def used_backup(self) -> bool:
        """Whether the IFO's backup copy gave any sector read so far."""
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
        return self._read_chapters(title_number)

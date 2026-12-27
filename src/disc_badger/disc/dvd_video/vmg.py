# SPDX-License-Identifier: GPL-3.0-or-later
"""`read_vmg`: the Video Manager's list of titles, from `VIDEO_TS.IFO`."""

# The Video Manager's IFO starts with its VMGI_MAT (Video Manager Information
# Management Table), from libdvdread's `src/dvdread/ifo_types.h`, `vmgi_mat_t`.
# Only the fields this module uses are listed::
#
#     bytes 62-63    vmg_nr_of_title_sets: how many title sets the disc has
#     bytes 196-199  tt_srpt: the sector where the TT_SRPT starts, counted
#                    from the start of the IFO
#
# The TT_SRPT (Title Search Pointer Table) lists the disc's titles, from
# libdvdread's `tt_srpt_t` and `title_info_t`::
#
#     bytes 0-1  nr_of_srpts: how many titles it lists
#     bytes 2-3  zero_1
#     bytes 4-7  last_byte: the offset of its last byte
#     bytes 8-   title: each title's entry, title 1 first, back to back, 12
#                bytes each
#
# Each title's entry::
#
#     byte 0      pb_ty: the playback type
#     byte 1      nr_of_angles: how many angles the title has
#     bytes 2-3   nr_of_ptts: how many chapters the title has
#     bytes 4-5   parental_id
#     byte 6      title_set_nr: which title set holds the title, from 1
#     byte 7      vts_ttn: which of that title set's titles it is, from 1
#     bytes 8-11  title_set_sector: the sector where the title set starts
#
# libdvdread notes that some discs leave last_byte 0, so then the title count
# alone says how long the TT_SRPT is. Where the title sets are comes from the
# file system, not title_set_sector, which a disc may count from another sector
# than its first.

import logging
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.dvd_video.ifo import VMG_NAME, IfoFile
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES

_LOGGER = logging.getLogger(__name__)

# The fields of the VMGI_MAT used.
_TITLE_SET_COUNT_BYTES = slice(62, 64)
_TT_SRPT_SECTOR_BYTES = slice(196, 200)

# How much of the VMGI_MAT is read: up to the end of its last field used,
# tt_srpt.
_VMGI_MAT_READ_SIZE_BYTES = _TT_SRPT_SECTOR_BYTES.stop  # 200

# The TT_SRPT's header, and its fields.
_TT_SRPT_HEADER_SIZE_BYTES = 8
_TITLE_COUNT_BYTES = slice(0, 2)
_LAST_BYTE_BYTES = slice(4, 8)

# A title's entry in the TT_SRPT, and its fields.
_TITLE_ENTRY_SIZE_BYTES = 12
_ANGLE_COUNT_BYTE = 1
_CHAPTER_COUNT_BYTES = slice(2, 4)
_TITLE_SET_NUMBER_BYTE = 6
_TITLE_SET_TITLE_NUMBER_BYTE = 7

# The smallest last_byte holding the first title's entry: the offset of that
# entry's last byte.
_TT_SRPT_MIN_LAST_BYTE = (
    _TT_SRPT_HEADER_SIZE_BYTES + _TITLE_ENTRY_SIZE_BYTES - 1  # 19
)

# A disc's title sets are numbered from 1 to 99, as their files' names hold two
# digits, from `VTS_01_0.IFO` to `VTS_99_0.IFO`. libdvdread also checks that a
# disc lists at most 99 titles, and a title set at most 99. A real disc
# typically has a few title sets, and from a few titles to a few dozen.
_VMG_MAX_TITLE_SETS = 99
_VMG_MAX_TITLES = 99
_VTS_MAX_TITLES = 99

# A title has from 1 to 9 angles, as libdvdread checks, but libdvdread only logs
# a count outside them: so does Disc Badger. A real title typically has one.
_TITLE_MIN_ANGLES = 1
_TITLE_MAX_ANGLES = 9

# A title has at most 999 chapters, as libdvdread checks, but libdvdread only
# logs a title with more: so does Disc Badger. A real title typically has a few
# dozen.
_TITLE_MAX_CHAPTERS = 999


@dataclass(frozen=True)
class _VmgiMat:
    """The VMGI_MAT's fields used.

    Attributes:
        title_set_count: How many title sets the disc has.
        tt_srpt_sector: The sector where the TT_SRPT starts, counted from the
            start of the IFO.
    """

    title_set_count: int
    tt_srpt_sector: int


@dataclass(frozen=True)
class VmgTitle:
    """A title's entry in the Video Manager's title table.

    It says where the title is, and how many angles and chapters it has. The
    counts are as the disc gives them: an angle count outside 1 to 9, or a
    chapter count over 999, is logged.

    Attributes:
        title_set_number: Which title set holds the title, from 1.
        title_set_title_number: Which of that title set's titles it is, from 1:
            its VTS_TTN.
        angle_count: How many angles the title has.
        chapter_count: How many chapters the title has, as the title table gives
            it. The title set's own list of the title's chapters is what locates
            them; this count is for checking that list against.
    """

    title_set_number: int
    title_set_title_number: int
    angle_count: int
    chapter_count: int


@dataclass(frozen=True)
class Vmg:
    """What the Video Manager says about the disc's titles.

    Attributes:
        titles: Each title's entry in the title table, title 1 first: a
            `VmgTitle`, from the title's entry, or a `DiscFormatError` saying
            why its entry can't be used. One entry that can't be used leaves
            only its own title unreadable, so a caller checks each with
            `isinstance`, and reads the others.
        used_backup: Whether `VIDEO_TS.BUP` gave any sector read, because
            `VIDEO_TS.IFO` couldn't.
    """

    titles: tuple[VmgTitle | DiscFormatError, ...]
    used_backup: bool


def _read_vmgi_mat(ifo: IfoFile) -> _VmgiMat:
    """Read the VMGI_MAT's fields used, from the Video Manager's IFO.

    Args:
        ifo: The Video Manager's IFO file.

    Returns:
        The VMGI_MAT's fields used.

    Raises:
        UnreadError: If a sector it needs wasn't read from either copy.
        DiscFormatError: If the IFO is too short to hold them, or they aren't
            valid.
    """
    vmgi_mat = ifo.read_range(offset=0, size_bytes=_VMGI_MAT_READ_SIZE_BYTES)

    # Check how many title sets the disc has, which each title's entry must keep
    # to.
    title_set_count = int.from_bytes(
        vmgi_mat[_TITLE_SET_COUNT_BYTES],
        byteorder="big",
    )
    if not (1 <= title_set_count <= _VMG_MAX_TITLE_SETS):
        message = (
            f"the VMGI_MAT gives {title_set_count} title sets (1 to "
            f"{_VMG_MAX_TITLE_SETS} required)"
        )
        raise DiscFormatError(message)

    # Check where the TT_SRPT is: never in the first sector, which holds the
    # VMGI_MAT.
    tt_srpt_sector = int.from_bytes(
        vmgi_mat[_TT_SRPT_SECTOR_BYTES],
        byteorder="big",
    )
    if tt_srpt_sector == 0:
        message = (
            "the VMGI_MAT gives the TT_SRPT's sector as 0 (1 or more required)"
        )
        raise DiscFormatError(message)
    return _VmgiMat(
        title_set_count=title_set_count,
        tt_srpt_sector=tt_srpt_sector,
    )


def _read_title_count(
    ifo: IfoFile,
    tt_srpt_offset: int,
) -> int:
    """Read how many titles the TT_SRPT lists, as its last_byte bounds them.

    If last_byte ends the table before the last title's entry, only the entries
    it holds count, and a warning is logged.

    Args:
        ifo: The Video Manager's IFO file.
        tt_srpt_offset: Where the TT_SRPT starts, in bytes from the start of the
            IFO.

    Returns:
        How many titles to read from the TT_SRPT.

    Raises:
        UnreadError: If a sector it needs wasn't read from either copy.
        DiscFormatError: If the IFO is too short to hold the TT_SRPT's header,
            or the TT_SRPT lists none or more than are allowed, or its last_byte
            ends it before its first title's entry ends.
    """
    header = ifo.read_range(
        offset=tt_srpt_offset,
        size_bytes=_TT_SRPT_HEADER_SIZE_BYTES,
    )

    # Check how many titles it lists.
    title_count = int.from_bytes(header[_TITLE_COUNT_BYTES], byteorder="big")
    if not (1 <= title_count <= _VMG_MAX_TITLES):
        message = (
            f"the TT_SRPT lists {title_count} titles (1 to {_VMG_MAX_TITLES} "
            "required)"
        )
        raise DiscFormatError(message)

    # If last_byte is 0, the title count alone says where the table ends.
    last_byte = int.from_bytes(header[_LAST_BYTE_BYTES], byteorder="big")
    if last_byte == 0:
        return title_count

    # If last_byte ends the table before the first title's entry ends, the table
    # holds no title, so raise.
    if last_byte < _TT_SRPT_MIN_LAST_BYTE:
        message = (
            f"the TT_SRPT ends at byte {last_byte} (at least "
            f"{_TT_SRPT_MIN_LAST_BYTE} required, to hold its first title's "
            "entry)"
        )
        raise DiscFormatError(message)

    # If last_byte ends the table before the last title's entry, take only the
    # entries it holds, as libdvdread does: the bytes past the table aren't the
    # entries'.
    held_size_bytes = last_byte + 1 - _TT_SRPT_HEADER_SIZE_BYTES
    held_count = held_size_bytes // _TITLE_ENTRY_SIZE_BYTES
    if held_count < title_count:
        _LOGGER.warning(
            "only the TT_SRPT's first %d titles are read (it lists %d, but "
            "ends at byte %d)",
            held_count,
            title_count,
            last_byte,
        )
    return min(title_count, held_count)


def _parse_title(
    entry: bytes,
    title_number: int,
    title_set_count: int,
) -> VmgTitle | DiscFormatError:
    """Return a title's entry in the TT_SRPT, or why it can't be used.

    Why is returned rather than raised, as it leaves only this title unreadable,
    and the next entry is parsed.

    Args:
        entry: The entry's bytes.
        title_number: The title's number, from 1.
        title_set_count: How many title sets the disc has.
    """
    # Check the title's title set and VTS_TTN.
    title_set_number = entry[_TITLE_SET_NUMBER_BYTE]
    if not (1 <= title_set_number <= title_set_count):
        return DiscFormatError(
            f"title {title_number}'s entry in the TT_SRPT gives title set "
            f"{title_set_number} (1 to {title_set_count} required)",
        )
    title_set_title_number = entry[_TITLE_SET_TITLE_NUMBER_BYTE]
    if not (1 <= title_set_title_number <= _VTS_MAX_TITLES):
        return DiscFormatError(
            f"title {title_number}'s entry in the TT_SRPT gives VTS_TTN "
            f"{title_set_title_number} (1 to {_VTS_MAX_TITLES} required)",
        )

    # Log an angle count outside 1 to 9, or a chapter count over 999, but take
    # them as they are, as libdvdread does: they describe the title, but locate
    # nothing in it. A chapter count of 0 isn't logged: libdvdread notes real
    # titles with none.
    angle_count = entry[_ANGLE_COUNT_BYTE]
    if not (_TITLE_MIN_ANGLES <= angle_count <= _TITLE_MAX_ANGLES):
        _LOGGER.warning(
            "title %d's entry in the TT_SRPT gives %d angles, taken as they "
            "are (%d to %d allowed)",
            title_number,
            angle_count,
            _TITLE_MIN_ANGLES,
            _TITLE_MAX_ANGLES,
        )
    chapter_count = int.from_bytes(
        entry[_CHAPTER_COUNT_BYTES],
        byteorder="big",
    )
    if chapter_count > _TITLE_MAX_CHAPTERS:
        _LOGGER.warning(
            "title %d's entry in the TT_SRPT gives %d chapters, taken as they "
            "are (at most %d allowed)",
            title_number,
            chapter_count,
            _TITLE_MAX_CHAPTERS,
        )
    return VmgTitle(
        title_set_number=title_set_number,
        title_set_title_number=title_set_title_number,
        angle_count=angle_count,
        chapter_count=chapter_count,
    )


def _read_titles(ifo: IfoFile) -> tuple[VmgTitle | DiscFormatError, ...]:
    """Read each title's entry in the TT_SRPT, from the Video Manager's IFO.

    Args:
        ifo: The Video Manager's IFO file.

    Returns:
        Each title's entry, title 1 first, or why it can't be used.

    Raises:
        UnreadError: If a sector it needs wasn't read from either copy.
        DiscFormatError: If the structures it needs aren't valid.
    """
    # Read how many title sets the disc has, and where the TT_SRPT is.
    vmgi_mat = _read_vmgi_mat(ifo)

    # Read how many titles the TT_SRPT lists.
    tt_srpt_offset = vmgi_mat.tt_srpt_sector * SECTOR_SIZE_BYTES
    title_count = _read_title_count(ifo=ifo, tt_srpt_offset=tt_srpt_offset)

    # Read their entries, and parse each.
    entries = ifo.read_range(
        offset=tt_srpt_offset + _TT_SRPT_HEADER_SIZE_BYTES,
        size_bytes=title_count * _TITLE_ENTRY_SIZE_BYTES,
    )
    return tuple(
        _parse_title(
            entry=entries[offset : offset + _TITLE_ENTRY_SIZE_BYTES],
            title_number=title_number,
            title_set_count=vmgi_mat.title_set_count,
        )
        for title_number, offset in enumerate(
            range(0, len(entries), _TITLE_ENTRY_SIZE_BYTES),
            start=1,
        )
    )


def read_vmg(file_source: FileSource) -> Vmg:
    """Read the Video Manager's title table, from `VIDEO_TS.IFO` or its backup.

    Only the sectors holding the fields used are read.

    Args:
        file_source: The disc's files.

    Returns:
        What the Video Manager says about the disc's titles.

    Raises:
        FileNotFoundError: If neither `VIDEO_TS.IFO` nor `VIDEO_TS.BUP` is
            there.
        UnreadError: If a sector it needs wasn't read from either copy.
        DiscFormatError: If the structures it needs aren't valid.
    """
    ifo = IfoFile(file_source=file_source, name=VMG_NAME)
    titles = _read_titles(ifo)
    return Vmg(titles=titles, used_backup=ifo.used_backup)

# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic title set IFO files, such as `VTS_01_0.IFO`."""

# The layout is in `disc_badger.disc.dvd_video.vts`. Values are restated here on
# purpose, rather than imported, so a wrong one in the module is caught.

from collections.abc import Sequence

from disc_badger.disc import SECTOR_SIZE_BYTES

# Where a title set's IFO a test makes holds its VTS_PTT_SRPT, unless the test
# gives another sector.
VTS_PTT_SRPT_SECTOR = 1

# How long a program chain or a cell a test makes plays, unless the test gives
# another time: 0:01:23 and 5 frames at 25 frames a second, 83.2 seconds.
_VTS_PLAYBACK_TIME = bytes((0x00, 0x01, 0x23, 0x45))

# The chapters of the titles a title set's IFO a test makes lists, unless the
# test gives others: each chapter as its program chain's number and its
# program's number.
_VTS_TITLES = (((1, 1), (1, 2), (2, 1)), ((3, 1),))


def make_vts_ifo(
    titles: Sequence[Sequence[tuple[int, int]]] = _VTS_TITLES,
    ptt_srpt_sector: int = VTS_PTT_SRPT_SECTOR,
    last_byte: int | None = None,
    title_offsets: Sequence[int] | None = None,
    pgcit: bytes | None = None,
) -> bytes:
    """Return a title set's IFO, listing the chapters of `titles`.

    The IFO holds its VTSI_MAT in sector 0, and its VTS_PTT_SRPT from sector
    `ptt_srpt_sector`. If `pgcit` is given, the VTS_PTT_SRPT fills its last
    sector, and the VTS_PGCIT runs from the next sector to the end of the IFO;
    if not, the VTS_PTT_SRPT runs to the end of the IFO, and the VTSI_MAT gives
    the VTS_PGCIT sector 0.

    Args:
        titles: Each title's chapters, title 1 first, each chapter as its
            program chain's number and its program's number.
        ptt_srpt_sector: The sector the VTSI_MAT says the VTS_PTT_SRPT starts
            at. If it's 0, the VTS_PTT_SRPT is put in sector 1.
        last_byte: The VTS_PTT_SRPT's last_byte, or None for the offset of its
            last byte, as a real disc typically gives.
        title_offsets: Where each title's chapters start, from the start of the
            VTS_PTT_SRPT, or None for where they're put: back to back after the
            list of titles, title 1 first.
        pgcit: The VTS_PGCIT, as `make_vts_pgcit` makes it, or None for none.
    """
    # Make the VTSI_MAT, in its own sector.
    vtsi_mat = bytearray(SECTOR_SIZE_BYTES)
    vtsi_mat[0:12] = b"DVDVIDEO-VTS"
    vtsi_mat[200:204] = ptt_srpt_sector.to_bytes(length=4, byteorder="big")

    # Make each title's chapters, and find where each title's start.
    chapters = [
        b"".join(
            pgc_number.to_bytes(length=2, byteorder="big")
            + program_number.to_bytes(length=2, byteorder="big")
            for pgc_number, program_number in title
        )
        for title in titles
    ]
    if title_offsets is None:
        title_offsets = []
        offset = 8 + 4 * len(titles)
        for title_chapters in chapters:
            title_offsets.append(offset)
            offset += len(title_chapters)

    # Make the VTS_PTT_SRPT, and put it in its sector, with empty sectors before
    # it.
    entries = b"".join(
        title_offset.to_bytes(length=4, byteorder="big")
        for title_offset in title_offsets
    ) + b"".join(chapters)
    if last_byte is None:
        last_byte = 8 + len(entries) - 1
    ptt_srpt = (
        len(titles).to_bytes(length=2, byteorder="big")
        + bytes(2)
        + last_byte.to_bytes(length=4, byteorder="big")
        + entries
    )
    empty_sectors = bytes((max(ptt_srpt_sector, 1) - 1) * SECTOR_SIZE_BYTES)
    ifo = bytes(vtsi_mat) + empty_sectors + ptt_srpt
    if pgcit is None:
        return ifo

    # Fill the VTS_PTT_SRPT's last sector, and put the VTS_PGCIT after it.
    padding_size_bytes = -len(ifo) % SECTOR_SIZE_BYTES
    ifo += bytes(padding_size_bytes)
    pgcit_sector = len(ifo) // SECTOR_SIZE_BYTES
    vtsi_mat[204:208] = pgcit_sector.to_bytes(length=4, byteorder="big")
    return bytes(vtsi_mat) + ifo[SECTOR_SIZE_BYTES:] + pgcit


def make_vts_cell(
    first_sector: int = 0,
    last_sector: int = 0,
    flags: int = 0,
    playback_time: bytes = _VTS_PLAYBACK_TIME,
) -> bytes:
    """Return a cell's entry in a program chain's cell table.

    Args:
        first_sector: Its first sector.
        last_sector: Its last sector.
        flags: Its byte 0: its block mode, block type, and flags.
        playback_time: How long it plays, as 4 bytes.
    """
    cell = bytearray(24)
    cell[0] = flags
    cell[4:8] = playback_time
    cell[8:12] = first_sector.to_bytes(length=4, byteorder="big")
    cell[20:24] = last_sector.to_bytes(length=4, byteorder="big")
    return bytes(cell)


def make_vts_pgc(
    entry_cells: Sequence[int],
    cells: Sequence[bytes],
    playback_time: bytes = _VTS_PLAYBACK_TIME,
    playback_mode: int = 0,
) -> bytes:
    """Return a program chain: its header, then its program map and its cells.

    Its header gives its program map's offset as 236, right after the header,
    and its cell table's as right after the program map; or either as 0 if it
    has no programs or no cells.

    Args:
        entry_cells: Each program's first cell, program 1 first.
        cells: Each cell's entry, as `make_vts_cell` makes it, cell 1 first.
        playback_time: How long it plays, as 4 bytes.
        playback_mode: Its pg_playback_mode.
    """
    program_map = bytes(entry_cells)
    program_map_offset = 236 if entry_cells else 0
    cell_table_offset = 236 + len(program_map) if cells else 0
    header = bytearray(236)
    header[2] = len(entry_cells)
    header[3] = len(cells)
    header[4:8] = playback_time
    header[162] = playback_mode
    header[230:232] = program_map_offset.to_bytes(length=2, byteorder="big")
    header[232:234] = cell_table_offset.to_bytes(length=2, byteorder="big")
    return bytes(header) + program_map + b"".join(cells)


def make_vts_pgcit(
    pgcs: Sequence[bytes],
    last_byte: int | None = None,
    pgc_starts: Sequence[int] | None = None,
) -> bytes:
    """Return a VTS_PGCIT, listing `pgcs`.

    Args:
        pgcs: Each program chain, as `make_vts_pgc` makes it, program chain 1
            first.
        last_byte: The table's last_byte, or None for the offset of its last
            byte, as a real disc typically gives.
        pgc_starts: Where each program chain starts, from the start of the
            table, or None for where they're put: back to back after the list of
            pointers, program chain 1 first.
    """
    if pgc_starts is None:
        pgc_starts = []
        start = 8 + 8 * len(pgcs)
        for pgc in pgcs:
            pgc_starts.append(start)
            start += len(pgc)
    pointers = b"".join(
        bytes(4) + start.to_bytes(length=4, byteorder="big")
        for start in pgc_starts
    )
    entries = pointers + b"".join(pgcs)
    if last_byte is None:
        last_byte = 8 + len(entries) - 1
    return (
        len(pgcs).to_bytes(length=2, byteorder="big")
        + bytes(2)
        + last_byte.to_bytes(length=4, byteorder="big")
        + entries
    )

# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic title set IFO files, such as `VTS_01_0.IFO`."""

# The layout is in `disc_badger.disc.dvd_video.vts`. Values are restated here on
# purpose, rather than imported, so a wrong one in the module is caught.

from collections.abc import Sequence

from disc_badger.disc import SECTOR_SIZE_BYTES

# Where a title set's IFO a test makes holds its VTS_PTT_SRPT, unless the test
# gives another sector.
VTS_PTT_SRPT_SECTOR = 1

# The chapters of the titles a title set's IFO a test makes lists, unless the
# test gives others: each chapter as its program chain's number and its
# program's number.
_VTS_TITLES = (((1, 1), (1, 2), (2, 1)), ((3, 1),))


def make_vts_ifo(
    titles: Sequence[Sequence[tuple[int, int]]] = _VTS_TITLES,
    ptt_srpt_sector: int = VTS_PTT_SRPT_SECTOR,
    last_byte: int | None = None,
    title_offsets: Sequence[int] | None = None,
) -> bytes:
    """Return a title set's IFO, listing the chapters of `titles`.

    The IFO holds its VTSI_MAT in sector 0, and its VTS_PTT_SRPT from sector
    `ptt_srpt_sector` to the end of the IFO.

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
    return bytes(vtsi_mat) + empty_sectors + ptt_srpt

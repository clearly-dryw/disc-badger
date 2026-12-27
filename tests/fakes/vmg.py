# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic `VIDEO_TS.IFO` files."""

# The layout is in `disc_badger.disc.dvd_video.vmg`. Values are restated here on
# purpose, rather than imported, so a wrong one in the module is caught.

from collections.abc import Sequence

from disc_badger.disc import SECTOR_SIZE_BYTES

# Where a Video Manager's IFO a test makes holds its TT_SRPT, unless the test
# gives another sector.
VMG_TT_SRPT_SECTOR = 1

# The titles a Video Manager's IFO a test makes lists, unless the test gives
# others, each as its title set's number and its number in that title set, and
# how many title sets the IFO says the disc has.
_VMG_TITLES = ((1, 1), (1, 2), (2, 1))
_VMG_TITLE_SET_COUNT = 2


def make_vmg_ifo(
    titles: Sequence[tuple[int, int]] = _VMG_TITLES,
    title_set_count: int = _VMG_TITLE_SET_COUNT,
    tt_srpt_sector: int = VMG_TT_SRPT_SECTOR,
    last_byte: int | None = None,
    title_counts: tuple[int, int] = (1, 1),
) -> bytes:
    """Return a Video Manager's IFO, listing `titles`.

    The IFO holds its VMGI_MAT in sector 0, and its TT_SRPT from sector
    `tt_srpt_sector` to the end of the IFO.

    Args:
        titles: The titles the TT_SRPT lists, title 1 first, each as its title
            set's number and its number in that title set.
        title_set_count: How many title sets the VMGI_MAT says the disc has.
        tt_srpt_sector: The sector the VMGI_MAT says the TT_SRPT starts at. If
            it's 0, the TT_SRPT is put in sector 1.
        last_byte: The TT_SRPT's last_byte, or None for the offset of its last
            byte, as a real disc typically gives.
        title_counts: How many angles and chapters each title's entry gives.
    """
    # Make the VMGI_MAT, in its own sector.
    vmgi_mat = bytearray(SECTOR_SIZE_BYTES)
    vmgi_mat[0:12] = b"DVDVIDEO-VMG"
    vmgi_mat[62:64] = title_set_count.to_bytes(length=2, byteorder="big")
    vmgi_mat[196:200] = tt_srpt_sector.to_bytes(length=4, byteorder="big")

    # Make each title's entry.
    angle_count, chapter_count = title_counts
    entries = b"".join(
        bytes([0, angle_count])
        + chapter_count.to_bytes(length=2, byteorder="big")
        + bytes(2)
        + bytes([title_set_number, title_set_title_number])
        + bytes(4)
        for title_set_number, title_set_title_number in titles
    )

    # Make the TT_SRPT, and put it in its sector, with empty sectors before it.
    if last_byte is None:
        last_byte = 8 + len(entries) - 1
    tt_srpt = (
        len(titles).to_bytes(length=2, byteorder="big")
        + bytes(2)
        + last_byte.to_bytes(length=4, byteorder="big")
        + entries
    )
    empty_sectors = bytes((max(tt_srpt_sector, 1) - 1) * SECTOR_SIZE_BYTES)
    return bytes(vmgi_mat) + empty_sectors + tt_srpt

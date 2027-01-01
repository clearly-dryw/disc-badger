# SPDX-License-Identifier: GPL-3.0-or-later
"""`read_table_header`: the header of an IFO table listing entries."""

# An IFO table listing entries, such as the TT_SRPT, VTS_PTT_SRPT, or VTS_PGCIT,
# starts with this header, from libdvdread's `src/dvdread/ifo_types.h`,
# `tt_srpt_t`, `vts_ptt_srpt_t`, and `pgcit_t`, then lists its entries, back to
# back, all the same size::
#
#     bytes 0-1  nr_of_srpts (nr_of_pgci_srp in the VTS_PGCIT): how many
#                entries the table lists
#     bytes 2-3  zero_1
#     bytes 4-7  last_byte: the offset of the table's last byte

from dataclasses import dataclass

from disc_badger.disc.dvd_video.ifo import IfoFile

TABLE_HEADER_SIZE_BYTES = 8
"""The size of the header of an IFO table listing entries."""

# The header's fields.
_ENTRY_COUNT_BYTES = slice(0, 2)
_LAST_BYTE_BYTES = slice(4, 8)


@dataclass(frozen=True)
class TableHeader:
    """What the header of an IFO table listing entries says.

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


def read_table_header(
    ifo: IfoFile,
    ifo_offset: int,
    entry_size_bytes: int,
) -> TableHeader:
    """Read the header of an IFO table listing entries.

    Args:
        ifo: The IFO file holding the table.
        ifo_offset: Where the table starts, in bytes from the start of the IFO.
        entry_size_bytes: The size of each entry in the table's list.

    Returns:
        What the header says.

    Raises:
        UnreadError: If a sector it needs wasn't read from either copy.
        DiscFormatError: If the IFO is too short to hold the header.
    """
    header = ifo.read_range(
        offset=ifo_offset,
        size_bytes=TABLE_HEADER_SIZE_BYTES,
    )
    entry_count = int.from_bytes(header[_ENTRY_COUNT_BYTES], byteorder="big")
    last_byte = int.from_bytes(header[_LAST_BYTE_BYTES], byteorder="big")
    return TableHeader(
        ifo_offset=ifo_offset,
        entry_count=entry_count,
        list_end=TABLE_HEADER_SIZE_BYTES + entry_count * entry_size_bytes,
        size_bytes=last_byte + 1 if last_byte else None,
    )

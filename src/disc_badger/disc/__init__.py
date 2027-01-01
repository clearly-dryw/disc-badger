# SPDX-License-Identifier: GPL-3.0-or-later
"""The disc layer: how a disc is organized, read from it or from a copy.

A `SectorSource` supplies a disc's sectors. There's a different source for each
place they can come from, such as the disc in a drive, a rip folder's cache, or
a disc image, and every source offers the same operations.

The layer's parsers are the modules that read the structures those sectors hold,
such as the disc's file systems, each from the standard that defines them. They
read through a source, so they work the same whichever one they're given, and
`DiscStructure` gathers what they find.
"""

# The standards the disc layer is built from, and the code it follows where a
# standard isn't free to read. Each module names the standard and section, or
# the file, it relies on:
#
# - ECMA-167 (the volume and file structures UDF builds on), 3rd edition:
#   https://www.ecma-international.org/wp-content/uploads/ECMA-167_3rd_edition_june_1997.pdf
# - UDF (the Universal Disk Format, which DVDs and Blu-rays use), revision 2.60:
#   https://web.archive.org/web/2020/http://www.osta.org/specs/pdf/udf260.pdf
# - ECMA-119 (ISO 9660, the file system of CDs, which many DVDs also carry), 4th
#   edition:
#   https://www.ecma-international.org/wp-content/uploads/ECMA-119_4th_edition_june_2019.pdf
# - libbluray (the open-source Blu-ray library, for the files the Blu-ray
#   standard defines), commit c0aaaab2 of 7 December 2026:
#   https://code.videolan.org/videolan/libbluray/-/tree/c0aaaab2150192aa329dd11c5531db545e5d902b
# - libdvdread (the open-source DVD-Video library, for the files the DVD-Video
#   standard defines), commit 9acbe44d of 18 December 2026:
#   https://code.videolan.org/videolan/libdvdread/-/tree/9acbe44df417baad08c4b8d896d876d8f8bce6e8
# - libdvdnav (the open-source DVD navigation library players use, built on
#   libdvdread), commit 39e8c210 of 22 December 2026:
#   https://code.videolan.org/videolan/libdvdnav/-/tree/39e8c210d07b718779f9b5cf316219bdf3350bb3
#
# The terms the disc layer uses:
#
# - Sector: the unit a disc is read in, 2,048 bytes of data on a DVD or Blu-ray.
# - LBA (logical block address): a sector's number, counting from 0 where the
#   disc's data starts.
# - Disc image: a file holding a copy of a disc's sectors.
# - Volume: the files a disc's file system holds, under one name.
# - Regular file: a file that holds data, not a directory or a symbolic link.
#   It's the term POSIX and Python use.
# - Rip folder: the directory Disc Badger keeps a disc's rip in.
# - Title: one of the videos a video disc lists, such as the film or an extra.
# - DVD-Video: the format of video DVDs, as opposed to DVDs of data files.
# - UHD (Ultra HD Blu-ray): the kind of Blu-ray made for 4K video.
# - IFO file (information file): one of a DVD's files describing its titles and
#   menus.
# - Playlist file: one of a Blu-ray's files describing a title: which video
#   files it plays, in what order.
# - Clip information file: one of a Blu-ray's files describing one of its video
#   files.

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.disc_structure import DiscStructure
from disc_badger.disc.disc_type import DiscType
from disc_badger.disc.disc_unsupported_error import DiscUnsupportedError
from disc_badger.disc.sector_source import (
    SECTOR_SIZE_BYTES,
    SectorSource,
    UnreadError,
)
from disc_badger.disc.udf import UdfVolume

__all__ = [
    "SECTOR_SIZE_BYTES",
    "DiscFormatError",
    "DiscStructure",
    "DiscType",
    "DiscUnsupportedError",
    "SectorSource",
    "UdfVolume",
    "UnreadError",
]

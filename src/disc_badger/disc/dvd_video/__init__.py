# SPDX-License-Identifier: GPL-3.0-or-later
"""DVD-Video: the structures describing a video DVD's titles."""

# The DVD-Video standard isn't free to read, so this package follows libdvdread,
# and libdvdnav for how players count a playback time. Every number in a
# DVD-Video structure is big-endian.
#
# The terms this package uses, besides those the disc layer defines in
# `disc/__init__.py`, such as IFO file:
#
# - Video Manager (VMG): the part of a DVD-Video disc describing the disc as a
#   whole, such as its list of titles, in the IFO file `VIDEO_TS`.
# - Title set (VTS, Video Title Set): a group of titles sharing their video
#   files, described in its own IFO file, `VTS_01_0` for the first.
# - VOB file (Video Object): a file holding a DVD's video, named with the
#   extension `.VOB`.
# - Title VOBs: the VOB files holding a title set's titles' video,
#   `VTS_01_1.VOB` onward for the first title set, read as one run of sectors in
#   the order of their numbers.
# - Primary copy: one of the two copies an IFO file is recorded in, named with
#   the extension `.IFO`, such as `VIDEO_TS.IFO`.
# - Backup copy: the other copy of an IFO file, named with the extension `.BUP`,
#   such as `VIDEO_TS.BUP`, holding the same bytes as the primary copy.
# - Chosen copy: the copy of an IFO file read first: the primary copy, or the
#   backup copy if the primary copy can't be used.
# - Spare: the copy of an IFO file that isn't the chosen copy, which gives a
#   sector the chosen copy can't.
# - Cell: a run of sectors of a title set's video, the smallest stretch of a
#   title a player is told to play.
# - Angle block: cells holding the same stretch of a title, each seen from
#   another camera angle, of which a player plays one.
# - Program: a run of cells, starting at the cell a viewer can skip to.
# - Program chain (PGC): the cells a player plays in order, divided into
#   programs. A title plays one program chain or several.
# - Chapter (PTT, Part of Title): a stretch of a title a viewer can skip to,
#   from the start of one of its program chains' programs to the next chapter's.
# - Part: a cell as Disc Badger lists a title's video: a cell outside an angle
#   block, or angle 1's cell of one. Not the standard's Part of Title, which is
#   a chapter.

from disc_badger.disc.dvd_video.title import (
    DvdPart,
    DvdTitle,
    DvdTitles,
    read_dvd_titles,
)

__all__ = [
    "DvdPart",
    "DvdTitle",
    "DvdTitles",
    "read_dvd_titles",
]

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
# - Primary copy: one of the two copies an IFO file is recorded in, named with
#   the extension `.IFO`, such as `VIDEO_TS.IFO`.
# - Backup copy: the other copy of an IFO file, named with the extension `.BUP`,
#   such as `VIDEO_TS.BUP`, holding the same bytes as the primary copy.
# - Chosen copy: the copy of an IFO file read first: the primary copy, or the
#   backup copy if the primary copy can't be used.
# - Spare: the copy of an IFO file that isn't the chosen copy, which gives a
#   sector the chosen copy can't.

__all__: list[str] = []

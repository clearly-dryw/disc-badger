# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscUnsupportedError`: a disc, or part of one, that isn't supported."""


class DiscUnsupportedError(Exception):
    """A disc, or part of one, that isn't supported; the message says why.

    For example "the disc holds both a VIDEO_TS and a BDMV directory". Its data
    may be valid, but what it holds isn't known well enough to rip it, or it's
    recorded in a way Disc Badger doesn't read, so it's refused rather than
    guessed at.
    """

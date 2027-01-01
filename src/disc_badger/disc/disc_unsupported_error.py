# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscUnsupportedError`: a disc Disc Badger doesn't support."""


class DiscUnsupportedError(Exception):
    """A disc Disc Badger doesn't support; the message says why.

    For example "the disc holds both a VIDEO_TS and a BDMV directory". Its data
    may be valid, but what it holds isn't known well enough to rip it, so it's
    refused rather than guessed at.
    """

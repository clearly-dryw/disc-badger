# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscFormatError`: data on a disc that isn't valid, or exceeds a limit."""


class DiscFormatError(Exception):
    """Data on a disc that isn't valid, or far beyond what any real disc holds.

    The message says what is wrong, for example "logical block size is 4096
    bytes (2048 bytes required)". The disc may have been made wrongly, or be a
    crafted copy. Data its standard allows can still be far beyond any real
    disc, such as a file too large to read whole, so the limits on what's read
    from a disc raise it too.
    """

# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscFormatError`: data on a disc that isn't valid."""


class DiscFormatError(Exception):
    """Data on a disc that isn't valid; the message says what is wrong.

    For example "logical block size is not 2048". The disc may have been made
    wrongly, or be a crafted copy.
    """

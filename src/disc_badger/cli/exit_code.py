# SPDX-License-Identifier: GPL-3.0-or-later
"""Exit codes shared by every command."""

# The numbers run on without gaps; a new code takes the next free number.

import enum


@enum.unique
class ExitCode(enum.IntEnum):
    """How a command ended."""

    OK = 0
    """Everything asked for is done."""

    INTERNAL_ERROR = 1
    """A bug. Python also exits with 1 when an exception isn't caught."""

    USAGE = 2
    """Bad command line; nothing was changed. (argparse uses 2 as well.)"""

    SOURCE_UNAVAILABLE = 3
    """No disc, no connection to the drive, or the command didn't work."""

    STOPPED = 4
    """The user stopped the command, with Ctrl+C."""

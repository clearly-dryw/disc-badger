# SPDX-License-Identifier: GPL-3.0-or-later
"""`disc-badger eject <drive>`: eject a drive."""

import argparse
import sys
from collections.abc import Callable
from functools import partial
from typing import override

from disc_badger.cli import background
from disc_badger.cli.command import Command
from disc_badger.cli.exit_code import ExitCode
from disc_badger.drive import (
    CommandError,
    Drive,
    DriveConnectError,
    DriveConnectReason,
)

# The messages for connect failures whose sentence itself gives the reason:
# `{name}` is the drive, and `{report}` what was reported.
_CONNECT_FAILURE_SENTENCES: dict[DriveConnectReason, str] = {
    # No button to point to for these: say what to check instead.
    DriveConnectReason.NO_SUCH_DRIVE: (
        "There is no drive {name} ({report}). Check its letter."
    ),
    DriveConnectReason.NOT_OPTICAL: (
        "{name} isn't an optical drive ({report}). Check its letter."
    ),
    DriveConnectReason.NOT_CONNECTED: (
        "{name} has no device connected ({report}). Check that the drive "
        "is plugged in and switched on."
    ),
    DriveConnectReason.INQUIRY_FAILED: (
        "{name} didn't say what kind of device it is ({report}). Press its "
        "eject button."
    ),
    DriveConnectReason.INQUIRY_INVALID: (
        "{name} said what kind of device it is in a form Disc Badger can't "
        "read ({report}). Press its eject button."
    ),
}


class CommandEject(Command):
    """Eject a drive, even when another program left its tray locked."""

    name = "eject"
    help = "eject a drive"

    def __init__(
        self,
        connect_drive: Callable[[str], Drive] = Drive.connect,
    ) -> None:
        """Take the function to connect to drives; tests pass a fake.

        Args:
            connect_drive: The function that connects to the drive with a given
                name.
        """
        self._connect_drive = connect_drive

    def _eject(self, drive_name: str) -> None:
        """Connect to the drive, eject it, and disconnect.

        Args:
            drive_name: The drive's name, normalized.

        Raises:
            DriveConnectError: If the drive can't be reached.
            CommandError: If the drive doesn't eject.
        """
        with self._connect_drive(drive_name) as drive:
            drive.eject()

    @override
    def configure(self, parser: argparse.ArgumentParser) -> None:
        """Add the drive argument.

        Args:
            parser: The command's own parser.
        """
        # add_argument returns the argument it made, which isn't needed again.
        _ = parser.add_argument(
            "drive",
            help="the drive, for example D:",
        )

    @override
    def run(self, args: argparse.Namespace) -> ExitCode:
        """Eject the drive, or print what went wrong and what to do instead.

        Args:
            args: The parsed command line.

        Returns:
            How the command ended.
        """
        # Parse the provided drive name.
        try:
            drive_name = Drive.normalize_name(args.drive)
        except NotImplementedError as error:
            print(error, file=sys.stderr)
            return ExitCode.SOURCE_UNAVAILABLE
        except ValueError as error:
            print(error, file=sys.stderr)
            return ExitCode.USAGE

        # Connect and eject in the background, waiting so that Ctrl+C still
        # stops the command: connecting waits while the system mounts a newly
        # loaded disc, and the drive may be missing or stuck.
        try:
            background.wait(
                background.start(partial(self._eject, drive_name)),
            )
        except DriveConnectError as error:
            print(_connect_failure(error), file=sys.stderr)
            return ExitCode.SOURCE_UNAVAILABLE
        except CommandError as error:
            print(_didnt_eject(str(error)), file=sys.stderr)
            return ExitCode.SOURCE_UNAVAILABLE
        print(f"Ejected {drive_name}.")
        return ExitCode.OK


def _didnt_eject(reason: str) -> str:
    """Return a failure message: what went wrong, then what to do instead.

    Args:
        reason: What went wrong.
    """
    return f"The drive didn't eject ({reason}). Press its eject button."


def _connect_failure(error: DriveConnectError) -> str:
    """Return the message for a drive Disc Badger couldn't connect to.

    Args:
        error: What connecting to the drive raised.
    """
    name = error.drive_name
    # When the sentence itself gives the reason, only what was reported follows
    # it.
    sentence = _CONNECT_FAILURE_SENTENCES.get(error.reason)
    if sentence is not None:
        return sentence.format(name=name, report=error.report)
    return (
        f"Couldn't connect to {name} ({error.failure_reason()}). Press its "
        "eject button."
    )

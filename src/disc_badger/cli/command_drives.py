# SPDX-License-Identifier: GPL-3.0-or-later
"""`disc-badger drives`: list all connected optical drives and what they are."""

import argparse
import sys
from collections.abc import Callable
from typing import override

from disc_badger.cli.command import Command
from disc_badger.cli.exit_code import ExitCode
from disc_badger.drive import (
    Drive,
    DriveConnectError,
    DriveDescription,
    DriveListError,
)


class CommandDrives(Command):
    """List every optical drive, with everything the system knows about it."""

    name = "drives"
    help = "list all connected optical drives and what they are"

    def __init__(
        self,
        find_drive_names: Callable[[], list[str]] = Drive.optical_drive_names,
        describe_drive: Callable[[str], DriveDescription] = Drive.describe,
    ) -> None:
        """Take the functions to find and describe drives; tests pass fakes.

        Args:
            find_drive_names: The function that lists the names of all connected
                optical drives.
            describe_drive: The function that describes the drive with a given
                name.
        """
        self._find_drive_names = find_drive_names
        self._describe_drive = describe_drive

    def _details(self, drive_name: str) -> str:
        """Return a drive's details, or why they couldn't be had.

        Each line is indented 2 spaces, to sit under the drive's name.

        Args:
            drive_name: The drive's name, as the system lists it.
        """
        # Ask the system what it knows about the drive.
        try:
            description = self._describe_drive(drive_name)
        except DriveConnectError as error:
            return f"  Couldn't get its details ({error.failure_reason()})."

        # Label each detail as the user sees it.
        details = {
            "Maker": description.vendor,
            "Model": description.product,
            "Firmware": description.revision,
            "Connection": description.connection,
        }

        # Line the values up two spaces past the longest label and its colon.
        width = max(len(f"{label}:  ") for label in details)

        # Put each detail on its own line, indented under the drive's name; one
        # the system didn't give reads "unknown".
        return "\n".join(
            f"  {label + ':':<{width}}{value or 'unknown'}"
            for label, value in details.items()
        )

    @override
    def configure(self, parser: argparse.ArgumentParser) -> None:
        """Add nothing: the command takes no arguments.

        Args:
            parser: The command's own parser.
        """

    @override
    def run(self, args: argparse.Namespace) -> ExitCode:
        """Print each drive's details, or why they couldn't be had.

        Args:
            args: The parsed command line, which holds nothing for this command.

        Returns:
            How the command ended.
        """
        # Find all connected optical drives.
        try:
            drive_names = self._find_drive_names()
        except NotImplementedError as error:
            print(error, file=sys.stderr)
            return ExitCode.SOURCE_UNAVAILABLE
        except DriveListError as error:
            print(
                f"Couldn't list the drives ({error.failure_reason()}).",
                file=sys.stderr,
            )
            return ExitCode.SOURCE_UNAVAILABLE

        # Check whether any drives were found.
        if not drive_names:
            print(
                "No optical drives found. A drive that was just plugged in can "
                "take a few seconds to appear.",
            )
            return ExitCode.OK

        # Print each drive's details, with a blank line between drives.
        blocks = [
            f"{drive_name}\n{self._details(drive_name)}"
            for drive_name in drive_names
        ]
        print("\n\n".join(blocks))

        return ExitCode.OK

# SPDX-License-Identifier: GPL-3.0-or-later
"""The template every command follows."""

import argparse
from abc import ABC, abstractmethod
from typing import ClassVar

from disc_badger.cli.exit_code import ExitCode


class Command(ABC):
    """One `disc-badger` command.

    A command names itself, adds its own options to its parser, and carries
    itself out, returning an exit code.

    Attributes:
        name: What the user types, e.g. `eject`.
        help: One line for the command list, starting lower case, no full stop.
    """

    name: ClassVar[str]
    help: ClassVar[str]

    @abstractmethod
    def configure(self, parser: argparse.ArgumentParser) -> None:
        """Add this command's arguments and options.

        Args:
            parser: The command's own parser.
        """

    @abstractmethod
    def run(self, args: argparse.Namespace) -> ExitCode:
        """Carry out the command.

        Args:
            args: The parsed command line.

        Returns:
            How the command ended.
        """

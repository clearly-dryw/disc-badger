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
    """

    name: ClassVar[str]
    """What the user types, e.g. `eject`."""

    help: ClassVar[str]
    """One line for the command list, starting lower case, no full stop."""

    @abstractmethod
    def configure(self, parser: argparse.ArgumentParser) -> None:
        """Add this command's arguments and options."""

    @abstractmethod
    def run(self, args: argparse.Namespace) -> ExitCode:
        """Carry out the command; return an exit code."""

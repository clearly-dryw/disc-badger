# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for a command, so `main` is tested apart from real commands."""

import argparse
from typing import override

import pytest

from disc_badger import cli
from disc_badger.cli.command import Command
from disc_badger.cli.exit_code import ExitCode


class CommandFake(Command):
    """A command taking one `<drive>`, which records each run.

    Attributes:
        raises: The type of exception each run raises, or None to raise none.
        runs: The parsed command line of each run, in order.
    """

    name = "fake"
    help = "stand in for a real command"

    def __init__(self, raises: type[BaseException] | None = None) -> None:
        """Make the command.

        Args:
            raises: The type of exception each run raises, or None to raise
                none.
        """
        self.raises = raises
        self.runs: list[argparse.Namespace] = []

    @override
    def configure(self, parser: argparse.ArgumentParser) -> None:
        """Add the drive argument.

        Args:
            parser: The command's own parser.
        """
        # add_argument returns the argument it made, which isn't needed.
        _ = parser.add_argument("drive", help="the drive")

    @override
    def run(self, args: argparse.Namespace) -> ExitCode:
        """Record `args`, then raise `raises` if it was given.

        Args:
            args: The parsed command line.

        Returns:
            `ExitCode.OK`, if it doesn't raise.
        """
        self.runs.append(args)
        if self.raises is not None:
            raise self.raises
        return ExitCode.OK


def only_command_fake(
    monkeypatch: pytest.MonkeyPatch,
    command: CommandFake,
) -> None:
    """Make `command` the only one `main` knows, in place of the real ones.

    Args:
        monkeypatch: The test's monkeypatch, which undoes the change after it.
        command: The command `main` is to know.
    """
    monkeypatch.setattr(cli, "COMMANDS", (command,))

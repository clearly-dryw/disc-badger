# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for a command, so `main` is tested apart from real commands."""

import argparse
from typing import override

import pytest

from disc_badger import cli
from disc_badger.cli.command import Command
from disc_badger.cli.exit_code import ExitCode


class CommandFake(Command):
    """A command taking one `<drive>`, which records each run."""

    name = "fake"
    help = "stand in for a real command"

    def __init__(self, raises: type[BaseException] | None = None) -> None:
        """Make the command; `raises`, if given, is raised by each run."""
        self.raises = raises
        self.runs: list[argparse.Namespace] = []

    @override
    def configure(self, parser: argparse.ArgumentParser) -> None:
        # add_argument returns the argument it made, which isn't needed.
        _ = parser.add_argument("drive", help="the drive")

    @override
    def run(self, args: argparse.Namespace) -> ExitCode:
        self.runs.append(args)
        if self.raises is not None:
            raise self.raises
        return ExitCode.OK


def only_command_fake(
    monkeypatch: pytest.MonkeyPatch,
    command: CommandFake,
) -> None:
    """Make `command` the only one `main` knows, in place of the real ones."""
    monkeypatch.setattr(cli, "COMMANDS", (command,))

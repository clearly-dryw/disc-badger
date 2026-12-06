# SPDX-License-Identifier: GPL-3.0-or-later
"""The command-line interface: commands, options, output, and exit codes.

Each command is a class in its own module, following `Command`.
"""

import argparse
import sys
from collections.abc import Callable

from disc_badger.cli.command import Command
from disc_badger.cli.command_drives import CommandDrives
from disc_badger.cli.command_eject import CommandEject
from disc_badger.cli.exit_code import ExitCode
from disc_badger.cli.formatting import ArgumentParser, HelpFormatter

# To add a command, add its module and list it here. List the most used or most
# helpful first, not alphabetically, so a new user reading the help meets the
# commands they need before the rarer ones.
COMMANDS: tuple[Command, ...] = (CommandDrives(), CommandEject())
"""Every command, in the order the help lists them."""


def main(argv: list[str] | None = None) -> ExitCode:
    """Run `disc-badger` and return its exit code.

    `argv` is the command line without the program name; `None` means the real
    one (`sys.argv`). Tests pass their own.
    """
    parser = ArgumentParser(
        prog="disc-badger",
        description="Rips scratched DVDs, Blu-rays, and 4K UHDs.",
        epilog='Run "disc-badger <command> --help" for a command\'s options.',
        formatter_class=HelpFormatter,
        add_help=False,  # _add_help_option adds our own -h
    )
    subparsers = parser.add_subparsers(
        title="commands",
        dest="command",
        metavar="<command>",
    )
    _add_help_option(parser)

    # Give each command its own parser, so `disc-badger eject --help` shows only
    # eject's arguments.
    for command in COMMANDS:
        command_parser = subparsers.add_parser(
            command.name,
            help=command.help,
            description=f"{command.help[0].upper()}{command.help[1:]}.",
            formatter_class=HelpFormatter,
            add_help=False,  # _add_help_option adds our own -h
        )
        _add_help_option(command_parser)
        command.configure(command_parser)
        # Have parsing put the chosen command's run method in `args.run`, so
        # calling it below needs no list of names to check against.
        command_parser.set_defaults(run=command.run)

    # Parse the command line; usage errors and --help print and exit here.
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return ExitCode.OK
    run: Callable[[argparse.Namespace], ExitCode] = args.run
    # Stop at once on Ctrl+C, with a word instead of Python's traceback. Work
    # still waiting on a drive runs in threads Python doesn't wait for at exit
    # (`background`), so a stuck drive can't keep the command from stopping.
    try:
        return run(args)
    except KeyboardInterrupt:
        print("Stopping...", file=sys.stderr)
        return ExitCode.STOPPED


def _add_help_option(parser: argparse.ArgumentParser) -> None:
    """Add -h in its own "options" section, listed after everything else."""
    options = parser.add_argument_group("options")
    # add_argument returns the option it made, which isn't needed again.
    _ = options.add_argument(
        "-h",
        "--help",
        action="help",
        help="show this help message",
    )

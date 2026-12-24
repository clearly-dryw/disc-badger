# SPDX-License-Identifier: GPL-3.0-or-later
"""The command-line interface: commands, options, output, and exit codes.

Each command is a class in its own module, following `Command`.
"""

import argparse
import re
import sys
import traceback
from collections.abc import Callable
from pathlib import Path

from disc_badger.cli.command import Command
from disc_badger.cli.command_drives import CommandDrives
from disc_badger.cli.command_eject import CommandEject
from disc_badger.cli.exit_code import ExitCode
from disc_badger.cli.formatting import ArgumentParser, HelpFormatter
from disc_badger.cli.version import version_text

# To add a command, add its module and list it here. List the most used or most
# helpful first, not alphabetically, so a new user reading the help meets the
# commands they need before the rarer ones.
COMMANDS: tuple[Command, ...] = (CommandDrives(), CommandEject())
"""Every command, in the order the help lists them."""

ISSUES_URL = "https://github.com/clearly-dryw/disc-badger/issues"
"""Where to report a bug."""

_TRACEBACK_FILE = re.compile(r'^( *File ")(.+)(", line \d+)', re.MULTILINE)
"""A traceback line naming a file: what's before the path, it, and after."""


def _add_options(
    parser: argparse.ArgumentParser,
    version_line: str | None,
) -> None:
    """Add `-h`, and `--version` if given its line, in an "options" section.

    The section is listed after everything else.

    Args:
        parser: The parser to add them to.
        version_line: What `--version` prints, or None to leave it out.
    """
    options = parser.add_argument_group("options")
    # add_argument returns the option it made, which isn't needed again.
    _ = options.add_argument(
        "-h",
        "--help",
        action="help",
        help="show this help message",
    )
    if version_line is not None:
        _ = options.add_argument(
            "-V",
            "--version",
            action="version",
            version=version_line,
            help="show the version",
        )


def _shorten_path(path: str) -> str:
    """Return `path` from the directory Python imported it from, if any.

    Args:
        path: A file's full path, as a traceback gives it.

    Returns:
        `path` from the directory Python imported it from, or `path` as it is.
    """
    # The deepest directory Python imports from that holds the file: the
    # package's own, then the standard library's, and so on.
    file = Path(path)
    roots = [Path(entry) for entry in sys.path if entry]
    holders = [root for root in roots if file.is_relative_to(root)]
    if not holders:
        return path
    deepest = max(holders, key=lambda root: len(root.parts))
    return str(file.relative_to(deepest))


def _bug_report(error: Exception) -> str:
    """Return what to print for `error`, a bug: the details, then what to do.

    Args:
        error: The exception the bug raised.
    """
    # Shorten the traceback's file paths, which hold the user's directory and so
    # their account name, since they're asked to publish the report.
    details = _TRACEBACK_FILE.sub(
        lambda match: f"{match[1]}{_shorten_path(match[2])}{match[3]}",
        "".join(traceback.format_exception(error)),
    )

    # Put the plain words last, where the user's eye lands.
    return (
        f"{version_text()}\n"
        f"{details}\n"
        "Disc Badger hit a bug and stopped. Please report it, with everything "
        f"above, at:\n{ISSUES_URL}"
    )


def _run_command_line(argv: list[str] | None) -> ExitCode:
    """Parse the command line, run the command, and return its exit code.

    Args:
        argv: The command line without the program name, or None for the real
            one (`sys.argv[1:]`).

    Returns:
        The command's exit code, or `ExitCode.OK` if no command was given.

    Raises:
        SystemExit: If the command line asks for `--help` or `--version`, or has
            a usage error, as argparse does.
    """
    # Build the parser for `disc-badger` itself, with its options.
    parser = ArgumentParser(
        prog="disc-badger",
        description="Rips scratched DVDs, Blu-rays, and 4K UHDs.",
        epilog='Run "disc-badger <command> --help" for a command\'s options.',
        formatter_class=HelpFormatter,
        add_help=False,  # _add_options adds our own -h
    )
    subparsers = parser.add_subparsers(
        title="commands",
        dest="command",
        metavar="<command>",
    )
    _add_options(parser=parser, version_line=version_text())

    # Give each command its own parser, so `disc-badger eject --help` shows only
    # eject's arguments.
    for command in COMMANDS:
        command_parser = subparsers.add_parser(
            command.name,
            help=command.help,
            description=f"{command.help[0].upper()}{command.help[1:]}.",
            formatter_class=HelpFormatter,
            add_help=False,  # _add_options adds our own -h
        )
        _add_options(parser=command_parser, version_line=None)
        command.configure(command_parser)
        # Have parsing put the chosen command's run method in `args.run`, so
        # calling it below needs no list of names to check against.
        command_parser.set_defaults(run=command.run)

    # Parse the command line.
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return ExitCode.OK

    # Run the chosen command.
    run: Callable[[argparse.Namespace], ExitCode] = args.run
    return run(args)


def main(argv: list[str] | None = None) -> ExitCode:
    """Run `disc-badger` and return its exit code.

    Args:
        argv: The command line without the program name, or None for the real
            one (`sys.argv[1:]`). Tests pass their own.

    Returns:
        The exit code to end with.

    Raises:
        SystemExit: If the command line asks for `--help` or `--version`, or has
            a usage error, as argparse does.
    """
    try:
        return _run_command_line(argv)

    # Stop at once on Ctrl+C, with a word instead of Python's traceback. Work
    # still waiting on a drive runs in threads Python doesn't wait for at exit
    # (`background`), so a stuck drive can't keep the command from stopping.
    except KeyboardInterrupt:
        print("Stopping...", file=sys.stderr)
        return ExitCode.STOPPED

    # Catch any bug, and say how to report it. argparse's exits aren't
    # `Exception`s, so they pass through.
    except Exception as error:
        print(_bug_report(error), file=sys.stderr)
        return ExitCode.INTERNAL_ERROR

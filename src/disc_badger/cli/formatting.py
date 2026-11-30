# SPDX-License-Identifier: GPL-3.0-or-later
"""How help and usage errors are laid out, for every command alike."""

import argparse
import re
import sys
from collections.abc import Iterable
from typing import Any, NoReturn, override

from disc_badger.cli.exit_code import ExitCode


class HelpFormatter(argparse.HelpFormatter):
    """argparse's layout, with Disc Badger's conventions.

    - Usage lines read `disc-badger <command> [options]`, built from the
      command's real arguments.
    - Placeholders are written `<name>`.
    - Commands are listed once, under "commands".
    - Positional arguments are listed under "arguments".
    """

    @override
    def add_usage(
        self,
        usage: str | None,
        actions: Iterable[argparse.Action],
        groups: Iterable[Any],
        prefix: str | None = None,
    ) -> None:
        """Build the usage line ourselves, then let argparse print it.

        argparse would list every option in the usage line; ours lists the
        positional arguments and sums the options up as `[options]`.
        """
        actions = list(actions)  # it may be a one-pass iterator
        if usage is None:
            words = [self._prog]
            words += [
                self._usage_name(action)
                for action in actions
                if not action.option_strings
            ]
            if any(action.option_strings for action in actions):
                words.append("[options]")
            usage = " ".join(words)
        super().add_usage(usage, actions, groups, prefix)

    @override
    def start_section(self, heading: str | None) -> None:
        """Rename argparse's "positional arguments" heading."""
        if heading == "positional arguments":
            heading = "arguments"
        super().start_section(heading)

    @override
    def _format_action(self, action: argparse.Action) -> str:
        text = super()._format_action(action)
        if action.nargs == argparse.PARSER:
            # Keep only argparse's second list of commands: it first lists the
            # names as one choice, then each command with its help.
            lines = text.splitlines(keepends=True)[1:]
            text = "".join(_outdent_command(line) for line in lines)
        return text

    @override
    def _get_default_metavar_for_positional(
        self,
        action: argparse.Action,
    ) -> str:
        # Write placeholders as `<drive>`; argparse calls this for them, and
        # would otherwise write the bare name, `drive`.
        return f"<{action.dest}>"

    def _usage_name(self, action: argparse.Action) -> str:
        """Return how an argument appears in the usage line: `<drive>`."""
        if isinstance(action.metavar, str):
            return action.metavar
        return self._get_default_metavar_for_positional(action)


def _outdent_command(line: str) -> str:
    """Move a command's name 2 columns left, keeping its help where it was."""
    if not line.startswith("    ") or line.startswith("     "):
        return line  # a wrapped help line, already at the help column
    name, gap, rest = line[4:].partition("  ")
    if not gap:
        return "  " + line[4:]  # the help starts on the next line
    help_text = rest.lstrip(" ")
    spaces = len(gap) + len(rest) - len(help_text) + 2
    return f"  {name}{' ' * spaces}{help_text}"


class ArgumentParser(argparse.ArgumentParser):
    """argparse's parser, with usage errors in Disc Badger's style.

    For example::

        Error: missing <drive>.

        usage: disc-badger eject <drive> [options]
        Run "disc-badger eject --help" for details.
    """

    @override
    def error(self, message: str) -> NoReturn:
        """Print a usage error in Disc Badger's style, then exit."""
        # write returns how many characters it wrote, which isn't needed.
        _ = sys.stderr.write(f"Error: {_plain(message)}\n\n")
        _ = sys.stderr.write(self.format_usage())
        _ = sys.stderr.write(f'Run "{self.prog} --help" for details.\n')
        sys.exit(ExitCode.USAGE)


# argparse's wording for the errors we reword. If a Python release changes it,
# the original message is shown instead, and a test fails.
_REQUIRED = "the following arguments are required: "
_UNKNOWN_COMMAND = re.compile(r"^argument <command>: invalid choice: '([^']*)'")


def _plain(message: str) -> str:
    """Reword argparse's error message where we know a better form."""
    if message.startswith(_REQUIRED):
        names = message.removeprefix(_REQUIRED).split(", ")
        message = "missing " + ", ".join(_placeholder(name) for name in names)
    elif match := _UNKNOWN_COMMAND.match(message):
        message = f"{match.group(1)} isn't a command"
    return message if message.endswith(".") else message + "."


def _placeholder(name: str) -> str:
    """Turn `drive` into `<drive>`; leave options and placeholders."""
    if name.startswith(("-", "<")):
        return name
    return f"<{name}>"

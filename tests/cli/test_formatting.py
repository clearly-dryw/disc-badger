# SPDX-License-Identifier: GPL-3.0-or-later
"""The help and error layout, on parsers built just for the test."""

import argparse

import pytest

from disc_badger.cli.exit_code import ExitCode
from disc_badger.cli.formatting import ArgumentParser, HelpFormatter


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tool",
        formatter_class=HelpFormatter,
        add_help=False,
    )
    subparsers = parser.add_subparsers(title="commands", metavar="<command>")
    options = parser.add_argument_group("options")
    # add_argument and add_parser return what they made; only the parser is
    # needed.
    _ = options.add_argument(
        "-h",
        "--help",
        action="help",
        help="show this help message",
    )
    _ = subparsers.add_parser(
        "go",
        help="start",
        formatter_class=HelpFormatter,
    )
    _ = subparsers.add_parser(
        "a-name-longer-than-the-help-column",
        help="has its help on the next line",
    )
    return parser


def test_usage_line_is_built_from_the_arguments() -> None:
    help_text = build_parser().format_help()
    assert help_text.startswith("usage: tool <command> [options]\n")


def test_commands_are_listed_once_and_aligned_with_options() -> None:
    help_text = build_parser().format_help()
    assert "{" not in help_text
    assert "\n  <command>\n" not in help_text
    assert "\n  go" in help_text
    go_line = next(line for line in help_text.splitlines() if "start" in line)
    help_line = next(
        line for line in help_text.splitlines() if "-h, --help" in line
    )
    assert go_line.index("start") == help_line.index("show this help message")


def test_a_long_command_name_keeps_its_help() -> None:
    lines = build_parser().format_help().splitlines()
    name_at = lines.index("  a-name-longer-than-the-help-column")
    assert lines[name_at + 1].strip() == "has its help on the next line"


def test_positional_placeholders_and_section_title() -> None:
    parser = argparse.ArgumentParser(
        prog="tool go",
        formatter_class=HelpFormatter,
    )
    # add_argument returns the argument it made; only the parser is needed.
    _ = parser.add_argument("drive", help="the drive")
    help_text = parser.format_help()
    assert help_text.startswith("usage: tool go <drive> [options]\n")
    assert "\narguments:\n  <drive>" in help_text
    assert "positional arguments" not in help_text


def error_text(
    capsys: pytest.CaptureFixture[str],
    *argv: str,
) -> str:
    parser = ArgumentParser(prog="tool", formatter_class=HelpFormatter)
    # add_argument returns the argument it made; only the parser is needed.
    _ = parser.add_argument("first")
    _ = parser.add_argument("second")
    _ = parser.add_argument("--level", choices=["low", "high"])
    with pytest.raises(SystemExit) as exit_info:
        # It exits, so there is no result to use.
        _ = parser.parse_args(argv)
    assert exit_info.value.code == ExitCode.USAGE
    return capsys.readouterr().err


def test_usage_errors_have_a_hint(capsys: pytest.CaptureFixture[str]) -> None:
    text = error_text(capsys)
    assert text.startswith("Error: missing <first>, <second>.\n\nusage: tool ")
    assert text.endswith('Run "tool --help" for details.\n')


def test_other_errors_keep_argparse_wording(
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = error_text(capsys, "a", "b", "--level", "max")
    assert text.startswith("Error: argument --level: invalid choice: 'max'")
    assert text.splitlines()[0].endswith(".")

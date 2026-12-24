# SPDX-License-Identifier: GPL-3.0-or-later

import argparse
import pathlib

import pytest

from disc_badger import cli
from disc_badger.cli.exit_code import ExitCode
from disc_badger.cli.version import version_text
from tests.fakes import CommandFake, use_only_command


def test_every_command_has_a_name_help_and_options() -> None:
    names = [command.name for command in cli.COMMANDS]
    assert len(names) == len(set(names))
    for command in cli.COMMANDS:
        assert command.help
        command.configure(argparse.ArgumentParser())


def test_main_runs_the_named_command(monkeypatch: pytest.MonkeyPatch) -> None:
    command = CommandFake()
    use_only_command(monkeypatch=monkeypatch, command=command)
    assert cli.main(["fake", "D:"]) == ExitCode.OK
    assert [args.drive for args in command.runs] == ["D:"]


def test_ctrl_c_stops_any_command_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_only_command(
        monkeypatch=monkeypatch,
        command=CommandFake(raises=KeyboardInterrupt),
    )
    assert cli.main(["fake", "D:"]) == ExitCode.STOPPED
    assert capsys.readouterr().err == "Stopping...\n"


def test_a_bug_gives_the_details_then_how_to_report_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_only_command(
        monkeypatch=monkeypatch,
        command=CommandFake(raises=RuntimeError),
    )
    assert cli.main(["fake", "D:"]) == ExitCode.INTERNAL_ERROR
    stderr = capsys.readouterr().err
    assert stderr.startswith(f"{version_text()}\nTraceback")
    assert "\nRuntimeError\n" in stderr
    # File paths start where Python imported them from, without the directories
    # above, which hold the user's account name.
    short_path = pathlib.Path("disc_badger", "cli", "__init__.py")
    assert f'File "{short_path}"' in stderr
    assert str(pathlib.Path.home()) not in stderr
    assert stderr.endswith(
        "Disc Badger hit a bug and stopped. Please report it, with everything "
        f"above, at:\n{cli.ISSUES_URL}\n",
    )


@pytest.mark.parametrize("option", ["--version", "-V"])
def test_version_prints_the_version_line(
    option: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        # It exits, so there is no result to use.
        _ = cli.main([option])
    assert exit_info.value.code == ExitCode.OK
    assert capsys.readouterr().out == f"{version_text()}\n"


def test_no_command_prints_the_help(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_only_command(monkeypatch=monkeypatch, command=CommandFake())
    assert cli.main([]) == ExitCode.OK
    stdout = capsys.readouterr().out
    assert stdout.startswith("usage: disc-badger <command> [options]\n")
    commands_at, options_at = (
        stdout.index("\ncommands:\n"),
        stdout.index("\noptions:\n"),
    )
    assert commands_at < options_at
    assert "\n  fake " in stdout[commands_at:options_at]
    assert stdout.rstrip().endswith("for a command's options.")


def test_each_command_has_its_own_help(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for command in cli.COMMANDS:
        with pytest.raises(SystemExit) as exit_info:
            # It exits, so there is no result to use.
            _ = cli.main([command.name, "--help"])
        assert exit_info.value.code == ExitCode.OK
        stdout = capsys.readouterr().out
        assert stdout.startswith(f"usage: disc-badger {command.name}")
        assert "show this help message" in stdout


def test_unknown_command_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        # It exits, so there is no result to use.
        _ = cli.main(["spin"])
    assert exit_info.value.code == ExitCode.USAGE
    assert capsys.readouterr().err.startswith("Error: spin isn't a command.")


def test_missing_argument_names_it(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    use_only_command(monkeypatch=monkeypatch, command=CommandFake())
    with pytest.raises(SystemExit) as exit_info:
        # It exits, so there is no result to use.
        _ = cli.main(["fake"])
    assert exit_info.value.code == ExitCode.USAGE
    assert capsys.readouterr().err == (
        "Error: missing <drive>.\n"
        "\n"
        "usage: disc-badger fake <drive> [options]\n"
        'Run "disc-badger fake --help" for details.\n'
    )

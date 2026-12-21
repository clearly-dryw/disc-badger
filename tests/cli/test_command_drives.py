# SPDX-License-Identifier: GPL-3.0-or-later

import argparse
import sys

import pytest

from disc_badger.cli.command_drives import CommandDrives
from disc_badger.cli.exit_code import ExitCode
from disc_badger.drive import (
    DriveConnectError,
    DriveConnectReason,
    DriveDescription,
    DriveListError,
)

FAKE_DESCRIPTION = DriveDescription(
    vendor="FAKE",
    product="OPTICAL DRIVE",
    revision="1.00",
    connection="USB",
)


def _describe(drive_name: str) -> DriveDescription:
    """Describe a fake drive; `G:` gives no text.

    Args:
        drive_name: The drive's name.

    Returns:
        What the system knows about the drive.

    Raises:
        DriveConnectError: If the drive is `F:`.
    """
    if drive_name == "F:":
        raise DriveConnectError(
            drive_name=drive_name,
            os_error=5,
            report="Windows error 5",
            reason=DriveConnectReason.DENIED,
        )
    if drive_name == "G:":
        return DriveDescription(
            vendor=None,
            product=None,
            revision=None,
            connection="SATA",
        )
    return FAKE_DESCRIPTION


def _run_drives(drive_names: list[str]) -> ExitCode:
    """Run `drives` as if the system listed these drives.

    Args:
        drive_names: The names of the drives the system lists.

    Returns:
        How the command ended.
    """
    command = CommandDrives(
        list_drives=lambda: drive_names,
        describe_drive=_describe,
    )
    return command.run(argparse.Namespace())


# The expected output is written out, so a wrong format can't pass unnoticed.


def test_each_drive_is_listed_with_its_details(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run_drives(["D:", "E:"]) == ExitCode.OK
    assert capsys.readouterr().out == (
        "D:\n"
        "  Maker:       FAKE\n"
        "  Model:       OPTICAL DRIVE\n"
        "  Firmware:    1.00\n"
        "  Connection:  USB\n"
        "\n"
        "E:\n"
        "  Maker:       FAKE\n"
        "  Model:       OPTICAL DRIVE\n"
        "  Firmware:    1.00\n"
        "  Connection:  USB\n"
    )


def test_details_the_system_doesnt_give_are_unknown(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run_drives(["G:"]) == ExitCode.OK
    assert capsys.readouterr().out == (
        "G:\n"
        "  Maker:       unknown\n"
        "  Model:       unknown\n"
        "  Firmware:    unknown\n"
        "  Connection:  SATA\n"
    )


def test_a_drive_that_cant_be_described_says_why(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _run_drives(["F:"]) == ExitCode.OK
    assert capsys.readouterr().out == (
        "F:\n  Couldn't get its details (Windows error 5: access denied).\n"
    )


def test_no_drives_is_said_plainly(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run_drives([]) == ExitCode.OK
    assert capsys.readouterr().out == (
        "No optical drives found. A drive that was just plugged in can take a "
        "few seconds to appear.\n"
    )


def test_an_unsupported_system_says_so(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "platform", "FakeOS")
    assert CommandDrives().run(argparse.Namespace()) == (
        ExitCode.SOURCE_UNAVAILABLE
    )
    assert "doesn't support FakeOS" in capsys.readouterr().err


def test_a_failed_list_says_why(capsys: pytest.CaptureFixture[str]) -> None:
    def fail_to_list() -> list[str]:
        raise DriveListError(report="Windows error 31")

    command = CommandDrives(list_drives=fail_to_list)
    assert command.run(argparse.Namespace()) == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "Couldn't list the drives (Windows error 31: unrecognized).\n"
    )

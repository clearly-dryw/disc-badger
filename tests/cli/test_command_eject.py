# SPDX-License-Identifier: GPL-3.0-or-later

import argparse
import sys
import threading
from collections.abc import Callable

import pytest

from disc_badger.cli.command_eject import CommandEject
from disc_badger.cli.exit_code import ExitCode
from disc_badger.drive import CommandResult, Drive
from disc_badger.drive.inquiry import PeripheralDeviceType, PeripheralQualifier
from disc_badger.drive.transport.transport_windows import (
    DriveType,
    ErrorCode,
    TransportWindows,
)
from tests.fakes import (
    ERROR_GEN_FAILURE,
    GOOD,
    OS_FAILED,
    REFUSED,
    TransportFake,
    TransportWindowsCFake,
    make_inquiry_answer,
    pretend_windows,
)


@pytest.fixture(autouse=True)
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run as if on Windows: these tests use Windows drive names.

    Args:
        monkeypatch: The test's monkeypatch, which undoes the change after it.
    """
    pretend_windows(monkeypatch)


def eject(
    drive_name: str,
    connect_drive: Callable[[str], Drive] = Drive.connect,
) -> ExitCode:
    command = CommandEject(connect_drive=connect_drive)
    return command.run(argparse.Namespace(drive=drive_name))


def test_eject_succeeds(capsys: pytest.CaptureFixture[str]) -> None:
    fake = TransportFake(GOOD, GOOD)
    exit_code = eject(drive_name="d", connect_drive=lambda _: Drive(fake))
    assert exit_code == ExitCode.OK
    assert capsys.readouterr().out == "Ejected D:.\n"
    assert fake.disconnected


def test_the_drive_is_used_where_ctrl_c_cant_be_held_up() -> None:
    # Connecting may wait on the system for a long time; doing it in a daemon
    # thread lets Ctrl+C stop the command without waiting for it.
    daemon: list[bool] = []

    def connect(_drive_name: str) -> Drive:
        daemon.append(threading.current_thread().daemon)
        return Drive(TransportFake(GOOD, GOOD))

    assert eject(drive_name="D:", connect_drive=connect) == ExitCode.OK
    assert daemon == [True]


def test_eject_refused(capsys: pytest.CaptureFixture[str]) -> None:
    fake = TransportFake(GOOD, REFUSED)
    exit_code = eject(drive_name="D:", connect_drive=lambda _: Drive(fake))
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "The drive didn't eject (sense 5/53/02: the drive rejected the "
        "request). Press its eject button.\n"
    )
    assert fake.disconnected


def test_eject_undelivered(capsys: pytest.CaptureFixture[str]) -> None:
    fake = TransportFake(GOOD, OS_FAILED)
    exit_code = eject(drive_name="D:", connect_drive=lambda _: Drive(fake))
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "The drive didn't eject (Windows error 121: the drive didn't answer in "
        "time). Press its eject button.\n"
    )
    assert fake.disconnected


def _make_connect_drive(
    c_calls: TransportWindowsCFake,
) -> Callable[[str], Drive]:
    """Return a way to connect through the Windows transport and `c_calls`.

    Args:
        c_calls: The fake calls into C the transport makes.
    """

    def connect_drive(drive_name: str) -> Drive:
        return Drive(TransportWindows(drive_name=drive_name, c_calls=c_calls))

    return connect_drive


# The expected messages are written out, so a wrong format or number can't pass
# unnoticed.


def test_a_refused_connection_points_to_the_button(
    capsys: pytest.CaptureFixture[str],
) -> None:
    stuck = TransportWindowsCFake(
        device_handle=None,
        os_error=ErrorCode.INVALID_FUNCTION,
    )
    connect_drive = _make_connect_drive(stuck)
    exit_code = eject(drive_name="D:", connect_drive=connect_drive)
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "Couldn't connect to D: (Windows error 1: refused). Press its eject "
        "button.\n"
    )


def test_no_such_drive(capsys: pytest.CaptureFixture[str]) -> None:
    nothing = TransportWindowsCFake(drive_type=DriveType.NO_ROOT_DIR)
    connect_drive = _make_connect_drive(nothing)
    exit_code = eject(drive_name="Q:", connect_drive=connect_drive)
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "There is no drive Q: (Windows drive type 1: nothing at that letter). "
        "Check its letter.\n"
    )


def test_no_such_drive_found_on_connecting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = TransportWindowsCFake(
        device_handle=None,
        os_error=ErrorCode.FILE_NOT_FOUND,
    )
    connect_drive = _make_connect_drive(missing)
    exit_code = eject(drive_name="Q:", connect_drive=connect_drive)
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    expected = "There is no drive Q: (Windows error 2). Check its letter.\n"
    assert capsys.readouterr().err == expected


def test_a_drive_that_isnt_optical_is_left_alone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    hard_disk = TransportWindowsCFake(drive_type=DriveType.FIXED)
    connect_drive = _make_connect_drive(hard_disk)
    exit_code = eject(drive_name="C:", connect_drive=connect_drive)
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "C: isn't an optical drive (Windows drive type 3: fixed drive, such as "
        "a hard disk). Check its letter.\n"
    )


def test_unrecognized_connect_failures_name_the_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    failing = TransportWindowsCFake(
        device_handle=None,
        os_error=ERROR_GEN_FAILURE,
    )
    connect_drive = _make_connect_drive(failing)
    exit_code = eject(drive_name="D:", connect_drive=connect_drive)
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert capsys.readouterr().err == (
        "Couldn't connect to D: (Windows error 31: unrecognized). "
        "Press its eject button.\n"
    )


def _eject_device(
    inquiry_answer: CommandResult,
    capsys: pytest.CaptureFixture[str],
) -> str:
    """Eject a device that answers INQUIRY so.

    Args:
        inquiry_answer: What the device answers INQUIRY with.
        capsys: The test's captured output.

    Returns:
        What was printed to stderr.
    """
    fake = TransportFake(inquiry_answer=inquiry_answer)
    exit_code = eject(drive_name="D:", connect_drive=lambda _: Drive(fake))
    assert exit_code == ExitCode.SOURCE_UNAVAILABLE
    assert fake.disconnected
    return capsys.readouterr().err


def test_a_device_that_says_it_isnt_optical_is_left_alone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    disk = make_inquiry_answer(PeripheralDeviceType.DIRECT_ACCESS_BLOCK)
    assert _eject_device(inquiry_answer=disk, capsys=capsys) == (
        "D: isn't an optical drive (SCSI device type 0x00: direct access block "
        "device, such as a magnetic disk). Check its letter.\n"
    )


def test_a_drive_that_isnt_connected_says_to_check_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    not_connected = make_inquiry_answer(
        device_type=PeripheralDeviceType.CD_DVD,
        qualifier=PeripheralQualifier.NOT_CONNECTED,
    )
    assert _eject_device(inquiry_answer=not_connected, capsys=capsys) == (
        "D: has no device connected (SCSI peripheral qualifier 001b: not "
        "connected). Check that the drive is plugged in and switched on.\n"
    )


def test_a_device_that_doesnt_say_what_it_is_is_left_alone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _eject_device(inquiry_answer=OS_FAILED, capsys=capsys) == (
        "D: didn't say what kind of device it is (Windows error 121: the drive "
        "didn't answer in time). Press its eject button.\n"
    )


def test_a_device_with_unreadable_inquiry_data_is_left_alone(
    capsys: pytest.CaptureFixture[str],
) -> None:
    no_data = GOOD  # GOOD, but with no INQUIRY data
    assert _eject_device(inquiry_answer=no_data, capsys=capsys) == (
        "D: said what kind of device it is in a form Disc Badger can't read "
        "(INQUIRY data is 0 bytes (at least 36 bytes required)). Press its "
        "eject button.\n"
    )


def test_bad_drive_name_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert eject(drive_name="D:\\Videos") == ExitCode.USAGE
    assert "isn't a drive letter" in capsys.readouterr().err


def test_an_unsupported_system_says_so(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "platform", "FakeOS")
    assert eject(drive_name="D:") == ExitCode.SOURCE_UNAVAILABLE
    assert "doesn't support FakeOS" in capsys.readouterr().err

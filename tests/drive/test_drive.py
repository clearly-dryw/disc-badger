# SPDX-License-Identifier: GPL-3.0-or-later

import sys

import pytest

from disc_badger import drive
from disc_badger.drive import CommandError, commands
from disc_badger.drive.commands import (
    CommandNotAllowedError,
    DriveCommand,
    make_eject,
    make_inquiry,
    make_unlock,
)
from disc_badger.drive.inquiry import PeripheralDeviceType, PeripheralQualifier
from disc_badger.drive.scsi_status import ScsiStatus
from disc_badger.drive.transport import (
    CommandResult,
    DriveAnswer,
    DriveConnectError,
    DriveConnectReason,
    system,
)
from disc_badger.drive.transport.transport_windows import DriveType
from tests.fakes import (
    CAPACITY_DATA,
    CAPACITY_SECTOR_COUNT,
    GOOD,
    INQUIRY_DATA_OPTICAL_DRIVE,
    OS_FAILED,
    REFUSED,
    TransportFake,
    TransportWindowsCFake,
    make_inquiry_answer,
    pretend_windows,
)

# The commands `Drive` sends, built once for the tests to compare against.
INQUIRY = make_inquiry()
UNLOCK = make_unlock()
EJECT = make_eject()


def _catch_connect_error(inquiry_answer: CommandResult) -> DriveConnectError:
    """Make a Drive whose device answers INQUIRY so, which raises.

    Args:
        inquiry_answer: The device's answer to INQUIRY.

    Returns:
        The error `Drive` raised.
    """
    fake = TransportFake(inquiry_answer=inquiry_answer)
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = drive.Drive(fake)
    assert fake.sent == [(INQUIRY.cdb, INQUIRY.timeout_s)]  # nothing else
    assert fake.disconnected
    return error_info.value


def test_a_drive_is_asked_what_it_is_before_anything_else() -> None:
    fake = TransportFake()
    _ = drive.Drive(fake)  # an optical drive: nothing is raised
    # Written out, so a wrong command can't pass unnoticed.
    assert fake.sent == [(bytes.fromhex("12 00 00 00 60 00"), 10)]
    assert not fake.disconnected


def test_a_drive_keeps_what_it_said_it_is() -> None:
    inquiry_data = drive.Drive(TransportFake()).inquiry_data
    assert inquiry_data.raw == INQUIRY_DATA_OPTICAL_DRIVE
    assert (
        inquiry_data.vendor,
        inquiry_data.product,
        inquiry_data.revision,
    ) == (
        "FAKE",
        "OPTICAL DRIVE",
        "1.00",
    )


def test_a_device_that_isnt_optical_is_refused() -> None:
    disk = make_inquiry_answer(PeripheralDeviceType.DIRECT_ACCESS_BLOCK)
    error = _catch_connect_error(disk)
    assert error.reason is DriveConnectReason.NOT_OPTICAL
    assert error.drive_name == "D:"
    assert error.report == (
        "SCSI device type 0x00: direct access block device, such as a "
        "magnetic disk"
    )


def test_an_optical_drive_that_isnt_connected_is_refused() -> None:
    not_connected = make_inquiry_answer(
        device_type=PeripheralDeviceType.CD_DVD,
        qualifier=PeripheralQualifier.NOT_CONNECTED,
    )
    error = _catch_connect_error(not_connected)
    assert error.reason is DriveConnectReason.NOT_CONNECTED
    assert error.report == "SCSI peripheral qualifier 001b: not connected"


def test_the_device_type_is_checked_before_the_qualifier() -> None:
    disk_not_connected = make_inquiry_answer(
        device_type=PeripheralDeviceType.DIRECT_ACCESS_BLOCK,
        qualifier=PeripheralQualifier.NOT_CONNECTED,
    )
    error = _catch_connect_error(disk_not_connected)
    assert error.reason is DriveConnectReason.NOT_OPTICAL


@pytest.mark.parametrize(
    ("inquiry_answer", "reason", "report"),
    [
        (
            OS_FAILED,
            DriveConnectReason.INQUIRY_FAILED,
            "Windows error 121: the drive didn't answer in time",
        ),
        (
            REFUSED,
            DriveConnectReason.INQUIRY_FAILED,
            "sense 5/53/02: the drive rejected the request",
        ),
        (
            GOOD,  # it sent no data
            DriveConnectReason.INQUIRY_INVALID,
            "INQUIRY data is 0 bytes (at least 36 bytes required)",
        ),
        (
            DriveAnswer(
                scsi_status=ScsiStatus.GOOD,
                sense_data=None,
                data=INQUIRY_DATA_OPTICAL_DRIVE[:35],  # SPC-3 requires 36
            ),
            DriveConnectReason.INQUIRY_INVALID,
            "INQUIRY data is 35 bytes (at least 36 bytes required)",
        ),
    ],
)
def test_a_device_that_doesnt_say_what_it_is_is_refused(
    inquiry_answer: CommandResult,
    reason: DriveConnectReason,
    report: str,
) -> None:
    error = _catch_connect_error(inquiry_answer)
    assert error.reason is reason
    assert error.report == report


def test_a_drive_is_disconnected_if_asking_it_is_interrupted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = TransportFake()

    def interrupted(_: DriveCommand) -> CommandResult:
        raise KeyboardInterrupt  # such as the user pressing Ctrl+C

    monkeypatch.setattr(fake, "send", interrupted)
    with pytest.raises(KeyboardInterrupt):
        # It raises, so there is no result to use.
        _ = drive.Drive(fake)
    assert fake.disconnected


def test_eject_unlocks_then_ejects() -> None:
    fake = TransportFake(GOOD, GOOD)
    drive.Drive(fake).eject()
    # Written out, so a wrong command can't pass unnoticed.
    assert fake.sent == [
        (bytes.fromhex("12 00 00 00 60 00"), 10),  # sent by Drive itself
        (bytes.fromhex("1E 00 00 00 00 00"), 10),
        (bytes.fromhex("1B 00 00 00 02 00"), 30),
    ]


def test_a_failed_unlock_doesnt_stop_the_eject() -> None:
    fake = TransportFake(REFUSED, GOOD)
    drive.Drive(fake).eject()  # doesn't raise
    sent = [cdb for cdb, _ in fake.sent]
    assert sent == [INQUIRY.cdb, UNLOCK.cdb, EJECT.cdb]


def test_an_undelivered_unlock_doesnt_stop_the_eject() -> None:
    fake = TransportFake(OS_FAILED, GOOD)
    drive.Drive(fake).eject()  # doesn't raise
    sent = [cdb for cdb, _ in fake.sent]
    assert sent == [INQUIRY.cdb, UNLOCK.cdb, EJECT.cdb]


def test_a_refused_eject_raises() -> None:
    fake = TransportFake(GOOD, REFUSED)
    with pytest.raises(CommandError) as error_info:
        drive.Drive(fake).eject()
    assert error_info.value.result == REFUSED
    assert str(error_info.value) == (
        "sense 5/53/02: the drive rejected the request"
    )


def test_an_undelivered_eject_raises() -> None:
    fake = TransportFake(GOOD, OS_FAILED)
    with pytest.raises(CommandError) as error_info:
        drive.Drive(fake).eject()
    assert error_info.value.result == OS_FAILED
    assert str(error_info.value) == OS_FAILED.failure_reason()


def test_the_sectors_are_counted() -> None:
    fake = TransportFake(
        DriveAnswer(
            scsi_status=ScsiStatus.GOOD,
            sense_data=None,
            data=CAPACITY_DATA,
        ),
    )
    assert drive.Drive(fake).read_sector_count() == CAPACITY_SECTOR_COUNT
    # Written out, so a wrong command can't pass unnoticed.
    read_capacity = bytes.fromhex("25 00 00 00 00 00 00 00 00 00")
    assert fake.sent[-1] == (read_capacity, 10)


def test_a_refused_sector_count_raises() -> None:
    fake = TransportFake(REFUSED)
    with pytest.raises(CommandError) as error_info:
        # It raises, so there is no result to use.
        _ = drive.Drive(fake).read_sector_count()
    assert error_info.value.result == REFUSED


def test_a_sector_count_that_cant_be_used_raises() -> None:
    fake = TransportFake(
        DriveAnswer(
            scsi_status=ScsiStatus.GOOD,
            sense_data=None,
            data=CAPACITY_DATA[:4],
        ),
    )
    with pytest.raises(drive.CapacityDataError, match="4 bytes"):
        # It raises, so there is no result to use.
        _ = drive.Drive(fake).read_sector_count()


def test_a_read_returns_the_sectors() -> None:
    sectors = bytes(range(256)) * 16  # two sectors of 2,048 bytes
    answer = DriveAnswer(
        scsi_status=ScsiStatus.GOOD,
        sense_data=None,
        data=sectors,
    )
    fake = TransportFake(answer)
    assert drive.Drive(fake).read(lba=16, sector_count=2) == answer
    # Written out, so a wrong command can't pass unnoticed.
    read_16_and_17 = bytes.fromhex("A8 00 00 00 00 10 00 00 00 02 00 00")
    assert fake.sent[-1][0] == read_16_and_17


@pytest.mark.parametrize("result", [REFUSED, OS_FAILED])
def test_a_failed_read_is_returned_not_raised(result: CommandResult) -> None:
    fake = TransportFake(result)
    assert drive.Drive(fake).read(lba=16, sector_count=2) == result


def test_a_read_of_too_many_sectors_is_never_sent() -> None:
    fake = TransportFake()
    with pytest.raises(CommandNotAllowedError):
        # It raises, so there is no result to use.
        _ = drive.Drive(fake).read(lba=16, sector_count=33)
    assert [cdb for cdb, _ in fake.sent] == [INQUIRY.cdb]


def test_a_refused_command_is_never_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Make eject send a command the allowlist refuses: locking the tray.
    lock = DriveCommand(cdb=bytes.fromhex("1E 00 00 00 01 00"), timeout_s=10)
    monkeypatch.setattr(commands, "make_eject", lambda: lock)
    fake = TransportFake(GOOD)  # only the unlock is sent
    with pytest.raises(CommandNotAllowedError):
        drive.Drive(fake).eject()
    # Only INQUIRY and the unlock were sent; the lock never reached the drive.
    assert fake.sent == [
        (INQUIRY.cdb, INQUIRY.timeout_s),
        (UNLOCK.cdb, UNLOCK.timeout_s),
    ]


def test_each_command_keeps_its_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    longer = DriveCommand(cdb=EJECT.cdb, timeout_s=60)
    monkeypatch.setattr(commands, "make_eject", lambda: longer)
    fake = TransportFake(GOOD, GOOD)
    drive.Drive(fake).eject()
    assert fake.sent[-1] == (EJECT.cdb, 60)


def test_with_disconnects_the_drive() -> None:
    fake = TransportFake()
    with drive.Drive(fake):
        assert not fake.disconnected
    assert fake.disconnected


def test_with_disconnects_the_drive_after_an_exception() -> None:
    fake = TransportFake()
    with pytest.raises(KeyboardInterrupt), drive.Drive(fake):
        raise KeyboardInterrupt  # such as the user pressing Ctrl+C
    assert fake.disconnected


def test_windows_drive_names_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pretend_windows(monkeypatch)
    assert drive.Drive.normalize_name("d") == "D:"


def test_connect_normalizes_the_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pretend_windows(monkeypatch)
    names: list[str] = []

    def record(drive_name: str) -> TransportFake:
        names.append(drive_name)
        return TransportFake()

    # Stand in for connecting through a transport, so no real drive is needed.
    monkeypatch.setattr(system, "connect", record)
    _ = drive.Drive.connect("d")  # the drive itself isn't needed
    assert names == ["D:"]


def test_list_optical_drives_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pretend_windows(monkeypatch)
    # Stand in for the calls into Windows, so no real drive is needed.
    c_calls = TransportWindowsCFake(
        drive_type=DriveType.NO_ROOT_DIR,
        drive_types={"E:\\": DriveType.CDROM},
    )
    monkeypatch.setattr(
        system,
        "transport_windows_c",
        c_calls,
        raising=False,
    )
    assert drive.Drive.list_optical_drives() == ["E:"]


def test_describe_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pretend_windows(monkeypatch)
    # Stand in for the calls into Windows, so no real drive is needed.
    monkeypatch.setattr(
        system,
        "transport_windows_c",
        TransportWindowsCFake(),
        raising=False,
    )
    description = drive.Drive.describe("e")  # any form of the name
    assert (description.vendor, description.connection) == ("FAKE", "USB")


def test_connect_refuses_a_name_that_cant_be_a_drive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pretend_windows(monkeypatch)
    with pytest.raises(ValueError, match="isn't a drive letter"):
        # It raises, so there is no result to use.
        _ = drive.Drive.connect("D:\\Videos")


def test_an_unsupported_system_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "FakeOS")
    with pytest.raises(NotImplementedError, match="doesn't support FakeOS"):
        # It raises, so there is no result to use.
        _ = drive.Drive.normalize_name("D:")
    with pytest.raises(NotImplementedError, match="doesn't support FakeOS"):
        # It raises, so there is no result to use.
        _ = drive.Drive.connect("D:")
    with pytest.raises(NotImplementedError, match="doesn't support FakeOS"):
        # It raises, so there is no result to use.
        _ = drive.Drive.list_optical_drives()
    with pytest.raises(NotImplementedError, match="doesn't support FakeOS"):
        # It raises, so there is no result to use.
        _ = drive.Drive.describe("D:")

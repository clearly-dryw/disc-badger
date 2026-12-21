# SPDX-License-Identifier: GPL-3.0-or-later
"""Stand-ins for a transport: `TransportFake` and the answers it gives."""

from typing import ClassVar, override

from disc_badger.drive.commands import DriveCommand, OpcodeInquiry
from disc_badger.drive.inquiry import PeripheralQualifier
from disc_badger.drive.scsi_status import ScsiStatus
from disc_badger.drive.sense_data import SenseData
from disc_badger.drive.transport import (
    CommandResult,
    DriveAnswer,
    OsFailure,
    OsFailureKind,
    Transport,
    transport_windows,
)

# Sense data for a refusal because the tray is locked: sense key 5h ILLEGAL
# REQUEST, ASC/ASCQ 53h/02h MEDIUM REMOVAL PREVENTED. The codes are from T10's
# lists:
#
# - https://www.t10.org/lists/2sensekey.htm
# - https://www.t10.org/lists/asc-num.htm
#
# In fixed format (SPC-3 section 4.5.3): response code 70h in byte 0, the key in
# byte 2, additional sense length 0Ah in byte 7 (18 bytes in all), and the ASC
# and ASCQ in bytes 12 and 13.
SENSE_DATA_TRAY_LOCKED_FIXED = bytes.fromhex(
    "70 00 05 00 00 00 00 0A 00 00 00 00 53 02 00 00 00 00",
)
# In descriptor format (section 4.5.2): response code 72h in byte 0; the key,
# ASC, and ASCQ in bytes 1 to 3; and no descriptors after byte 7.
SENSE_DATA_TRAY_LOCKED_DESCRIPTOR = bytes.fromhex("72 05 53 02 00 00 00 00")

# Standard INQUIRY data for an optical drive, with a made-up identity (SPC-3
# section 6.4.2, table 81): qualifier 000b and device type 05h in byte 0, RMB
# (removable) in byte 1, version 05h (SPC-3) in byte 2, response data format 2
# in byte 3, additional length 31 in byte 4 (36 bytes in all), then the vendor,
# product, and revision.
INQUIRY_DATA_OPTICAL_DRIVE = (
    bytes([0x05, 0x80, 0x05, 0x02, 31, 0, 0, 0])
    + b"FAKE    "
    + b"OPTICAL DRIVE   "
    + b"1.00"
)

# READ CAPACITY data for a disc of 2,000,000 sectors (MMC-5 section 6.19.3,
# table 358): the last sector's address, 1,999,999, in bytes 0-3, and the sector
# size, 2,048 bytes, in bytes 4-7.
CAPACITY_SECTOR_COUNT = 2_000_000
CAPACITY_DATA = bytes.fromhex("00 1E 84 7F 00 00 08 00")

GOOD = DriveAnswer(scsi_status=ScsiStatus.GOOD, sense_data=None)
OPTICAL_DRIVE = DriveAnswer(
    scsi_status=ScsiStatus.GOOD,
    sense_data=None,
    data=INQUIRY_DATA_OPTICAL_DRIVE,
)
REFUSED = DriveAnswer(
    scsi_status=ScsiStatus.CHECK_CONDITION,
    sense_data=SenseData.parse(SENSE_DATA_TRAY_LOCKED_FIXED),
)
# A command the OS couldn't deliver, so the drive never answered: a timeout, as
# Windows reports one when a drive stops answering.
_SEM_TIMEOUT = transport_windows.ErrorCode.SEM_TIMEOUT
OS_FAILED = OsFailure(
    kind=OsFailureKind.TIMEOUT,
    os_error=_SEM_TIMEOUT,
    os_report=f"Windows error {_SEM_TIMEOUT}",
)


def make_inquiry_answer(
    device_type: int,
    qualifier: int = PeripheralQualifier.CONNECTED,
) -> DriveAnswer:
    """Return an answer to INQUIRY from a device of this type and qualifier.

    Args:
        device_type: The device's type; see `PeripheralDeviceType`.
        qualifier: Whether a device is there; see `PeripheralQualifier`.
    """
    first_byte = qualifier << 5 | device_type
    return DriveAnswer(
        scsi_status=ScsiStatus.GOOD,
        sense_data=None,
        data=bytes([first_byte]) + INQUIRY_DATA_OPTICAL_DRIVE[1:],
    )


class TransportFake(Transport):
    """Records the commands it is sent and answers them.

    INQUIRY gets `inquiry_answer`, an optical drive's unless set; every other
    command gets the next answer from a list. A command with no answer left
    fails the test, and so does an answer left unused when the test ends
    (`check_all_answered`, which `conftest.py` runs after every test).

    Attributes:
        made: Every fake made since the last `check_all_answered`.
        answers: The answers left for commands other than INQUIRY, next first.
        inquiry_answer: The answer to INQUIRY.
        sent: Each command sent, as its CDB and its timeout in seconds.
        disconnected: Whether it has been disconnected.
    """

    drive_name = "D:"
    made: ClassVar[list["TransportFake"]] = []

    def __init__(
        self,
        *answers: CommandResult,
        inquiry_answer: CommandResult = OPTICAL_DRIVE,
    ) -> None:
        self.answers = list(answers)
        self.inquiry_answer = inquiry_answer
        self.sent: list[tuple[bytes, int]] = []
        self.disconnected = False
        TransportFake.made.append(self)

    @override
    def disconnect(self) -> None:
        self.disconnected = True

    @override
    def send(self, command: DriveCommand) -> CommandResult:
        """Record the command, then return the answer to it.

        INQUIRY gets `inquiry_answer`; every other command gets the next of
        `answers`.

        Args:
            command: The command sent.

        Returns:
            `inquiry_answer` for INQUIRY, or the next of `answers`.

        Raises:
            AssertionError: If no answer is left.
        """
        if self.disconnected:
            raise RuntimeError("the fake transport is disconnected")
        self.sent.append((command.cdb, command.timeout_s))
        if command.cdb[:1] == bytes([OpcodeInquiry.opcode]):
            return self.inquiry_answer
        if not self.answers:
            message = f"no answer left for CDB [{command.cdb.hex(' ')}]"
            raise AssertionError(message)
        return self.answers.pop(0)

    @classmethod
    def check_all_answered(cls) -> None:
        """Check every fake made since the last check used all its answers.

        Raises:
            AssertionError: If one has answers left over: a command the test
                expected was never sent.
        """
        unused = [fake.answers for fake in cls.made if fake.answers]
        cls.made.clear()
        if unused:
            raise AssertionError(f"answers never used: {unused}")

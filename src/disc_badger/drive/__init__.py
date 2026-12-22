# SPDX-License-Identifier: GPL-3.0-or-later
"""The drive layer: `Drive`, one connected optical drive."""

# The drafts of the SCSI standards the drive layer is built from. Each module
# names the draft and section it relies on:
#
# - MMC-5 (MultiMedia Commands, for optical drives), revision 4:
#   https://www.13thmonkey.org/documentation/SCSI/mmc5r04.pdf
# - SPC-3 (SCSI Primary Commands, for every kind of device), revision 23:
#   https://www.13thmonkey.org/documentation/SCSI/spc3r23.pdf
# - MMC-3 (an earlier MultiMedia Commands), revision 10g:
#   https://archive.org/details/mmc3r10g
#
# The terms the drive layer uses:
#
# - SCSI (Small Computer System Interface): the command set computers use to
#   control storage devices, which optical drives understand whether they
#   connect by SATA or USB.
# - T10: the committee that writes the SCSI standards. It keeps public lists of
#   their codes.
# - A number ending in h, such as 12h: one in hexadecimal, as the drafts write
#   it.
# - A number ending in b, such as 010b: one in binary, as the drafts write it.
# - Sector: `disc` defines it.
# - LBA: `disc` defines it.
# - CDB (Command Descriptor Block): the bytes of one command: which command it
#   is, then its settings.
# - Opcode (operation code): a CDB's first byte, which names the command.
# - Status: the byte a drive answers every command with, saying how the command
#   went, such as GOOD or CHECK CONDITION.
# - Sense key: a number giving the kind of condition a drive reports, such as an
#   error reading the disc.
# - ASC (additional sense code): a number giving which condition a drive
#   reports, within its sense key.
# - ASCQ (additional sense code qualifier): a number giving detail on the ASC.
# - Sense data: a drive's report of an error or other condition, sent when a
#   command's status is CHECK CONDITION. In the standard formats, it gives the
#   condition's sense key, ASC, and ASCQ.

from typing import Self

from disc_badger.drive import commands
from disc_badger.drive.answers import CapacityDataError, parse_sector_count
from disc_badger.drive.commands import DriveCommand
from disc_badger.drive.inquiry import (
    InquiryData,
    InquiryDataError,
    PeripheralDeviceType,
    PeripheralQualifier,
)
from disc_badger.drive.sense_data import SenseCode, SenseData
from disc_badger.drive.transport import (
    CommandResult,
    DriveAnswer,
    DriveConnectError,
    DriveConnectReason,
    DriveDescription,
    DriveListError,
    OsFailure,
    OsFailureKind,
    Transport,
    system,
)

__all__ = [
    "CapacityDataError",
    "CommandError",
    "CommandResult",
    "Drive",
    "DriveAnswer",
    "DriveConnectError",
    "DriveConnectReason",
    "DriveDescription",
    "DriveListError",
    "InquiryData",
    "OsFailure",
    "OsFailureKind",
    "SenseCode",
    "SenseData",
]


class CommandError(Exception):
    """A command that failed; the message is why, from `failure_reason`.

    For example "sense 5/53/02: the drive rejected the request".

    Attributes:
        result: What came back: the drive's answer, or why there was none.
    """

    result: CommandResult

    def __init__(self, result: CommandResult) -> None:
        """Keep the failed command's result.

        Args:
            result: What came back from a command that failed.
        """
        super().__init__(result.failure_reason())
        self.result = result


class Drive:
    """One connected optical drive.

    Use a `Drive` in a `with` block, so it's disconnected even when something
    fails.

    Attributes:
        inquiry_data: What the drive said it is when connected, such as its
            maker and model.
    """

    inquiry_data: InquiryData

    def __init__(self, transport: Transport) -> None:
        """Take a connected transport, and check it reaches an optical drive.

        `connect` makes the transport for a real drive.

        Args:
            transport: A connected transport.

        Raises:
            DriveConnectError: If the device isn't an optical drive, has none
                connected, or doesn't say what it is. The transport is
                disconnected before the error is raised.
        """
        self._transport = transport

        # Ask the device what it is before anything else, on every system, so
        # only an optical drive is ever sent another command. If anything stops
        # either step, Ctrl+C included, disconnect, so the drive isn't left
        # connected.
        try:
            inquiry_data = self._request_inquiry_data()
            self._check_optical_drive(inquiry_data)
        except BaseException:
            transport.disconnect()
            raise
        self.inquiry_data = inquiry_data

    @classmethod
    def connect(cls, name: str) -> Self:
        """Connect to a drive by name, in any form `normalize_name` accepts.

        Args:
            name: The drive's name, such as `D:`.

        Returns:
            The connected drive.

        Raises:
            ValueError: If the name can't be a drive.
            DriveConnectError: If the drive can't be used or reached.
            NotImplementedError: If Disc Badger doesn't support this operating
                system.
        """
        return cls(system.connect(cls.normalize_name(name)))

    def disconnect(self) -> None:
        """Disconnect from the drive.

        Don't use the drive after this.
        """
        self._transport.disconnect()

    def __enter__(self) -> Self:
        """Start `with Drive.connect(...) as drive:`.

        Returns:
            The drive itself.
        """
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Disconnect at the end of `with`, even after an exception.

        Args:
            *exc_info: The exception that ended the `with` block, if any, as its
                type, value, and traceback; it isn't suppressed.
        """
        self.disconnect()

    def _send(self, command: DriveCommand) -> CommandResult:
        """Check a command against the allowlist, then send it.

        This is the only way a command reaches the drive. The allowlist is in
        `commands`.

        Args:
            command: The command to send.

        Returns:
            The drive's answer, or why there was none.
        """
        # Private, so callers outside Drive can only use its named operations,
        # such as eject: every command goes through a method this layer
        # designed, as well as the allowlist.
        commands.check_allowed(command)
        return self._transport.send(command)

    def _send_or_raise(self, command: DriveCommand) -> bytes:
        """Send one allowed command, and return its data.

        Args:
            command: The command to send.

        Returns:
            The data the drive sent back.

        Raises:
            CommandError: If the command fails.
        """
        # Operations use this when a failed command means they can't carry on,
        # so their callers get an exception rather than a result whose two types
        # they would have to sort.
        result = self._send(command)
        if isinstance(result, DriveAnswer) and result.succeeded():
            return result.data
        raise CommandError(result)

    def _request_inquiry_data(self) -> InquiryData:
        """Return the device's INQUIRY data.

        Raises:
            DriveConnectError: If INQUIRY fails, or its data can't be read.
        """
        # Attempt to read the INQUIRY data.
        try:
            data = self._send_or_raise(commands.make_inquiry())
        except CommandError as error:
            raise DriveConnectError(
                drive_name=self._transport.drive_name,
                os_error=None,
                report=str(error),
                reason=DriveConnectReason.INQUIRY_FAILED,
            ) from error

        # Attempt to parse the INQUIRY data.
        try:
            return InquiryData.parse(data)
        except InquiryDataError as error:
            raise DriveConnectError(
                drive_name=self._transport.drive_name,
                os_error=None,
                report=str(error),
                reason=DriveConnectReason.INQUIRY_INVALID,
            ) from error

    def _check_optical_drive(self, inquiry_data: InquiryData) -> None:
        """Check the device is a connected optical drive.

        Args:
            inquiry_data: What the device said it is.

        Raises:
            DriveConnectError: If it's another kind of device, or none is
                connected.
        """
        # The type comes first, as a device of another kind is the bigger
        # problem, even when none is connected either.
        if inquiry_data.peripheral_device_type != PeripheralDeviceType.CD_DVD:
            raise DriveConnectError(
                drive_name=self._transport.drive_name,
                os_error=None,
                report=inquiry_data.peripheral_device_type_report(),
                reason=DriveConnectReason.NOT_OPTICAL,
            )
        if inquiry_data.peripheral_qualifier != PeripheralQualifier.CONNECTED:
            raise DriveConnectError(
                drive_name=self._transport.drive_name,
                os_error=None,
                report=inquiry_data.peripheral_qualifier_report(),
                reason=DriveConnectReason.NOT_CONNECTED,
            )

    # Names --------------------------------------------------------------------

    @staticmethod
    def normalize_name(name: str) -> str:
        r"""Turn a drive name as typed into this operating system's form.

        On each operating system:

        - Windows: `D`, `D:`, `D:\`, `d:`, and `\\.\D:` all become `D:`.

        Args:
            name: The drive's name, as a user typed it.

        Returns:
            The name in this operating system's form, such as `D:`.

        Raises:
            ValueError: If it can't be a drive.
            NotImplementedError: If Disc Badger doesn't support this operating
                system.
        """
        return system.normalize_name(name)

    @staticmethod
    def describe(name: str) -> DriveDescription:
        """Return what the system knows about a drive, sending it nothing.

        Args:
            name: The drive's name, in any form `normalize_name` accepts.

        Raises:
            ValueError: If the name can't be a drive.
            DriveConnectError: If the drive can't be described.
            NotImplementedError: If Disc Badger doesn't support this operating
                system.
        """
        return system.describe_drive(system.normalize_name(name))

    @staticmethod
    def list_optical_drives() -> list[str]:
        """Return the names of the optical drives, sending them nothing.

        Raises:
            DriveListError: If the system can't list them.
            NotImplementedError: If Disc Badger doesn't support this operating
                system.
        """
        return system.list_optical_drives()

    # Tray ---------------------------------------------------------------------

    def eject(self) -> None:
        """Unlock the tray, then eject.

        The eject is tried even if the unlock fails.

        Raises:
            CommandError: If the eject fails.
        """
        # Unlock first: a lock another program left behind is the usual reason a
        # drive's eject button stops working. The unlock's result isn't needed,
        # since the eject is sent either way.
        _ = self._send(commands.make_unlock())
        # The eject returns no data.
        _ = self._send_or_raise(commands.make_eject())

    # Disc ---------------------------------------------------------------------

    def read_sector_count(self) -> int:
        """Return how many sectors the disc has.

        Raises:
            CommandError: If the drive doesn't say, as when it has no disc.
            CapacityDataError: If its answer can't be used.
        """
        return parse_sector_count(
            self._send_or_raise(commands.make_read_capacity()),
        )

    def read(
        self,
        lba: int,
        sector_count: int,
    ) -> CommandResult:
        """Read `sector_count` sectors, up to 32, from address `lba`.

        A failed read is returned, not raised, as sorting the results of reads,
        failed ones included, is the reader's job.

        Args:
            lba: The first sector's address, from 0 to `2**32 - 1`.
            sector_count: How many sectors to read, 1 to 32.

        Returns:
            The sectors' data, or why there's none.
        """
        return self._send(
            commands.make_read(lba=lba, sector_count=sector_count),
        )

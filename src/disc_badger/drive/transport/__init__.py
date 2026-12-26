# SPDX-License-Identifier: GPL-3.0-or-later
"""The drive layer's backend: transports, which carry commands to a drive.

`Transport` is the interface every transport follows. `system` picks the
transport for the operating system Disc Badger is running on.

Each operating system has two modules here: `transport_<system>`, with its
transport (such as `TransportWindows`) and everything it needs that works on any
system, and `transport_<system>_c`, with only the calls into that system's C
functions, which loads only on that system.

Modules outside the drive layer use `Drive` instead; only `Drive` and the
transports use this package directly.
"""

# The terms the transports use:
#
# - Pass-through: sending a SCSI command straight to a drive through the
#   operating system, which passes it on unchanged and returns the drive's
#   answer, rather than reading the disc through the system's file system.
# - Handle: the operating system's reference to a device a program has connected
#   to. Every request names it, and disconnecting releases it.
# - IOCTL (input/output control): a request asking a device's driver for
#   something other than reading or writing, such as a pass-through.
# - Control code: the number naming what an IOCTL asks for.

from dataclasses import dataclass
from enum import Enum, unique
from typing import Protocol

from disc_badger.drive.commands import DriveCommand
from disc_badger.drive.scsi_status import ScsiStatus, scsi_status_meaning
from disc_badger.drive.sense_data import SenseData

__all__ = [
    "CommandResult",
    "DriveAnswer",
    "DriveConnectError",
    "DriveConnectReason",
    "DriveDescription",
    "DriveListError",
    "OsFailure",
    "OsFailureKind",
    "Transport",
]


@unique
class DriveConnectReason(Enum):
    """Why `DriveConnectError` was raised, the same on every system."""

    NO_SUCH_DRIVE = "no such drive"
    NOT_OPTICAL = "not an optical drive"
    NOT_CONNECTED = "no device connected"
    INQUIRY_FAILED = "INQUIRY failed"
    INQUIRY_INVALID = "invalid INQUIRY data"
    DESCRIPTION_INVALID = "invalid drive description"
    REFUSED = "refused"
    DENIED = "access denied"
    UNRECOGNIZED = "unrecognized"


class DriveConnectError(Exception):
    """Disc Badger couldn't connect to a drive.

    Attributes:
        drive_name: The drive's normalized name, such as `D:`.
        os_error: The number of the operating system error `report` gives, or
            None when `report` is an answer that says its own meaning.
        report: What the system or the drive reported, in its own form: either
            an operating system error, whose meaning is `reason` ("Windows error
            5"), or an answer that says its own meaning ("Windows drive type 3:
            fixed drive, such as a hard disk", "SCSI device type 0x00: ...").
        reason: Why it couldn't connect, the same on every operating system.
    """

    def __init__(
        self,
        drive_name: str,
        os_error: int | None,
        report: str,
        reason: DriveConnectReason,
    ) -> None:
        """Record the drive, what was reported, and what it means.

        Args:
            drive_name: The drive's normalized name, such as `D:`.
            os_error: The number of the operating system error `report` gives,
                or None when `report` is an answer that says its own meaning.
            report: What the system or the drive reported, in its own form.
            reason: Why it couldn't connect, the same on every operating system.
        """
        self.drive_name = drive_name
        self.os_error = os_error
        self.report = report
        self.reason = reason
        message = f"couldn't connect to {drive_name} ({self.failure_reason()})"
        super().__init__(message)

    def failure_reason(self) -> str:
        """Return what was reported, then what it means.

        For example "Windows error 5: access denied", or "Windows drive type 3:
        fixed drive, such as a hard disk", which says its own meaning.
        """
        if self.os_error is None:
            return self.report  # it says its own meaning
        return f"{self.report}: {self.reason.value}"


@dataclass(frozen=True)
class DriveDescription:
    """What the system knows about a drive, read without connecting to it.

    The system takes the text from the drive's own INQUIRY answer, when it first
    finds the drive.

    Attributes:
        vendor: Who made it, as its T10 vendor ID, or None if the system gave
            none.
        product: Its model, or None if the system gave none.
        revision: Its firmware's version, or None if the system gave none.
        connection: How it's connected, such as "USB", or what the system
            reported.
    """

    vendor: str | None
    product: str | None
    revision: str | None
    connection: str


class DriveListError(Exception):
    """The system couldn't say which drives it has.

    Attributes:
        report: What the system reported, in its own form, such as "Windows
            error 8".
    """

    def __init__(self, report: str) -> None:
        """Record what the system reported.

        Args:
            report: What the system reported, in its own form.
        """
        self.report = report
        super().__init__(f"couldn't list the drives ({self.failure_reason()})")

    def failure_reason(self) -> str:
        """Return what the system reported, then what it means."""
        # Listing the drives has no documented way to fail, so no report has a
        # known meaning.
        return f"{self.report}: unrecognized"


@unique
class OsFailureKind(Enum):
    """What an `OsFailure` means, the same on every operating system.

    Each value is what the failure means to a user, in plain words. `INVALID`
    means a malformed or unsupported request: a bug in Disc Badger.
    `UNRECOGNIZED` is a failure the transport doesn't know, such as an error
    code no table lists; it's handled like `TRANSPORT`.
    """

    TIMEOUT = "the drive didn't answer in time"
    DENIED = "the operating system didn't allow the command"
    GONE = "the drive was disconnected"
    NO_MEDIUM = "there's no disc in the drive"
    INVALID = "the operating system rejected the request"
    TRANSPORT = "the connection to the drive failed"
    UNRECOGNIZED = "unrecognized"


@dataclass(frozen=True)
class OsFailure:
    """Why a command got no answer from the drive, as the system reported it.

    Either the call to the operating system failed, or it reported a fault on
    the way to the drive (such as a Linux host status).

    Attributes:
        kind: What it means, the same on every system; Disc Badger acts on this.
        os_error: The system's own number for it, for logs.
        os_report: The system's name for `os_error`, such as "Windows error
            121".
    """

    kind: OsFailureKind
    os_error: int
    os_report: str

    def succeeded(self) -> bool:
        """Return False: a command that got no answer didn't work."""
        return False

    def failure_reason(self) -> str:
        """Return why the command failed: the system's report, then its meaning.

        For example "Windows error 121: the drive didn't answer in time".
        """
        return f"{self.os_report}: {self.kind.value}"


@dataclass(frozen=True)
class DriveAnswer:
    """The drive's answer to a command: its status, sense data, and data.

    Attributes:
        scsi_status: The SCSI status, as a plain number. A drive may return
            values `ScsiStatus` doesn't name.
        sense_data: The drive's report on the command, or None when it sent
            none.
        data: The data the drive sent back: only what arrived, and only with
            GOOD. Empty for a command that receives none, such as an eject. A
            command may receive less than it asked for; `len(data)` says how
            much.
    """

    scsi_status: int
    sense_data: SenseData | None
    data: bytes = b""

    def __post_init__(self) -> None:
        """Check that data only comes with GOOD, as SCSI sends it.

        Raises:
            ValueError: If there's data with a status other than GOOD.
        """
        if self.data and not self.succeeded():
            raise ValueError("data comes only with a GOOD status")

    def succeeded(self) -> bool:
        """Return whether the command worked: the drive answered GOOD."""
        return self.scsi_status == ScsiStatus.GOOD

    def failure_reason(self) -> str:
        """Return why the command failed.

        The drive's report comes first, then what it means in plain words:
        "sense 5/53/02: the drive rejected the request", "SCSI status 0x08: the
        drive was busy". Call it only for a command that failed.
        """
        if self.succeeded():
            raise ValueError("no failure reason (the command succeeded)")
        # With CHECK CONDITION, the sense data says why when it gives a sense
        # key. Otherwise the status itself is the report.
        if (
            self.scsi_status == ScsiStatus.CHECK_CONDITION
            and self.sense_data is not None
        ):
            sense_report = self.sense_data.sense_report()
            sense_key_meaning = self.sense_data.sense_key_meaning()
            if sense_report is not None and sense_key_meaning is not None:
                return f"{sense_report}: {sense_key_meaning}"
        meaning = scsi_status_meaning(self.scsi_status)
        return f"SCSI status 0x{self.scsi_status:02X}: {meaning}"


type CommandResult = DriveAnswer | OsFailure
"""What came back from one command: the drive's answer, or why there was none.

Both have `succeeded` and `failure_reason`, so a caller that only needs to know
whether the command worked, and why not, doesn't have to ask which one it got.
A failed command's result is returned, not raised, so the code that sent it
decides what the failure means.
"""


class Transport(Protocol):
    """A connected drive that can run one command at a time.

    Attributes:
        drive_name: The drive's normalized name, such as `D:`.
    """

    drive_name: str

    def disconnect(self) -> None:
        """Give up the connection; calling it again does nothing."""
        ...

    def send(self, command: DriveCommand) -> CommandResult:
        """Send one command and return what came back.

        Call it only before `disconnect`.

        Args:
            command: The command to send.

        Returns:
            The drive's answer, or why there was none.
        """
        ...

# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows: SCSI pass-through to a drive, `TransportWindows`.

Everything here works on any operating system, so the tests check it everywhere.
The calls into Windows itself are in `transport_windows_c`, which `system`
passes to `TransportWindows`.
"""

# Where the Windows values below come from. Microsoft documents most of them:
#
# - "Defining I/O Control Codes", the CTL_CODE formula:
#   https://learn.microsoft.com/windows-hardware/drivers/kernel/defining-i-o-control-codes
# - "Specifying Device Types", FILE_DEVICE_CONTROLLER:
#   https://learn.microsoft.com/windows-hardware/drivers/kernel/specifying-device-types
# - "Generic Access Rights", GENERIC_READ, and GENERIC_WRITE:
#   https://learn.microsoft.com/windows/win32/secauthz/generic-access-rights
# - "CreateFileW", FILE_SHARE_READ, FILE_SHARE_WRITE, and OPEN_EXISTING:
#   https://learn.microsoft.com/windows/win32/api/fileapi/nf-fileapi-createfilew
#
# The rest appear only in the Windows SDK's headers (ntddscsi.h, devioctl.h);
# Microsoft's windows-sys bindings, generated from the SDK, give the same
# values: https://docs.rs/windows-sys/0.59.0/windows_sys/

import ctypes
import re
import string
from enum import IntEnum, unique
from typing import NewType, Protocol, override

from disc_badger.drive.commands import DriveCommand
from disc_badger.drive.safe_text import make_safe_text
from disc_badger.drive.scsi_status import ScsiStatus
from disc_badger.drive.sense_data import SenseData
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
)

################################################################################
# Drive names
################################################################################

# Match a drive letter, with or without the colon, a trailing backslash, or the
# `\\.\` device prefix Windows uses for raw drives.
_DRIVE_NAME = re.compile(r"^(?:\\\\\.\\)?([A-Za-z]):?\\?$")


def normalize_name(name: str) -> str:
    r"""Turn `D`, `D:`, `D:\`, `d:`, or `\\.\D:` into `D:`.

    Args:
        name: The drive's name, as a user typed it.

    Returns:
        The name as a capital letter and a colon, such as `D:`.

    Raises:
        ValueError: If it isn't a drive letter.
    """
    stripped = name.strip()
    match = _DRIVE_NAME.match(stripped)
    if match is None:
        shown = stripped or "an empty name"
        raise ValueError(f"{shown} isn't a drive letter such as D:")
    return f"{match.group(1).upper()}:"


def root_path(drive_name: str) -> str:
    r"""Return the drive's root directory, `D:\`, as GetDriveTypeW takes it.

    Args:
        drive_name: The drive's normalized name, such as `D:`.
    """
    return f"{drive_name}\\"


def device_path(drive_name: str) -> str:
    r"""Return the path to the drive itself, `\\.\D:`, not a file on it.

    Args:
        drive_name: The drive's normalized name, such as `D:`.
    """
    return f"\\\\.\\{drive_name}"


################################################################################
# Drive types
################################################################################


# Values from Microsoft's page for GetDriveTypeW:
# https://learn.microsoft.com/windows/win32/api/fileapi/nf-fileapi-getdrivetypew
@unique
class DriveType(IntEnum):
    """What kind of drive a letter is, as Windows reports it."""

    UNKNOWN = 0
    NO_ROOT_DIR = 1
    REMOVABLE = 2
    FIXED = 3
    REMOTE = 4
    CDROM = 5
    RAMDISK = 6


# What each drive type means, in plain words. Microsoft counts some flash drives
# as fixed, so a fixed drive is "such as" a hard disk.
_DRIVE_TYPE_MEANINGS: dict[int, str] = {
    DriveType.UNKNOWN: "unknown type",
    DriveType.NO_ROOT_DIR: "nothing at that letter",
    DriveType.REMOVABLE: "removable drive, such as a USB stick",
    DriveType.FIXED: "fixed drive, such as a hard disk",
    DriveType.REMOTE: "network drive",
    DriveType.CDROM: "optical drive",
    DriveType.RAMDISK: "RAM disk",
}


def drive_type_reason(drive_type: int) -> DriveConnectReason:
    """Return why a drive of this type, which isn't optical, can't be used.

    Args:
        drive_type: The drive's type, as GetDriveTypeW reports it.
    """
    if drive_type == DriveType.NO_ROOT_DIR:
        return DriveConnectReason.NO_SUCH_DRIVE
    return DriveConnectReason.NOT_OPTICAL


def drive_type_report(drive_type: int) -> str:
    """Return a drive type and its meaning, as `DriveConnectError` shows it.

    For example "Windows drive type 3: fixed drive, such as a hard disk".

    Args:
        drive_type: The drive's type, as GetDriveTypeW reports it.
    """
    meaning = _DRIVE_TYPE_MEANINGS.get(drive_type, "unrecognized")
    return f"Windows drive type {drive_type}: {meaning}"


################################################################################
# Error codes
################################################################################


# Values from Microsoft's lists of system error codes:
# https://learn.microsoft.com/windows/win32/debug/system-error-codes--0-499-
# https://learn.microsoft.com/windows/win32/debug/system-error-codes--1000-1299-
@unique
class ErrorCode(IntEnum):
    """A Windows error code that Disc Badger tells apart from the others."""

    INVALID_FUNCTION = 1
    FILE_NOT_FOUND = 2
    PATH_NOT_FOUND = 3
    ACCESS_DENIED = 5
    INVALID_HANDLE = 6
    NOT_READY = 21
    NOT_SUPPORTED = 50
    DEV_NOT_EXIST = 55
    INVALID_PARAMETER = 87
    SEM_TIMEOUT = 121
    IO_DEVICE = 1117
    DEVICE_NOT_CONNECTED = 1167


# What each Windows error code from sending a command means. Any other code is
# unrecognized.
_OS_FAILURE_KINDS: dict[int, OsFailureKind] = {
    ErrorCode.SEM_TIMEOUT: OsFailureKind.TIMEOUT,
    ErrorCode.ACCESS_DENIED: OsFailureKind.DENIED,
    ErrorCode.FILE_NOT_FOUND: OsFailureKind.GONE,
    ErrorCode.PATH_NOT_FOUND: OsFailureKind.GONE,
    ErrorCode.INVALID_HANDLE: OsFailureKind.GONE,
    ErrorCode.DEV_NOT_EXIST: OsFailureKind.GONE,
    ErrorCode.DEVICE_NOT_CONNECTED: OsFailureKind.GONE,
    ErrorCode.NOT_READY: OsFailureKind.NO_MEDIUM,  # how Windows reports no disc
    ErrorCode.NOT_SUPPORTED: OsFailureKind.INVALID,
    ErrorCode.INVALID_PARAMETER: OsFailureKind.INVALID,
    ErrorCode.IO_DEVICE: OsFailureKind.TRANSPORT,
}


def _os_error_report(os_error: int) -> str:
    """Return what a Windows error code is, such as "Windows error 121".

    Args:
        os_error: A Windows error code, as `last_error` returns it.
    """
    return f"Windows error {os_error}"


def os_failure_kind(os_error: int) -> OsFailureKind:
    """Return what a Windows error code from sending a command means.

    Args:
        os_error: A Windows error code, as `last_error` returns it.
    """
    return _OS_FAILURE_KINDS.get(os_error, OsFailureKind.UNRECOGNIZED)


def connect_reason(os_error: int) -> DriveConnectReason:
    """Translate a Windows error code from connecting to a drive.

    Args:
        os_error: A Windows error code, as `last_error` returns it.

    Returns:
        Why the drive couldn't be connected to, the same on every system.
    """
    if os_error in (ErrorCode.FILE_NOT_FOUND, ErrorCode.PATH_NOT_FOUND):
        return DriveConnectReason.NO_SUCH_DRIVE
    if os_error == ErrorCode.INVALID_FUNCTION:
        return DriveConnectReason.REFUSED
    if os_error == ErrorCode.ACCESS_DENIED:
        return DriveConnectReason.DENIED
    return DriveConnectReason.UNRECOGNIZED


################################################################################
# Pass-through structures
################################################################################

# Room for the drive's sense data. In fixed format, its fields take the first 18
# bytes, and a drive may add more, up to 252 in all (SPC-3 section 4.5.3). Room
# for all 252 means none is ever cut off.
SENSE_DATA_SIZE_BYTES = 252

# The structures below follow the 64-bit C headers, and a test checks their
# layout. Disc Badger runs only on 64-bit Python; `system` refuses any other.


class ScsiPassThroughDirect(ctypes.Structure):
    """Windows SCSI_PASS_THROUGH_DIRECT, field for field, from ntddscsi.h.

    "Direct": the drive reads and writes the caller's data buffer itself, rather
    than through a copy Windows makes.
    """

    # C starts each field at a multiple of its own size, and makes the
    # structure's size a multiple of its largest field's, adding padding where
    # needed; ctypes does the same. The comments below mark the padding.

    _fields_ = (
        ("Length", ctypes.c_uint16),
        ("ScsiStatus", ctypes.c_uint8),
        ("PathId", ctypes.c_uint8),
        ("TargetId", ctypes.c_uint8),
        ("Lun", ctypes.c_uint8),
        ("CdbLength", ctypes.c_uint8),
        ("SenseInfoLength", ctypes.c_uint8),
        ("DataIn", ctypes.c_uint8),
        # Padding: 3 bytes, so the next field starts at a multiple of 4 (12).
        ("DataTransferLength", ctypes.c_uint32),
        ("TimeOutValue", ctypes.c_uint32),
        # Padding: 4 bytes, so the next field starts at a multiple of 8 (24).
        ("DataBuffer", ctypes.c_void_p),
        ("SenseInfoOffset", ctypes.c_uint32),
        ("Cdb", ctypes.c_uint8 * 16),
        # Padding: 4 bytes, to make the size a multiple of 8 (56).
    )


class ScsiPassThroughBuffer(ctypes.Structure):
    """The buffer handed to Windows for one command.

    It holds `ScsiPassThroughDirect`, then room for the drive's sense data.
    """

    # Windows writes the sense data SenseInfoOffset bytes from the start of the
    # buffer, so it has to live in the same block of memory.

    _fields_ = (
        ("pass_through", ScsiPassThroughDirect),
        # Matches Microsoft's sample structure, so Sense starts at 60.
        ("Filler", ctypes.c_uint32),
        ("Sense", ctypes.c_uint8 * SENSE_DATA_SIZE_BYTES),
        # Padding: none, since the size is already a multiple of 8 (312).
    )


################################################################################
# Sending a command
################################################################################

# The control code that asks Windows to pass a SCSI command straight to the
# drive, with the drive reading and writing the data buffer directly. ntddscsi.h
# builds it with CTL_CODE::
#
#     CTL_CODE(FILE_DEVICE_CONTROLLER, 0x405, METHOD_BUFFERED,
#              FILE_READ_ACCESS | FILE_WRITE_ACCESS)
#     = (4 << 16) | ((1 | 2) << 14) | (0x405 << 2) | 0
#     = 0x4D014
IOCTL_SCSI_PASS_THROUGH_DIRECT = 0x4D014
# Direction of the data a command moves, from ntddscsi.h: from the drive, or
# none at all.
SCSI_IOCTL_DATA_IN = 1
SCSI_IOCTL_DATA_UNSPECIFIED = 2
# Data buffers start at a multiple of the page size, since some adapters require
# it. Windows' pages are 4 KiB on x64 and ARM64.
PAGE_SIZE_BYTES = 4096

type DataBuffer = ctypes.Array[ctypes.c_char]
"""Room for the data a command receives, which the drive writes directly."""


def make_data_buffer(command: DriveCommand) -> DataBuffer | None:
    """Return a page-aligned buffer for the data `command` receives.

    Args:
        command: The command to make the buffer for.

    Returns:
        The buffer, or None when the command receives no data.
    """
    size_bytes = command.data_in_size_bytes
    if size_bytes == 0:
        return None
    # Make room for a whole extra page, then start the buffer at the first page
    # boundary inside it. The buffer keeps the larger block alive.
    block = ctypes.create_string_buffer(size_bytes + PAGE_SIZE_BYTES)
    offset_bytes = -ctypes.addressof(block) % PAGE_SIZE_BYTES
    return (ctypes.c_char * size_bytes).from_buffer(block, offset_bytes)


def make_pass_through_buffer(
    command: DriveCommand,
    data_buffer: DataBuffer | None,
) -> ScsiPassThroughBuffer:
    """Return the buffer that sends `command`, receiving into `data_buffer`.

    Args:
        command: The command to send.
        data_buffer: The buffer for the data the command receives, or None for a
            command that receives none.
    """
    # Describe the command: its CDB, the room for sense data, and the timeout.
    cdb = command.cdb
    pass_through_buffer = ScsiPassThroughBuffer()
    pass_through = pass_through_buffer.pass_through
    pass_through.Length = ctypes.sizeof(ScsiPassThroughDirect)
    pass_through.CdbLength = len(cdb)
    pass_through.SenseInfoLength = SENSE_DATA_SIZE_BYTES
    pass_through.SenseInfoOffset = ScsiPassThroughBuffer.Sense.offset
    pass_through.TimeOutValue = command.timeout_s
    pass_through.Cdb[: len(cdb)] = list(cdb)

    # If the command receives data, point Windows to the data buffer.
    if data_buffer is None:
        pass_through.DataIn = SCSI_IOCTL_DATA_UNSPECIFIED
    else:
        pass_through.DataIn = SCSI_IOCTL_DATA_IN
        pass_through.DataTransferLength = len(data_buffer)
        pass_through.DataBuffer = ctypes.addressof(data_buffer)
    return pass_through_buffer


def parse_command_result(
    pass_through_buffer: ScsiPassThroughBuffer,
    data_buffer: DataBuffer | None,
    os_error: int | None,
) -> CommandResult:
    """Return what came back from sending `pass_through_buffer`.

    Args:
        pass_through_buffer: The buffer that was sent, which Windows filled in.
        data_buffer: The buffer the drive wrote its data into, or None for a
            command that receives none.
        os_error: Windows' error code when it couldn't deliver the command, or
            None if it did.
    """
    # Report a failed call as an OS error. A command the drive rejected is still
    # delivered, with a bad status.
    if os_error is not None:
        return OsFailure(
            kind=os_failure_kind(os_error),
            os_error=os_error,
            os_report=_os_error_report(os_error),
        )

    # If any data arrived, read it.
    pass_through = pass_through_buffer.pass_through
    data = b""
    if pass_through.ScsiStatus == ScsiStatus.GOOD and data_buffer is not None:
        # Windows writes back how many bytes arrived, which may be fewer than
        # asked for; the rest of the buffer isn't data. Never read past the
        # buffer, whatever the count says.
        received_size_bytes = min(
            pass_through.DataTransferLength,
            len(data_buffer),
        )
        data = data_buffer.raw[:received_size_bytes]

    # Return the drive's answer.
    return DriveAnswer(
        scsi_status=pass_through.ScsiStatus,
        sense_data=SenseData.parse(bytes(pass_through_buffer.Sense)),
        data=data,
    )


################################################################################
# Drive descriptions
################################################################################

# Windows keeps the INQUIRY answer of each drive it knows, and describes the
# drive from it, through a handle with no access (see `describe_drive`).
# Microsoft documents the request and its structures:
#
# - IOCTL_STORAGE_QUERY_PROPERTY:
#   https://learn.microsoft.com/windows/win32/api/winioctl/ni-winioctl-ioctl_storage_query_property
# - STORAGE_PROPERTY_QUERY, with STORAGE_PROPERTY_ID and STORAGE_QUERY_TYPE:
#   https://learn.microsoft.com/windows/win32/api/winioctl/ns-winioctl-storage_property_query
# - STORAGE_DEVICE_DESCRIPTOR:
#   https://learn.microsoft.com/windows/win32/api/winioctl/ns-winioctl-storage_device_descriptor
# - STORAGE_BUS_TYPE:
#   https://learn.microsoft.com/windows/win32/api/winioctl/ne-winioctl-storage_bus_type
#
# The control code isn't on Microsoft's page; winioctl.h builds it with
# CTL_CODE, and windows-sys gives the same value::
#
#     CTL_CODE(IOCTL_STORAGE_BASE, 0x500, METHOD_BUFFERED,
#              FILE_ANY_ACCESS)
#     = (0x2D << 16) | (0 << 14) | (0x500 << 2) | 0
#     = 0x2D1400
IOCTL_STORAGE_QUERY_PROPERTY = 0x2D1400
STORAGE_DEVICE_PROPERTY = 0  # StorageDeviceProperty: the device descriptor
PROPERTY_STANDARD_QUERY = 0  # PropertyStandardQuery: return the descriptor
NO_ACCESS = 0  # CreateFileW's dwDesiredAccess for a handle with no access

# Room for the descriptor and the text after it; the drive tested needed 120.
_DESCRIPTOR_ROOM_SIZE_BYTES = 1024


class StoragePropertyQuery(ctypes.Structure):
    """Windows STORAGE_PROPERTY_QUERY, field for field, from winioctl.h."""

    _fields_ = (
        ("PropertyId", ctypes.c_int32),  # STORAGE_PROPERTY_ID, a C enum
        ("QueryType", ctypes.c_int32),  # STORAGE_QUERY_TYPE, a C enum
        ("AdditionalParameters", ctypes.c_uint8 * 1),
        # Padding: 3 bytes, to make the size a multiple of 4 (12).
    )


class StorageDeviceDescriptor(ctypes.Structure):
    """Windows STORAGE_DEVICE_DESCRIPTOR, field for field, from winioctl.h.

    Disc Badger reads it from bytes, by these fields' offsets: Windows appends
    the text it points to, so the whole answer is longer than the structure.
    """

    _fields_ = (
        ("Version", ctypes.c_uint32),
        ("Size", ctypes.c_uint32),
        ("DeviceType", ctypes.c_uint8),
        ("DeviceTypeModifier", ctypes.c_uint8),
        ("RemovableMedia", ctypes.c_uint8),  # BOOLEAN
        ("CommandQueueing", ctypes.c_uint8),  # BOOLEAN
        # Each offset is from the start of the structure to null-terminated
        # ASCII text, or 0 if there is none.
        ("VendorIdOffset", ctypes.c_uint32),
        ("ProductIdOffset", ctypes.c_uint32),
        ("ProductRevisionOffset", ctypes.c_uint32),
        # Never read: Disc Badger doesn't look at serial numbers.
        ("SerialNumberOffset", ctypes.c_uint32),
        ("BusType", ctypes.c_int32),  # STORAGE_BUS_TYPE, a C enum
        ("RawPropertiesLength", ctypes.c_uint32),
        ("RawDeviceProperties", ctypes.c_uint8 * 1),
        # Padding: 3 bytes, to make the size a multiple of 4 (40).
    )


# The fields read, up to and including BusType.
_DESCRIPTOR_READ_SIZE_BYTES = StorageDeviceDescriptor.RawPropertiesLength.offset

# Where text can start at the earliest: after the fields, where the raw
# properties begin when there are none.
_DESCRIPTOR_TEXT_START = StorageDeviceDescriptor.RawDeviceProperties.offset


class DriveDescriptionError(ValueError):
    """A drive description too short to read; the message is the report."""


# Values from Microsoft's page for STORAGE_BUS_TYPE, linked above.
@unique
class BusType(IntEnum):
    """How a drive is connected, as Windows reports it."""

    UNKNOWN = 0x00
    SCSI = 0x01
    ATAPI = 0x02
    ATA = 0x03
    IEEE_1394 = 0x04
    SSA = 0x05
    FIBRE = 0x06
    USB = 0x07
    RAID = 0x08
    ISCSI = 0x09
    SAS = 0x0A
    SATA = 0x0B
    SD = 0x0C
    MMC = 0x0D
    VIRTUAL = 0x0E
    FILE_BACKED_VIRTUAL = 0x0F
    SPACES = 0x10
    NVME = 0x11
    SCM = 0x12
    UFS = 0x13
    NVMEOF = 0x14


# What each bus type means, in plain words.
_BUS_TYPE_MEANINGS: dict[int, str] = {
    BusType.UNKNOWN: "unknown",
    BusType.SCSI: "SCSI",
    BusType.ATAPI: "ATAPI",
    BusType.ATA: "ATA",
    BusType.IEEE_1394: "FireWire (IEEE 1394)",
    BusType.SSA: "SSA",
    BusType.FIBRE: "Fibre Channel",
    BusType.USB: "USB",
    BusType.RAID: "RAID",
    BusType.ISCSI: "iSCSI",
    BusType.SAS: "SAS",
    BusType.SATA: "SATA",
    BusType.SD: "SD card",
    BusType.MMC: "MMC card",
    BusType.VIRTUAL: "virtual",
    BusType.FILE_BACKED_VIRTUAL: "virtual, backed by a file",
    BusType.SPACES: "Storage Spaces",
    BusType.NVME: "NVMe",
    BusType.SCM: "storage-class memory",
    BusType.UFS: "UFS",
    BusType.NVMEOF: "NVMe over Fabrics",
}


def _parse_descriptor_text(
    raw: bytes,
    offset: int,
) -> str | None:
    """Return the text a descriptor's offset points to, or None if none.

    Args:
        raw: The descriptor's bytes, as Windows returned them.
        offset: Where the text starts, from the start of the descriptor.
    """
    # 0 means no text, and any other offset inside the fields themselves can't
    # be text either; an offset past what Windows returned can't be read.
    if offset < _DESCRIPTOR_TEXT_START or offset >= len(raw):
        return None
    # The text ends at its null byte, where make_safe_text stops.
    return make_safe_text(raw[offset:])


def _parse_descriptor_field(
    raw: bytes,
    field: str,
) -> int:
    """Return one 4-byte field of a descriptor, taken from its bytes.

    Args:
        raw: The descriptor's bytes, as Windows returned them.
        field: The field's name in `StorageDeviceDescriptor`.
    """
    offset: int = getattr(StorageDeviceDescriptor, field).offset
    return int.from_bytes(raw[offset : offset + 4], byteorder="little")


def bus_type_report(bus_type: int) -> str:
    """Return how a drive is connected, such as "USB".

    A type Microsoft's list doesn't give reads "Windows bus type 21:
    unrecognized".

    Args:
        bus_type: How Windows reports the drive's connection, as a
            STORAGE_BUS_TYPE.
    """
    meaning = _BUS_TYPE_MEANINGS.get(bus_type)
    if meaning is None:
        return f"Windows bus type {bus_type}: unrecognized"
    return meaning


def parse_drive_description(raw: bytes) -> DriveDescription:
    """Return the description in a STORAGE_DEVICE_DESCRIPTOR's bytes.

    Args:
        raw: The descriptor's bytes, as Windows returned them.

    Raises:
        DriveDescriptionError: If there are too few to read.
    """
    # Check there's enough to read.
    if len(raw) < _DESCRIPTOR_READ_SIZE_BYTES:
        message = (
            f"Windows drive description is {len(raw)} bytes "
            f"(at least {_DESCRIPTOR_READ_SIZE_BYTES} bytes required)"
        )
        raise DriveDescriptionError(message)

    # Read the text fields and the connection.
    return DriveDescription(
        vendor=_parse_descriptor_text(
            raw=raw,
            offset=_parse_descriptor_field(raw=raw, field="VendorIdOffset"),
        ),
        product=_parse_descriptor_text(
            raw=raw,
            offset=_parse_descriptor_field(raw=raw, field="ProductIdOffset"),
        ),
        revision=_parse_descriptor_text(
            raw=raw,
            offset=_parse_descriptor_field(
                raw=raw,
                field="ProductRevisionOffset",
            ),
        ),
        connection=bus_type_report(
            _parse_descriptor_field(raw=raw, field="BusType"),
        ),
    )


################################################################################
# The transport
################################################################################

# For connecting to a drive.
GENERIC_READ_WRITE = 0x80000000 | 0x40000000  # GENERIC_READ | GENERIC_WRITE
FILE_SHARE_READ_WRITE = 1 | 2  # FILE_SHARE_READ | FILE_SHARE_WRITE
OPEN_EXISTING = 3

Handle = NewType("Handle", int)
"""A Windows handle, as ctypes gives it to Python: an int.

In C it's pointer-sized (HANDLE), but only Windows knows what it refers to.
"""


class TransportWindowsC(Protocol):
    """The calls into Windows that `TransportWindows` makes.

    `transport_windows_c` follows it on Windows; tests use a fake. Each call
    reports failure by what it returns, as its Windows function does, rather
    than raising: `TransportWindows` decides what each failure means.
    """

    def get_logical_drives(self) -> int:
        """Return the drive letters in use, as bits, or 0 if the call failed."""
        ...

    def get_drive_type(self, root_path_name: str) -> int:
        """Return what kind of drive a root directory is on.

        Args:
            root_path_name: The root directory, as `root_path` returns it.
        """
        ...

    def create_file(
        self,
        file_name: str,
        desired_access: int,
        share_mode: int,
        creation_disposition: int,
    ) -> Handle | None:
        """Return a handle to a file or device, or None if Windows refused.

        Args:
            file_name: The path to the file or device.
            desired_access: The access asked for, CreateFileW's dwDesiredAccess.
            share_mode: What other handles may do, CreateFileW's dwShareMode.
            creation_disposition: What to do if the file exists or doesn't,
                CreateFileW's dwCreationDisposition.
        """
        ...

    def device_io_control(
        self,
        device_handle: Handle,
        io_control_code: int,
        in_buffer: ScsiPassThroughBuffer | StoragePropertyQuery,
        out_buffer: ScsiPassThroughBuffer | ctypes.Array[ctypes.c_char],
    ) -> int | None:
        """Send a request to a device, which answers in `out_buffer`.

        Args:
            device_handle: A handle to the device.
            io_control_code: The control code naming the request.
            in_buffer: The request.
            out_buffer: Room for the answer.

        Returns:
            How many bytes Windows wrote to `out_buffer`, or None if it refused.
        """
        ...

    def close_handle(self, device_handle: Handle) -> bool:
        """Close a handle.

        Args:
            device_handle: The handle to close.

        Returns:
            Whether Windows closed it.
        """
        ...

    def last_error(self) -> int:
        """Return Windows' error code for the last call."""
        ...


def _check_optical_drive(
    drive_name: str,
    c_calls: TransportWindowsC,
) -> None:
    """Refuse a name that isn't normalized, or a letter that isn't optical.

    Args:
        drive_name: The drive's name, as `normalize_name` returns it.
        c_calls: The calls into Windows.

    Raises:
        ValueError: If the name isn't normalized, a bug in the caller.
        DriveConnectError: If the letter isn't an optical drive.
    """
    # The name goes into a device path, so accept only a normalized drive
    # letter, which is all the drive layer passes.
    if normalize_name(drive_name) != drive_name:
        message = f"{drive_name!r} isn't a normalized drive name such as D:"
        raise ValueError(message)
    # Ask Windows what kind of drive the letter is, and refuse all but an
    # optical drive, so a hard disk or USB stick never even gets a handle.
    drive_type = c_calls.get_drive_type(root_path(drive_name))
    if drive_type != DriveType.CDROM:
        raise DriveConnectError(
            drive_name=drive_name,
            os_error=None,
            report=drive_type_report(drive_type),
            reason=drive_type_reason(drive_type),
        )


def _make_refused_error(
    drive_name: str,
    c_calls: TransportWindowsC,
) -> DriveConnectError:
    """Return the error for a call about the drive that Windows refused.

    Args:
        drive_name: The drive's normalized name, such as `D:`.
        c_calls: The calls into Windows, whose last error says why it refused.
    """
    os_error = c_calls.last_error()
    return DriveConnectError(
        drive_name=drive_name,
        os_error=os_error,
        report=_os_error_report(os_error),
        reason=connect_reason(os_error),
    )


class TransportWindows(Transport):
    """One optical drive connected for SCSI pass-through, e.g. `D:`.

    Attributes:
        drive_name: The drive's normalized name, such as `D:`.
    """

    def __init__(
        self,
        drive_name: str,
        c_calls: TransportWindowsC,
    ) -> None:
        """Connect to a drive through `c_calls`.

        Args:
            drive_name: The drive's name, as `normalize_name` returns it.
            c_calls: The calls into Windows: `transport_windows_c`, or a fake in
                tests.

        Raises:
            DriveConnectError: If the letter isn't an optical drive, or Windows
                refuses the connection.
        """
        # Check that the letter belongs to an optical drive.
        _check_optical_drive(drive_name=drive_name, c_calls=c_calls)
        self.drive_name = drive_name
        self._c_calls = c_calls

        # Get a handle to the drive itself, for reading and writing, as
        # pass-through needs. Share it: an exclusive handle can't be had while
        # another program, such as Windows Explorer, has a handle to the drive.
        device_handle = c_calls.create_file(
            file_name=device_path(drive_name),
            desired_access=GENERIC_READ_WRITE,
            share_mode=FILE_SHARE_READ_WRITE,
            creation_disposition=OPEN_EXISTING,
        )
        if device_handle is None:
            raise _make_refused_error(drive_name=drive_name, c_calls=c_calls)
        self._device_handle: Handle | None = device_handle

    @override
    def disconnect(self) -> None:
        """Give up the handle; calling it again does nothing."""
        # Windows reuses handle numbers, so closing one twice could close
        # another program's handle.
        if self._device_handle is None:
            return
        # CloseHandle's result is ignored: if it fails there is nothing more to
        # do, and the handle is given up either way.
        _ = self._c_calls.close_handle(self._device_handle)
        self._device_handle = None

    @override
    def send(self, command: DriveCommand) -> CommandResult:
        """Send one command, and return what came back.

        Call it only before `disconnect`.

        Args:
            command: The command to send.

        Returns:
            The drive's answer, or why there was none.
        """
        # Refuse once disconnected.
        if self._device_handle is None:
            raise RuntimeError(f"{self.drive_name} is disconnected")

        # Build the buffers: the pass-through buffer with the command, and the
        # buffer for any data the drive sends back.
        data_buffer = make_data_buffer(command)
        pass_through_buffer = make_pass_through_buffer(
            command=command,
            data_buffer=data_buffer,
        )

        # Send the buffer and get it back: Windows fills in ScsiStatus, Sense,
        # and the data when the drive answers. The answer is read from the
        # buffer's own fields, so how many bytes Windows wrote isn't needed.
        returned_size_bytes = self._c_calls.device_io_control(
            device_handle=self._device_handle,
            io_control_code=IOCTL_SCSI_PASS_THROUGH_DIRECT,
            in_buffer=pass_through_buffer,
            out_buffer=pass_through_buffer,
        )

        # Return what came back. Windows' error code means something only when
        # the call failed.
        delivered = returned_size_bytes is not None
        os_error = None if delivered else self._c_calls.last_error()
        return parse_command_result(
            pass_through_buffer=pass_through_buffer,
            data_buffer=data_buffer,
            os_error=os_error,
        )


################################################################################
# Listing and describing drives
################################################################################


def list_optical_drives(c_calls: TransportWindowsC) -> list[str]:
    """Return the letters Windows lists as optical drives, such as `D:`.

    Args:
        c_calls: The calls into Windows.

    Raises:
        DriveListError: If Windows can't say which letters are in use.
    """
    # Ask which letters are in use. Windows always has one in use, for its own
    # drive, so 0 means the call failed.
    letters_in_use = c_calls.get_logical_drives()
    if letters_in_use == 0:
        raise DriveListError(report=_os_error_report(c_calls.last_error()))

    # Name the letters in use: bit 0 is A, bit 1 is B, and so on.
    names = [
        f"{letter}:"
        for bit, letter in enumerate(string.ascii_uppercase)
        if letters_in_use >> bit & 1
    ]

    # Keep the ones Windows lists as optical drives, as connecting checks them;
    # nothing is sent to a drive.
    return [
        name
        for name in names
        if c_calls.get_drive_type(root_path(name)) == DriveType.CDROM
    ]


def describe_drive(
    drive_name: str,
    c_calls: TransportWindowsC,
) -> DriveDescription:
    """Return what Windows knows about an optical drive, sending it nothing.

    Args:
        drive_name: The drive's name, as `normalize_name` returns it.
        c_calls: The calls into Windows.

    Raises:
        DriveConnectError: If the drive can't be described.
    """
    # Check that the letter belongs to an optical drive.
    _check_optical_drive(drive_name=drive_name, c_calls=c_calls)

    # Get a handle to the drive. If Windows is still mounting a newly loaded
    # disc, getting one with read and write access can block for several
    # seconds, so use no access instead.
    device_handle = c_calls.create_file(
        file_name=device_path(drive_name),
        desired_access=NO_ACCESS,
        share_mode=FILE_SHARE_READ_WRITE,
        creation_disposition=OPEN_EXISTING,
    )
    if device_handle is None:
        raise _make_refused_error(drive_name=drive_name, c_calls=c_calls)

    # Ask Windows for the drive's description, then give up the handle, even if
    # the request failed.
    description_buffer = ctypes.create_string_buffer(
        _DESCRIPTOR_ROOM_SIZE_BYTES,
    )
    try:
        returned_size_bytes = c_calls.device_io_control(
            device_handle=device_handle,
            io_control_code=IOCTL_STORAGE_QUERY_PROPERTY,
            in_buffer=StoragePropertyQuery(
                PropertyId=STORAGE_DEVICE_PROPERTY,
                QueryType=PROPERTY_STANDARD_QUERY,
            ),
            out_buffer=description_buffer,
        )
        if returned_size_bytes is None:
            raise _make_refused_error(drive_name=drive_name, c_calls=c_calls)
    finally:
        # CloseHandle's result is ignored: if it fails there is nothing more to
        # do, and the handle is given up either way.
        _ = c_calls.close_handle(device_handle)

    # Read the maker, model, firmware, and connection from what Windows wrote. A
    # slice never runs past the buffer, whatever the count says.
    try:
        return parse_drive_description(
            description_buffer.raw[:returned_size_bytes],
        )
    except DriveDescriptionError as error:
        raise DriveConnectError(
            drive_name=drive_name,
            os_error=None,
            report=str(error),
            reason=DriveConnectReason.DESCRIPTION_INVALID,
        ) from error

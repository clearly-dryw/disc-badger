# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for `transport_windows_c`, the calls into Windows."""

import ctypes
from collections.abc import Mapping
from dataclasses import dataclass

from disc_badger.drive.scsi_status import ScsiStatus
from disc_badger.drive.transport.transport_windows import (
    DriveType,
    Handle,
    ScsiPassThroughBuffer,
    StoragePropertyQuery,
)

DEVICE_HANDLE = Handle(1234)  # any number: the fake only passes it back

# A Windows error code the transport doesn't name, since it treats it like any
# other it doesn't know, for tests to have the fake answer with. From
# Microsoft's lists of system error codes, which `transport_windows` links.
ERROR_GEN_FAILURE = 31  # "A device attached to the system is not functioning."

# Where the fake descriptor's text starts: just after the 40-byte structure.
_DESCRIPTOR_TEXT_START = 40
_VENDOR = b"FAKE\0"
_PRODUCT = b"OPTICAL DRIVE\0"
_REVISION = b"1.00\0"
_BUS_TYPE_USB = 7


def _pack_descriptor_field(value: int) -> bytes:
    """Return a 4-byte field of a descriptor, as Windows stores it.

    Args:
        value: The field's value.
    """
    return value.to_bytes(length=4, byteorder="little")


# Windows' description of the fake optical drive: a STORAGE_DEVICE_DESCRIPTOR
# (winioctl.h, linked from `transport_windows`), then the text it points to. No
# serial number: its offset is 0.
STORAGE_DESCRIPTOR_OPTICAL_DRIVE = (
    _pack_descriptor_field(
        _DESCRIPTOR_TEXT_START,
    )  # Version: the structure's size
    + _pack_descriptor_field(
        _DESCRIPTOR_TEXT_START + len(_VENDOR + _PRODUCT + _REVISION),
    )  # Size: the whole descriptor's
    + bytes([0x05, 0, 1, 0])  # CD/DVD, no modifier, removable, no queueing
    + _pack_descriptor_field(_DESCRIPTOR_TEXT_START)  # VendorIdOffset
    + _pack_descriptor_field(_DESCRIPTOR_TEXT_START + len(_VENDOR))
    + _pack_descriptor_field(_DESCRIPTOR_TEXT_START + len(_VENDOR + _PRODUCT))
    + _pack_descriptor_field(0)  # SerialNumberOffset: none
    + _pack_descriptor_field(_BUS_TYPE_USB)
    + _pack_descriptor_field(0)  # RawPropertiesLength
    + bytes(4)  # RawDeviceProperties and padding
    + _VENDOR
    + _PRODUCT
    + _REVISION
)


@dataclass(frozen=True)
class WindowsAnswer:
    """What Windows writes into a delivered command's buffers from the drive.

    Attributes:
        scsi_status: The status the drive answers with.
        sense_data: The sense data the drive sends; empty leaves the buffer as
            zeros.
        data: The data the drive sends; as much as the data buffer holds
            arrives.
    """

    scsi_status: int = ScsiStatus.GOOD
    sense_data: bytes = b""
    data: bytes = b""


class TransportWindowsCFake:
    r"""Stands in for `transport_windows_c`: records calls, answers as set.

    Tests may set `letters_in_use` and `storage_descriptor` themselves.

    Attributes:
        drive_type: The type of every letter but those in `drive_types`.
        drive_types: The type of each letter that isn't of `drive_type`, by root
            path such as `D:\`.
        letters_in_use: What GetLogicalDrives answers: one bit per letter, bit 0
            for A. With `drive_types`, only its letters are in use; otherwise
            `C:` and `D:`.
        storage_descriptor: What a description request returns; None makes it
            fail.
        device_handle: The handle connecting gets; None makes connecting fail,
            with `os_error`.
        windows_answer: What Windows writes for each command sent; None makes
            sending fail, with `os_error`.
        os_error: The error code `last_error` returns.
        calls: Each call made, as its name and what it was given.
    """

    def __init__(
        self,
        *,
        drive_type: int = DriveType.CDROM,
        drive_types: Mapping[str, int] | None = None,
        device_handle: Handle | None = DEVICE_HANDLE,
        windows_answer: WindowsAnswer | None = WindowsAnswer(),
        os_error: int = 0,
    ) -> None:
        self.drive_type = drive_type
        self.drive_types = drive_types or {}
        self.letters_in_use = sum(
            1 << (ord(root_path[0]) - ord("A"))
            for root_path in drive_types or ("C:\\", "D:\\")
        )
        self.storage_descriptor: bytes | None = STORAGE_DESCRIPTOR_OPTICAL_DRIVE
        self.device_handle = device_handle
        self.windows_answer = windows_answer
        self.os_error = os_error
        self.calls: list[tuple[object, ...]] = []

    def get_logical_drives(self) -> int:
        self.calls.append(("get_logical_drives",))
        return self.letters_in_use

    def get_drive_type(self, root_path_name: str) -> int:
        self.calls.append(("get_drive_type", root_path_name))
        return self.drive_types.get(root_path_name, self.drive_type)

    def create_file(
        self,
        file_name: str,
        desired_access: int,
        share_mode: int,
        creation_disposition: int,
    ) -> Handle | None:
        self.calls.append(
            (
                "create_file",
                file_name,
                desired_access,
                share_mode,
                creation_disposition,
            ),
        )
        return self.device_handle

    def _pass_through(
        self,
        device_handle: Handle,
        io_control_code: int,
        in_buffer: ScsiPassThroughBuffer,
        out_buffer: ScsiPassThroughBuffer | ctypes.Array[ctypes.c_char],
    ) -> int | None:
        """Answer a command sent through SCSI pass-through.

        Args:
            device_handle: The handle the command is sent to.
            io_control_code: The control code naming the request.
            in_buffer: The command.
            out_buffer: Room for the answer, which must be `in_buffer` itself,
                as pass-through answers in the buffer it's sent.

        Returns:
            How many bytes Windows wrote to `out_buffer`, or None if it refused.
        """
        if out_buffer is not in_buffer:
            raise ValueError("pass-through answers in the buffer it's sent")
        pass_through = in_buffer.pass_through
        cdb = bytes(pass_through.Cdb)[: pass_through.CdbLength]
        self.calls.append(
            ("device_io_control", device_handle, io_control_code, cdb),
        )
        answer = self.windows_answer
        if answer is None:
            return None
        pass_through.ScsiStatus = answer.scsi_status
        in_buffer.Sense[: len(answer.sense_data)] = list(answer.sense_data)
        # Write the data into the data buffer, no more than it holds, and say
        # how much arrived, as Windows does. memmove returns the buffer's
        # address, which isn't needed.
        received = answer.data[: pass_through.DataTransferLength]
        if received:
            _ = ctypes.memmove(pass_through.DataBuffer, received, len(received))
        pass_through.DataTransferLength = len(received)
        return ctypes.sizeof(in_buffer)

    def _query_property(
        self,
        device_handle: Handle,
        io_control_code: int,
        in_buffer: StoragePropertyQuery,
        out_buffer: ScsiPassThroughBuffer | ctypes.Array[ctypes.c_char],
    ) -> int | None:
        """Answer a request for the drive's description.

        Args:
            device_handle: The handle the request is sent to.
            io_control_code: The control code naming the request.
            in_buffer: The request.
            out_buffer: Room for the description.

        Returns:
            How many bytes Windows wrote to `out_buffer`, or None if it refused.
        """
        out_size_bytes = ctypes.sizeof(out_buffer)
        self.calls.append(
            (
                "device_io_control",
                device_handle,
                io_control_code,
                in_buffer.PropertyId,
                in_buffer.QueryType,
                out_size_bytes,
            ),
        )
        if self.storage_descriptor is None:
            return None
        # Write the description, no more than the buffer holds, and say how much
        # was written, as Windows does. memmove returns the buffer's address,
        # which isn't needed.
        written = self.storage_descriptor[:out_size_bytes]
        _ = ctypes.memmove(ctypes.byref(out_buffer), written, len(written))
        return len(written)

    def device_io_control(
        self,
        device_handle: Handle,
        io_control_code: int,
        in_buffer: ScsiPassThroughBuffer | StoragePropertyQuery,
        out_buffer: ScsiPassThroughBuffer | ctypes.Array[ctypes.c_char],
    ) -> int | None:
        """Answer a request for the drive's description, or a command.

        Args:
            device_handle: The handle the request is sent to.
            io_control_code: The control code naming the request.
            in_buffer: The request, or the command.
            out_buffer: Room for the answer; for a command, `in_buffer` itself.

        Returns:
            How many bytes Windows wrote to `out_buffer`, or None if it refused.
        """
        if isinstance(in_buffer, StoragePropertyQuery):
            return self._query_property(
                device_handle=device_handle,
                io_control_code=io_control_code,
                in_buffer=in_buffer,
                out_buffer=out_buffer,
            )
        return self._pass_through(
            device_handle=device_handle,
            io_control_code=io_control_code,
            in_buffer=in_buffer,
            out_buffer=out_buffer,
        )

    def close_handle(self, device_handle: Handle) -> bool:
        self.calls.append(("close_handle", device_handle))
        return True

    def last_error(self) -> int:
        return self.os_error

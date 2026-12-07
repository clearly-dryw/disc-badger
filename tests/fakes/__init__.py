# SPDX-License-Identifier: GPL-3.0-or-later
"""Stand-ins the tests use in place of real drives, systems, and transports.

Each module stands in for the source module of the same name. This package
re-exports every name, so tests import them from `tests.fakes` itself.
"""

from tests.fakes.command import CommandFake, only_command_fake
from tests.fakes.system import pretend_windows
from tests.fakes.transport import (
    CAPACITY_DATA,
    CAPACITY_SECTOR_COUNT,
    GOOD,
    INQUIRY_DATA_OPTICAL_DRIVE,
    OPTICAL_DRIVE,
    OS_FAILED,
    REFUSED,
    SENSE_DATA_TRAY_LOCKED_DESCRIPTOR,
    SENSE_DATA_TRAY_LOCKED_FIXED,
    TransportFake,
    inquiry_answer_for,
)
from tests.fakes.transport_windows_c import (
    DEVICE_HANDLE,
    ERROR_GEN_FAILURE,
    STORAGE_DESCRIPTOR_OPTICAL_DRIVE,
    TransportWindowsCFake,
    WindowsAnswer,
)

__all__ = [
    "CAPACITY_DATA",
    "CAPACITY_SECTOR_COUNT",
    "DEVICE_HANDLE",
    "ERROR_GEN_FAILURE",
    "GOOD",
    "INQUIRY_DATA_OPTICAL_DRIVE",
    "OPTICAL_DRIVE",
    "OS_FAILED",
    "REFUSED",
    "SENSE_DATA_TRAY_LOCKED_DESCRIPTOR",
    "SENSE_DATA_TRAY_LOCKED_FIXED",
    "STORAGE_DESCRIPTOR_OPTICAL_DRIVE",
    "CommandFake",
    "TransportFake",
    "TransportWindowsCFake",
    "WindowsAnswer",
    "inquiry_answer_for",
    "only_command_fake",
    "pretend_windows",
]
